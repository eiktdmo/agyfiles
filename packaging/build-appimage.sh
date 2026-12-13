#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(grep -m1 '^version' "$ROOT/Cargo.toml" | cut -d'"' -f2)"
ARCH="$(uname -m)"
OUT_DIR="$ROOT/dist"
SKIP_BUILD=0
STAGE_ONLY=0
BUNDLE_UV_QT="${BUNDLE_UV_QT:-0}"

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
    --bundle-uv-qt)
      BUNDLE_UV_QT=1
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

APPDIR="$WORK_DIR/AgyFiles.AppDir"
mkdir -p \
  "$APPDIR/usr/bin" \
  "$APPDIR/usr/share/agyfiles/bin" \
  "$APPDIR/usr/share/agyfiles/qt_ui" \
  "$APPDIR/usr/share/agyfiles/assets" \
  "$APPDIR/usr/share/applications" \
  "$APPDIR/usr/share/metainfo" \
  "$APPDIR/usr/share/icons/hicolor/256x256/apps"

if [ "$SKIP_BUILD" -eq 0 ]; then
  (cd "$ROOT" && cargo build --release)
fi

install -m755 "$ROOT/target/release/agyfiles" "$APPDIR/usr/share/agyfiles/bin/agyfiles"
ln -sf ../share/agyfiles/bin/agyfiles "$APPDIR/usr/bin/agyfiles"

for f in "$ROOT/qt_ui"/*.py; do
  [ -e "$f" ] || continue
  case "$(basename "$f")" in
    test_*) continue ;;
  esac
  install -m644 "$f" "$APPDIR/usr/share/agyfiles/qt_ui/$(basename "$f")"
done

install -m644 "$ROOT/assets/icon-256.png" "$APPDIR/usr/share/agyfiles/assets/icon-256.png"
[ -f "$ROOT/assets/icon-64.png" ] && install -m644 "$ROOT/assets/icon-64.png" "$APPDIR/usr/share/agyfiles/assets/icon-64.png"

install -m644 "$ROOT/assets/icon-256.png" "$APPDIR/org.agyapps.AgyFiles.png"
ln -sf org.agyapps.AgyFiles.png "$APPDIR/.DirIcon"
install -m644 "$ROOT/assets/icon-256.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/org.agyapps.AgyFiles.png"
install -m644 "$ROOT/packaging/desktop/org.agyapps.AgyFiles.desktop" "$APPDIR/org.agyapps.AgyFiles.desktop"
install -m644 "$ROOT/packaging/desktop/org.agyapps.AgyFiles.desktop" "$APPDIR/usr/share/applications/org.agyapps.AgyFiles.desktop"
install -m644 "$ROOT/packaging/desktop/org.agyapps.AgyFiles.metainfo.xml" "$APPDIR/usr/share/metainfo/org.agyapps.AgyFiles.metainfo.xml"

if [ "$BUNDLE_UV_QT" -eq 1 ] && command -v uv >/dev/null 2>&1; then
  PY_RT="$APPDIR/usr/opt/python-qt"
  uv venv --python 3.12 "$PY_RT"
  uv pip install --python "$PY_RT/bin/python" PyQt6
fi

cat > "$APPDIR/AppRun" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SHARE_DIR="$HERE/usr/share/agyfiles"
RUST_BIN="$SHARE_DIR/bin/agyfiles"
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

if [ -x "$HERE/usr/opt/python-qt/bin/python" ]; then
  export QT_QPA_PLATFORMTHEME="${QT_QPA_PLATFORMTHEME:-kde}"
  exec "$HERE/usr/opt/python-qt/bin/python" "$SHARE_DIR/qt_ui/agyfiles_qt.py" "$@"
fi

PY_BIN="${AGYFILES_PYTHON:-/usr/bin/python3}"
if ! command -v "$PY_BIN" >/dev/null 2>&1; then
  PY_BIN="$(command -v python3 || true)"
fi
if [ -n "$PY_BIN" ] && "$PY_BIN" -c "import PyQt6" >/dev/null 2>&1; then
  export QT_QPA_PLATFORMTHEME="${QT_QPA_PLATFORMTHEME:-kde}"
  exec "$PY_BIN" "$SHARE_DIR/qt_ui/agyfiles_qt.py" "$@"
fi

exec "$RUST_BIN" "$@"
EOF
chmod 755 "$APPDIR/AppRun"

if [ "$STAGE_ONLY" -eq 1 ]; then
  echo "Staged AppImage AppDir cleanly at $APPDIR (cleaned on exit)"
  exit 0
fi

APPIMAGETOOL="${APPIMAGETOOL:-$(command -v appimagetool || true)}"
if [ -z "$APPIMAGETOOL" ]; then
  echo "Error: appimagetool not found in PATH (use --stage-only to verify staging)." >&2
  exit 1
fi

mkdir -p "$OUT_DIR"
OUT_APPIMAGE="$OUT_DIR/AgyFiles-${VERSION}-${ARCH}.AppImage"
ARCH="$ARCH" "$APPIMAGETOOL" "$APPDIR" "$OUT_APPIMAGE"
echo "Built $OUT_APPIMAGE"
