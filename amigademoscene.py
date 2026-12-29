#!/usr/bin/env python3
"""
amigademoscene - fill in batocera gamelist.xml metadata for an Amiga demoscene
collection, using a pouet.net data dump (https://data.pouet.net/).

Usage:
  amigademoscene.py update gamelist.xml pouetdatadump-prods-DATE.json [options]
  amigademoscene.py slim   pouetdatadump-prods-DATE.json -o pouet-amiga.json

`slim` makes a small Amiga-only copy of the (very large) dump, handy for
copying to and running on the batocera box itself.

Only the python3 standard library is used.
"""
import argparse
import collections
import datetime
import difflib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

# ---------------------------------------------------------------- helpers

EXT_RE = re.compile(
    r"(\.(adf|adz|dms|lha|lzh|lzx|zip|exe|gz|rar|7z|ipf|hdf|warp|txt|m3u))+$", re.I)
# trailing disk / side markers: -A, _b, Disk2, side1, (Disk 1 of 2) ...
DISK_RE = re.compile(
    r"([-_ .]?\(?(disk|disc|side)?[-_ ]?([a-f]|[1-4])(\s*of\s*[2-4])?\)?)$", re.I)
# TOSEC-ish / misc bracketed suffixes: "(MD)", "(19xx)(Parasite)", "[a]"
BRACKET_RE = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")


def strip_ext(name):
    return EXT_RE.sub("", name)


def norm(s):
    """lower-case alnum only, leading zeros of numbers removed (08 -> 8)."""
    s = re.sub(r"[^a-z0-9]", "", strip_ext(s or "").lower())
    return re.sub(r"(?<![0-9])0+(?=[0-9])", "", s)


def numbers(s):
    return [int(n) for n in re.findall(r"\d+", s or "")]


def is_amiga(prod):
    plats = prod.get("platforms")
    if not isinstance(plats, dict):
        return False
    return any("amiga" in (p.get("name") or "").lower() for p in plats.values())


def prod_links(prod):
    links = [prod.get("download") or ""]
    links += [l.get("link") or "" for l in prod.get("downloadLinks") or []]
    return [l for l in links if l]


def link_basename(link):
    return os.path.basename(urllib.parse.unquote(link.rstrip("/")))


# ---------------------------------------------------------------- pouet data

SLIM_KEYS = ("id", "name", "type", "types", "releaseDate", "voteup", "votepig",
             "votedown", "voteavg", "download", "downloadLinks", "groups",
             "placings", "platforms", "awards", "credits", "screenshot", "party",
             "party_year", "party_place")


def slim_prod(p):
    out = {k: p.get(k) for k in SLIM_KEYS}
    out["groups"] = [{"name": g.get("name"), "acronym": g.get("acronym")}
                     for g in p.get("groups") or []]
    out["downloadLinks"] = [{"type": l.get("type"), "link": l.get("link")}
                            for l in p.get("downloadLinks") or []]
    out["credits"] = [{"nick": (c.get("user") or {}).get("nickname"),
                       "role": c.get("role")} for c in p.get("credits") or []]
    out["placings"] = [{"party": (pl.get("party") or {}).get("name"),
                        "ranking": pl.get("ranking"), "year": pl.get("year"),
                        "compo_name": pl.get("compo_name")}
                       for pl in p.get("placings") or []]
    out["awards"] = [{"categoryName": a.get("categoryName"),
                      "series": a.get("series"), "year": a.get("year"),
                      "awardType": a.get("awardType")}
                     for a in p.get("awards") or []]
    out["party"] = None
    return out


def load_prods(path):
    print(f"loading {path} ...", file=sys.stderr)
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    prods = data["prods"] if isinstance(data, dict) else data
    prods = [p for p in prods if is_amiga(p)]
    print(f"  {len(prods)} amiga prods", file=sys.stderr)
    return prods


class Index:
    def __init__(self, prods):
        self.byid = {}
        self.by_file = collections.defaultdict(set)   # download basename
        self.by_gname = collections.defaultdict(set)  # group + prod name
        self.by_name = collections.defaultdict(set)   # prod name only
        self.by_group = collections.defaultdict(set)  # group -> prods
        self.group_name = {}                          # norm group -> display
        for p in prods:
            pid = p["id"]
            self.byid[pid] = p
            for l in prod_links(p):
                b = link_basename(l)
                if b and norm(b):
                    self.by_file[norm(b)].add(pid)
            pn = norm(p.get("name"))
            if pn:
                self.by_name[pn].add(pid)
            for g in p.get("groups") or []:
                for gname in {g.get("name") or "", g.get("acronym") or ""}:
                    gk = norm(gname)
                    if not gk:
                        continue
                    self.by_gname[gk + pn].add(pid)
                    self.by_group[gk].add(pid)
                    self.group_name.setdefault(gk, g.get("name"))

    @staticmethod
    def _variants(stem):
        out = [stem]
        b = BRACKET_RE.sub("", stem).strip()
        if b and b != stem:
            out.append(b)
        for s in list(out):
            d = DISK_RE.sub("", s)
            if d != s and len(norm(d)) > 3:
                out.append(d)
        return out

    @staticmethod
    def _split_group(stem):
        """'TEK-WeirdScience22' -> ('TEK', 'WeirdScience22')."""
        m = re.match(r"\s*(.+?)\s*(?:\s-\s|[-_.])\s*(.+)$", stem)
        return (m.group(1), m.group(2)) if m else (None, None)

    def _pick(self, ids, stem):
        """several candidates: prefer the one whose numbers match."""
        ids = sorted(ids, key=int)
        if len(ids) == 1:
            return ids[0]
        nums = numbers(stem)
        same = [i for i in ids if numbers(self.byid[i]["name"]) == nums]
        return (same or ids)[0]

    def match(self, filename, min_ratio=0.85):
        """return (prod or None, method, guessed_group or None)."""
        stem = strip_ext(os.path.basename(filename))
        variants = self._variants(stem)
        for v in variants:
            k = norm(v)
            if k in self.by_file:
                return self.byid[self._pick(self.by_file[k], v)], "file", None
        for v in variants:
            k = norm(v)
            if k in self.by_gname:
                return self.byid[self._pick(self.by_gname[k], v)], "group+name", None

        grp, rest = None, None
        for v in variants:
            g, r = self._split_group(v)
            if g and norm(g) in self.by_group:
                grp, rest = norm(g), r
                break
        if grp:
            rest_n = norm(rest)
            want_nums = numbers(rest)
            best = (0.0, None)
            for pid in self.by_group[grp]:
                pname = self.byid[pid].get("name") or ""
                if numbers(pname) != want_nums:      # never mix up pack #8/#9
                    continue
                r = difflib.SequenceMatcher(None, rest_n, norm(pname)).ratio()
                if r > best[0]:
                    best = (r, pid)
            if best[0] >= min_ratio:
                return self.byid[best[1]], f"fuzzy({best[0]:.2f})", None
            return None, "group-only", self.group_name.get(grp)

        for v in variants:
            k = norm(v)
            if len(k) >= 5 and len(self.by_name.get(k, ())) == 1:
                return self.byid[next(iter(self.by_name[k]))], "name-only", None
        return None, "none", None


# ---------------------------------------------------------------- metadata

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def parse_date(s):
    """pouet uses YYYY-MM-15 with MM=00 when only the year is known."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s or "")
    if not m:
        return None, None
    y, mo, _ = (int(x) for x in m.groups())
    if y < 1980:
        return None, None
    if 1 <= mo <= 12:
        return f"{y:04d}{mo:02d}01T000000", f"{MONTHS[mo - 1]} {y}"
    return f"{y:04d}0101T000000", str(y)


def ordinal(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return None
    if n <= 0 or n >= 97:   # pouet uses 97/98/99 for disqualified/n.a.
        return None
    suf = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def developer_of(prod):
    names = [g.get("name") for g in prod.get("groups") or [] if g.get("name")]
    return " & ".join(names) if names else None


def credits_of(prod):
    """credits from either the full or the slim dump format."""
    out = []
    for c in prod.get("credits") or []:
        nick = c.get("nick") or (c.get("user") or {}).get("nickname")
        if nick:
            out.append((nick, (c.get("role") or "").strip()))
    return out


def placings_of(prod):
    out = []
    for pl in prod.get("placings") or []:
        party = pl.get("party")
        if isinstance(party, dict):
            party = party.get("name")
        out.append((party, pl.get("ranking"), pl.get("year"), pl.get("compo_name")))
    return out


def build_desc(prod):
    types = prod.get("types") or ([prod["type"]] if prod.get("type") else [])
    kind = "/".join(types) or "prod"
    kind = kind[0].upper() + kind[1:]
    dev = developer_of(prod)
    lines = []
    head = f"{kind} by {dev}" if dev else kind
    _, pretty_date = parse_date(prod.get("releaseDate"))
    if pretty_date:
        head += f", released {pretty_date}"
    lines.append(head + ".")

    for party, rank, year, compo in placings_of(prod):
        if not party:
            continue
        where = f"{party} {year}" if year else party
        o = ordinal(rank)
        compo = f" {compo} compo" if compo else ""
        lines.append(f"Ranked {o} in the{compo} at {where}." if o
                     else f"Released at {where}.")

    for a in prod.get("awards") or []:
        cat = a.get("categoryName")
        if cat:
            lines.append(f"Award: {a.get('series') or ''} {a.get('year') or ''} "
                         f"- {cat} ({a.get('awardType') or ''})".replace("  ", " "))

    roles = collections.OrderedDict()
    for nick, role in credits_of(prod):
        roles.setdefault(role.lower() or "credits", []).append(nick)
    if roles:
        lines.append("Credits: " + "; ".join(
            f"{r}: {', '.join(n)}" for r, n in roles.items()) + ".")

    plats = [p.get("name") for p in (prod.get("platforms") or {}).values()]
    if plats:
        lines.append("Platform: " + ", ".join(plats) + ".")
    up, pig, down = (int(prod.get(k) or 0) for k in ("voteup", "votepig", "votedown"))
    if up + pig + down:
        lines.append(f"Pouet votes: {up} rulez / {pig} piggie / {down} sucks.")
    lines.append(f"https://www.pouet.net/prod.php?which={prod['id']}")
    return "\n".join(lines)


def rating_of(prod):
    """pouet voteavg is -1..1; batocera wants 0..1."""
    try:
        avg = float(prod.get("voteavg"))
    except (TypeError, ValueError):
        return None
    votes = sum(int(prod.get(k) or 0) for k in ("voteup", "votepig", "votedown"))
    if votes == 0:
        return None
    return f"{max(0.0, min(1.0, (avg + 1) / 2)):.2f}"


def fields_for(prod, disk_suffix=""):
    f = collections.OrderedDict()
    f["name"] = (prod.get("name") or "").strip() + disk_suffix
    f["desc"] = build_desc(prod)
    f["releasedate"], _ = parse_date(prod.get("releaseDate"))
    f["developer"] = developer_of(prod)
    f["genre"] = ", ".join(prod.get("types") or []) or prod.get("type")
    f["rating"] = rating_of(prod)
    return {k: v for k, v in f.items() if v}


def disk_suffix_of(filename, prod):
    """keep multi-disk entries distinguishable: ' (Disk B)'."""
    stem = BRACKET_RE.sub("", strip_ext(os.path.basename(filename))).strip()
    pname = prod.get("name") or ""
    pn = norm(pname)
    n = norm(stem)
    # trailing digit that is just the prod's own number (Pack 12, Hardwired 2)
    if re.search(r"\d$", stem) and numbers(pname) and \
            numbers(stem)[-1:] == numbers(pname)[-1:]:
        return ""
    m = re.search(r"(?:[-_ .]|disk|disc|side)\(?(?:disk|disc|side)?[-_ ]?([a-f]|[1-4])\)?$",
                  stem, re.I)
    if m and not n.endswith(pn):
        return f" (Disk {m.group(1).upper()})"
    # no separator: 'WorldOfMangaB' for prod 'World Of Manga'
    if pn and len(n) > len(pn) and n[:-1].endswith(pn) and n[-1] in "abcdef1234":
        return f" (Disk {n[-1].upper()})"
    return ""


# ---------------------------------------------------------------- images

USER_AGENT = "amigademoscene/1.0 (batocera gamelist tool)"


def image_size(data):
    """(w, h) of a png / gif / jpeg from its header, or None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg = struct.unpack(">H", data[i + 2:i + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + seg
    return None


def target_size(w, h, max_w):
    """Amiga screenshots: fix squashed hires (640x256), pixel-double lowres
    (320x256 -> 640x512), shrink anything wider than max_w.
    Returns (w, h, pixel_art)."""
    if h and w / h > 2.2:            # hires non-interlaced: double the lines
        h *= 2
    pixel = True
    while w * 2 <= max_w:
        w, h = w * 2, h * 2
    if w > max_w:
        w, h, pixel = max_w, max(1, round(h * max_w / w)), False
    return w, h - (h % 2), pixel


class ImageFetcher:
    def __init__(self, out_dir, delay, max_w, limit, verbose=False):
        self.verbose = verbose
        self.todo = None
        self.started = None
        self.out_dir = out_dir
        self.delay = delay
        self.max_w = max_w
        self.limit = limit
        self.fetched = 0
        self.last = 0.0
        self.stats = collections.Counter()
        self.backend = self._pick_backend()
        os.makedirs(out_dir, exist_ok=True)
        print(f"images: {out_dir} (converter: {self.backend}, "
              f"{delay}s between downloads)", file=sys.stderr)

    @staticmethod
    def _pick_backend():
        try:
            import PIL.Image  # noqa: F401
            return "pillow"
        except ImportError:
            pass
        if shutil.which("ffmpeg"):
            return "ffmpeg"
        return "none"

    def plan(self, games, idx, min_ratio):
        """count the downloads ahead, so progress can show time left."""
        ids = set()
        for game in games:
            if (game.findtext("image") or "").strip():
                continue
            prod, _, _ = idx.match(game.findtext("path") or "", min_ratio)
            if prod and prod.get("screenshot") and not self._existing(prod["id"]):
                ids.add(prod["id"])
        self.todo = len(ids) if self.limit is None else min(len(ids), self.limit)
        print(f"images to download: {self.todo} "
              f"(about {self.todo * self.delay / 60:.0f} min at {self.delay}s each)",
              file=sys.stderr)

    def _progress(self):
        if self.todo is None:
            return f"image {self.fetched}"
        done = self.fetched
        elapsed = time.monotonic() - self.started
        left = (elapsed / done) * (self.todo - done) if done else 0
        return (f"image {done}/{self.todo}, {elapsed / 60:.1f} min elapsed, "
                f"~{left / 60:.1f} min left")

    def exhausted(self):
        return self.limit is not None and self.fetched >= self.limit

    def _existing(self, pid):
        for ext in (".png", ".jpg", ".gif"):
            f = os.path.join(self.out_dir, f"pouet-{pid}{ext}")
            if os.path.exists(f) and os.path.getsize(f) > 0:
                return f
        return None

    def _download(self, url):
        url = re.sub(r"^http://", "https://", url)
        for attempt in range(4):
            wait = self.delay - (time.monotonic() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    retry = e.headers.get("Retry-After")
                    pause = int(retry) if retry and retry.isdigit() else 10 * 2 ** attempt
                    print(f"  HTTP {e.code}, waiting {pause}s", file=sys.stderr)
                    time.sleep(pause)
                    continue
                raise
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < 3:
                    time.sleep(5 * 2 ** attempt)
                    continue
                raise
        raise RuntimeError("unreachable")

    def _convert(self, data, dst_png):
        size = image_size(data)
        if self.backend == "pillow":
            import io
            from PIL import Image
            im = Image.open(io.BytesIO(data))
            im.seek(0)
            im = im.convert("RGB")
            w, h, pixel = target_size(*im.size, self.max_w)
            if (w, h) != im.size:
                im = im.resize((w, h), Image.NEAREST if pixel else Image.LANCZOS)
            im.save(dst_png, "PNG", optimize=True)
            return dst_png
        if self.backend == "ffmpeg" and size:
            w, h, pixel = target_size(*size, self.max_w)
            with tempfile.NamedTemporaryFile(delete=False) as tf:
                tf.write(data)
            try:
                subprocess.run(
                    ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-i", tf.name,
                     "-frames:v", "1", "-vf",
                     f"scale={w}:{h}:flags={'neighbor' if pixel else 'lanczos'}",
                     "-pix_fmt", "rgb24", dst_png], check=True)
            finally:
                os.unlink(tf.name)
            return dst_png
        return None

    def get(self, prod):
        """path of the local image for prod, downloading it if needed."""
        url = prod.get("screenshot")
        if not url:
            self.stats["no screenshot"] += 1
            return None
        pid = prod["id"]
        have = self._existing(pid)
        if have:
            self.stats["already on disk"] += 1
            return have
        if self.exhausted():
            return None
        self.fetched += 1
        if self.started is None:
            self.started = time.monotonic()
        try:
            data = self._download(url)
        except Exception as e:  # noqa: BLE001
            print(f"  failed {url}: {e}", file=sys.stderr)
            self.stats["failed"] += 1
            return None
        dst = os.path.join(self.out_dir, f"pouet-{pid}.png")
        try:
            out = self._convert(data, dst)
        except Exception as e:  # noqa: BLE001
            print(f"  convert failed for {url}: {e}; keeping original", file=sys.stderr)
            out = None
        if not out:
            ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower() or ".img"
            out = os.path.join(self.out_dir, f"pouet-{pid}{ext}")
            with open(out, "wb") as fh:
                fh.write(data)
        self.stats["downloaded"] += 1
        if self.verbose:
            print(f"    {self._progress()}: {os.path.basename(out)} "
                  f"{image_size(open(out, 'rb').read(32)) or ''}", file=sys.stderr)
        return out


# ---------------------------------------------------------------- gamelist

def set_field(game, tag, value, overwrite):
    el = game.find(tag)
    if el is None:
        el = ET.SubElement(game, tag)
    elif (el.text or "").strip() and not overwrite:
        return False
    if el.text == value:
        return False
    el.text = value
    return True


def backup(path):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = f"{path}.bak-{stamp}"
    shutil.copy2(path, dst)
    return dst


def cmd_update(a):
    prods = load_prods(a.pouet)
    idx = Index(prods)
    tree = ET.parse(a.gamelist)
    root = tree.getroot()
    games = root.findall("game")
    stats = collections.Counter()
    report = []
    fetcher = None
    base_dir = os.path.dirname(os.path.abspath(a.gamelist))
    if a.images and not a.dry_run:
        fetcher = ImageFetcher(os.path.join(base_dir, a.images_dir), a.delay,
                               a.image_width, a.image_limit, a.verbose)
    elif a.images:
        print("dry run: images not downloaded", file=sys.stderr)

    try:
        if fetcher and a.verbose:
            fetcher.plan(games, idx, a.min_ratio)
        for n, game in enumerate(games, 1):
            process_game(a, idx, game, stats, report, fetcher, base_dir,
                         f"[{n}/{len(games)}]")
    except KeyboardInterrupt:
        print("\ninterrupted: saving what is done so far", file=sys.stderr)

    finish_update(a, tree, root, games, stats, report, fetcher)


def process_game(a, idx, game, stats, report, fetcher, base_dir, progress=""):
    path = (game.findtext("path") or "").strip()
    if not path:
        return
    prod, method, guess = idx.match(path, a.min_ratio)
    stats[method.split("(")[0]] += 1
    changed = []
    if prod:
        fields = fields_for(prod, disk_suffix_of(path, prod))
        if a.keep_names:
            fields.pop("name", None)
        # batocera fills <name> with the file name: that one may be replaced
        auto_name = (game.findtext("name") or "").strip() in (
            "", strip_ext(os.path.basename(path)))
        for tag, val in fields.items():
            ow = a.overwrite or (tag == "name" and auto_name)
            if set_field(game, tag, val, ow):
                changed.append(tag)
        if fetcher and not (game.findtext("image") or "").strip():
            img = fetcher.get(prod)
            if img:
                rel = "./" + os.path.relpath(img, base_dir).replace(os.sep, "/")
                if set_field(game, "image", rel, False):
                    changed.append("image")
    elif guess and a.group_developer:
        if set_field(game, "developer", guess, a.overwrite):
            changed.append("developer")
    if changed:
        stats["changed"] += 1
    report.append((path, method, prod["id"] if prod else "",
                   prod.get("name") if prod else "",
                   developer_of(prod) if prod else (guess or ""),
                   ",".join(changed)))
    if a.verbose:
        target = (prod or {}).get("name") or guess or "-"
        extra = f"  [{','.join(changed)}]" if changed else ""
        print(f"{progress} {method:12} {path} -> {target}{extra}", file=sys.stderr)


def finish_update(a, tree, root, games, stats, report, fetcher):
    total = len(games)
    print(f"\n{total} games in gamelist", file=sys.stderr)
    for k in ("file", "group+name", "fuzzy", "name-only", "group-only", "none"):
        print(f"  {k:11} {stats[k]:6}", file=sys.stderr)
    print(f"  entries changed: {stats['changed']}", file=sys.stderr)
    if fetcher:
        print("images: " + ", ".join(f"{k} {v}" for k, v in fetcher.stats.items()),
              file=sys.stderr)
        if fetcher.exhausted():
            print(f"  stopped at --image-limit {fetcher.limit}", file=sys.stderr)

    if a.report:
        import csv
        with open(a.report, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["path", "method", "pouet_id", "pouet_name", "developer", "changed"])
            w.writerows(report)
        print(f"report written to {a.report}", file=sys.stderr)

    if a.dry_run:
        print("dry run: gamelist not written", file=sys.stderr)
        return
    if not stats["changed"]:
        print("nothing changed: gamelist not written", file=sys.stderr)
        return
    if not a.no_backup:
        print(f"backup: {backup(a.gamelist)}", file=sys.stderr)
    for el in root.iter():
        if el.text is not None and not el.text.strip():
            el.text = None
        el.tail = None
    ET.indent(tree, space="\t")
    tmp = a.gamelist + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(b'<?xml version="1.0"?>\n')
        tree.write(fh, encoding="utf-8", xml_declaration=False)
        fh.write(b"\n")
    os.replace(tmp, a.gamelist)
    print(f"written {a.gamelist}", file=sys.stderr)


def cmd_slim(a):
    prods = [slim_prod(p) for p in load_prods(a.pouet)]
    with open(a.output, "w", encoding="utf-8") as fh:
        json.dump({"prods": prods}, fh, ensure_ascii=False, separators=(",", ":"))
    print(f"wrote {len(prods)} prods to {a.output} "
          f"({os.path.getsize(a.output) // 1024} KiB)", file=sys.stderr)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    u = sub.add_parser("update", help="fill in gamelist.xml from a pouet dump")
    u.add_argument("gamelist", help="path to gamelist.xml")
    u.add_argument("pouet", help="pouetdatadump-prods-DATE.json (full or slim)")
    u.add_argument("-n", "--dry-run", action="store_true", help="do not write gamelist")
    u.add_argument("-o", "--overwrite", action="store_true",
                   help="replace fields that already have a value")
    u.add_argument("-k", "--keep-names", action="store_true",
                   help="do not replace <name> with the pouet prod name")
    u.add_argument("--no-group-developer", dest="group_developer", action="store_false",
                   help="for unmatched files, do not set <developer> from a "
                        "recognised group prefix in the file name")
    u.add_argument("--min-ratio", type=float, default=0.85,
                   help="fuzzy match threshold 0-1 (default 0.85)")
    u.add_argument("-r", "--report", help="write a CSV of every match to this file")
    u.add_argument("--no-backup", action="store_true", help="do not back up gamelist.xml")
    u.add_argument("-i", "--images", action="store_true",
                   help="download the pouet screenshot for matched entries with no "
                        "<image>, convert to PNG and add it to the gamelist")
    u.add_argument("--images-dir", default="images",
                   help="folder next to gamelist.xml for images (default: images)")
    u.add_argument("--image-limit", type=int, default=None,
                   help="download at most this many images (e.g. 1 to test)")
    u.add_argument("--image-width", type=int, default=640,
                   help="max image width; small Amiga shots are pixel-doubled up "
                        "to it (default 640)")
    u.add_argument("--delay", type=float, default=1.0,
                   help="seconds between image downloads (default 1.0)")
    u.add_argument("-v", "--verbose", action="store_true",
                   help="show progress: every entry as it is matched, and each "
                        "image download with time left")
    u.set_defaults(func=cmd_update)

    s = sub.add_parser("slim", help="write a small amiga-only copy of the pouet dump")
    s.add_argument("pouet")
    s.add_argument("-o", "--output", default="pouet-amiga.json")
    s.set_defaults(func=cmd_slim)

    a = ap.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
