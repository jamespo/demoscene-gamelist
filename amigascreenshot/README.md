# amigascreenshot

Runs each Amiga demo on the batocera box, takes a screenshot after a delay
(default 30 s) and uses it as the entry's image in `gamelist.xml`. Python 3
standard library plus Pillow and ffmpeg, which batocera already has.

Run it on the batocera box while EmulationStation is up (it needs ES's X
display). Copy `amigascreenshot.py` there, for example to
`/userdata/system/amigascreenshot/`.

```sh
./amigascreenshot.py -n                       # list what would be done
./amigascreenshot.py -b 500                   # 500 demos, then update gamelist.xml and quit
./amigascreenshot.py                          # every entry with no image (about 2 days)
./amigascreenshot.py -t AA-First.adf          # just one (name, file name or path)
./amigascreenshot.py --scope all --delay 45   # redo every image, pouet ones too
nohup ./amigascreenshot.py -b 500 -q &        # keeps going after ssh closes
```

## How it works

For each entry in scope it:

1. starts the demo with `batocera-launch`, so the emulator, core and
   `puae_model` set per game in `batocera.conf` all apply;
2. waits `--delay` seconds and grabs the screen with ffmpeg (x11grab);
3. crops the black borders around the picture. The crop is kept centred
   and at least 4:3, so a small logo keeps its black border. Then it shrinks
   the image to `--width` (default 640);
4. closes the emulator. `batocera-launch` then puts the resolution back.

A shot that is still blank (black or one flat colour) is retried
`--retries` times (default 2), `--retry-delay` seconds apart (default 10).
After that the entry is logged as `blank` and keeps no image. Add
`--keep-blank` to keep the blank shots as `NAME.blank.png`.

The demo is not launched through EmulationStation, so play counts and
last-played dates are not changed.

Images go to `images/amigass/<rom name>.png` (`-i` to change). If two roms in
different folders have the same name, the folder is put in front of the file
name.

## Options

| option | default | |
|---|---|---|
| `-s`, `--system-dir` | `/userdata/roms/amigademoscene` | roms folder with `gamelist.xml` |
| `-d`, `--delay` | 30 | seconds from launch to screenshot |
| `-g`, `--gamelist` | `apply` | `apply`, `copy` or `none`, see below |
| `-i`, `--image-dir` | `SYSTEM_DIR/images/amigass` | |
| `--scope` | `empty` | `empty`: entries with no `<image>`; `all`: every entry; `title`: only those given with `-t` |
| `-t`, `--title` | | entry name, rom file name or path, as many as you like; implies `--scope title` |
| `-b`, `--batch` | 0 (no limit) | quit after launching N demos |
| `--skip` | 0 | skip the first N entries in scope |
| `-q` / `-v` | verbose | progress lines with time elapsed and time left |
| `--log`, `--log-file` | `on`, `./amigascreenshot.log` | log of every run, failures included |
| `--retry-failed` | | try again entries that failed or stayed blank last time, see below |
| `--launch-log` | | append `batocera-launch` output to a file |
| `-n`, `--dry-run` | | list what would be done |

## Gamelist modes

- `apply` (default): backs up `gamelist.xml` as `gamelist.xml.bak-amigass-*`
  and works on a copy, `gamelist.xml.amigass`. At the end it stops
  EmulationStation, writes the new `<image>` lines into `gamelist.xml` and
  starts ES again. `gamelist.xml` is read again after ES has stopped, so
  anything ES saved in the meantime is kept. Only `<image>` changes.
- `copy`: only writes `gamelist.xml.amigass`. Stop ES
  (`/etc/init.d/S31emulationstation stop`), copy the file over
  `gamelist.xml`, then start ES.
- `none`: only makes the images.

## Batches, Ctrl-C and resuming

`-b N` counts only demos that are actually launched. With the default scope
(`empty`) the next run starts at the first entry that still has no image, so
running `-b 500` again and again works through the list. Images already in
`images/amigass/` are reused and not shot again, even if the gamelist was
not updated (`-g none`, or a crash). With `--scope all`, use `--skip` to go
on from where a batch stopped.

Entries that failed or stayed blank in an earlier run are skipped, so a run
does not spend time on demos that will not work. The script finds them in
the log file (`--log-file`): an entry is skipped when its most recent
attempt there was `fail` or `blank`. Pass `--retry-failed` to try them
again (for example with a longer `--delay`), or name one with `-t`, which
never skips. Deleting or moving the log file clears the list.

Ctrl-C (or SIGTERM) closes the demo that is running and drops its shot. It
keeps every image finished so far, then updates the gamelist as the
`--gamelist` mode says (`apply` still restarts ES). If you press Ctrl-C
again during the clean-up, it is ignored. The exit code is 130. Under
`nohup`, closing the ssh session does not stop the run.

At about 35 s per demo, a batch of 500 takes about 5 hours, and the roughly
5,100 entries with no pouet image take about 2 days.
