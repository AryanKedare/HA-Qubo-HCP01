#!/bin/sh
# Install the HCP01 beta into an HA configuration directory. No HA restart.
set -eu

CONFIG_DIR=${1:-${QUBO_CONFIG_DIR:-/config}}
REF=${QUBO_REF:-master}
WORK_DIR=""
STAGE_DIR=""
BACKUP=""
INSTALLED=0

say() { printf '%s\n' "$*"; }
die() { say "ERROR: $*" >&2; exit 1; }
select_source() {
  if [ -d "$1/custom_components/qubo_hcp01" ]; then
    SOURCE="$1/custom_components/qubo_hcp01"
  elif [ -d "$1/experiments/hcp01/custom_components/qubo_hcp01" ]; then
    SOURCE="$1/experiments/hcp01/custom_components/qubo_hcp01"
  else
    die "HCP01 integration source is missing from the selected repository."
  fi
}
cleanup() {
  result=$?
  trap - 0 INT TERM
  if [ "$INSTALLED" -eq 0 ] && [ -n "$BACKUP" ] && [ -d "$BACKUP" ] && [ ! -e "$TARGET" ]; then
    mv "$BACKUP" "$TARGET" || say "Restore the previous integration manually from $BACKUP" >&2
  fi
  if [ -n "$STAGE_DIR" ] && [ -d "$STAGE_DIR" ]; then rm -rf "$STAGE_DIR" || true; fi
  if [ -n "$WORK_DIR" ] && [ -d "$WORK_DIR" ]; then rm -rf "$WORK_DIR" || true; fi
  exit "$result"
}

if [ "$CONFIG_DIR" = "--help" ] || [ "$CONFIG_DIR" = "-h" ]; then
  say "Usage: sh install-hcp01.sh [/absolute/path/to/ha/config]"
  say "Default: /config. QUBO_REF selects a Git ref; QUBO_SOURCE_DIR selects a local checkout."
  exit 0
fi
[ "$#" -le 1 ] || die "Supply only the HA configuration directory."
case "$CONFIG_DIR" in /*) ;; *) die "Use an absolute HA configuration path." ;; esac
[ -d "$CONFIG_DIR" ] && [ -f "$CONFIG_DIR/configuration.yaml" ] || die "No configuration.yaml found in $CONFIG_DIR."
COMPONENTS_DIR="$CONFIG_DIR/custom_components"
TARGET="$COMPONENTS_DIR/qubo_hcp01"
BACKUPS_DIR="$CONFIG_DIR/qubo_hcp01_backups"
[ ! -L "$COMPONENTS_DIR" ] || die "Refusing a symlinked custom_components directory."
[ ! -L "$TARGET" ] || die "Refusing a symlinked integration directory."
[ ! -e "$TARGET" ] || [ -d "$TARGET" ] || die "The integration target is not a directory."
[ ! -L "$BACKUPS_DIR" ] || die "Refusing a symlinked backups directory."
mkdir -p "$COMPONENTS_DIR"
trap cleanup 0
trap 'exit 130' INT
trap 'exit 143' TERM
WORK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/qubo-hcp01-install.XXXXXXXX") || die "Cannot create a temporary directory."

if [ -n "${QUBO_SOURCE_DIR:-}" ]; then
  case "$QUBO_SOURCE_DIR" in /*) ;; *) die "QUBO_SOURCE_DIR must be absolute." ;; esac
  select_source "$QUBO_SOURCE_DIR"
  say "Using the selected local source."
else
  ARCHIVE="$WORK_DIR/source.tar.gz"
  URL="https://codeload.github.com/AryanKedare/HA-Qubo-HCP01/tar.gz/$REF"
  say "Downloading Qubo HCP01 ($REF)..."
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 3 --connect-timeout 15 --max-time 120 -o "$ARCHIVE" "$URL" || die "Download failed."
  elif command -v wget >/dev/null 2>&1; then
    wget -q -T 120 -O "$ARCHIVE" "$URL" || die "Download failed."
  else
    die "curl or wget is required."
  fi
  command -v tar >/dev/null 2>&1 || die "tar is required."
  tar -tzf "$ARCHIVE" > "$WORK_DIR/members" || die "Invalid source archive."
  while IFS= read -r member; do
    case "$member" in /*) die "Archive contains an absolute path." ;; esac
    case "/$member/" in */../*) die "Archive contains a parent path." ;; esac
  done < "$WORK_DIR/members"
  tar -tvzf "$ARCHIVE" > "$WORK_DIR/types" || die "Cannot inspect source archive."
  if awk 'substr($0,1,1)=="l" || substr($0,1,1)=="h" { found=1 } END { exit !found }' "$WORK_DIR/types"; then
    die "Source archive contains links."
  fi
  mkdir "$WORK_DIR/source"
  tar -xzf "$ARCHIVE" -C "$WORK_DIR/source" --strip-components=1 || die "Could not unpack source."
  select_source "$WORK_DIR/source"
fi

[ -d "$SOURCE" ] && [ ! -L "$SOURCE" ] || die "HCP01 integration source is missing."
find "$SOURCE" -type l > "$WORK_DIR/links"
[ ! -s "$WORK_DIR/links" ] || die "Integration source contains links."
for file in manifest.json __init__.py config_flow.py const.py video_constants.py auth.py api.py camera.py coordinator.py detections.py ptz.py media.py media_library.py recordings.py relay.py state.py stream_identity.py entity.py switch.py select.py button.py sensor.py event.py diagnostics.py strings.json translations/en.json; do
  [ -s "$SOURCE/$file" ] || die "Integration source is incomplete: $file"
done
grep -q '"domain"[[:space:]]*:[[:space:]]*"qubo_hcp01"' "$SOURCE/manifest.json" || die "Unexpected integration domain."
if command -v python3 >/dev/null 2>&1; then
  python3 - "$SOURCE/manifest.json" <<'PY'
import json,sys
with open(sys.argv[1]) as f:
    manifest=json.load(f)
if manifest.get('domain') != 'qubo_hcp01' or not manifest.get('version'):
    raise SystemExit('Invalid HCP01 manifest')
PY
fi

STAGE_DIR=$(mktemp -d "$COMPONENTS_DIR/.qubo_hcp01-stage.XXXXXXXX") || die "Cannot prepare installation."
cp -R "$SOURCE/." "$STAGE_DIR/" || die "Could not stage integration files."
find "$STAGE_DIR" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$STAGE_DIR" -type f \( -name '*.pyc' -o -name '*.pyo' \) -exec rm -f {} +
if [ -d "$TARGET" ]; then
  mkdir -p "$BACKUPS_DIR"
  BACKUP="$BACKUPS_DIR/qubo_hcp01-$(date +%Y%m%d-%H%M%S)-$$"
  mv "$TARGET" "$BACKUP" || die "Could not back up the existing integration."
fi
mv "$STAGE_DIR" "$TARGET" || die "Could not activate the staged integration."
STAGE_DIR=""
INSTALLED=1
say "Qubo HCP01 installed."
grep '"version"' "$TARGET/manifest.json" || true
[ -z "$BACKUP" ] || say "Previous integration saved to $BACKUP"
say "Restart Home Assistant. Existing Qubo HCP01 entries keep their settings; new installations can add Qubo HCP01 in Settings > Devices & services."
say "If video is blank or audio-only on a 3MP HCP01, enable Force H.265/HEVC in the integration options."
say "For person alerts and Apple iCloud recording, follow FEATURES.md in the repository."
