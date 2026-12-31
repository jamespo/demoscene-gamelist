# amigademoscene

Fills in batocera `gamelist.xml` metadata for an Amiga demoscene collection
using a pouet.net data dump (`pouetdatadump-prods-DATE.json` from
https://data.pouet.net/). Python 3.9+, standard library only.

```sh
# preview, with a CSV of every match
./amigademoscene.py update gamelist.xml pouetdatadump-prods-20261216.json -n -r report.csv

# write it (a timestamped gamelist.xml.bak-* is made first)
./amigademoscene.py update gamelist.xml pouetdatadump-prods-20261216.json

# optional: shrink the 150 MB dump to a ~15 MB Amiga-only file for the batocera box
./amigademoscene.py slim pouetdatadump-prods-20261216.json -o pouet-amiga.json
```

To set up the Amiga Demoscene system itself on batocera (roms folder, system
cfg, emulator settings, custom theme and logo), see
[custom-theme/README.md](custom-theme/README.md).

On batocera, stop EmulationStation before you run the tool
(`/etc/init.d/S31emulationstation stop`), or ES will overwrite the gamelist
when it exits.

## What is set

| field         | from pouet                                                         |
|---------------|--------------------------------------------------------------------|
| `name`        | prod name (+ ` (Disk B)` for multi-disk sets); only replaced while it is still the file name |
| `developer`   | group(s)                                                           |
| `releasedate` | release date (unknown month: 1 January of that year)               |
| `desc`        | type, group, date, party placings, credits, platform, votes, pouet link |
| `genre`       | prod type(s): demo, intro, musicdisk, …                            |
| `rating`      | pouet average vote mapped to 0–1                                   |

Fields that already have a value are kept unless you pass `--overwrite`. Play
counts and other stats are kept. If you run the tool again, nothing changes.

Matching order: download file name → group+name → fuzzy within the group (the
numbers must match exactly, so pack #8 is never matched to pack #9) → name only
(only when one prod has that name). Files that are not on pouet but start with
a known group name get only `<developer>`. Turn this off with
`--no-group-developer`.

## Images

```sh
./amigademoscene.py update gamelist.xml pouet-amiga.json --images --image-limit 1   # test
./amigademoscene.py update gamelist.xml pouet-amiga.json --images                    # all
```

This works only on matched entries that have no `<image>` yet. It downloads the
pouet screenshot to `images/pouet-<id>.png` next to `gamelist.xml` and adds
`<image>./images/pouet-<id>.png</image>`. Disks of the same prod share one
image.

Conversion uses Pillow if it is installed, otherwise ffmpeg, otherwise the
original file is saved as it is. Images are converted to PNG as follows:

- Lowres shots are pixel-doubled with nearest neighbour (320×256 → 640×512).
- Squashed hires shots get their lines doubled (640×256 → 640×512).
- Anything wider than `--image-width` (default 640) is shrunk.

Downloads are throttled with `--delay` (default 1 s). The tool retries with
backoff on HTTP 429 and 5xx. The full list is about 4,600 images, which takes
about 80 minutes. Add `-v` to see each entry as it is processed and, for
each download, a count with time elapsed and time left. You can resume at any time: images already on disk are not
downloaded again, and Ctrl-C saves the gamelist with what is done so far.

For prods with no pouet screenshot, see
[amigascreenshot/README.md](amigascreenshot/README.md): it runs each demo on
the batocera box and takes a screenshot of it.

## HDF demos that open a file requester

If HDF demos boot to a file requester listing `Disk.info` instead of running,
see [hdfload/README.md](hdfload/README.md): it writes a `load` script into
each HDF so puae starts the demo.
