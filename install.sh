#!/bin/sh
# Install or update the unofficial Qubo Doorbell integration for Home Assistant.
# Run inside the Home Assistant Terminal & SSH add-on (where /config is mounted).
# Optional: sh install.sh /path/to/your/home-assistant-config
set -eu

REPO_ARCHIVE="https://github.com/AryanKedare/Qubo-Camera/archive/refs/heads/main.tar.gz"
CONFIG_DIR=${1:-${CONFIG_DIR:-/config}}
COMPONENTS_DIR="$CONFIG_DIR/custom_components"
TARGET="$COMPONENTS_DIR/qubo_doorbell"
BACKUPS_DIR="$CONFIG_DIR/qubo_doorbell_backups"

WORK_DIR=""
STAGE_DIR=""

say() { printf '%s\n' "$*"; }
die() { say "ERROR: $*" >&2; exit 1; }

cleanup() {
  if [ -n "$WORK_DIR" ] && [ -d "$WORK_DIR" ]; then
    rm -rf "$WORK_DIR"
  fi
  if [ -n "$STAGE_DIR" ] && [ -d "$STAGE_DIR" ]; then
    rm -rf "$STAGE_DIR"
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

case "$CONFIG_DIR" in
  /*) ;;
  *) die "Use an absolute Home Assistant config path (default: /config)." ;;
esac
[ -d "$CONFIG_DIR" ] || die "Configuration directory not found: $CONFIG_DIR"
[ -f "$CONFIG_DIR/configuration.yaml" ] || die "No configuration.yaml found in $CONFIG_DIR. Run inside the Home Assistant Terminal & SSH add-on or supply the correct config path."
[ ! -L "$COMPONENTS_DIR" ] || die "Refusing to use a symlinked custom_components directory."
mkdir -p "$COMPONENTS_DIR"
[ ! -L "$TARGET" ] || die "Refusing to replace a symlinked Qubo integration."

WORK_DIR=$(mktemp -d) || die "Cannot create a temporary directory."
if [ -n "${QUBO_SOURCE_DIR:-}" ]; then
  # Allows installation from a reviewed local checkout and offline CI testing.
  SOURCE="$QUBO_SOURCE_DIR/custom_components/qubo_doorbell"
  say "Installing from local checkout: $QUBO_SOURCE_DIR"
else
  ARCHIVE="$WORK_DIR/qubo-camera.tar.gz"
  say "Downloading Qubo-Camera from GitHub..."
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 3 --connect-timeout 15 --max-time 120 \
      -o "$ARCHIVE" "$REPO_ARCHIVE" || die "Download failed. Check internet access."
  elif command -v wget >/dev/null 2>&1; then
    wget -q -O "$ARCHIVE" "$REPO_ARCHIVE" || die "Download failed. Check internet access."
  else
    die "Install curl or wget in the shell that runs this script."
  fi
  command -v tar >/dev/null 2>&1 || die "tar is required to unpack the archive."
  tar -xzf "$ARCHIVE" -C "$WORK_DIR" || die "Could not unpack the GitHub archive."
  SOURCE="$WORK_DIR/Qubo-Camera-main/custom_components/qubo_doorbell"
fi

[ -f "$SOURCE/manifest.json" ] || die "Qubo integration manifest was not found in the downloaded source."
[ -f "$SOURCE/__init__.py" ] || die "Integration source was incomplete."
grep -q '"domain"[[:space:]]*:[[:space:]]*"qubo_doorbell"' "$SOURCE/manifest.json" \
  || die "Downloaded integration manifest has an unexpected domain."

# Prepare a complete replacement on the same filesystem before modifying the
# installed integration. No Qubo account passwords or HA configuration files
# are copied or removed.
STAGE_DIR=$(mktemp -d "$COMPONENTS_DIR/.qubo_doorbell-stage.XXXXXX") \
  || die "Could not create an installation staging directory."
cp -R "$SOURCE/." "$STAGE_DIR/" || die "Could not copy integration files."
[ -f "$STAGE_DIR/manifest.json" ] || die "Staging verification failed."

BACKUP=""
if [ -e "$TARGET" ]; then
  mkdir -p "$BACKUPS_DIR"
  BACKUP="$BACKUPS_DIR/qubo_doorbell-$(date +%Y%m%d-%H%M%S)-$$"
  say "Backing up the current integration..."
  mv "$TARGET" "$BACKUP" || die "Could not back up the existing integration."
fi

if ! mv "$STAGE_DIR" "$TARGET"; then
  if [ -n "$BACKUP" ] && [ -d "$BACKUP" ]; then
    mv "$BACKUP" "$TARGET" || say "WARNING: Automatic rollback failed; restore $BACKUP manually."
  fi
  die "Installation failed while switching to the new integration."
fi
STAGE_DIR=""

say ""
say "Qubo Doorbell installed successfully."
grep '"version"' "$TARGET/manifest.json" | head -n 1 || true
[ -z "$BACKUP" ] || say "Previous version backed up to: $BACKUP"
say ""
say "NEXT: Restart Home Assistant from Settings > System > Restart Home Assistant."
say "Then visit Settings > Devices & services to check Qubo Doorbell."
say "Your existing Qubo credentials, entities, and Apple Home pairing were not touched."
