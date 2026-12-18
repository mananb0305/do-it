#!/bin/sh
# From a fresh clone to a working `do-it` command in one command.
#
#   scripts/install.sh                Python brain and the `do-it` command in .venv
#   scripts/install.sh --brain        the same (kept for older instructions)
#   scripts/install.sh --app          also check GTK4 and libadwaita for the desktop app
#   scripts/install.sh --voice-local  desktop app plus local Whisper speech (faster-whisper)
#
# Needs Linux and Python 3.11+ (or uv, which fetches Python for you). Installs
# pinned dependencies only, into .venv inside this folder. Nothing is
# installed system-wide and no key is asked for here.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

INSTALL_APP=0
INSTALL_VOICE_LOCAL=0
for arg in "$@"; do
  case "$arg" in
    --brain) ;;
    --app) INSTALL_APP=1 ;;
    --voice-local) INSTALL_APP=1; INSTALL_VOICE_LOCAL=1 ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg (see --help)"; exit 2 ;;
  esac
done

step() { printf '\n==> %s\n' "$1"; }
fail() { printf '\nerror: %s\n' "$1" >&2; exit 1; }
print_app_deps() {
  cat >&2 <<'EOF'

GTK4 / libadwaita system packages needed for the desktop app:
  Arch:          sudo pacman -S python-gobject gtk4 libadwaita gtk4-layer-shell
  Debian/Ubuntu: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 libgtk-4-layer-shell0
  Fedora:        sudo dnf install python3-gobject gtk4 libadwaita gtk4-layer-shell
EOF
}
START=$(date +%s)

[ "$(uname -s)" = Linux ] || fail "Do It runs on Linux only."

# ---------------------------------------------------------------- Python brain
step "Python brain (.venv)"
VENV="$ROOT/.venv"
UV="$(command -v uv || true)"
pick_python() {
  for name in python3.13 python3.12 python3.11 python3; do
    p="$(command -v "$name" || true)"
    [ -n "$p" ] || continue
    if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      echo "$p"; return 0
    fi
  done
  return 1
}
if [ ! -x "$VENV/bin/python" ] || ! "$VENV/bin/python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
  rm -rf "$VENV"
  if [ -n "$UV" ]; then
    "$UV" venv --quiet --python ">=3.11" "$VENV"
  else
    PY="$(pick_python)" || fail "Python 3.11 or newer is missing. Install uv (https://docs.astral.sh/uv/) or your distribution's python package."
    "$PY" -m venv "$VENV"
  fi
fi
echo "    $("$VENV/bin/python" --version) at $VENV"
SPEC="$ROOT"
if [ "$INSTALL_VOICE_LOCAL" -eq 1 ]; then
  SPEC="$ROOT[app,voice-local]"
elif [ "$INSTALL_APP" -eq 1 ]; then
  SPEC="$ROOT[app]"
fi
if [ -n "$UV" ]; then
  if ! "$UV" pip install --quiet --python "$VENV/bin/python" -e "$SPEC"; then
    [ "$INSTALL_APP" -eq 1 ] && print_app_deps
    fail "pip install failed; see output above"
  fi
else
  if ! "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check -e "$SPEC"; then
    [ "$INSTALL_APP" -eq 1 ] && print_app_deps
    fail "pip install failed; see output above"
  fi
fi
"$VENV/bin/python" -m do_it.cli --version >/dev/null || fail "the brain did not import; see the pip output above"
echo "    brain installed (pinned dependencies)"

if [ "$INSTALL_APP" -eq 1 ]; then
  step "Desktop app (GTK4 + libadwaita)"
  if ! "$VENV/bin/python" -c "import gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1')" 2>/dev/null; then
    print_app_deps
    fail "GTK4 and libadwaita (PyGObject) are not available in .venv."
  fi
  echo "    GTK4 + libadwaita ready"
fi

# ---------------------------------------------------------------- done
END=$(date +%s)
step "Ready in $((END - START)) s"
echo "    .venv/bin/do-it doctor          check permissions, keys and desktop setup"
echo "    .venv/bin/do-it app             launch the desktop app"
if [ ! -f "$ROOT/.env" ] && [ -f "$ROOT/.env.example" ]; then
  echo "    cp .env.example .env            copy and add API keys if needed"
fi
echo "    make demo                       safe dry run on your screen with the scripted model (no key)"
