# Amiga Demoscene system for batocera

`install.sh` adds a separate **Amiga Demoscene** system to batocera, with its
own roms folder and logo. It sits inside the Amiga group, apart from the
normal Amiga systems.

## Install

Copy this folder to the batocera box and run the script there:

```sh
scp -r custom-theme root@batocera.local:/userdata/
ssh root@batocera.local
cd /userdata/custom-theme && ./install.sh
```

EmulationStation is stopped while the script runs and is started again at
the end. Every file it changes is backed up first as `*.bak-YYYYMMDD-HHMMSS`.
You can run it again at any time. A second run gives the same result.

| option            | effect                                                           |
|-------------------|------------------------------------------------------------------|
| `--refresh-theme` | delete the theme copy and copy it again from the stock carbon theme (use after a batocera upgrade) |
| `--no-restart`    | do not stop or start ES, and do not select the theme             |

## What it does

1. Creates `/userdata/roms/amigademoscene`. ES skips a system whose folder
   does not exist.
2. Writes `/userdata/system/configs/emulationstation/es_systems_amiga_demoscene.cfg`
   with these settings:
   - extensions: `.adf .adz .dms .dmz .exe .hdf .ipf .lha .m3u .raw .scp .uae .zip`
   - emulators: amiberry, fsuae, and libretro (puae is the default)
   - `<theme>amigademoscene</theme>` and `<group>amiga</group>`
   
   The script checks the file with `xmllint` if it is installed.
3. Sets these lines in `/userdata/system/batocera.conf`. A line that already
   exists is replaced:
   ```
   amigademoscene.emulator=libretro
   amigademoscene.core=puae
   amigademoscene.bezel=none
   ```
4. Copies `/usr/share/emulationstation/themes/es-theme-carbon` to
   `/userdata/themes/es-theme-carbon-custom` (about 175 MB). The built-in
   theme is read-only, so the logo cannot be added there.
5. In the copy, makes `amigademoscene.*` copies of the Amiga 500 art in
   `art/background`, `art/consoles` and `art/controllers`. It then adds
   the two logos from [`art/logos/`](art/logos/):
   - `amigademoscene.svg`: dark, for light backgrounds
   - `amigademoscene-w.svg`: for dark backgrounds
   
   Both are needed, because some views load only the `-w` logo.
6. Sets `ThemeSet` to `es-theme-carbon-custom` in `es_settings.cfg`.

Next, put demos in `/userdata/roms/amigademoscene`, update games lists in ES,
and fill in the metadata with [`amigademoscene.py`](../README.md).

## Check

```sh
curl -s http://127.0.0.1:1234/systems | grep -o '"name":"amiga[a-z0-9]*"'
curl -s http://127.0.0.1:1234/systems/amigademoscene/logo | head -c 300
```

If the system does not appear, check that the roms folder exists and that the
cfg is valid XML:
`xmllint --noout /userdata/system/configs/emulationstation/es_systems_amiga_demoscene.cfg`.

## Display

- `amigademoscene.bezel=none`: plain black side borders, with no bezel.
- To stretch the picture to fill the screen, set `amigademoscene.ratio=full`.
  This distorts the 4:3 picture.
- In-game, press **F12** to toggle the PUAE overscan crop (`puae_crop` is
  `auto` by default).

## Notes and reverting

- The theme copy does not get theme updates when batocera is upgraded. To
  update it, run `./install.sh --refresh-theme`.
- To go back to the stock theme:
  1. Select UI Settings → Theme Set → `es-theme-carbon`.
  2. Set `<theme>amiga500</theme>` in the system cfg, because the stock theme
     has no `amigademoscene` art.
- To show the system on the main carousel instead of inside the Amiga group,
  remove `<group>amiga</group>` from the cfg.
