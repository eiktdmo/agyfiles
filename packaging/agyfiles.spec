Name:           agyfiles
Version:        0.1.0
Release:        1%{?dist}
Summary:        Fast KDE-styled dual-pane file explorer with embedded terminal and Quick Look
License:        MIT
URL:            https://github.com/agyapps/agyfiles

Requires:       mesa-libGL, libxkbcommon, libwayland-client
Recommends:     python3, python3-pyqt6

%description
AgyFiles pairs a persistent Rust JSON-RPC worker engine with a native KDE Breeze Qt6
desktop UI (Details/Compact/Icon Grid/Miller Columns, PTY terminal, Quick Look, virtual archives)
and an optional lightweight egui fallback.

%install
rm -rf %{buildroot}
mkdir -p %{buildroot}/usr/bin \
         %{buildroot}/usr/share/agyfiles/bin \
         %{buildroot}/usr/share/agyfiles/qt_ui \
         %{buildroot}/usr/share/agyfiles/assets \
         %{buildroot}/usr/share/applications \
         %{buildroot}/usr/share/metainfo \
         %{buildroot}/usr/share/icons/hicolor/256x256/apps

install -m755 %{_sourcedir}/target/release/agyfiles %{buildroot}/usr/share/agyfiles/bin/agyfiles
for f in %{_sourcedir}/qt_ui/*.py; do
  case "$(basename "$f")" in
    test_*) continue ;;
  esac
  install -m644 "$f" %{buildroot}/usr/share/agyfiles/qt_ui/
done
install -m644 %{_sourcedir}/assets/icon-256.png %{buildroot}/usr/share/agyfiles/assets/icon-256.png
install -m644 %{_sourcedir}/assets/icon-64.png %{buildroot}/usr/share/agyfiles/assets/icon-64.png
install -m644 %{_sourcedir}/assets/icon-256.png %{buildroot}/usr/share/icons/hicolor/256x256/apps/org.agyapps.AgyFiles.png
install -m644 %{_sourcedir}/assets/icon-256.png %{buildroot}/usr/share/icons/hicolor/256x256/apps/agyfiles.png
install -m644 %{_sourcedir}/packaging/desktop/org.agyapps.AgyFiles.desktop %{buildroot}/usr/share/applications/org.agyapps.AgyFiles.desktop
install -m644 %{_sourcedir}/packaging/desktop/org.agyapps.AgyFiles.metainfo.xml %{buildroot}/usr/share/metainfo/org.agyapps.AgyFiles.metainfo.xml

cat > %{buildroot}/usr/bin/agyfiles <<'EOF'
#!/usr/bin/env bash
SHARE_DIR="/usr/share/agyfiles"
RUST_BIN="$SHARE_DIR/bin/agyfiles"
export AGYFILES_BIN="$RUST_BIN"
case "${1:-}" in
  --egui) shift; exec "$RUST_BIN" "$@" ;;
  --worker|--print-last-dir|--last-dir-path*) exec "$RUST_BIN" "$@" ;;
esac
PY_BIN="${AGYFILES_PYTHON:-/usr/bin/python3}"
if ! command -v "$PY_BIN" >/dev/null 2>&1; then PY_BIN="$(command -v python3 || true)"; fi
if [ -n "$PY_BIN" ] && "$PY_BIN" -c "import PyQt6" >/dev/null 2>&1; then
  export QT_QPA_PLATFORMTHEME="${QT_QPA_PLATFORMTHEME:-kde}"
  exec "$PY_BIN" "$SHARE_DIR/qt_ui/agyfiles_qt.py" "$@"
fi
exec "$RUST_BIN" "$@"
EOF
chmod 755 %{buildroot}/usr/bin/agyfiles

%files
/usr/bin/agyfiles
/usr/share/agyfiles
/usr/share/applications/org.agyapps.AgyFiles.desktop
/usr/share/metainfo/org.agyapps.AgyFiles.metainfo.xml
/usr/share/icons/hicolor/256x256/apps/org.agyapps.AgyFiles.png
/usr/share/icons/hicolor/256x256/apps/agyfiles.png
