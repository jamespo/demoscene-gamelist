#!/usr/bin/env python3
"""Make "drawer" style Amiga demo HDFs start on batocera (libretro-puae).

Most demo HDFs are just a Workbench drawer: the demo files plus icons, meant
to be double-clicked from a running Workbench. They have no
S/Startup-Sequence, so puae boots its WHDLoad helper volume, finds no .slave
and falls back to a file requester (the "select file / Disk.info" dialog).

The WHDLoad helper does run DH0:load if the HDF has one, after it has set up
C:, LIBS: (xpk, xfd, reqtools, powerpacker, asl, lowlevel ...), ENV: and T:.
This tool writes such a `load` script into each HDF: it adds the demo's own
Libs/Fonts, CDs to the demo's drawer and runs the main program, which it
picks from the icons and executables in the HDF.

    ./hdfload.py scan  "HDF Demos"              # show what would be run
    ./hdfload.py apply "HDF Demos"              # write load scripts
    ./hdfload.py apply "HDF Demos" --only X.hdf # just one
    ./hdfload.py remove "HDF Demos"             # take them out again
    ./hdfload.py cpu "HDF Demos" --write-conf /userdata/system/batocera.conf  # CPU per demo

Needs amitools (pure python). If it is not installed, the wheel is fetched
from PyPI into .hdfload-cache/ next to this script and imported from there (batocera has no pip).
Keep puae's "WHDLoad" option on (puae_use_whdload = files): it is what runs
the load script.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

MARKER = "; hdfload"
LOAD_NAME = "load"

AMITOOLS_WHL = "amitools-0.11.0-py3-none-any.whl"
AMITOOLS_URL = (
    "https://files.pythonhosted.org/packages/22/fa/"
    "c3eb298553cbf58f5a215b0678c553411a99ff57a9ffa1a982c9006af7f7/" + AMITOOLS_WHL
)
AMITOOLS_SHA256 = "b847e5ca22434d67c53e90c43074c5870905ceaa1237711fb9c4c35a038c8453"


def import_amitools():
    try:
        import amitools  # noqa: F401
    except ImportError:
        cache = Path(__file__).resolve().parent / ".hdfload-cache"
        whl = cache / AMITOOLS_WHL
        if not whl.exists():
            cache.mkdir(exist_ok=True)
            print(f"amitools not installed: fetching {AMITOOLS_WHL} from PyPI", file=sys.stderr)
            data = urllib.request.urlopen(AMITOOLS_URL, timeout=60).read()
            if hashlib.sha256(data).hexdigest() != AMITOOLS_SHA256:
                sys.exit("amitools wheel checksum mismatch")
            whl.write_bytes(data)
        sys.path.insert(0, str(whl))
    global BlkDevFactory, ADFSVolume, FSString
    from amitools.fs.ADFSVolume import ADFSVolume
    from amitools.fs.blkdev.BlkDevFactory import BlkDevFactory
    from amitools.fs.FSString import FSString


# ---------------------------------------------------------------- filesystem

@dataclass
class Entry:
    name: str
    is_dir: bool
    size: int = 0
    node: object = None
    children: list = field(default_factory=list)

    def child(self, name):
        name = name.lower()
        for c in self.children:
            if c.name.lower() == name:
                return c
        return None


def fsname(node):
    return node.get_file_name().get_name().get_unicode()


def read_tree(vol):
    def walk(d, depth):
        out = []
        d.ensure_entries()
        for n in d.get_entries_sorted_by_name():
            if n.is_dir():
                e = Entry(fsname(n), True, node=n)
                if depth < 2:
                    e.children = walk(n, depth + 1)
                out.append(e)
            else:
                out.append(Entry(fsname(n), False, n.get_size(), node=n))
        return out

    root = Entry("", True, node=vol.get_root_dir())
    root.children = walk(vol.get_root_dir(), 0)
    return root


def file_head(e, n=None):
    data = e.node.get_file_data()
    return data if n is None else data[:n]


# --------------------------------------------------------------------- icons

def parse_icon(data):
    """Return (type, default_tool, stack) of a .info file, or None."""
    if len(data) < 78 or data[:2] != b"\xe3\x10":
        return None
    be = lambda o, n=4: int.from_bytes(data[o:o + n], "big")
    typ = data[48]
    has_tool, has_tt = be(50), be(54)
    has_drawer, stack = be(66), be(74)
    has_sel = be(4 + 22)  # gadget SelectRender
    off = 78
    if has_drawer:
        off += 56
    try:
        for _ in range(2 if has_sel else 1):
            w, h, depth = be(off + 4, 2), be(off + 6, 2), be(off + 8, 2)
            off += 20 + ((w + 15) // 16) * 2 * h * depth
        tool = None
        if has_tool:
            ln = be(off)
            tool = data[off + 4: off + 4 + ln].split(b"\0")[0].decode("latin1")
    except Exception:
        tool = None
    return typ, tool, stack


WBDISK, WBDRAWER, WBTOOL, WBPROJECT = 1, 2, 3, 4


# ------------------------------------------------------------ picking target

SKIP_WORDS = re.compile(
    r"install|read.?me|readme|prefs|setup|config|note|\.txt$|\.doc$|\.diz$|"
    r"\.guide$|\.nfo$|vote|uninstall|^cpu$|setpatch|iconx|decruncher|check",
    re.I,
)
PART_NAME = re.compile(
    r"^\d+$|\.(dat|bin|obj|page|x|elk|dll|data\d*|e\d\d|\d\d\d?|library|mod|"
    r"ilbm|iff|pic|raw|p61|ays|trm|tds|emb|eib|ssn|spb|kof|buz|dcs|cgx|uncr|"
    r"decrunched|unpacked|uae)$|^(mod|p61|smp)\.|^part|fade(in|out)|^_|^!",
    re.I,
)
GOOD_NAME = re.compile(r"start|\.exe$|main|demo|loader|run", re.I)
SCRIPT_WORDS = {
    "run", "execute", "cd", "stack", "wait", "echo", "assign", "failat", "if", "endif",
    "else", "skip", "lab", "quit", "setpatch", "avail", "addbuffers", "resident", "path",
    "setenv", "set", "version", "cpu", "delete", "copy", "makedir", "endcli", "ask",
    "type", "info", "list", "dir", "prompt", "iconx", "nofastmem", "degrader",
}


def is_exe(e):
    return not e.is_dir and file_head(e, 4) == b"\x00\x00\x03\xf3"


def is_script(e, exes):
    """A small text file whose lines look like AmigaDOS commands and that runs one of the exes."""
    if e.is_dir or e.size > 4096 or e.size == 0 or is_exe(e):
        return False
    data = file_head(e)
    if b"\0" in data:
        return False
    text = data.decode("latin1")
    if sum(c.isprintable() or c in "\r\n\t" for c in text) / len(text) < 0.95:
        return False
    names = {x.name.lower() for x in exes}
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith(";")]
    if not lines or len(lines) > 40:
        return False
    def cmdlike(ln):
        w = ln.split()[0].strip('"').lower()
        return w in SCRIPT_WORDS or w in names or w.split("/")[-1].split(":")[-1] in names \
            or w.startswith(("c:", "sys:", "dh0:", "s:"))
    runs = any(ln.split()[0].strip('"').lower().split("/")[-1].split(":")[-1] in names
               or (len(ln.split()) > 1 and ln.split()[0].lower() in ("run", "execute")
                   and ln.split()[1].strip('"').lower().split("/")[-1].split(":")[-1] in names)
               for ln in lines)
    return runs and sum(map(cmdlike, lines)) / len(lines) >= 0.6


def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def title_of(hdf):
    stem = Path(hdf).stem
    stem = re.sub(r"\((ocs|aga|ecs)\)", "", stem, flags=re.I)
    parts = re.split(r"[-_.]", stem, maxsplit=1)
    return norm(parts[-1]), norm(stem)


@dataclass
class Choice:
    kind: str          # exe | wbrun | script | startup | none
    target: str = ""   # file name within drawer
    drawer: str = ""   # sub drawer ("" = root)
    stack: int = 0
    how: str = ""      # why it was picked
    sure: bool = True
    others: list = field(default_factory=list)


def stem(name):
    return re.sub(r"\.(exe|run|bat)$", "", name, flags=re.I)


def part_prefixes(names):
    """Prefixes shared by 3+ numbered/lettered siblings: fr1..fr12, fish.a..e."""
    seen = {}
    for n in names:
        m = re.match(r"^(.*?)[._\- ]?(\d+|[a-z])$", n, re.I)
        if m and len(n) > 1:
            seen.setdefault(m.group(1).lower(), []).append(n)
    return {k for k, v in seen.items() if len(v) >= 3}


def is_part(name, parts):
    m = re.match(r"^(.*?)[._\- ]?(\d+|[a-z])$", name, re.I)
    return bool(m and len(name) > 1 and m.group(1).lower() in parts)


def score_name(name, hdf, parts=frozenset()):
    title, full = title_of(hdf)
    n = norm(stem(name))
    s = 0
    if n and (n == title or n == full):
        s += 6
    elif len(n) >= 4 and len(title) >= 4 and (n in title or title in n):
        s += 4
    if GOOD_NAME.search(name):
        s += 2
    if PART_NAME.search(name) or is_part(name, parts):
        s -= 4
    if re.search(r"aga", name, re.I):
        s += 1
    if re.search(r"cgx|rtg|ahi|ppc|wos|060|040|windowed", name, re.I):
        s -= 2
    return s


def pick_in(drawer, hdf, path=""):
    files = [c for c in drawer.children if not c.is_dir]
    exes = [c for c in files if is_exe(c) and not c.name.lower().endswith(".library")]
    byname = {c.name.lower(): c for c in files}
    parts = part_prefixes([c.name for c in files])
    sn = lambda n: score_name(n, hdf, parts)

    # icons first: they say what the author meant to be double-clicked
    cands = []
    for c in files:
        if not c.name.lower().endswith(".info") or c.name.lower() == "disk.info":
            continue
        base = c.name[:-5]
        info = parse_icon(file_head(c))
        if not info or SKIP_WORDS.search(base):
            continue
        typ, tool, stack = info
        target = byname.get(base.lower())
        if typ == WBTOOL and target and is_exe(target):
            cands.append((sn(base) + 10, Choice("wbrun", target.name, path, stack, "tool icon")))
        elif typ == WBPROJECT and target and tool:
            t = re.sub(r"^(sys:|:)", "", tool, flags=re.I).split("/")[-1].split(":")[-1]
            if t.lower() in ("iconx", "execute"):
                cands.append((sn(base) + 12, Choice("script", target.name, path, stack, f"project icon ({tool})")))
            elif t.lower() in byname and is_exe(byname[t.lower()]):
                cands.append((sn(t) + 11, Choice("wbrun", target.name, path, stack, f"project icon -> {t}")))
        elif typ == WBPROJECT and target and is_exe(target):
            cands.append((sn(base) + 9, Choice("exe", target.name, path, stack, "exe with project icon")))

    for c in files:
        if c.name.lower() in ("startup-sequence", "startup") and is_script(c, exes):
            cands.append((30, Choice("script", c.name, path, 0, "startup script in drawer")))
        elif is_script(c, exes) and not SKIP_WORDS.search(c.name):
            cands.append((sn(c.name) + 3, Choice("script", c.name, path, 0, "script")))

    for c in exes:
        if SKIP_WORDS.search(c.name):
            continue
        cands.append((sn(c.name), Choice("exe", c.name, path, 0, "executable")))

    if not cands and exes:
        cands = [(sn(c.name), Choice("exe", c.name, path, 0, "executable")) for c in exes]
    return cands


def choose(root, hdf):
    s = root.child("s")
    if s and s.is_dir and s.child("startup-sequence"):
        return Choice("startup", how="HDF has S/Startup-Sequence (run by puae already)")

    cands = pick_in(root, hdf)
    if not cands:
        for d in root.children:
            if d.is_dir and d.name.lower() not in ("libs", "fonts", "devs", "c", "s", "l", "t", "env"):
                cands += [(sc - 1, ch) for sc, ch in pick_in(d, hdf, d.name)]
    if not cands:
        return Choice("none", how="no executable found", sure=False)

    cands.sort(key=lambda x: -x[0])
    best_score, best = cands[0]
    others = [c.target for sc, c in cands[1:] if c.target != best.target]
    best.others = others
    runners_up = [sc for sc, c in cands[1:] if c.target != best.target]
    best.sure = not runners_up or best_score - max(runners_up) >= 3
    return best


# ------------------------------------------------------------- CPU needs

# puae models: the A1200 default is a 68020 without FPU
MODEL_FOR = {3: "A4030", 4: "A4040", 6: "A4040"}  # A4030 = 030+FPU, A4040 = 040+FPU
DOC_NAME = re.compile(r"read.?me|\.txt$|\.diz$|\.doc$|\.nfo$|\.dok$|note|install|info$", re.I)
CPU_TOK = re.compile(r"(?<![\d.,:/-])(?:mc|m)?(?:680|0)([2346])0(?!\d)(\+(?!\s*\d))?", re.I)
NEED_BEFORE = re.compile(r"(requir|need|minimum|min\.|at least|must have|works only|runs only|only (on|for|with))"
                         r"[^\w.!?]*(\w+[^\w.!?]+){0,3}$", re.I)
NOT_NEED = re.compile(r"(needed|required|least) on\W*$|(needed|required|least) on \w+\W*$", re.I)
NEED_AFTER = re.compile(r"^\s*(\+|or (better|higher|above|faster)|required|needed|only|minimum|min\b|"
                        r"and (up|above|higher)|\+?\s*fpu|/fpu)", re.I)
FPU_NEED = re.compile(r"(requir|need|with|\+|and)\W*(\w+\W+){0,3}(\bfpu\b|6888[12])|"
                      r"(\bfpu\b|6888[12])\W*(required|needed|only)|0[346]0\s*fpu\b|0[346]0fpu", re.I)
NO_FPU = re.compile(r"no.?fpu|nofpu|without (a |an )?fpu|fpu not|n'?t need (a |an )?fpu|not fpu|"
                    r"not need (a |an )?fpu", re.I)
RECOMMEND = re.compile(r"recom|advi[sc]ed|suggest|better on|best on|faster|optimal|ideal|prefer|perfect|tested", re.I)
WORDY = re.compile(r"[A-Za-z][A-Za-z ',.!:()/+-]{10,}")


def text_of(e):
    data = file_head(e)
    if not data or b"\0" in data[:2048] or len(data) > 65536:
        return None
    t = data.decode("latin1")
    if sum(c.isprintable() or c in "\r\n\t" for c in t) / len(t) < 0.9:
        return None
    return t


def exe_strings(e):
    """Readable messages in an executable; crunched data is mostly noise, so keep wordy runs only."""
    out = []
    for x in re.findall(rb"[\x20-\x7e]{12,}", file_head(e)):
        t = x.decode("latin1")
        if sum(c.isalpha() or c == " " for c in t) / len(t) >= 0.75 and " " in t.strip():
            out.append(t)
    return " \n ".join(out)


def needs_in(text):
    """CPUs (2,3,4,6) a text says are required, whether it asks for an FPU, and the snippets."""
    need, hits = set(), []
    for m in CPU_TOK.finditer(text):
        before = text[max(0, m.start() - 50): m.start()]
        after = text[m.end(): m.end() + 40]
        req = NEED_BEFORE.search(before)
        if RECOMMEND.search(before[req.start():] if req else before[-40:]) or RECOMMEND.search(after[:30]):
            continue  # "recommended", "advised", "best on" ...
        if NOT_NEED.search(before):
            continue  # "setpatch needed on 040", "at least on 68030 it is slow"
        if m.group(2) or req or NEED_AFTER.search(after):
            need.add(int(m.group(1)))
            hits.append(" ".join((before[-25:] + m.group(0) + after[:12]).split()))
    f = next((x for x in FPU_NEED.finditer(text) if not text[x.end():x.end() + 1] == ":"), None)  # "FPU:" is a label
    fpu = bool(f) and not NO_FPU.search(text) and not RECOMMEND.search(text[max(0, f.start() - 30): f.end() + 20])
    if fpu:
        hits.append(" ".join(text[max(0, f.start() - 15): f.end() + 10].split()))
    return need, fpu, hits


def cpu_need(root, choice, override=None):
    """(cpu, fpu, evidence): the lowest CPU the demo says it needs, or None."""
    drawer = root.child(choice.drawer) if choice.drawer else root
    target = choice.target
    if override:
        target = override.split('"')[1] if override.startswith('"') else override.split()[0]
    evidence = []
    cpus, fpu = set(), False

    # 1. the program's own name: mwi-mtag.030, Mime!_060.exe, face-off.030fpu
    name_cpu = None
    m = re.search(r"(?<!\d)0([346])0(?!\d)", target or "")
    if m:
        name_cpu = int(m.group(1))
        evidence.append(f"name {target}")
    if re.search(r"fpu", target or "", re.I) and not NO_FPU.search(target):
        fpu = True

    # 2. the program's check message ("This demo needs a 68030")
    exe = drawer.child(target) if drawer and target else None
    if exe and not exe.is_dir and is_exe(exe):
        n, f, h = needs_in(exe_strings(exe))
        if n or f:
            cpus |= n
            evidence.append(f"{target}: " + " | ".join(h[:2]))
        fpu = fpu or f

    # 3. readmes and file_id.diz next to it and at the root
    seen = set()
    for d in {id(root): root, id(drawer): drawer}.values():
        for e in d.children:
            if e.is_dir or id(e) in seen or not DOC_NAME.search(e.name) or e.name.lower().endswith(".info"):
                continue
            seen.add(id(e))
            t = text_of(e)
            if not t:
                continue
            n, f, h = needs_in(t)
            if n or f:
                cpus |= n
                evidence.append(f"{e.name}: " + " | ".join(h[:2]))
            fpu = fpu or f

    # the lowest CPU any text calls a requirement; a program built for a CPU
    # (name says 030/040/060) wins. An 020 is what puae's A1200 already is.
    cpu = name_cpu or (min(cpus) if cpus else None)
    if cpu == 2:
        cpu = None
    return cpu, fpu, ", ".join(evidence)


def model_for(cpu, fpu):
    if cpu:
        return MODEL_FOR[cpu]
    return "A4030" if fpu else None


# ------------------------------------------------------------- load scripts

def q(s):
    return '"' + s.replace('"', "") + '"'


def make_load(choice, root, override=None):
    lines = [f"{MARKER} - started by puae's WHDLoad boot (DH0:load)", "FailAt 21"]
    # RASystem:Libs, only if puae mounts its system dir as RASystem: (it does not in
    # "files" WHDLoad mode; put shared libs in the WHDLoad helper's Libs instead).
    # Kept so that load scripts written by earlier runs stay "up to date".
    lines += ["C:Assign EXISTS RASystem: >NIL:", "IF NOT WARN",
              "  IF EXISTS RASystem:Libs", "    C:Assign LIBS: RASystem:Libs ADD", "  ENDIF",
              "ENDIF"]
    for d in ("Libs", "Fonts"):
        if root.child(d):
            lines += [f"IF EXISTS DH0:{d}", f"  C:Assign {d.upper()}: DH0:{d} ADD", "ENDIF"]
    drawer = choice.drawer
    if drawer:
        sub = root.child(drawer)
        for d in ("Libs", "Fonts"):
            if sub and sub.child(d):
                lines += [f"C:Assign {d.upper()}: {q('DH0:' + drawer + '/' + d)} ADD"]
        lines.append(f"CD {q('DH0:' + drawer)}")
    else:
        lines.append("CD DH0:")
    stack = max(choice.stack or 0, 65536)
    lines.append(f"Stack {stack}")
    if override:
        lines.append(override)
    elif choice.kind == "script":
        lines.append(f"C:Execute {q(choice.target)}")
    elif choice.kind == "wbrun":
        lines.append(f"C:WBRun {q(choice.target)} SYNC")
    else:
        lines.append(q(choice.target))
    return ("\n".join(lines) + "\n").encode("latin1")


# ---------------------------------------------------------------------- main

def open_vol(path, write):
    blk = BlkDevFactory().open(str(path), read_only=not write)
    vol = ADFSVolume(blk)
    vol.open()
    return blk, vol


def load_overrides(path):
    out = {}
    if path and Path(path).exists():
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.reader(f):
                if not row or row[0].startswith("#") or len(row) < 2:
                    continue
                out[row[0].strip().lower()] = row[1].strip()
    return out


def iter_hdfs(paths, only):
    for p in paths:
        p = Path(p)
        files = sorted(p.rglob("*")) if p.is_dir() else [p]
        for f in files:
            if f.is_file() and f.suffix.lower() == ".hdf":
                if only and f.name.lower() not in only:
                    continue
                yield f


def existing_load(root):
    e = root.child(LOAD_NAME)
    if not e or e.is_dir:
        return None
    return file_head(e)


CONF_HEADER = "## hdfload: CPU per demo (from file names, readmes and check messages)"


def cmd_cpu(args, overrides):
    only = {o.lower() for o in args.only}
    conf_lines, have = [], {}
    if args.write_conf:
        conf_lines = Path(args.write_conf).read_text(encoding="utf-8").splitlines()
        key = re.compile(re.escape(args.system) + r'\["(.+?)"\]\.puae_model=(.*)$')
        for ln in conf_lines:
            m = key.match(ln.strip())
            if m:
                have[m.group(1).lower()] = m.group(2)
    add, report, counts = [], [], {}
    for hdf in iter_hdfs(args.paths, only):
        try:
            blk, vol = open_vol(hdf, False)
            try:
                root = read_tree(vol)
                choice = choose(root, hdf.name)
                cpu, fpu, ev = cpu_need(root, choice, overrides.get(hdf.name.lower()))
            finally:
                vol.close()
                blk.close()
        except Exception as e:  # noqa: BLE001
            print(f"{hdf.name}: ERROR {e}")
            continue
        model = model_for(cpu, fpu)
        if not model:
            counts["A1200 default"] = counts.get("A1200 default", 0) + 1
            continue
        need = (f"680{cpu}0" if cpu else "FPU") + ("+FPU" if fpu and cpu else "")
        status = model
        if hdf.name.lower() in have:
            status = f"kept {have[hdf.name.lower()]}"
        elif '"' in hdf.name:
            status = "skip (quote in name)"
        else:
            add.append(f'{args.system}["{hdf.name}"].puae_model={model}')
        counts[status.split()[0]] = counts.get(status.split()[0], 0) + 1
        report.append([hdf.name, need, status, ev])
        print(f"{hdf.name}: {need} -> {status}  ({ev})")

    if args.report:
        with open(args.report, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["hdf", "needs", "model", "evidence"])
            w.writerows(report)
    if args.write_conf and add:
        conf = Path(args.write_conf)
        bak = conf.with_name(conf.name + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(conf, bak)
        out = list(conf_lines)
        if CONF_HEADER not in out:
            out.append(CONF_HEADER)
        at = out.index(CONF_HEADER) + 1
        while at < len(out) and out[at].startswith(args.system + '["') and ".puae_model=" in out[at]:
            at += 1
        out[at:at] = add
        tmp = conf.with_name(conf.name + ".tmp")
        tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
        with open(tmp, "rb") as src, open(conf, "r+b") as dst:  # keep the file's owner and mode
            dst.write(src.read())
            dst.truncate()
        tmp.unlink()
        print(f"\n{len(add)} lines added to {conf} (backup: {bak})", file=sys.stderr)
    print("\n" + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())), file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["scan", "apply", "remove", "cpu"])
    ap.add_argument("paths", nargs="+", help="HDF files or folders (searched recursively)")
    ap.add_argument("--only", action="append", default=[], help="only this HDF file name (repeatable)")
    ap.add_argument("--overrides", default="hdfload-overrides.csv",
                    help="CSV: hdf name, AmigaDOS command to run (default: %(default)s)")
    ap.add_argument("--report", help="write a CSV of every HDF and what it runs")
    ap.add_argument("--backup-dir", help="copy each HDF here before changing it")
    ap.add_argument("--force", action="store_true", help="rewrite load scripts written by an older run")
    ap.add_argument("--guesses", action="store_true", help="scan: list only the HDFs where the pick is a guess")
    ap.add_argument("--write-conf", metavar="BATOCERA_CONF",
                    help="cpu: add puae_model lines to this batocera.conf (a backup is made)")
    ap.add_argument("--system", default="amigademoscene", help="cpu: batocera system name (default: %(default)s)")
    args = ap.parse_args()
    import_amitools()

    overrides = load_overrides(args.overrides)
    if args.cmd == "cpu":
        return cmd_cpu(args, overrides)
    only = {o.lower() for o in args.only}
    report = []
    counts = {}
    t0 = time.time()

    for hdf in iter_hdfs(args.paths, only):
        write = args.cmd != "scan"
        status = ""
        try:
            blk, vol = open_vol(hdf, False)
            try:
                root = read_tree(vol)
                cur = existing_load(root)
                choice = choose(root, hdf.name)
                ov = overrides.get(hdf.name.lower())
                new = None
                if args.cmd == "remove":
                    status = "remove" if cur is not None and cur.startswith(MARKER.encode()) else "skip"
                elif cur is not None and not cur.startswith(MARKER.encode()):
                    status = "has own load script"
                elif choice.kind == "startup" and not ov:
                    status = "skip: startup-sequence"
                elif choice.kind == "none" and not ov:
                    status = "NO TARGET"
                else:
                    new = make_load(choice, root, ov)
                    if cur == new:
                        status = "up to date"
                    elif cur is not None and not args.force:
                        status = "changed (use --force)"
                    else:
                        status = "write"
            finally:
                vol.close()
                blk.close()

            if write and status in ("write", "remove"):
                if args.backup_dir:
                    bdir = Path(args.backup_dir)
                    bdir.mkdir(parents=True, exist_ok=True)
                    bak = bdir / hdf.name
                    if not bak.exists():
                        shutil.copy2(hdf, bak)
                # work on a temp copy, then swap it in, so a crash never leaves a half-written HDF
                fd, tmp = tempfile.mkstemp(prefix=".hdfload-", suffix=".hdf", dir=hdf.parent)
                os.close(fd)
                try:
                    shutil.copy2(hdf, tmp)
                    blk, vol = open_vol(tmp, True)
                    try:
                        if status == "remove":
                            vol.delete(FSString(LOAD_NAME))
                        else:
                            if cur is not None:
                                vol.delete(FSString(LOAD_NAME))
                            vol.write_file(new, FSString(LOAD_NAME))
                    finally:
                        vol.close()
                        blk.close()
                    blk, vol = open_vol(tmp, False)  # re-read to check
                    try:
                        got = existing_load(read_tree(vol))
                    finally:
                        vol.close()
                        blk.close()
                    if (status == "remove" and got is not None) or (status == "write" and got != new):
                        raise RuntimeError("verify failed")
                    os.replace(tmp, hdf)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                status = "written" if status == "write" else "removed"
        except Exception as e:  # noqa: BLE001
            status = f"ERROR: {e}"
            choice = Choice("none", how="error", sure=False)
            ov = None

        counts[status.split(":")[0]] = counts.get(status.split(":")[0], 0) + 1
        what = ov or (f"{choice.kind} {choice.drawer + '/' if choice.drawer else ''}{choice.target}".strip())
        flag = "" if (choice.sure or ov) else "  [GUESS: also " + ", ".join(choice.others[:5]) + "]"
        report.append([hdf.name, status, choice.kind if not ov else "override",
                       choice.drawer, choice.target, ov or "", choice.how,
                       "yes" if (choice.sure or ov) else "no", " ".join(choice.others)])
        if not args.guesses or (not choice.sure and not ov and choice.kind not in ("startup",)):
            print(f"{hdf.name}: {status} -> {what} ({choice.how}){flag}")

    if args.report:
        with open(args.report, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["hdf", "status", "kind", "drawer", "target", "override", "how", "sure", "others"])
            w.writerows(report)
    print(f"\n{len(report)} HDFs in {time.time() - t0:.0f}s: "
          + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())), file=sys.stderr)


if __name__ == "__main__":
    main()
