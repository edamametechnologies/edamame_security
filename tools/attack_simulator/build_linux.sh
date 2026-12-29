#!/usr/bin/env bash
# Build a self-contained Linux bundle of the EDAMAME Attack Simulator that
# embeds its own standalone CPython (the build that embedded_python.json names)
# plus the EDAMAME trigger scripts, their catalog.json, a run.sh launcher, the
# third-party notices and the SBOM. Recipients do not need Python installed. No
# code signing on Linux.
#
# Usage: build_linux.sh [OUTPUT_DIR]
#
# Required:
#   EDAMAME_TRIGGERS_DIR   the edamame_posture trigger scripts
#                          (tests/security/triggers), which carry catalog.json.
# Optional:
#   EDAMAME_NOTICES_GENERATOR  tools/notices/notices.py of an edamame_foundation
#                          checkout (default: the one beside this repository)
#
# The asset version is read from ./VERSION. Prints "ARTIFACT=<path>" as its
# last stdout line (the produced .tar.gz); the release's copies of the notices
# and of the SBOM are beside it.
set -euo pipefail

PANEL_DIR="$(cd "$(dirname "$0")" && pwd)"
DIST_DIR="${1:-$PANEL_DIR/dist}"
PLATFORM="x86_64-unknown-linux-gnu"
APP_NAME="edamame-attack-simulator"
BUNDLE_DIR="$DIST_DIR/$APP_NAME"

if [[ -f "$PANEL_DIR/VERSION" ]]; then
  VERSION="$(tr -d ' \t\n\r' < "$PANEL_DIR/VERSION")"
else
  VERSION="${EDAMAME_SIMULATOR_VERSION:-dev}"
fi
[[ -n "$VERSION" ]] || VERSION="dev"

TRIGGERS_SRC="${EDAMAME_TRIGGERS_DIR:-}"
if [[ -z "$TRIGGERS_SRC" ]]; then
  echo "EDAMAME_TRIGGERS_DIR is required (path to edamame_posture/tests/security/triggers)." >&2
  exit 1
fi
if [[ ! -d "$TRIGGERS_SRC" ]]; then
  echo "EDAMAME_TRIGGERS_DIR is not a directory: $TRIGGERS_SRC" >&2
  exit 1
fi
if ! ls "$TRIGGERS_SRC"/trigger_*.py >/dev/null 2>&1; then
  echo "No trigger_*.py scripts found in $TRIGGERS_SRC" >&2
  exit 1
fi
if [[ ! -f "$TRIGGERS_SRC/catalog.json" ]]; then
  echo "catalog.json not found in $TRIGGERS_SRC (the simulator catalog ships with the triggers)." >&2
  exit 1
fi

# Beside the bundle and not under the temporary directory: a program that
# downloads executables and unpacks them there is what the security gate of
# the build job reports, as it should.
RUNTIME_DIR="$DIST_DIR/.python-runtime"
rm -rf "$RUNTIME_DIR"
mkdir -p "$RUNTIME_DIR"
trap 'rm -rf "$RUNTIME_DIR"' EXIT
python3 "$PANEL_DIR/embedded_python.py" fetch "$PLATFORM" "$RUNTIME_DIR"
PY_HOME="$RUNTIME_DIR/python"
if ! "$PY_HOME/bin/python3" -c "import tkinter" >/dev/null 2>&1; then
  echo "The embedded Python has no tkinter; pin another build (embedded_python.py)." >&2
  exit 1
fi

echo "Assembling $BUNDLE_DIR"
rm -rf "$BUNDLE_DIR"
mkdir -p "$BUNDLE_DIR/python" "$BUNDLE_DIR/triggers"

# Left out: what the simulator does not use. _dbm (Berkeley DB), itcl and thread
# (Tcl packages) and the packages of site-packages (pip, setuptools) would each
# bring a licence of their own; embedded_python.py refuses what is not listed.
rsync -a \
  --exclude 'lib/python*/site-packages/*' \
  --exclude 'lib/python*/lib-dynload/_dbm.*' \
  --exclude 'lib/itcl*' \
  --exclude 'lib/thread*' \
  --exclude 'include' \
  --exclude 'share' \
  --exclude 'lib/python*/test' \
  --exclude 'lib/python*/idlelib' \
  --exclude 'lib/python*/turtledemo' \
  --exclude 'lib/python*/ensurepip' \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  "$PY_HOME/" "$BUNDLE_DIR/python/"

if [[ ! -x "$BUNDLE_DIR/python/bin/python3" ]]; then
  echo "Failed to assemble python/bin/python3" >&2
  exit 1
fi

cp "$PANEL_DIR/app.py" "$BUNDLE_DIR/app.py"
cp "$PANEL_DIR/app_texts.json" "$BUNDLE_DIR/app_texts.json"
cp "$PANEL_DIR/run_linux.sh" "$BUNDLE_DIR/run.sh"
chmod +x "$BUNDLE_DIR/run.sh"
rsync -a \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude '.DS_Store' \
  "$TRIGGERS_SRC/" "$BUNDLE_DIR/triggers/"
if [[ ! -f "$BUNDLE_DIR/triggers/catalog.json" ]]; then
  echo "catalog.json did not make it into the bundle." >&2
  exit 1
fi

export PYTHONDONTWRITEBYTECODE=1
"$BUNDLE_DIR/python/bin/python3" - <<'PY'
import tkinter, sys
print(f"embedded python ok: {sys.version.split()[0]} tk={tkinter.TkVersion}")
PY

# The licences of what the bundle contains, before it is sealed.
"$BUNDLE_DIR/python/bin/python3" "$PANEL_DIR/embedded_python.py" finish "$PLATFORM" "$BUNDLE_DIR" "$VERSION"
cp "$BUNDLE_DIR/third-party-notices.txt" "$DIST_DIR/third-party-notices-attack-simulator-${VERSION}-linux-x64.txt"
cp "$BUNDLE_DIR/sbom.cdx.json" "$DIST_DIR/sbom-attack-simulator-${VERSION}-linux-x64.cdx.json"

TAR_NAME="edamame-attack-simulator-linux-x64-${VERSION}.tar.gz"
TAR_PATH="$DIST_DIR/$TAR_NAME"
rm -f "$TAR_PATH"
tar -C "$DIST_DIR" -czf "$TAR_PATH" "$APP_NAME"

SIZE="$(du -sh "$BUNDLE_DIR" | awk '{print $1}')"
echo "Built: $BUNDLE_DIR ($SIZE)"
echo "Tar:   $TAR_PATH"
ABS_TAR="$(cd "$(dirname "$TAR_PATH")" && pwd)/$(basename "$TAR_PATH")"
echo "ARTIFACT=$ABS_TAR"
