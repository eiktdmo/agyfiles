#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_SRC="$APP_DIR/target/release/agyfiles"
BIN_DST="$HOME/.local/bin/agyfiles"
ICON_DST="$HOME/.local/share/icons/hicolor/256x256/apps/agyfiles.png"
DESKTOP_DST="$HOME/.local/share/applications/agyfiles.desktop"

echo "Building AgyFiles (release)..."
(cd "$APP_DIR" && cargo build --release)

mkdir -p "$HOME/.local/bin" \
         "$HOME/.local/share/icons/hicolor/256x256/apps" \
         "$HOME/.local/share/applications"

ln -sf "$BIN_SRC" "$BIN_DST"
cp "$APP_DIR/assets/icon-256.png" "$ICON_DST"

cat > "$DESKTOP_DST" <<EOF
[Desktop Entry]
Type=Application
Name=AgyFiles
GenericName=File Manager
Comment=Fast KDE-styled file explorer integrated with agemacs, agymol, and glint
Exec=$BIN_DST %u
Icon=agyfiles
Terminal=false
StartupNotify=false
Categories=System;FileTools;FileManager;KDE;
MimeType=inode/directory;
EOF

chmod +x "$BIN_SRC" "$DESKTOP_DST"
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
fi
echo "Installed AgyFiles:"
echo "  CLI     : $BIN_DST"
echo "  Icon    : $ICON_DST"
echo "  Launcher: $DESKTOP_DST"
