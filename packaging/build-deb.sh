#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(grep -m1 '^version' "$ROOT/Cargo.toml" | cut -d'"' -f2)"
ARCH="$(dpkg --print-architecture 2>/dev/null || echo amd64)"
OUT_DIR="$ROOT/dist"
SKIP_BUILD=0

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
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

PKG="$WORK_DIR/agyfiles_${VERSION}_${ARCH}"
mkdir -p \
  "$PKG/DEBIAN" \
  "$PKG/usr/bin" \
  "$PKG/usr/share/agyfiles/bin" \
  "$PKG/usr/share/agyfiles/qt_ui" \
  "$PKG/usr/share/agyfiles/assets" \
  "$PKG/usr/share/applications" \
  "$PKG/usr/share/metainfo" \
  "$PKG/usr/share/icons/hicolor/256x256/apps"

if [ "$SKIP_BUILD" -eq 0 ]; then
  (cd "$ROOT" && cargo build --release)
fi

install -m755 "$ROOT/target/release/agyfiles" "$PKG/usr/share/agyfiles/bin/agyfiles"
for f in "$ROOT/qt_ui"/*.py; do
  [ -e "$f" ] || continue
  case "$(basename "$f")" in
    test_*) continue ;;
  esac
  install -m644 "$f" "$PKG/usr/share/agyfiles/qt_ui/$(basename "$f")"
done
install -m644 "$ROOT/assets/icon-256.png" "$PKG/usr/share/agyfiles/assets/icon-256.png"
[ -f "$ROOT/assets/icon-64.png" ] && install -m644 "$ROOT/assets/icon-64.png" "$PKG/usr/share/agyfiles/assets/icon-64.png"

install -m644 "$ROOT/assets/icon-256.png" "$PKG/usr/share/icons/hicolor/256x256/apps/org.agyapps.AgyFiles.png"
install -m644 "$ROOT/assets/icon-256.png" "$PKG/usr/share/icons/hicolor/256x256/apps/agyfiles.png"
install -m644 "$ROOT/packaging/desktop/org.agyapps.AgyFiles.desktop" "$PKG/usr/share/applications/org.agyapps.AgyFiles.desktop"
install -m644 "$ROOT/packaging/desktop/org.agyapps.AgyFiles.metainfo.xml" "$PKG/usr/share/metainfo/org.agyapps.AgyFiles.metainfo.xml"

cat > "$PKG/usr/bin/agyfiles" <<'EOF'
#!/usr/bin/env bash
SHARE_DIR="/usr/share/agyfiles"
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
chmod 755 "$PKG/usr/bin/agyfiles"

cat > "$PKG/DEBIAN/control" <<EOF
Package: agyfiles
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Depends: libc6, libgl1, libxkbcommon0, libwayland-client0
Recommends: python3, python3-pyqt6
Maintainer: AgyApps <maintainers@agyapps.org>
Description: Fast KDE-styled dual-pane file explorer with embedded terminal and Quick Look
 AgyFiles pairs a persistent Rust JSON-RPC worker engine with a native KDE Breeze Qt6
 desktop UI (Details/Compact/Icon Grid/Miller Columns, PTY terminal, Quick Look, virtual archives)
 and an optional lightweight egui fallback.
EOF

mkdir -p "$OUT_DIR"
DEB_PATH="$OUT_DIR/agyfiles_${VERSION}_${ARCH}.deb"
dpkg-deb --build --root-owner-group "$PKG" "$DEB_PATH"
echo "Built $DEB_PATH"
