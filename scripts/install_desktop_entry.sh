#!/bin/sh
# Put Do It in the app launcher.
#
#   scripts/install_desktop_entry.sh            copy data/do-it.desktop (pointed at this checkout) and data/do-it.svg
#                                               into ~/.local/share/applications and ~/.local/share/icons
#   scripts/install_desktop_entry.sh --remove   take them out again
#
# The entry starts the app the way the talk key's bind does: from this checkout's .venv, with the keys in its .env
# (if there is one) in the environment, and shows the panel. Run scripts/install.sh first. Nothing else is touched.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APPS="$DATA/applications"
ICONS="$DATA/icons/hicolor/scalable/apps"

case "${1:-}" in
  --remove)
    rm -f "$APPS/do-it.desktop" "$ICONS/do-it.svg"
    echo "Removed Do It from the app launcher."
    exit 0 ;;
  "") ;;
  -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
  *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
esac

[ -x "$ROOT/.venv/bin/do-it" ] || { echo "error: $ROOT/.venv/bin/do-it is missing: run scripts/install.sh first" >&2; exit 1; }
mkdir -p "$APPS" "$ICONS"
escaped="$(printf '%s' "$ROOT" | sed 's/[\\|&]/\\&/g')"
sed "s|@ROOT@|$escaped|" "$ROOT/data/do-it.desktop" > "$APPS/do-it.desktop"
cp "$ROOT/data/do-it.svg" "$ICONS/do-it.svg"
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q "$APPS" || true
fi
echo "Do It is in the app launcher ($APPS/do-it.desktop)."
