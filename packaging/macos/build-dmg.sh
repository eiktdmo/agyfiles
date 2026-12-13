#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="$(grep -m1 '^version' "$ROOT/Cargo.toml" | cut -d'"' -f2)"
OUT_DIR="$ROOT/dist"
SKIP_BUILD=0
STAGE_ONLY=0
BUNDLE_UV_QT=1

while [ $# -gt 0 ]; do
  case "$1" in
    --out-dir)
      OUT_DIR="$2"
      shift 2
      ;;
    --skip-build)
      SKIP_BUILD=1
      shift
      ;;
    --stage-only)
      STAGE_ONLY=1
      shift
      ;;
    --no-uv)
      BUNDLE_UV_QT=0
      shift
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

APP_BUNDLE="$WORK_DIR/AgyFiles.app"
CONTENTS="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS/MacOS"
RES_DIR="$CONTENTS/Resources"

mkdir -p "$MACOS_DIR" "$RES_DIR/qt_ui" "$RES_DIR/assets"

if [ "$SKIP_BUILD" -eq 0 ]; then
  if [ "$(uname -s)" != "Darwin" ]; then
    echo "Error: macOS universal2 build requires macOS (or pass --skip-build --stage-only)." >&2
    exit 1
  fi
  rustup target add aarch64-apple-darwin x86_64-apple-darwin >/dev/null 2>&1 || true
  (cd "$ROOT" && cargo build --release --target aarch64-apple-darwin)
  (cd "$ROOT" && cargo build --release --target x86_64-apple-darwin)
  lipo -create \
    "$ROOT/target/aarch64-apple-darwin/release/agyfiles" \
    "$ROOT/target/x86_64-apple-darwin/release/agyfiles" \
    -output "$MACOS_DIR/agyfiles-bin"
elif [ -f "$ROOT/target/release/agyfiles" ]; then
  install -m755 "$ROOT/target/release/agyfiles" "$MACOS_DIR/agyfiles-bin"
fi

for f in "$ROOT/qt_ui"/*.py; do
  [ -e "$f" ] || continue
  case "$(basename "$f")" in
    test_*) continue ;;
  esac
  install -m644 "$f" "$RES_DIR/qt_ui/$(basename "$f")"
done

install -m644 "$ROOT/assets/icon-256.png" "$RES_DIR/assets/icon-256.png"
[ -f "$ROOT/assets/icon-64.png" ] && install -m644 "$ROOT/assets/icon-64.png" "$RES_DIR/assets/icon-64.png"

if command -v sips >/dev/null 2>&1 && command -v iconutil >/dev/null 2>&1; then
  ICONSET="$WORK_DIR/AgyFiles.iconset"
  mkdir -p "$ICONSET"
  sips -z 16 16     "$ROOT/assets/icon-256.png" --out "$ICONSET/icon_16x16.png" >/dev/null
  sips -z 32 32     "$ROOT/assets/icon-256.png" --out "$ICONSET/icon_16x16@2x.png" >/dev/null
  sips -z 32 32     "$ROOT/assets/icon-256.png" --out "$ICONSET/icon_32x32.png" >/dev/null
  sips -z 64 64     "$ROOT/assets/icon-256.png" --out "$ICONSET/icon_32x32@2x.png" >/dev/null
  sips -z 128 128   "$ROOT/assets/icon-256.png" --out "$ICONSET/icon_128x128.png" >/dev/null
  sips -z 256 256   "$ROOT/assets/icon-256.png" --out "$ICONSET/icon_128x128@2x.png" >/dev/null
  sips -z 256 256   "$ROOT/assets/icon-256.png" --out "$ICONSET/icon_256x256.png" >/dev/null
  cp "$ROOT/assets/icon-256.png" "$ICONSET/icon_256x256@2x.png"
  iconutil -c icns "$ICONSET" -o "$RES_DIR/AgyFiles.icns"
fi

if [ "$BUNDLE_UV_QT" -eq 1 ] && [ "$STAGE_ONLY" -eq 0 ] && command -v uv >/dev/null 2>&1; then
  uv venv --python 3.12 "$RES_DIR/python-env"
  uv pip install --python "$RES_DIR/python-env/bin/python" PyQt6
fi

cat > "$MACOS_DIR/agyfiles" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
MACOS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RES_DIR="$(cd "$MACOS_DIR/../Resources" && pwd)"
RUST_BIN="$MACOS_DIR/agyfiles-bin"
export AGYFILES_BIN="$RUST_BIN"

case "${1:-}" in
  --egui)
    shift
    exec "$RUST_BIN" "$@"
    ;;
  --worker|--print-last-dir|--last-dir-path*)
    exec "$RUST_BIN" "$@"
    ;;
esac

if [ -x "$RES_DIR/python-env/bin/python" ]; then
  exec "$RES_DIR/python-env/bin/python" "$RES_DIR/qt_ui/agyfiles_qt.py" "$@"
fi

if command -v python3 >/dev/null 2>&1 && python3 -c "import PyQt6" >/dev/null 2>&1; then
  exec python3 "$RES_DIR/qt_ui/agyfiles_qt.py" "$@"
fi

exec "$RUST_BIN" "$@"
EOF
chmod 755 "$MACOS_DIR/agyfiles"

cat > "$CONTENTS/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleExecutable</key>
  <string>agyfiles</string>
  <key>CFBundleIconFile</key>
  <string>AgyFiles.icns</string>
  <key>CFBundleIdentifier</key>
  <string>org.agyapps.agyfiles</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>AgyFiles</string>
  <key>CFBundleDisplayName</key>
  <string>AgyFiles</string>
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

if [ "$STAGE_ONLY" -eq 1 ]; then
  echo "Staged macOS bundle cleanly at $APP_BUNDLE (cleaned on exit)"
  exit 0
fi

command -v hdiutil >/dev/null 2>&1 || { echo "Error: hdiutil requires macOS." >&2; exit 1; }
mkdir -p "$OUT_DIR"
DMG_STAGE="$WORK_DIR/dmg"
mkdir -p "$DMG_STAGE"
cp -R "$APP_BUNDLE" "$DMG_STAGE/"
ln -s /Applications "$DMG_STAGE/Applications"

DMG_PATH="$OUT_DIR/AgyFiles-${VERSION}-universal.dmg"
rm -f "$DMG_PATH"
hdiutil create -volname "AgyFiles ${VERSION}" -srcfolder "$DMG_STAGE" -ov -format UDZO "$DMG_PATH"
echo "Built $DMG_PATH"
