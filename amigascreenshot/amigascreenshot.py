#!/usr/bin/env python3
"""Take a screenshot of each Amiga demo on batocera and use it as its image.

Runs on the batocera box while EmulationStation (and so X) is up. For each
gamelist entry in scope it starts the demo with batocera-launch (so the
per-game emulator / puae_model settings in batocera.conf apply), waits
--delay seconds, grabs the screen with ffmpeg, crops the black borders,
closes the emulator and saves the shot as <image dir>/<rom name>.png.

The demo is launched directly, not through EmulationStation, so play counts
and last-played dates are left alone.

    ./amigascreenshot.py                         # every entry with no image
    ./amigascreenshot.py -n                      # list what would be done
    ./amigascreenshot.py --scope title -t AA-First.adf
    ./amigascreenshot.py --gamelist copy         # write gamelist.xml.amigass
    ./amigascreenshot.py --scope all --delay 45  # redo every image

Entries whose last attempt in the log file (--log-file) failed or stayed
blank are skipped, except with --scope title; --retry-failed tries them again.

Gamelist modes:
    apply (default)  back up gamelist.xml, work on a copy, then stop
                     EmulationStation, put the new images into gamelist.xml
                     and start EmulationStation again
    copy             only write gamelist.xml.amigass, to copy over by hand
                     while EmulationStation is stopped
    none             only make the images

Python 3 standard library plus Pillow (both on batocera). Without Pillow the
full screen is saved, shrunk by ffmpeg, without cropping.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

try:
    from PIL import Image, ImageStat
except ImportError:  # pragma: no cover - batocera has Pillow
    Image = None

DEFAULT_SYSTEM_DIR = "/userdata/roms/amigademoscene"
ES_INIT = "/etc/init.d/S31emulationstation"
LAUNCHER = "batocera-launch"
COPY_SUFFIX = ".amigass"
ES_API = "http://127.0.0.1:1234/caps"

log = logging.getLogger("amigascreenshot")


class Stop(Exception):
    """Ctrl-C or SIGTERM: finish the gamelist with what is done."""


class Signals:
    """Graceful Ctrl-C (and SIGTERM / SIGHUP).

    The first one stops the current demo, keeps what is done and updates the
    gamelist. While the emulator is being closed or a gamelist written
    (a critical section) it is only noted, and acted on right after. Later
    ones are ignored, so the clean-up is never cut short.
    """
    requested = False
    critical = 0

    @classmethod
    def handler(cls, signum, frame):
        if cls.requested:
            print("\nstill finishing, please wait...", file=sys.stderr, flush=True)
            return
        cls.requested = True
        print(f"\n{signal.Signals(signum).name}: stopping after clean-up "
              "(the current demo is not saved)", file=sys.stderr, flush=True)
        if not cls.critical:
            raise Stop()

    @classmethod
    def install(cls):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            # under nohup SIGHUP is ignored: keep it so, the run goes on
            # when the ssh session closes
            if signal.getsignal(sig) != signal.SIG_IGN:
                signal.signal(sig, cls.handler)

    @classmethod
    def check(cls):
        if cls.requested:
            raise Stop()


class critical:
    """with critical(): ... runs to the end even if Ctrl-C is pressed."""

    def __enter__(self):
        Signals.critical += 1

    def __exit__(self, *exc):
        Signals.critical -= 1
        return False


# ------------------------------------------------------------------ helpers

def fmt_secs(s: float) -> str:
    s = int(s)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


def say(a, msg: str) -> None:
    """Progress line on stdout (unless --quiet) and in the log."""
    if a.verbose:
        print(msg, flush=True)
    log.info(msg)


def warn(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)
    log.warning(msg)


def pids_of(name: str) -> list[int]:
    """pids of processes called name. /proc/PID/comm is cut to 15
    characters (emulationstation -> emulationstatio), so the command line
    is checked too: the program, or the script a python/sh runs."""
    out = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            comm = (d / "comm").read_text().strip()
            argv = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        names = {comm} | {os.path.basename(x.decode(errors="replace")) for x in argv[:2] if x}
        if name in names and int(d.name) != os.getpid():
            out.append(int(d.name))
    return out


def children_map() -> dict[int, list[int]]:
    kids: dict[int, list[int]] = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            stat = (d / "stat").read_text()
        except OSError:
            continue
        # pid (comm) state ppid ...: comm can hold spaces and brackets
        ppid = int(stat.rsplit(")", 1)[1].split()[1])
        kids.setdefault(ppid, []).append(int(d.name))
    return kids


def descendants(pid: int) -> list[int]:
    """All descendants of pid, deepest first."""
    kids = children_map()
    out: list[int] = []

    def walk(p):
        for c in kids.get(p, []):
            walk(c)
            out.append(c)

    walk(pid)
    return out


def x_env() -> dict[str, str]:
    """Environment to start a game in: EmulationStation's, if it runs."""
    env = dict(os.environ)
    es = pids_of("emulationstation")
    if es:
        try:
            raw = Path(f"/proc/{es[0]}/environ").read_bytes()
            for item in raw.split(b"\0"):
                k, sep, v = item.decode(errors="replace").partition("=")
                if sep and k in ("DISPLAY", "XAUTHORITY", "HOME", "XDG_RUNTIME_DIR",
                                 "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
                    env[k] = v
        except OSError:
            pass
    if "DISPLAY" not in env:
        socks = sorted(Path("/tmp/.X11-unix").glob("X*"))
        if socks:
            env["DISPLAY"] = ":" + socks[0].name[1:]
    env.setdefault("XAUTHORITY", "/var/lib/.Xauthority")
    env.setdefault("HOME", "/userdata/system")
    env.setdefault("XDG_RUNTIME_DIR", "/var/run")
    return env


def screen_geometry(env) -> tuple[str, str] | None:
    """(WxH, x,y) of the primary output, from xrandr."""
    try:
        out = subprocess.run(["xrandr"], env=env, capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in out.splitlines():
        if " primary " in line:
            for tok in line.split():
                if "x" in tok and "+" in tok and tok[0].isdigit():
                    size, x, y = tok.split("+")
                    return size, f"{x},{y}"
    return None


# ------------------------------------------------------------------ gamelist

def load_gamelist(path: Path) -> ET.ElementTree:
    return ET.parse(path)


def write_gamelist(tree: ET.ElementTree, path: Path) -> None:
    ET.indent(tree, space="\t")
    tmp = path.with_name(path.name + ".tmp")
    mode = path.stat().st_mode & 0o7777 if path.exists() else 0o644
    with open(tmp, "wb") as fh:
        fh.write(b'<?xml version="1.0"?>\n')
        tree.write(fh, encoding="utf-8", xml_declaration=False)
        fh.write(b"\n")
    os.chmod(tmp, mode)   # keep the file's mode, whatever the umask
    os.replace(tmp, path)


def set_image(game: ET.Element, value: str) -> None:
    el = game.find("image")
    if el is None:
        el = ET.SubElement(game, "image")
    el.text = value


def backup(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = path.with_name(f"{path.name}.bak-amigass-{stamp}")
    shutil.copy2(path, dst)
    return dst


def image_names(games: list[ET.Element]) -> dict[str, str]:
    """rom path -> png file name. The rom's file name, unless two roms in
    different folders share it: then the folder goes in front."""
    stems: dict[str, int] = {}
    for g in games:
        stem = Path(g.findtext("path", "")).stem.lower()
        stems[stem] = stems.get(stem, 0) + 1
    out = {}
    for g in games:
        p = g.findtext("path", "")
        rel = Path(p[2:] if p.startswith("./") else p)
        if stems[rel.stem.lower()] > 1 and rel.parent != Path("."):
            name = "_".join(rel.parent.parts) + "_" + rel.stem
        else:
            name = rel.stem
        out[p] = name.replace("/", "_") + ".png"
    return out


def image_ref(png: Path, system_dir: Path) -> str:
    """How gamelist.xml points at png: ./relative when it is under the
    system dir, else the absolute path."""
    try:
        return "./" + png.resolve().relative_to(system_dir.resolve()).as_posix()
    except ValueError:
        return str(png.resolve())


def select(a, games: list[ET.Element]) -> list[ET.Element]:
    if a.scope == "all":
        return games
    if a.scope == "empty":
        return [g for g in games if not (g.findtext("image") or "").strip()]

    wanted = [t.lower() for t in a.title]

    def keys(g):
        p = g.findtext("path", "")
        return {(g.findtext("name") or "").lower(), p.lower(), p[2:].lower(),
                Path(p).name.lower(), Path(p).stem.lower()}

    picked = [g for g in games if keys(g) & set(wanted)]
    if not picked:  # no exact match: try a substring of the name or file name
        picked = [g for g in games
                  if any(w in (g.findtext("name") or "").lower()
                         or w in Path(g.findtext("path", "")).name.lower()
                         for w in wanted)]
    return picked


# progress line of an earlier run, as written to the log by say():
#   2026-01-02 03:04:05 INFO    [12/500] ./Foo.adf: fail (emulator exited ...)
PROGRESS_RE = re.compile(r"\[\d+/\d+\] (.+): (ok|reused|blank|fail) \(")


def failed_before(log_file: Path) -> dict[str, str]:
    """rom path -> 'fail' or 'blank' for each entry whose last attempt in
    the log of earlier runs did not give an image."""
    last: dict[str, str] = {}
    try:
        with open(log_file, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = PROGRESS_RE.search(line)
                if m:
                    last[m.group(1)] = m.group(2)
    except OSError:
        return {}
    return {p: st for p, st in last.items() if st in ("fail", "blank")}


# ------------------------------------------------------------------ capture

def grab(env, dst: Path) -> bool:
    geo = screen_geometry(env)
    disp = env.get("DISPLAY", ":0")
    cmd = ["ffmpeg", "-loglevel", "error", "-y", "-f", "x11grab"]
    if geo:
        cmd += ["-video_size", geo[0], "-i", f"{disp}+{geo[1]}"]
    else:
        cmd += ["-i", disp]
    cmd += ["-vframes", "1", str(dst)]
    try:
        r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        log.warning("ffmpeg timed out")
        return False
    if r.returncode != 0 or not dst.exists():
        log.warning("ffmpeg failed: %s", r.stderr.strip())
        return False
    return True


def crop_box(im, threshold: int) -> tuple[int, int, int, int] | None:
    """Box around the emulator picture, or None when the screen is blank.

    batocera scales the picture to the full screen height and centres it,
    so the crop is kept symmetric about the centre and at least 4:3: black
    Amiga borders round a small logo stay in the shot.
    """
    W, H = im.size
    gray = im.convert("L")
    bbox = gray.point(lambda v: 255 if v > threshold else 0).getbbox()
    if not bbox:
        return None
    x0, y0, x1, y1 = bbox
    if (x1 - x0) * (y1 - y0) < W * H * 0.005:
        return None
    if ImageStat.Stat(gray.crop(bbox)).stddev[0] < 2:  # one flat colour
        return None
    dx = min(x0, W - x1)
    dy = min(y0, H - y1)
    w, h = W - 2 * dx, H - 2 * dy
    if w < h * 4 / 3:
        w = min(W, round(h * 4 / 3))
    elif w > h * 4 / 3:
        h = min(H, round(w * 3 / 4))
    x0, y0 = (W - w) // 2, (H - h) // 2
    return x0, y0, x0 + w, y0 + h


def save_shot(raw: Path, dst: Path, width: int, threshold: int) -> tuple[int, int] | None:
    """Crop and shrink raw into dst. None when the shot is blank."""
    tmp = dst.with_name(dst.name + ".tmp.png")
    if Image is None:
        r = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(raw),
                            "-vf", f"scale='min({width},iw)':-2", str(tmp)],
                           capture_output=True)
        if r.returncode != 0:
            return None
        os.replace(tmp, dst)
        return (width, 0)
    with Image.open(raw) as im:
        im = im.convert("RGB")
        box = crop_box(im, threshold)
        if box is None:
            return None
        im = im.crop(box)
        if im.width > width:
            im = im.resize((width, max(1, round(im.height * width / im.width))),
                           Image.LANCZOS)
        im.save(tmp, "PNG", optimize=True)
    os.chmod(tmp, 0o644)
    os.replace(tmp, dst)
    return im.size


class Game:
    """One running demo, started with batocera-launch."""

    def __init__(self, a, rom: Path, env):
        self.a = a
        cmd = [LAUNCHER, "-system", a.system, "-rom", str(rom)]
        log.debug("run: %s", cmd)
        self.out = open(a.launch_log, "ab") if a.launch_log else subprocess.DEVNULL
        self.proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL,
                                     stdout=self.out, stderr=subprocess.STDOUT,
                                     start_new_session=True)

    def running(self) -> bool:
        return self.proc.poll() is None

    def emulator_up(self) -> bool:
        return self.running() and bool(descendants(self.proc.pid))

    def stop(self) -> None:
        if self.running():
            # stop the emulator: batocera-launch then puts the resolution
            # and hotkeys back and exits by itself
            for pid in descendants(self.proc.pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                log.warning("emulator did not stop: killing it")
                for pid in descendants(self.proc.pid) + [self.proc.pid]:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                self.proc.wait(timeout=10)
        if self.out is not subprocess.DEVNULL:
            self.out.close()


def sleep_while(game: Game, secs: float) -> bool:
    """Sleep, but stop early if the game exits. True if it still runs."""
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if not game.running():
            return False
        time.sleep(min(0.5, max(0.0, end - time.monotonic())))
    return game.running()


def shoot(a, rom: Path, dst: Path, env, tmpdir: Path) -> tuple[str, str]:
    """Run one demo and screenshot it. Returns (status, detail)."""
    with critical():
        game = Game(a, rom, env)
    try:
        Signals.check()
        if not sleep_while(game, a.delay):
            return "fail", f"emulator exited after less than {a.delay}s (code {game.proc.returncode})"
        raw = tmpdir / "raw.png"
        for attempt in range(a.retries + 1):
            if not game.emulator_up():
                return "fail", "emulator not running when the shot was due"
            if not grab(env, raw):
                return "fail", "screen grab failed"
            size = save_shot(raw, dst, a.width, a.threshold)
            if size:
                extra = f", after {attempt} retr{'y' if attempt == 1 else 'ies'}" if attempt else ""
                return "ok", f"{size[0]}x{size[1]}{extra}"
            if attempt < a.retries:
                log.info("blank screen, waiting %ss more", a.retry_delay)
                if not sleep_while(game, a.retry_delay):
                    return "fail", "emulator exited while waiting for a picture"
        if a.keep_blank:
            shutil.copy(raw, dst.with_name(dst.stem + ".blank.png"))
        return "blank", f"screen still blank after {a.delay + a.retries * a.retry_delay}s"
    finally:
        with critical():
            game.stop()


# ------------------------------------------------------------------ ES

def es_running() -> bool:
    return bool(pids_of("emulationstation"))


def x_running() -> bool:
    return bool(pids_of("xinit") or pids_of("X") or pids_of("Xorg"))


def es_api_up() -> bool:
    try:
        with urllib.request.urlopen(ES_API, timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


def es_stop() -> None:
    subprocess.run([ES_INIT, "stop"], stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
    # the init script waits for ES only; X shuts down after it. Starting
    # again before X is gone leaves a new X server with no ES in it.
    for _ in range(120):
        if not es_running() and not x_running():
            return
        time.sleep(0.5)
    raise RuntimeError("EmulationStation / X did not stop")


def es_start(a) -> None:
    subprocess.Popen([ES_INIT, "start"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    for _ in range(90):
        time.sleep(2)
        if es_api_up():
            say(a, "EmulationStation is up")
            return
    warn(f"EmulationStation did not answer within 3 minutes: check the screen, "
         f"or restart it with {ES_INIT} stop; {ES_INIT} start")


def apply_changes(a, gamelist: Path, done: dict[str, str]) -> None:
    """Stop ES, put the new images into the live gamelist, start ES.

    The live file is read again after ES has stopped, so anything ES wrote
    meanwhile (play counts, edits) is kept; only <image> changes.
    """
    was_running = es_running()
    if was_running:
        say(a, "stopping EmulationStation")
        es_stop()
    try:
        tree = load_gamelist(gamelist)
        n = 0
        for g in tree.getroot().iter("game"):
            ref = done.get(g.findtext("path", ""))
            if ref:
                set_image(g, ref)
                n += 1
        write_gamelist(tree, gamelist)
        say(a, f"gamelist.xml updated: {n} images")
    finally:
        if was_running:
            say(a, "starting EmulationStation")
            es_start(a)


# ------------------------------------------------------------------ main

def setup_logging(a) -> None:
    log.setLevel(logging.DEBUG)
    if a.log == "on":
        fh = logging.FileHandler(a.log_file, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s",
                                          "%Y-%m-%d %H:%M:%S"))
        log.addHandler(fh)
    else:
        log.addHandler(logging.NullHandler())


def preflight(a, env) -> None:
    if shutil.which(LAUNCHER) is None:
        sys.exit(f"{LAUNCHER} not found: run this on the batocera box")
    if shutil.which("ffmpeg") is None:
        sys.exit("ffmpeg not found")
    disp = env.get("DISPLAY", "")
    if not disp or not Path(f"/tmp/.X11-unix/X{disp.lstrip(':').split('.')[0]}").exists():
        sys.exit("no X display: EmulationStation has to be running (it starts X)")
    busy = [n for n in ("retroarch", "amiberry", "fs-uae", "batocera-launch") if pids_of(n)]
    if busy:
        sys.exit(f"a game is running ({', '.join(busy)}): close it first")
    if Image is None:
        warn("Pillow not found: shots are not cropped")


def run(a) -> int:
    system_dir = Path(a.system_dir)
    gamelist = system_dir / "gamelist.xml"
    if not gamelist.exists():
        sys.exit(f"{gamelist} not found")
    image_dir = Path(a.image_dir) if a.image_dir else system_dir / "images" / "amigass"
    a.system = a.system or system_dir.name

    tree = load_gamelist(gamelist)
    games = [g for g in tree.getroot().iter("game") if g.findtext("path")]
    names = image_names(games)
    todo = select(a, games)
    if a.scope == "title" and not todo:
        sys.exit(f"no entry matches {', '.join(a.title)}")
    if a.skip:
        todo = todo[a.skip:]
    skipped = 0
    if a.scope != "title" and not a.retry_failed:
        failed = failed_before(Path(a.log_file))
        before = len(todo)
        todo = [g for g in todo if g.findtext("path") not in failed]
        skipped = before - len(todo)

    log.info("---- start: %s", " ".join(sys.argv))
    say(a, f"{gamelist}: {len(games)} entries, {len(todo)} in scope '{a.scope}', "
           f"delay {a.delay}s, gamelist {a.gamelist}")
    if skipped:
        say(a, f"skipping {skipped} that failed or stayed blank in earlier runs "
               f"(see {a.log_file}; --retry-failed to try them again)")

    if a.dry_run:
        launches = 0
        for g in todo:
            p = g.findtext("path")
            have = (image_dir / names[p]).exists()
            if a.batch and launches >= a.batch:
                break
            launches += not (have and a.scope == "empty")
            print(f"{p}\t{g.findtext('name') or ''}\t-> {names[p]}"
                  f"{' (exists, reused)' if have and a.scope == 'empty' else ''}")
        return 0

    env = x_env()
    preflight(a, env)
    if not image_dir.exists():
        image_dir.mkdir(parents=True)
        image_dir.chmod(0o755)

    work = None
    if a.gamelist in ("apply", "copy"):
        if a.gamelist == "apply":
            say(a, f"backup: {backup(gamelist)}")
        work = gamelist.with_name(gamelist.name + COPY_SUFFIX)
        shutil.copy2(gamelist, work)   # copy2 keeps gamelist.xml's mode
        tree = load_gamelist(work)
        by_path = {g.findtext("path"): g for g in tree.getroot().iter("game")}

    Signals.install()

    done: dict[str, str] = {}   # rom path -> image ref, for the gamelist
    counts = {"ok": 0, "reused": 0, "blank": 0, "fail": 0}
    shots = 0
    t0 = time.monotonic()
    stopped = False
    batch_full = False
    with tempfile.TemporaryDirectory(prefix="amigass-") as td:
        try:
            for i, g in enumerate(todo, 1):
                p = g.findtext("path")
                rom = (system_dir / p).resolve()
                dst = image_dir / names[p]
                ref = image_ref(dst, system_dir)
                head = f"[{i}/{len(todo)}] {p}"
                if not rom.exists():
                    counts["fail"] += 1
                    say(a, f"{head}: rom not found")
                    continue
                if a.scope == "empty" and dst.exists():
                    status, detail = "reused", "image already made"
                else:
                    t = time.monotonic()
                    status, detail = shoot(a, rom, dst, env, Path(td))
                    shots += 1
                    detail += f", {fmt_secs(time.monotonic() - t)}"
                counts[status] += 1
                if status in ("ok", "reused"):
                    done[p] = ref
                    if work is not None:
                        set_image(by_path[p], ref)
                        with critical():
                            write_gamelist(tree, work)
                left = len(todo) - i
                el = time.monotonic() - t0
                eta = f", left ~{fmt_secs(el / shots * left)}" if shots and left else ""
                say(a, f"{head}: {status} ({detail}) elapsed {fmt_secs(el)}{eta}")
                if status in ("blank", "fail"):
                    log.warning("%s: %s %s", p, status, detail)
                Signals.check()
                if a.batch and shots >= a.batch:
                    batch_full = i < len(todo)
                    break
                if i < len(todo) and status != "reused":
                    time.sleep(a.gap)
        except Stop:
            stopped = True
            warn("stopped: finishing with what is done")
    Signals.requested = True   # from here on Ctrl-C is only noted

    say(a, f"done: {counts['ok']} new, {counts['reused']} reused, "
           f"{counts['blank']} blank, {counts['fail']} failed in "
           f"{fmt_secs(time.monotonic() - t0)}")
    if batch_full:
        say(a, f"batch of {a.batch} done; run again for the next batch")
    if a.gamelist == "copy":
        say(a, f"gamelist copy: {work}\n  stop EmulationStation "
               f"({ES_INIT} stop), copy it over {gamelist}, start it again")
    elif a.gamelist == "apply":
        if done:
            apply_changes(a, gamelist, done)
        else:
            say(a, "no new images: gamelist.xml left as it is")
    return 130 if stopped else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Screenshot each Amiga demo on batocera and use it as its gamelist image.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("-s", "--system-dir", default=DEFAULT_SYSTEM_DIR,
                    help="roms folder of the system (has gamelist.xml)")
    ap.add_argument("-d", "--delay", type=float, default=30,
                    help="seconds from launch to screenshot")
    ap.add_argument("-g", "--gamelist", choices=("apply", "copy", "none"), default="apply",
                    help="apply: back up, update gamelist.xml, restart ES; "
                         "copy: write gamelist.xml.amigass only; none: images only")
    ap.add_argument("-i", "--image-dir",
                    help="where the shots go (default: SYSTEM_DIR/images/amigass)")
    ap.add_argument("--scope", choices=("empty", "all", "title"),
                    help="empty: entries with no image; all: every entry; "
                         "title: only those given with -t (default: empty, or title with -t)")
    ap.add_argument("-t", "--title", action="append", default=[],
                    help="entry name, rom file name or path; repeat for more")
    ap.add_argument("-v", "--verbose", dest="verbose", action="store_true", default=True,
                    help="progress updates")
    ap.add_argument("-q", "--quiet", dest="verbose", action="store_false",
                    help="no progress updates")
    ap.add_argument("--log", choices=("on", "off"), default="on", help="write a log file")
    ap.add_argument("--log-file", default="amigascreenshot.log", help="log file")
    ap.add_argument("--retry-failed", action="store_true",
                    help="try again entries the log file says failed or stayed "
                         "blank last time (they are skipped otherwise)")
    ap.add_argument("--launch-log", help="append batocera-launch output to this file")
    ap.add_argument("-n", "--dry-run", action="store_true", help="list what would be done")
    ap.add_argument("-b", "--batch", type=int, default=0,
                    help="quit after launching N demos (0: no limit); with scope "
                         "empty the next run carries on where this one stopped")
    ap.add_argument("--skip", type=int, default=0,
                    help="skip the first N entries in scope (to go on with --scope all)")
    ap.add_argument("--retries", type=int, default=2,
                    help="new tries when the screen is still blank")
    ap.add_argument("--retry-delay", type=float, default=10, help="seconds between tries")
    ap.add_argument("--width", type=int, default=640, help="largest image width")
    ap.add_argument("--threshold", type=int, default=24,
                    help="grey level (0-255) below which a pixel counts as black border")
    ap.add_argument("--gap", type=float, default=2,
                    help="seconds to wait between one demo and the next")
    ap.add_argument("--keep-blank", action="store_true",
                    help="keep blank shots as NAME.blank.png to look at")
    ap.add_argument("--system", help="batocera system name (default: SYSTEM_DIR's name)")
    a = ap.parse_args(argv)

    if a.scope is None:
        a.scope = "title" if a.title else "empty"
    if a.scope == "title" and not a.title:
        ap.error("--scope title needs -t TITLE")
    if a.title and a.scope != "title":
        ap.error("-t is only used with --scope title")
    setup_logging(a)
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
