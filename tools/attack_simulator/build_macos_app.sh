#!/usr/bin/env bash
# Build a double-clickable macOS .app of the EDAMAME Attack Simulator that
# embeds its own Python runtime (the build that embedded_python.json names) plus
# the EDAMAME trigger scripts, their catalog.json, the third-party notices and
# the SBOM. Recipients do not need Python installed.
#
# Usage: build_macos_app.sh [OUTPUT_DIR]
#
# Required:
#   EDAMAME_TRIGGERS_DIR   the edamame_posture trigger scripts
#                          (tests/security/triggers), which carry catalog.json.
#                          CI builds this app from the edamame_security checkout
#                          with the triggers from the edamame_posture checkout.
# Optional:
#   EDAMAME_NOTICES_GENERATOR     tools/notices/notices.py of an
#                                 edamame_foundation checkout (default: the one
#                                 beside this repository)
#   EDAMAME_CODESIGN_IDENTITY     Developer ID Application identity (CI);
#                                 unset -> ad-hoc ("-") signing for a local build
#   EDAMAME_NOTARIZE_PROFILE      notarytool keychain profile (CI) to notarize+staple
#   EDAMAME_EMBED_ARCH            override the target arch (arm64 / x86_64)
#
# The asset version is read from ./VERSION. Prints "ARTIFACT=<path>" as its
# last stdout line (the produced .zip); the release's copies of the notices and
# of the SBOM are beside it.
set -euo pipefail

PANEL_DIR="$(cd "$(dirname "$0")" && pwd)"
DIST_DIR="${1:-$PANEL_DIR/dist}"
APP_NAME="EDAMAME Attack Simulator"
APP_DIR="$DIST_DIR/$APP_NAME.app"
CONTENTS="$APP_DIR/Contents"
MACOS="$CONTENTS/MacOS"
RESOURCES="$CONTENTS/Resources"
BUNDLE_ID="com.edamametechnologies.attack-simulator"

# Release tag being built (asset name), read from VERSION; "dev" if absent.
if [[ -f "$PANEL_DIR/VERSION" ]]; then
  VERSION="$(tr -d ' \t\n\r' < "$PANEL_DIR/VERSION")"
else
  VERSION="${EDAMAME_SIMULATOR_VERSION:-dev}"
fi
[[ -n "$VERSION" ]] || VERSION="dev"

SIGN_IDENTITY="${EDAMAME_CODESIGN_IDENTITY:--}"
NOTARIZE_PROFILE="${EDAMAME_NOTARIZE_PROFILE:-}"

# Required triggers directory (no local fallback: the triggers live in a
# different repository).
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

# Prefer the machine arch over a Rosetta shell's uname (which reports x86_64).
if [[ -n "${EDAMAME_EMBED_ARCH:-}" ]]; then
  ARCH="$EDAMAME_EMBED_ARCH"
elif [[ "$(sysctl -n hw.optional.arm64 2>/dev/null || true)" == "1" ]]; then
  ARCH="arm64"
else
  ARCH="$(uname -m)"
fi

case "$ARCH" in
  arm64|aarch64) PLATFORM="aarch64-apple-darwin" ;;
  x86_64|amd64) PLATFORM="x86_64-apple-darwin" ;;
  *)
    echo "No embedded Python for the architecture $ARCH" >&2
    exit 1
    ;;
esac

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

echo "Assembling $APP_DIR"
rm -rf "$APP_DIR"
mkdir -p "$MACOS" "$RESOURCES/triggers" "$RESOURCES/python"

# Left out: what the simulator does not use. _dbm, itcl and thread (Tcl packages)
# and the packages of site-packages (pip, setuptools) would each bring a licence
# of their own; embedded_python.py refuses what is not listed.
rsync -a \
  --delete \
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
  "$PY_HOME/" "$RESOURCES/python/"

if [[ ! -e "$RESOURCES/python/bin/python3" ]]; then
  shopt -s nullglob
  for candidate in "$RESOURCES/python/bin"/python3.*; do
    [[ -x "$candidate" ]] || continue
    ln -sf "$(basename "$candidate")" "$RESOURCES/python/bin/python3"
    break
  done
  shopt -u nullglob
fi
if [[ ! -x "$RESOURCES/python/bin/python3" ]]; then
  echo "Failed to create Resources/python/bin/python3" >&2
  exit 1
fi

cp "$PANEL_DIR/app.py" "$RESOURCES/app.py"
cp "$PANEL_DIR/app_texts.json" "$RESOURCES/app_texts.json"
# The triggers directory carries catalog.json, which the app loads at runtime.
rsync -a \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude '.DS_Store' \
  "$TRIGGERS_SRC/" "$RESOURCES/triggers/"
if [[ ! -f "$RESOURCES/triggers/catalog.json" ]]; then
  echo "catalog.json did not make it into the bundle." >&2
  exit 1
fi

install_name_tool -id @rpath/libpython3.11.dylib \
  "$RESOURCES/python/lib/libpython3.11.dylib"

cc -Os -mmacosx-version-min=12.0 -arch "$ARCH" \
  -o "$MACOS/$APP_NAME" \
  "$PANEL_DIR/launcher.c"
chmod +x "$RESOURCES/python/bin/"python* 2>/dev/null || true

export PYTHONDONTWRITEBYTECODE=1
"$RESOURCES/python/bin/python3.11" - <<'PY'
import pathlib, tkinter, sys
assert pathlib.Path(sys.executable).is_file()
import tkinter as tk
print(f"embedded python ok: {sys.version.split()[0]} tk={tk.TkVersion}")
PY

# The licences of what the bundle contains, before it is signed.
"$RESOURCES/python/bin/python3.11" "$PANEL_DIR/embedded_python.py" finish "$PLATFORM" "$RESOURCES" "$VERSION"
cp "$RESOURCES/third-party-notices.txt" "$DIST_DIR/third-party-notices-attack-simulator-${VERSION}-macos-${ARCH}.txt"
cp "$RESOURCES/sbom.cdx.json" "$DIST_DIR/sbom-attack-simulator-${VERSION}-macos-${ARCH}.cdx.json"

xattr -cr "$APP_DIR" 2>/dev/null || true

cat > "$CONTENTS/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleExecutable</key>
  <string>$APP_NAME</string>
  <key>CFBundleIdentifier</key>
  <string>${BUNDLE_ID}</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>$APP_NAME</string>
  <key>CFBundleDisplayName</key>
  <string>$APP_NAME</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>${VERSION}</string>
  <key>CFBundleVersion</key>
  <string>${VERSION}</string>
  <key>LSMinimumSystemVersion</key>
  <string>12.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
EOF

# Sign nested Mach-O files first, then the bundle. With a Developer ID identity
# (CI) use the hardened runtime + a secure timestamp so the app can be
# notarized; otherwise ad-hoc ("-") so a locally built app still launches.
SIGN_ARGS=(--force --sign "$SIGN_IDENTITY")
if [[ "$SIGN_IDENTITY" != "-" ]]; then
  SIGN_ARGS+=(--options runtime --timestamp)
fi
find "$APP_DIR" -type f -print0 | while IFS= read -r -d '' candidate; do
  if file "$candidate" | grep -q 'Mach-O'; then
    codesign "${SIGN_ARGS[@]}" "$candidate" >/dev/null 2>&1
  fi
done
codesign "${SIGN_ARGS[@]}" "$MACOS/$APP_NAME"
codesign "${SIGN_ARGS[@]}" "$APP_DIR"

EDAMAME_ATTACK_SIMULATOR_CHECK=1 "$MACOS/$APP_NAME"
codesign --verify --deep --strict "$APP_DIR"
echo "codesign ok"

ZIP_NAME="edamame-attack-simulator-macos-${ARCH}-${VERSION}.zip"
ZIP_PATH="$DIST_DIR/$ZIP_NAME"
rm -f "$ZIP_PATH"
ditto -c -k --sequesterRsrc --keepParent "$APP_DIR" "$ZIP_PATH"

if [[ -n "$NOTARIZE_PROFILE" ]]; then
  echo "Submitting $ZIP_NAME for notarization (profile: $NOTARIZE_PROFILE)..."
  xcrun notarytool submit "$ZIP_PATH" --keychain-profile "$NOTARIZE_PROFILE" --wait
  xcrun stapler staple "$APP_DIR"
  xcrun stapler validate "$APP_DIR"
  rm -f "$ZIP_PATH"
  ditto -c -k --sequesterRsrc --keepParent "$APP_DIR" "$ZIP_PATH"
  echo "notarized and stapled"
fi

SIZE="$(du -sh "$APP_DIR" | awk '{print $1}')"
echo "Built: $APP_DIR ($SIZE, $ARCH)"
echo "Zip:   $ZIP_PATH"
echo "Open:  open \"$APP_DIR\""
# Final line: the artifact path (consumed by CI).
ABS_ZIP="$(cd "$(dirname "$ZIP_PATH")" && pwd)/$(basename "$ZIP_PATH")"
echo "ARTIFACT=$ABS_ZIP"
