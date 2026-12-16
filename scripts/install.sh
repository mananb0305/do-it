#!/bin/sh
# From a fresh clone to a working `do-it` command in one command.
#
#   scripts/install.sh            Python brain and the `do-it` command in .venv
#   scripts/install.sh --brain    the same (kept for older instructions)
#
# Needs Linux and Python 3.11+ (or uv, which fetches Python for you). Installs
# pinned dependencies only, into .venv inside this folder. Nothing is
# installed system-wide and no key is asked for here.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

for arg in "$@"; do
  case "$arg" in
    --brain) ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg (see --help)"; exit 2 ;;
  esac
done

step() { printf '\n==> %s\n' "$1"; }
fail() { printf '\nerror: %s\n' "$1" >&2; exit 1; }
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
if [ -n "$UV" ]; then
  "$UV" pip install --quiet --python "$VENV/bin/python" -e "$ROOT"
else
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check -e "$ROOT"
fi
"$VENV/bin/python" -m do_it.cli --version >/dev/null || fail "the brain did not import; see the pip output above"
echo "    brain installed (pinned dependencies)"

# ---------------------------------------------------------------- done
END=$(date +%s)
step "Ready in $((END - START)) s"
echo "    make demo                       safe dry run on your screen with the scripted model (no key)"
echo "    make doctor                     check permissions and keys, with fixes in plain words"
echo "    make brain                      run the brain by hand (for the CLI or another client)"
