#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_SRC="$APP_DIR/target/release/agyfiles"
BIN_DST="$HOME/.local/bin/agyfiles"
ICON_DST="$HOME/.local/share/icons/hicolor/256x256/apps/agyfiles.png"
ICON_ID_DST="$HOME/.local/share/icons/hicolor/256x256/apps/org.agyapps.AgyFiles.png"
DESKTOP_DST="$HOME/.local/share/applications/agyfiles.desktop"

WITH_EGUI=0
for arg in "$@"; do
    case "$arg" in
        --uninstall)
            rm -f "$BIN_DST" "$ICON_DST" "$ICON_ID_DST" "$DESKTOP_DST"
            if [ "$(uname -s)" = "Linux" ]; then
                command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
                command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 >/dev/null 2>&1 || true
            fi
            echo "Uninstalled AgyFiles."
            exit 0
            ;;
        --egui)
            WITH_EGUI=1
            ;;
    esac
done

echo "Building AgyFiles (release)..."
if [ "$WITH_EGUI" -eq 1 ]; then
    (cd "$APP_DIR" && cargo build --release --features egui-ui)
else
    (cd "$APP_DIR" && cargo build --release)
fi

has_pyqt6() {
    local cand
    for cand in "${AGYFILES_PYTHON:-/usr/bin/python3}" "$(command -v python3 || true)" "$APP_DIR/.venv/bin/python"; do
        if [ -n "$cand" ] && [ -x "$cand" ] && "$cand" -c "import PyQt6" >/dev/null 2>&1; then
            return 0
        fi
    done
    return 1
}

if ! has_pyqt6; then
    echo "PyQt6 not found — provisioning local .venv..."
    if command -v uv >/dev/null 2>&1; then
        uv venv --python 3.12 "$APP_DIR/.venv"
        uv pip install --python "$APP_DIR/.venv/bin/python" PyQt6
    elif command -v python3 >/dev/null 2>&1; then
        python3 -m venv "$APP_DIR/.venv"
        "$APP_DIR/.venv/bin/pip" install --upgrade pip >/dev/null 2>&1 || true
        "$APP_DIR/.venv/bin/pip" install PyQt6
    else
        echo "[NOTICE] Python 3 not found; building egui fallback UI..."
        (cd "$APP_DIR" && cargo build --release --features egui-ui)
    fi
fi

mkdir -p "$HOME/.local/bin"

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

for PY_BIN in "\${AGYFILES_PYTHON:-/usr/bin/python3}" "\$(command -v python3 || true)" "$APP_DIR/.venv/bin/python"; do
  if [ -n "\$PY_BIN" ] && [ -x "\$PY_BIN" ] && "\$PY_BIN" -c "import PyQt6" >/dev/null 2>&1; then
    if [ "\$(uname -s)" = "Linux" ]; then
      export QT_QPA_PLATFORMTHEME="\${QT_QPA_PLATFORMTHEME:-kde}"
    fi
    exec "\$PY_BIN" "$APP_DIR/qt_ui/agyfiles_qt.py" "\$@"
  fi
done

exec "$BIN_SRC" "\$@"
EOF

chmod +x "$BIN_SRC" "$BIN_DST"

if [ "$(uname -s)" = "Linux" ]; then
    mkdir -p "$HOME/.local/share/icons/hicolor/256x256/apps" \
             "$HOME/.local/share/applications"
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

    chmod 644 "$DESKTOP_DST"
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
    command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 >/dev/null 2>&1 || true
fi

echo "Installed AgyFiles ($(du -sh "$BIN_SRC" | cut -f1)):"
echo "  CLI     : $BIN_DST"
if [ "$(uname -s)" = "Linux" ]; then
    echo "  Icon    : $ICON_DST"
    echo "  Launcher: $DESKTOP_DST"
fi
