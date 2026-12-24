#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_SRC="$APP_DIR/target/release/agyfiles"
BIN_DST="$HOME/.local/bin/agyfiles"
ICON_DST="$HOME/.local/share/icons/hicolor/256x256/apps/agyfiles.png"
ICON_ID_DST="$HOME/.local/share/icons/hicolor/256x256/apps/org.agyapps.AgyFiles.png"
DESKTOP_DST="$HOME/.local/share/applications/agyfiles.desktop"

if [ "${1:-}" = "--uninstall" ]; then
    rm -f "$BIN_DST" "$ICON_DST" "$ICON_ID_DST" "$DESKTOP_DST"
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
    command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 >/dev/null 2>&1 || true
    echo "Uninstalled AgyFiles."
    exit 0
fi

echo "Building AgyFiles (release)..."
(cd "$APP_DIR" && cargo build --release)

mkdir -p "$HOME/.local/bin" \
         "$HOME/.local/share/icons/hicolor/256x256/apps" \
         "$HOME/.local/share/applications"

rm -f "$BIN_DST"
cat > "$BIN_DST" <<EOF
#!/usr/bin/env bash
export AGYFILES_BIN="$BIN_SRC"
case "\${1:-}" in
  --egui)
    shift
    exec "$BIN_SRC" "\$@"
    ;;
  --worker|--print-last-dir|--last-dir-path*)
    exec "$BIN_SRC" "\$@"
    ;;
esac

PY_BIN="\${AGYFILES_PYTHON:-/usr/bin/python3}"
if ! command -v "\$PY_BIN" >/dev/null 2>&1; then
  PY_BIN="\$(command -v python3 || true)"
fi

if [ -n "\$PY_BIN" ] && "\$PY_BIN" -c "import PyQt6" >/dev/null 2>&1; then
  export QT_QPA_PLATFORMTHEME="\${QT_QPA_PLATFORMTHEME:-kde}"
  exec "\$PY_BIN" "$APP_DIR/qt_ui/agyfiles_qt.py" "\$@"
fi

exec "$BIN_SRC" "\$@"
EOF

cp "$APP_DIR/assets/icon-256.png" "$ICON_DST"
cp "$APP_DIR/assets/icon-256.png" "$ICON_ID_DST"

cat > "$DESKTOP_DST" <<EOF
[Desktop Entry]
Type=Application
Version=1.5
Name=AgyFiles
GenericName=Dual-Pane File Manager
Comment=Fast KDE-styled file explorer integrated with agemacs, agymolden, and agydesk
Exec=$BIN_DST %u
Icon=agyfiles
Terminal=false
StartupNotify=false
StartupWMClass=agyfiles
Categories=System;FileTools;FileManager;Qt;
MimeType=inode/directory;
EOF

chmod +x "$BIN_SRC" "$BIN_DST"
chmod 644 "$DESKTOP_DST"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 >/dev/null 2>&1 || true

echo "Installed AgyFiles ($(du -sh "$BIN_SRC" | cut -f1)):"
echo "  CLI     : $BIN_DST"
echo "  Icon    : $ICON_DST"
echo "  Launcher: $DESKTOP_DST"
