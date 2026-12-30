#!/bin/bash
# Set up an "Amiga Demoscene" system on a batocera box:
#   - roms folder, es_systems cfg, batocera.conf emulator settings
#   - a copy of the carbon theme with amigademoscene art and logos
#   - selects that theme and restarts EmulationStation
#
# Run on the batocera box from this folder (art/logos/ must be next to it):
#   ./install.sh                 # install / update
#   ./install.sh --refresh-theme # re-copy carbon after a batocera upgrade
#   ./install.sh --no-restart    # leave ES alone (theme is not selected)

set -euo pipefail

SYSTEM=amigademoscene
ROMS=/userdata/roms/$SYSTEM
ES_CFG_DIR=/userdata/system/configs/emulationstation
SYSTEM_CFG=$ES_CFG_DIR/es_systems_amiga_demoscene.cfg
ES_SETTINGS=$ES_CFG_DIR/es_settings.cfg
BATO_CONF=/userdata/system/batocera.conf
THEME_SRC=/usr/share/emulationstation/themes/es-theme-carbon
THEME_NAME=es-theme-carbon-custom
THEME_DST=/userdata/themes/$THEME_NAME
ES_INIT=/etc/init.d/S31emulationstation

HERE=$(cd "$(dirname "$0")" && pwd)
LOGOS=$HERE/art/logos
STAMP=$(date +%Y%m%d-%H%M%S)

refresh_theme=0
restart=1
for arg in "$@"; do
    case $arg in
        --refresh-theme) refresh_theme=1 ;;
        --no-restart)    restart=0 ;;
        -h|--help)       sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done

say()  { echo "==> $*"; }
die()  { echo "error: $*" >&2; exit 1; }
# portable in-place sed (keeps file mode via cat)
sed_inplace() { local f=$1; shift; sed "$@" "$f" > "$f.tmp.$$" && cat "$f.tmp.$$" > "$f" && rm -f "$f.tmp.$$"; }
backup() { [ -f "$1" ] && cp -p "$1" "$1.bak-$STAMP" && echo "    backup: $1.bak-$STAMP"; return 0; }

[ -d /userdata ] || die "/userdata not found - run this on the batocera box"
[ -d "$THEME_SRC" ] || die "stock theme not found: $THEME_SRC"
for f in $SYSTEM.svg $SYSTEM-w.svg; do
    [ -f "$LOGOS/$f" ] || die "missing logo: $LOGOS/$f"
done

# ES writes es_settings.cfg when it exits, so stop it before editing
if [ $restart = 1 ] && [ -x $ES_INIT ]; then
    say "stopping EmulationStation"
    $ES_INIT stop || true
fi

# --- roms folder (ES skips the system if the path does not exist) ---
say "roms folder: $ROMS"
mkdir -p "$ROMS"

# --- system definition ---
say "system cfg: $SYSTEM_CFG"
mkdir -p "$ES_CFG_DIR"
backup "$SYSTEM_CFG"
cat > "$SYSTEM_CFG" <<'EOF'
<?xml version="1.0"?>
<systemList>
    <system>
        <fullname>Amiga Demoscene</fullname>
        <name>amigademoscene</name>
        <manufacturer>Commodore</manufacturer>
        <release>1987</release>
        <hardware>computer</hardware>
        <path>/userdata/roms/amigademoscene</path>
        <extension>.adf .adz .dms .dmz .exe .hdf .ipf .lha .m3u .raw .scp .uae .zip</extension>
        <command>batocera-launch %CONTROLLERSCONFIG% -system %SYSTEM% -rom %ROM% -gameinfoxml %GAMEINFOXML% -systemname %SYSTEMNAME%</command>
        <platform>amiga</platform>
        <theme>amigademoscene</theme>
        <group>amiga</group>
        <emulators>
            <emulator name="amiberry">
                <cores>
                    <core incompatible_extensions=".m3u">A500</core>
                    <core incompatible_extensions=".m3u">A500+</core>
                </cores>
            </emulator>
            <emulator name="fsuae">
                <cores>
                    <core>A1000</core>
                    <core>A3000</core>
                    <core>A500</core>
                    <core>A500+</core>
                    <core>A600</core>
                </cores>
            </emulator>
            <emulator name="libretro">
                <cores>
                    <core default="true">puae</core>
                </cores>
            </emulator>
        </emulators>
    </system>
</systemList>
EOF
if command -v xmllint >/dev/null; then
    xmllint --noout "$SYSTEM_CFG" || die "system cfg is not valid XML"
fi

# --- emulator settings in batocera.conf (set or replace each key) ---
say "emulator settings: $BATO_CONF"
backup "$BATO_CONF"
touch "$BATO_CONF"
for kv in "$SYSTEM.emulator=libretro" "$SYSTEM.core=puae" "$SYSTEM.bezel=none"; do
    key=${kv%%=*}
    if grep -q "^$key=" "$BATO_CONF"; then
        sed_inplace "$BATO_CONF" "s|^$key=.*|$kv|"
    else
        # make sure the file ends with a newline before appending
        [ -s "$BATO_CONF" ] && [ "$(tail -c1 "$BATO_CONF")" != "" ] && echo >> "$BATO_CONF"
        echo "$kv" >> "$BATO_CONF"
    fi
    echo "    $kv"
done

# --- custom theme ---
if [ $refresh_theme = 1 ] && [ -d "$THEME_DST" ]; then
    say "removing old theme copy: $THEME_DST"
    rm -rf "$THEME_DST"
fi
if [ -d "$THEME_DST" ]; then
    say "theme copy exists: $THEME_DST (use --refresh-theme to re-copy)"
else
    say "copying theme (~175 MB) to $THEME_DST"
    mkdir -p /userdata/themes
    cp -a "$THEME_SRC" "$THEME_DST"
fi

# reuse the Amiga 500 art under the new name so nothing is blank
for dir in background consoles controllers; do
    for src in "$THEME_DST/art/$dir"/amiga500.*; do
        [ -f "$src" ] || continue
        dst="$THEME_DST/art/$dir/$SYSTEM.${src##*.}"
        cp -f "$src" "$dst"
        echo "    art/$dir/$(basename "$dst")"
    done
done

# logos: dark (for light backgrounds) and -w (for dark backgrounds); both needed
mkdir -p "$THEME_DST/art/logos"
for f in $SYSTEM.svg $SYSTEM-w.svg; do
    cp -f "$LOGOS/$f" "$THEME_DST/art/logos/$f"
    echo "    art/logos/$f"
done

# --- select the theme, then start ES ---
if [ $restart = 1 ]; then
    say "theme set: $THEME_NAME ($ES_SETTINGS)"
    if [ ! -f "$ES_SETTINGS" ]; then
        printf '<?xml version="1.0"?>\n<config>\n</config>\n' > "$ES_SETTINGS"
    fi
    backup "$ES_SETTINGS"
    line="<string name=\"ThemeSet\" value=\"$THEME_NAME\" />"
    if grep -q 'name="ThemeSet"' "$ES_SETTINGS"; then
        sed_inplace "$ES_SETTINGS" "s|<string name=\"ThemeSet\"[^>]*>|$line|"
    elif grep -q '</config>' "$ES_SETTINGS"; then
        sed_inplace "$ES_SETTINGS" "s|</config>|    $line\\
</config>|"
    else
        echo "$line" >> "$ES_SETTINGS"
    fi

    if [ -x $ES_INIT ]; then
        say "starting EmulationStation"
        $ES_INIT start
    fi
else
    say "ES not restarted: pick UI Settings -> Theme Set -> $THEME_NAME, then restart ES"
fi

cat <<EOF

Done. Put demos in $ROMS, then fill in the gamelist with amigademoscene.py.
Check (once ES is up):
  curl -s http://127.0.0.1:1234/systems | grep -o '"name":"amiga[a-z0-9]*"'
  curl -s http://127.0.0.1:1234/systems/$SYSTEM/logo | head -c 300
EOF
