"""Shared native KDE Plasma 6 Breeze & cross-OS Qt6 styling helpers.

Self-contained module so each app in `agyapps` remains independently
installable with zero cross-repo import dependencies.
"""

from __future__ import annotations

import configparser
import os
import sys
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPalette
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QListView,
    QListWidget,
    QMainWindow,
    QPlainTextEdit,
    QSplitter,
    QStyleFactory,
    QToolBar,
    QTreeView,
    QTreeWidget,
)

_KDE_PLUGIN_CANDIDATES = (
    "/usr/lib/x86_64-linux-gnu/qt6/plugins/platformthemes/KDEPlasmaPlatformTheme6.so",
    "/usr/lib64/qt6/plugins/platformthemes/KDEPlasmaPlatformTheme6.so",
    "/usr/lib/qt6/plugins/platformthemes/KDEPlasmaPlatformTheme6.so",
)


def configure_platform_env() -> None:
    """Enable KDE Plasma 6 platform theme before QApplication creation when on KDE."""
    if not sys.platform.startswith("linux"):
        return
    if os.environ.get("QT_QPA_PLATFORMTHEME"):
        return
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    is_kde = "KDE" in desktop or bool(os.environ.get("KDE_FULL_SESSION"))
    if not is_kde:
        return
    if any(Path(p).is_file() for p in _KDE_PLUGIN_CANDIDATES):
        os.environ.setdefault("QT_QPA_PLATFORMTHEME", "kde")


def _parse_rgb(raw: str) -> Optional[QColor]:
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) < 3:
        return None
    try:
        r, g, b = int(parts[0]), int(parts[1]), int(parts[2])
        a = int(parts[3]) if len(parts) >= 4 else 255
        return QColor(r, g, b, a)
    except ValueError:
        return None


def parse_kdeglobals_palette(
    kdeglobals_path: Optional[Path] = None,
) -> tuple[Optional[QPalette], bool]:
    """Parse ~/.config/kdeglobals into a full QPalette and return (palette, is_dark)."""
    path = kdeglobals_path or (Path.home() / ".config" / "kdeglobals")
    if not path.is_file():
        return None, False

    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(path, encoding="utf-8")
    except Exception:
        return None, False

    def _get(section: str, key: str) -> Optional[QColor]:
        if cp.has_option(section, key):
            return _parse_rgb(cp.get(section, key))
        return None

    win_bg = _get("Colors:Window", "BackgroundNormal")
    win_fg = _get("Colors:Window", "ForegroundNormal")
    view_bg = _get("Colors:View", "BackgroundNormal") or win_bg
    view_alt = _get("Colors:View", "BackgroundAlternate") or view_bg
    view_fg = _get("Colors:View", "ForegroundNormal") or win_fg
    btn_bg = _get("Colors:Button", "BackgroundNormal") or win_bg
    btn_fg = _get("Colors:Button", "ForegroundNormal") or win_fg
    sel_bg = _get("Colors:Selection", "BackgroundNormal")
    sel_fg = _get("Colors:Selection", "ForegroundNormal")
    link_fg = _get("Colors:View", "ForegroundLink")
    tip_bg = _get("Colors:Tooltip", "BackgroundNormal") or btn_bg
    tip_fg = _get("Colors:Tooltip", "ForegroundNormal") or win_fg
    dis_fg = _get("Colors:Window", "ForegroundInactive")

    if win_bg is None or win_fg is None:
        return None, False

    is_dark = win_bg.lightness() < 128
    pal = QPalette()
    if dis_fg is None:
        dis_fg = QColor(win_fg)
        dis_fg.setAlpha(128)

    for grp in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        pal.setColor(grp, QPalette.ColorRole.Window, win_bg)
        pal.setColor(grp, QPalette.ColorRole.WindowText, win_fg)
        if view_bg is not None:
            pal.setColor(grp, QPalette.ColorRole.Base, view_bg)
        if view_alt is not None:
            pal.setColor(grp, QPalette.ColorRole.AlternateBase, view_alt)
        if view_fg is not None:
            pal.setColor(grp, QPalette.ColorRole.Text, view_fg)
        if btn_bg is not None:
            pal.setColor(grp, QPalette.ColorRole.Button, btn_bg)
        if btn_fg is not None:
            pal.setColor(grp, QPalette.ColorRole.ButtonText, btn_fg)
        if sel_bg is not None:
            pal.setColor(grp, QPalette.ColorRole.Highlight, sel_bg)
            if hasattr(QPalette.ColorRole, "Accent"):
                pal.setColor(grp, QPalette.ColorRole.Accent, sel_bg)
        if sel_fg is not None:
            pal.setColor(grp, QPalette.ColorRole.HighlightedText, sel_fg)
        if link_fg is not None:
            pal.setColor(grp, QPalette.ColorRole.Link, link_fg)
        if tip_bg is not None:
            pal.setColor(grp, QPalette.ColorRole.ToolTipBase, tip_bg)
        if tip_fg is not None:
            pal.setColor(grp, QPalette.ColorRole.ToolTipText, tip_fg)
        pal.setColor(grp, QPalette.ColorRole.PlaceholderText, dis_fg)
        pal.setColor(
            grp,
            QPalette.ColorRole.Mid,
            win_bg.lighter(130) if is_dark else win_bg.darker(120),
        )
        pal.setColor(
            grp,
            QPalette.ColorRole.Dark,
            win_bg.darker(140) if is_dark else win_bg.darker(150),
        )
        pal.setColor(
            grp,
            QPalette.ColorRole.Light,
            win_bg.lighter(150) if is_dark else QColor("#ffffff"),
        )

    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Window, win_bg)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, dis_fg)
    if view_bg is not None:
        pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, view_bg)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, dis_fg)
    if btn_bg is not None:
        pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, btn_bg)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, dis_fg)
    return pal, is_dark


def build_breeze_palette(mode: str) -> Optional[QPalette]:
    """Return an authentic KDE Breeze QPalette for 'dark'/'light'/'white', or kdeglobals for 'system'."""
    norm = (mode or "system").strip().lower()
    if norm == "system":
        pal, _ = parse_kdeglobals_palette()
        return pal

    pal = QPalette()
    if norm == "dark":
        win = QColor("#202326")
        win_fg = QColor("#fcfcfc")
        base = QColor("#141618")
        alt = QColor("#1b1e20")
        btn = QColor("#292c30")
        hi = QColor("#3daee9")
        hi_fg = QColor("#fcfcfc")
        dis_fg = QColor("#7f8c8d")
        mid = QColor("#373b40")
        dark = QColor("#141618")
        light = QColor("#31363b")
    else:
        win = QColor("#eff0f1")
        win_fg = QColor("#232629")
        base = QColor("#ffffff")
        alt = QColor("#f7f7f7")
        btn = QColor("#fcfcfc")
        hi = QColor("#3daee9")
        hi_fg = QColor("#ffffff")
        dis_fg = QColor("#7f8c8d")
        mid = QColor("#bdc3c7")
        dark = QColor("#95a5a6")
        light = QColor("#ffffff")

    for grp in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        pal.setColor(grp, QPalette.ColorRole.Window, win)
        pal.setColor(grp, QPalette.ColorRole.WindowText, win_fg)
        pal.setColor(grp, QPalette.ColorRole.Base, base)
        pal.setColor(grp, QPalette.ColorRole.AlternateBase, alt)
        pal.setColor(grp, QPalette.ColorRole.Text, win_fg)
        pal.setColor(grp, QPalette.ColorRole.Button, btn)
        pal.setColor(grp, QPalette.ColorRole.ButtonText, win_fg)
        pal.setColor(grp, QPalette.ColorRole.Highlight, hi)
        pal.setColor(grp, QPalette.ColorRole.HighlightedText, hi_fg)
        pal.setColor(grp, QPalette.ColorRole.ToolTipBase, btn)
        pal.setColor(grp, QPalette.ColorRole.ToolTipText, win_fg)
        pal.setColor(grp, QPalette.ColorRole.PlaceholderText, dis_fg)
        pal.setColor(grp, QPalette.ColorRole.Mid, mid)
        pal.setColor(grp, QPalette.ColorRole.Dark, dark)
        pal.setColor(grp, QPalette.ColorRole.Light, light)

    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Window, win)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, dis_fg)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, base)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, dis_fg)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, btn)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, dis_fg)
    return pal


def apply_native_style(
    app: QApplication,
    mode: str = "system",
    force_style: Optional[str] = None,
) -> bool:
    """Apply native OS Qt6 style (Breeze on Linux) and palette without wiping platform themes."""
    avail = QStyleFactory.keys()
    if force_style:
        app.setStyle(force_style)
    elif sys.platform.startswith("linux"):
        app.setStyle("Breeze" if "Breeze" in avail else "Fusion")

    style_name = app.style().objectName().lower()
    if style_name == "breeze":
        app.setStyleSheet("")

    pal = build_breeze_palette(mode)
    if pal is not None:
        app.setPalette(pal)

    is_dark = app.palette().color(QPalette.ColorRole.Window).lightness() < 128
    if sys.platform.startswith("linux"):
        candidates = (
            ("breeze-dark", "breeze", "Adwaita", "hicolor")
            if is_dark
            else ("breeze", "Breeze_Light", "Adwaita", "hicolor")
        )
        for name in candidates:
            QIcon.setThemeName(name)
            if not QIcon.fromTheme("go-previous").isNull():
                break
    return is_dark


def polish_kde_hig_window(window: QMainWindow) -> None:
    """Apply KDE Plasma 6 HIG polish: 1px splitters, frameless views, 22x22 toolbars."""
    for splitter in window.findChildren(QSplitter):
        splitter.setHandleWidth(1)

    for w in window.findChildren((QTreeView, QListView, QTreeWidget, QListWidget, QPlainTextEdit)):
        w.setFrameShape(QFrame.Shape.NoFrame)

    for tb in window.findChildren(QToolBar):
        tb.setIconSize(QSize(22, 22))
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonFollowStyle)
