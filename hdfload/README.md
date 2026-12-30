# hdfload

Makes "drawer" style Amiga demo HDFs start on batocera (libretro-puae).

## The problem

Most demo HDFs are just a Workbench drawer, the demo files plus icons, meant
to be double-clicked from a running Workbench. They have no
`S/Startup-Sequence`, so nothing boots. puae starts its WHDLoad helper
instead, finds no `.slave` file and falls back to a file requester that
lists `Disk.info`.

## The fix

The WHDLoad helper runs `DH0:load` if the HDF has one, after it has set up
C:, LIBS: (xpk, xfd, reqtools, powerpacker, asl, lowlevel, ...), ENV: and T:.
`hdfload.py` writes such a `load` script into each HDF. The script adds the
demo's own `Libs`/`Fonts` to LIBS:/FONTS:, CDs to the demo's
drawer, sets a 64 KB stack and runs the main program.

The main program is picked in this order:

1. a tool icon, or a project icon (IconX scripts or a default tool)
2. a small AmigaDOS script in the drawer that runs one of the executables
3. the executable whose name best matches the HDF name; parts such as
   `fr1`..`fr12`, `*.dat` and `*.bin` count against it

If the drawer has no program, it looks one sub-drawer down.

HDFs that already have `S/Startup-Sequence` (puae runs those already) or a
`load` file of their own are left alone.

## Use

Run it on the batocera box. Python 3 standard library only: if amitools is
not installed, the pure-python wheel is fetched from PyPI (checksum checked)
into `.hdfload-cache/` next to the script, since batocera has no pip. It also
runs on any machine that can see the HDFs.

```sh
D="/userdata/roms/amigademoscene/HDF Demos"
./hdfload.py scan  "$D" --report hdf.csv        # what each HDF would run
./hdfload.py scan  "$D" --guesses               # only the uncertain picks
./hdfload.py apply "$D" --backup-dir /userdata/hdf-backup
./hdfload.py apply "$D" --only IRIS-Kg2k.hdf    # just one
./hdfload.py remove "$D"                        # take the load scripts out
```

`apply` changes a temporary copy, re-reads it to check, then swaps it in.
Running it again changes nothing unless the pick changed (`--force` to
rewrite).

## Fixing a wrong pick

Add a line to `hdfload-overrides.csv` (in the current directory, or pass
`--overrides FILE`) with the HDF name and the AmigaDOS command to run
instead, then run `apply --force`:

```csv
Silicon-Mime.hdf,"Mime!_060.exe"
Apx-Midge.hdf,C:Execute StartMidgeCompo
```

## batocera settings

- Keep puae's WHDLoad option on (`puae_use_whdload = "files"`, the default):
  it is what runs `load`.
- Libraries the demos need but puae's helper lacks go in the helper's own
  `Libs` folder, which is LIBS: when it boots:
  `/userdata/saves/amigademoscene/WHDLoad/Libs` (xpk sublibs in
  `Libs/compressors`). For example `CrM.library` (about 97 of these demos),
  from CrunchMania (`util/pack/CrMv191t.lha` on Aminet). Copy them again if
  that folder is ever deleted or re-created.
- Demos that need more than the A1200 default (68020, no FPU) get a per-game
  `puae_model` line in `batocera.conf`; see below.

## CPU per demo

pouet only records the chipset (OCS/ECS, AGA, RTG), not the CPU, so `cpu`
looks in the HDFs instead:

- the program's name (`mwi-mtag.030`, `face-off.030fpu`, `trauma030.exe`)
- the check message in the executable ("you don't have a 68040 or higher!",
  "This intro requires a FPU"); crunched executables show nothing
- readmes, `.nfo` and `file_id.diz` ("Requires 68030", "030+", "needs AGA, 030")

Only requirements count: "recommended", "best on", "advised" and the like are
skipped, and the lowest CPU a demo says it needs is used. A demo that says it
needs only an 020 stays on the A1200.

| needs        | puae_model | machine         |
|--------------|------------|-----------------|
| FPU          | A4030      | 68030 + 68882   |
| 68030        | A4030      | 68030 + 68882   |
| 68040, 68060 | A4040      | 68040 + FPU     |

```sh
./hdfload.py cpu "$D" --report cpu.csv                               # look first
./hdfload.py cpu "$D" --write-conf /userdata/system/batocera.conf   # add the lines
```

`--write-conf` backs up the file, adds
`amigademoscene["X.hdf"].puae_model=...` lines under a
`## hdfload: CPU per demo` header and never changes a game that already has a
`puae_model` line. Restart EmulationStation afterwards: it keeps its own copy
of `batocera.conf` and writes it back when you change a setting in its menus.

Demos it misses (crunched, no readme) need a line by hand, for example:

```
amigademoscene["A8S-Elefantservice64k.hdf"].puae_model=A4030
```

Only `puae_model` is set: batocera sets it on every launch. A
`retroarchcore.puae_cpu_model` line would instead be saved into puae's core
options and carried over to every later game.
