#!/usr/bin/env python3
"""AgyFiles — 100% Native KDE Plasma 6 Dolphin-grade Qt6 File Manager."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

_UI_DIR = str(Path(__file__).resolve().parent)
if _UI_DIR not in sys.path:
    sys.path.insert(0, _UI_DIR)

from PyQt6.QtCore import QDir, QEvent, QItemSelectionModel, QModelIndex, QSize, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QFileSystemModel, QIcon, QKeySequence, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileIconProvider,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabBar,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from dialogs_extra import (
    AboutDialog,
    GlobSelectDialog,
    ShellCommandDialog,
    SshAuthDialog,
    VpnCredentialsDialog,
)
from hotkeys import DEFAULT_HOTKEYS, HOTKEY_LABELS, HotkeyEngine
from pty_terminal import PtyTerminalWidget
from quick_look import IMAGE_EXTS, MOLECULE_EXTS, QuickLookDialog, parse_molecule_metadata
from rust_bridge import RustBridge
from superpowers import (
    AddRemoteDialog,
    LfKeyFilter,
    PermissionsDialog,
    QuickJumpDialog,
    RunTemplateDialog,
    SubfolderSizeWorker,
)
from views import (
    BreadcrumbBar,
    DirModel,
    MillerColumnsView,
    extract_archive_members,
    format_size,
    is_archive_file,
    is_virtual_archive_path,
    make_virtual_archive_path,
    parent_of_virtual_archive,
    parse_virtual_archive_path,
    read_archive_member_bytes,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path.home() / ".config" / "agyfiles" / "qt_settings.json"
ICON_PATH = ROOT_DIR / "assets" / "icon-256.png"

DEFAULT_SETTINGS: dict = {
    "theme": "system",
    "show_hidden": False,
    "default_view_mode": "details",
    "smart_clean_patterns": [
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        "*.tmp",
        "*.bak",
        "*~",
        ".DS_Store",
        "Thumbs.db",
    ],
    "cmd_editor": "agemacs",
    "cmd_mol": "agymolden",
    "cmd_search": "agydesk",
    "cmd_terminal": "konsole",
    "pinned_places": [],
    "shortcut_split": "F3",
    "shortcut_preview": "F11",
    "shortcut_console": "F4",
    "shortcut_quicklook": "Space",
    "shortcut_location": "Ctrl+L",
    "shortcut_undo": "Ctrl+Z",
    "shortcut_rename": "F2",
    "shortcut_settings": "Ctrl+,",
    "visible_columns": ["Name", "Perms", "Type", "Size", "Modified"],
    "recent_dirs": [],
    "saved_remotes": [],
}


def load_settings() -> dict:
    data = dict(DEFAULT_SETTINGS)
    try:
        if CONFIG_PATH.is_file():
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
    except Exception:
        pass
    return data


def save_settings(data: dict) -> None:
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def apply_native_palette(app: QApplication, mode: str) -> bool:
    """Apply pure QPalette (ZERO global QSS) so KDE Breeze paints natively."""
    from native_style import apply_native_style

    return apply_native_style(app, mode=mode)


def move_to_trash(path: Path) -> bool:
    for cmd in (
        ["gio", "trash", str(path)],
        ["kioclient", "move", str(path), "trash:/"],
        ["trash-put", str(path)],
    ):
        if shutil.which(cmd[0]):
            res = subprocess.run(cmd, capture_output=True)
            if res.returncode == 0:
                return True
    return False


class _TabDropBar(QTabBar):
    """QTabBar that accepts file drops onto any tab."""

    files_dropped_on_tab = pyqtSignal(list, int, int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            idx = self.tabAt(event.position().toPoint())
            if idx < 0:
                idx = self.currentIndex()
            sources = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if sources and idx >= 0:
                act = int(
                    Qt.DropAction.MoveAction.value
                    if event.proposedAction() == Qt.DropAction.MoveAction
                    else Qt.DropAction.CopyAction.value
                )
                self.files_dropped_on_tab.emit(sources, idx, act)
                event.acceptProposedAction()
                return
        super().dropEvent(event)


class FilePane(QWidget):
    """Dolphin-style file pane with Tabs, BreadcrumbBar, Git badge, and 4 switchable views."""

    selection_changed = pyqtSignal(str)
    activated_dir = pyqtSignal(str)
    focused_in = pyqtSignal()
    quick_look_requested = pyqtSignal(str)
    files_drop_requested = pyqtSignal(list, str, int)
    file_open_requested = pyqtSignal(str)
    context_requested = pyqtSignal(object, str)

    def __init__(
        self,
        start_dir: Path,
        icon_provider: QFileIconProvider,
        get_hidden,
        bridge: Optional[RustBridge] = None,
        view_mode: str = "details",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.icon_provider = icon_provider
        self.get_hidden = get_hidden
        self.bridge = bridge
        self.view_mode = view_mode if view_mode in ("details", "compact", "icons", "columns") else "details"

        self.tabs_data: list[dict] = [
            {"dir": str(start_dir.resolve()), "history": [], "hist_idx": -1}
        ]
        self.active_tab = 0
        self.current_dir = str(start_dir.resolve())
        self.git_branch = ""
        self.git_statuses: dict[str, str] = {}

        vbox = QVBoxLayout(self)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(3)

        # Tab strip
        tab_row = QHBoxLayout()
        tab_row.setContentsMargins(0, 0, 0, 0)
        tab_row.setSpacing(2)
        self.tab_bar = _TabDropBar()
        self.tab_bar.setExpanding(False)
        self.tab_bar.setTabsClosable(True)
        self.tab_bar.addTab(start_dir.name or str(start_dir))
        self.tab_bar.currentChanged.connect(self._on_tab_switched)
        self.tab_bar.tabCloseRequested.connect(self._on_tab_closed)
        self.tab_bar.files_dropped_on_tab.connect(self._on_tab_drop)

        self.btn_new_tab = QToolButton()
        self.btn_new_tab.setIcon(QIcon.fromTheme("tab-new"))
        self.btn_new_tab.setText("+")
        self.btn_new_tab.setToolTip("New Tab")
        self.btn_new_tab.setAutoRaise(True)
        self.btn_new_tab.clicked.connect(lambda: self.add_tab(self.current_dir))

        self.lbl_git = QLabel("")
        self.lbl_git.hide()

        tab_row.addWidget(self.tab_bar, 1)
        tab_row.addWidget(self.btn_new_tab)
        tab_row.addWidget(self.lbl_git)
        vbox.addLayout(tab_row)

        # Breadcrumb + Filter + View Mode switcher
        nav = QHBoxLayout()
        nav.setContentsMargins(0, 0, 0, 0)
        nav.setSpacing(4)
        self.breadcrumb = BreadcrumbBar(self.get_hidden)
        self.breadcrumb.path_requested.connect(self.navigate)
        self.path_edit = self.breadcrumb.path_edit

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter...")
        self.filter_edit.setMaximumWidth(160)
        self.filter_edit.textChanged.connect(
            lambda t="": self.model.set_filter_text(t)
            if hasattr(self.model, "set_filter_text") and self.view_mode != "columns"
            else self.refresh(refresh_git=False)
        )

        nav.addWidget(self.breadcrumb, 1)
        nav.addWidget(self.filter_edit)

        self.view_buttons: dict[str, QToolButton] = {}
        for mode_key, icon_name, tip in (
            ("details", "view-list-details", "Details View"),
            ("compact", "view-list-text", "Compact View"),
            ("icons", "view-list-icons", "Icon Grid View"),
            ("columns", "view-file-columns", "Miller Columns View"),
        ):
            btn = QToolButton()
            ic = QIcon.fromTheme(icon_name)
            if ic.isNull():
                btn.setText(mode_key[0].upper())
            else:
                btn.setIcon(ic)
            btn.setCheckable(True)
            btn.setAutoRaise(True)
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _=False, m=mode_key: self.set_view_mode(m))
            nav.addWidget(btn)
            self.view_buttons[mode_key] = btn

        vbox.addLayout(nav)

        # Shared DirModel
        thumb_fn = (
            (lambda p, sz: self.bridge.generate_thumbnail(p, sz))
            if self.bridge and self.bridge.is_available()
            else None
        )
        self.model = DirModel(self.icon_provider, self, thumb_fn=thumb_fn)
        self.model.files_dropped.connect(self.files_drop_requested.emit)

        self.view_stack = QStackedWidget()

        # 0: Details (QTreeView)
        self.tree = QTreeView()
        self.tree.setModel(self.model)
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setDragEnabled(True)
        self.tree.setAcceptDrops(True)
        self.tree.setDropIndicatorShown(True)
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.tree.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(5, 36)
        self.tree.activated.connect(self._on_model_activated)
        self.tree.selectionModel().currentChanged.connect(self._on_current_changed)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(
            lambda pos: self._emit_context(self.tree, pos)
        )
        self.tree.installEventFilter(self)
        self.view_stack.addWidget(self.tree)

        # 1: Compact (QListView in ListMode, wrapping)
        self.compact_view = QListView()
        self.compact_view.setModel(self.model)
        self.compact_view.setModelColumn(0)
        self.compact_view.setViewMode(QListView.ViewMode.ListMode)
        self.compact_view.setFlow(QListView.Flow.TopToBottom)
        self.compact_view.setWrapping(True)
        self.compact_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.compact_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.compact_view.setDragEnabled(True)
        self.compact_view.setAcceptDrops(True)
        self.compact_view.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.compact_view.activated.connect(self._on_model_activated)
        self.compact_view.selectionModel().currentChanged.connect(self._on_current_changed)
        self.compact_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.compact_view.customContextMenuRequested.connect(
            lambda pos: self._emit_context(self.compact_view, pos)
        )
        self.compact_view.installEventFilter(self)
        self.view_stack.addWidget(self.compact_view)

        # 2: Icon Grid (QListView.IconMode + async thumbnails)
        self.icon_view = QListView()
        self.icon_view.setModel(self.model)
        self.icon_view.setModelColumn(0)
        self.icon_view.setViewMode(QListView.ViewMode.IconMode)
        self.icon_view.setIconSize(QSize(48, 48))
        self.icon_view.setGridSize(QSize(96, 84))
        self.icon_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.icon_view.setWordWrap(True)
        self.icon_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.icon_view.setDragEnabled(True)
        self.icon_view.setAcceptDrops(True)
        self.icon_view.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.icon_view.activated.connect(self._on_model_activated)
        self.icon_view.selectionModel().currentChanged.connect(self._on_current_changed)
        self.icon_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.icon_view.customContextMenuRequested.connect(
            lambda pos: self._emit_context(self.icon_view, pos)
        )
        self.icon_view.installEventFilter(self)
        self.view_stack.addWidget(self.icon_view)

        # 3: Miller Columns
        self.miller_view = MillerColumnsView(self.icon_provider, self.get_hidden)
        self.miller_view.selection_changed.connect(self.selection_changed.emit)
        self.miller_view.directory_changed.connect(self.navigate)
        self.miller_view.file_activated.connect(self.file_open_requested.emit)
        self.miller_view.context_menu_requested.connect(self.context_requested.emit)
        self.view_stack.addWidget(self.miller_view)

        vbox.addWidget(self.view_stack, 1)

        self.set_view_mode(self.view_mode, refresh_now=False)
        self.navigate(str(start_dir))

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.FocusIn:
            self.focused_in.emit()
        elif event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Space and not event.modifiers():
                sel = self.selected_paths()
                if sel:
                    self.quick_look_requested.emit(str(sel[0]))
                    return True
            if event.key() in (Qt.Key.Key_Backspace,):
                self.go_up()
                return True
        return super().eventFilter(obj, event)

    def current_dir_path(self) -> Optional[Path]:
        if is_virtual_archive_path(self.current_dir):
            return None
        return Path(self.current_dir)

    def set_view_mode(self, mode: str, refresh_now: bool = True) -> None:
        if mode not in ("details", "compact", "icons", "columns"):
            mode = "details"
        self.view_mode = mode
        for key, btn in self.view_buttons.items():
            btn.setChecked(key == mode)
        idx_map = {"details": 0, "compact": 1, "icons": 2, "columns": 3}
        self.view_stack.setCurrentIndex(idx_map[mode])
        self.model.set_thumbnails_enabled(mode == "icons")
        if refresh_now and mode == "columns":
            self.miller_view.set_directory(
                self.current_dir,
                filter_text=self.filter_edit.text(),
                git_statuses=self.git_statuses,
            )

    def active_item_view(self) -> QWidget:
        return self.view_stack.currentWidget()

    def add_tab(self, target_dir: str | Path) -> None:
        raw = str(target_dir)
        self.tabs_data.append({"dir": raw, "history": [], "hist_idx": -1})
        label = Path(raw).name if not is_virtual_archive_path(raw) else Path(parse_virtual_archive_path(raw)[0]).name
        new_idx = self.tab_bar.addTab(label or raw)
        self.tab_bar.setCurrentIndex(new_idx)

    def _on_tab_switched(self, idx: int) -> None:
        if 0 <= idx < len(self.tabs_data):
            self.active_tab = idx
            self.navigate(self.tabs_data[idx]["dir"], record_history=False)

    def _on_tab_closed(self, idx: int) -> None:
        if len(self.tabs_data) <= 1:
            return
        self.tabs_data.pop(idx)
        self.tab_bar.removeTab(idx)
        self.active_tab = self.tab_bar.currentIndex()

    def _on_tab_drop(self, sources: list[str], tab_idx: int, action_int: int) -> None:
        if 0 <= tab_idx < len(self.tabs_data):
            dest = self.tabs_data[tab_idx]["dir"]
            if not is_virtual_archive_path(dest):
                self.files_drop_requested.emit(sources, dest, action_int)

    def _tab_state(self) -> dict:
        return self.tabs_data[self.active_tab]

    def active_view(self) -> QAbstractItemView:
        if self.view_mode == "compact":
            return self.compact_view
        if self.view_mode == "icons":
            return self.icon_view
        if self.view_mode == "columns":
            return self.miller_view
        return self.tree

    def navigate(self, target: str | Path, record_history: bool = True) -> None:
        raw = str(target)
        if is_virtual_archive_path(raw):
            arch_p, _inner = parse_virtual_archive_path(raw)
            if not arch_p.is_file():
                return
            resolved_str = raw
        else:
            p = Path(raw)
            if p.is_file() and is_archive_file(p):
                resolved_str = make_virtual_archive_path(p)
            elif p.is_dir():
                resolved_str = str(p.resolve())
            else:
                return

        self.current_dir = resolved_str
        st = self._tab_state()
        st["dir"] = resolved_str
        if record_history:
            hist = st["history"][: st["hist_idx"] + 1]
            hist.append(resolved_str)
            st["history"] = hist
            st["hist_idx"] = len(hist) - 1

        # Update tab label
        if is_virtual_archive_path(resolved_str):
            arch_p, inner = parse_virtual_archive_path(resolved_str)
            tab_lbl = Path(inner).name if inner else arch_p.name
        else:
            tab_lbl = Path(resolved_str).name or resolved_str
        self.tab_bar.setTabText(self.active_tab, tab_lbl)

        self.breadcrumb.set_path(resolved_str)
        self.refresh()
        self.activated_dir.emit(resolved_str)

    def go_back(self) -> None:
        st = self._tab_state()
        if st["hist_idx"] > 0:
            st["hist_idx"] -= 1
            self.navigate(st["history"][st["hist_idx"]], record_history=False)

    def go_forward(self) -> None:
        st = self._tab_state()
        if st["hist_idx"] + 1 < len(st["history"]):
            st["hist_idx"] += 1
            self.navigate(st["history"][st["hist_idx"]], record_history=False)

    def go_up(self) -> None:
        if is_virtual_archive_path(self.current_dir):
            self.navigate(parent_of_virtual_archive(self.current_dir))
            return
        p = Path(self.current_dir)
        if p.parent != p:
            self.navigate(p.parent)

    def _refresh_git(self) -> None:
        self.git_branch = ""
        self.git_statuses = {}
        if is_virtual_archive_path(self.current_dir):
            self.lbl_git.hide()
            return
        if self.bridge and self.bridge.is_available():
            try:
                info = self.bridge.git_status(self.current_dir)
                if info.get("is_repo"):
                    self.git_branch = info.get("branch", "")
                    self.git_statuses = info.get("statuses", {}) or {}
            except Exception:
                pass
        if self.git_branch:
            self.lbl_git.setText(f"git: {self.git_branch}")
            self.lbl_git.show()
        else:
            self.lbl_git.hide()

    def refresh(self, refresh_git: bool = True) -> None:
        if refresh_git:
            self._refresh_git()
        self.model.load_directory(
            self.current_dir,
            show_hidden=self.get_hidden(),
            filter_text=self.filter_edit.text(),
            git_statuses=self.git_statuses,
        )
        if self.view_mode == "columns":
            self.miller_view.set_directory(
                self.current_dir,
                filter_text=self.filter_edit.text(),
                git_statuses=self.git_statuses,
            )

    def selected_paths(self) -> list[Path]:
        return [Path(s) for s in self.selected_raw_paths() if not is_virtual_archive_path(s)]

    def selected_raw_paths(self) -> list[str]:
        if self.view_mode == "columns":
            return self.miller_view.selected_paths()
        view = self.tree if self.view_mode == "details" else (
            self.compact_view if self.view_mode == "compact" else self.icon_view
        )
        sm = view.selectionModel()
        if sm is None:
            return []
        rows = sorted({idx.row() for idx in sm.selectedIndexes()})
        out: list[str] = []
        for r in rows:
            entry = self.model.entry_at(r)
            if entry:
                out.append(entry.path_str)
        return out

    def _on_model_activated(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        entry = self.model.entry_at(index.row())
        if entry is None:
            return
        if entry.is_dir:
            self.navigate(entry.path_str)
        elif not entry.is_virtual and is_archive_file(Path(entry.path_str)):
            self.navigate(make_virtual_archive_path(Path(entry.path_str)))
        elif entry.is_virtual:
            self.quick_look_requested.emit(entry.path_str)
        else:
            self.file_open_requested.emit(entry.path_str)

    def _on_current_changed(self, current: QModelIndex, _prev: QModelIndex) -> None:
        if not current.isValid():
            return
        entry = self.model.entry_at(current.row())
        if entry:
            self.selection_changed.emit(entry.path_str)

    def _emit_context(self, view: QAbstractItemView, pos) -> None:
        idx = view.indexAt(pos)
        target = ""
        if idx.isValid():
            entry = self.model.entry_at(idx.row())
            if entry:
                target = entry.path_str
        self.context_requested.emit(view.viewport().mapToGlobal(pos), target)


class SmartCleanDialog(QDialog):
    """Tools -> Smart Clean dialog backed by `smart_clean.rs`."""

    def __init__(
        self,
        bridge: RustBridge,
        root_dir: Path,
        patterns: list[str],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self.root_dir = root_dir
        self.patterns = patterns
        self.setWindowTitle(f"Smart Clean — {root_dir}")
        self.resize(680, 440)

        vbox = QVBoxLayout(self)
        self.lbl_summary = QLabel(f"Scanning {root_dir} ...")
        vbox.addWidget(self.lbl_summary)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Select", "Item", "Reason", "Size"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setAlternatingRowColors(True)
        vbox.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        btn_rescan = QPushButton("Rescan")
        btn_rescan.clicked.connect(self._scan)
        self.btn_trash = QPushButton("Move Selected to Trash")
        self.btn_trash.clicked.connect(self._trash_selected)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_rescan)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_trash)
        btn_row.addWidget(btn_close)
        vbox.addLayout(btn_row)

        self._candidates: list[dict] = []
        self._scan()

    def _scan(self) -> None:
        try:
            self._candidates = self.bridge.smart_clean_scan(self.root_dir, self.patterns)
        except Exception as exc:
            self._candidates = []
            self.lbl_summary.setText(f"Scan failed: {exc}")
            return

        self.table.setRowCount(len(self._candidates))
        total_bytes = 0
        for row, cand in enumerate(self._candidates):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Checked if cand.get("selected", True) else Qt.CheckState.Unchecked)
            self.table.setItem(row, 0, chk)
            self.table.setItem(row, 1, QTableWidgetItem(cand.get("rel_path", cand.get("path", ""))))
            self.table.setItem(row, 2, QTableWidgetItem(cand.get("reason", "")))
            sz = int(cand.get("size", 0))
            total_bytes += sz
            self.table.setItem(row, 3, QTableWidgetItem(format_size(sz)))

        self.lbl_summary.setText(
            f"Found {len(self._candidates)} candidate(s) • Reclaimable: {format_size(total_bytes)}"
        )

    def _trash_selected(self) -> None:
        paths = [
            self._candidates[r]["path"]
            for r in range(len(self._candidates))
            if self.table.item(r, 0).checkState() == Qt.CheckState.Checked
        ]
        if not paths:
            return
        try:
            removed = self.bridge.smart_clean_trash(paths, permanent=False)
            QMessageBox.information(self, "Smart Clean", f"Moved {removed} item(s) to Trash.")
            self._scan()
        except Exception as exc:
            QMessageBox.warning(self, "Smart Clean", str(exc))


class BulkRenameDialog(QDialog):
    """Tools -> Bulk Rename (F2) dialog backed by `bulk_rename.rs`."""

    def __init__(
        self,
        bridge: RustBridge,
        paths: list[Path],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self.paths = [str(p) for p in paths]
        self.plan_items: list[dict] = []
        self.renamed_count = 0

        self.setWindowTitle(f"Bulk Rename ({len(paths)} item(s))")
        self.resize(700, 460)

        vbox = QVBoxLayout(self)
        mode_row = QHBoxLayout()
        self.rb_find = QRadioButton("Find & Replace")
        self.rb_tpl = QRadioButton("Template ({name}, {ext}, ###)")
        self.rb_find.setChecked(True)
        self.rb_find.toggled.connect(self._update_mode_ui)
        mode_row.addWidget(self.rb_find)
        mode_row.addWidget(self.rb_tpl)
        mode_row.addStretch(1)
        vbox.addLayout(mode_row)

        self.find_widget = QWidget()
        ff = QHBoxLayout(self.find_widget)
        ff.setContentsMargins(0, 0, 0, 0)
        self.ed_find = QLineEdit()
        self.ed_find.setPlaceholderText("Find text or regex...")
        self.ed_replace = QLineEdit()
        self.ed_replace.setPlaceholderText("Replace with...")
        self.chk_regex = QCheckBox("Regex")
        self.chk_case = QCheckBox("Case sensitive")
        ff.addWidget(QLabel("Find:"))
        ff.addWidget(self.ed_find, 1)
        ff.addWidget(QLabel("Replace:"))
        ff.addWidget(self.ed_replace, 1)
        ff.addWidget(self.chk_regex)
        ff.addWidget(self.chk_case)
        vbox.addWidget(self.find_widget)

        self.tpl_widget = QWidget()
        tf = QHBoxLayout(self.tpl_widget)
        tf.setContentsMargins(0, 0, 0, 0)
        self.ed_pattern = QLineEdit("{name}_{###}.{ext}")
        self.ed_start = QLineEdit("1")
        self.ed_start.setMaximumWidth(60)
        self.ed_step = QLineEdit("1")
        self.ed_step.setMaximumWidth(60)
        tf.addWidget(QLabel("Pattern:"))
        tf.addWidget(self.ed_pattern, 1)
        tf.addWidget(QLabel("Start:"))
        tf.addWidget(self.ed_start)
        tf.addWidget(QLabel("Step:"))
        tf.addWidget(self.ed_step)
        self.tpl_widget.hide()
        vbox.addWidget(self.tpl_widget)

        for sig in (
            self.ed_find.textChanged,
            self.ed_replace.textChanged,
            self.ed_pattern.textChanged,
            self.ed_start.textChanged,
            self.ed_step.textChanged,
        ):
            sig.connect(self._recompute_plan)
        self.chk_regex.toggled.connect(self._recompute_plan)
        self.chk_case.toggled.connect(self._recompute_plan)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Current Name", "New Name", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setAlternatingRowColors(True)
        vbox.addWidget(self.table, 1)

        self.lbl_err = QLabel("")
        vbox.addWidget(self.lbl_err)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("Apply Rename")
        btns.accepted.connect(self._apply)
        btns.rejected.connect(self.reject)
        vbox.addWidget(btns)

        self._recompute_plan()

    def _update_mode_ui(self) -> None:
        is_find = self.rb_find.isChecked()
        self.find_widget.setVisible(is_find)
        self.tpl_widget.setVisible(not is_find)
        self._recompute_plan()

    def _recompute_plan(self) -> None:
        try:
            if self.rb_find.isChecked():
                self.plan_items = self.bridge.rename_plan(
                    self.paths,
                    mode="find_replace",
                    find=self.ed_find.text(),
                    replace=self.ed_replace.text(),
                    use_regex=self.chk_regex.isChecked(),
                    case_sensitive=self.chk_case.isChecked(),
                )
            else:
                start = int(self.ed_start.text().strip() or "1")
                step = max(1, int(self.ed_step.text().strip() or "1"))
                self.plan_items = self.bridge.rename_plan(
                    self.paths,
                    mode="template",
                    pattern=self.ed_pattern.text(),
                    start=start,
                    step=step,
                )
            self.lbl_err.setText("")
        except Exception as exc:
            self.plan_items = []
            self.lbl_err.setText(str(exc))

        self.table.setRowCount(len(self.plan_items))
        for r, it in enumerate(self.plan_items):
            self.table.setItem(r, 0, QTableWidgetItem(it.get("old_name", "")))
            self.table.setItem(r, 1, QTableWidgetItem(it.get("new_name", "")))
            err = it.get("error") or ("Changed" if it.get("old_name") != it.get("new_name") else "Unchanged")
            self.table.setItem(r, 2, QTableWidgetItem(err))

    def _apply(self) -> None:
        if not self.plan_items:
            return
        try:
            self.renamed_count = self.bridge.rename_execute(self.plan_items)
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Bulk Rename", str(exc))


class DirSyncDialog(QDialog):
    """Tools -> Compare / Sync Panes dialog backed by `dir_sync.rs` + `tasks.rs`."""

    def __init__(
        self,
        bridge: RustBridge,
        left_dir: Path,
        right_dir: Path,
        show_hidden: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self.left_dir = left_dir
        self.right_dir = right_dir
        self.show_hidden = show_hidden
        self.cmp_data: dict = {}

        self.setWindowTitle("Compare & Sync Panes")
        self.resize(740, 460)

        vbox = QVBoxLayout(self)
        self.lbl_paths = QLabel(f"Left: {left_dir}   ⇄   Right: {right_dir}")
        vbox.addWidget(self.lbl_paths)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Item", "Left Status", "Right Status"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setAlternatingRowColors(True)
        vbox.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        self.btn_sync_r = QPushButton("Copy Left-Only/Newer → Right")
        self.btn_sync_r.clicked.connect(lambda: self._sync(to_right=True))
        self.btn_sync_l = QPushButton("Copy Right-Only/Newer → Left")
        self.btn_sync_l.clicked.connect(lambda: self._sync(to_right=False))
        btn_refresh = QPushButton("Re-compare")
        btn_refresh.clicked.connect(self._compare)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)

        btn_row.addWidget(self.btn_sync_r)
        btn_row.addWidget(self.btn_sync_l)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_refresh)
        btn_row.addWidget(btn_close)
        vbox.addLayout(btn_row)

        self._compare()

    def _compare(self) -> None:
        try:
            self.cmp_data = self.bridge.sync_compare(
                self.left_dir, self.right_dir, show_hidden=self.show_hidden
            )
        except Exception as exc:
            QMessageBox.warning(self, "Compare Panes", str(exc))
            return

        lmap = self.cmp_data.get("left_map", {})
        rmap = self.cmp_data.get("right_map", {})
        names = sorted(set(lmap.keys()) | set(rmap.keys()))
        self.table.setRowCount(len(names))
        for r, name in enumerate(names):
            self.table.setItem(r, 0, QTableWidgetItem(name))
            self.table.setItem(r, 1, QTableWidgetItem(lmap.get(name, "—")))
            self.table.setItem(r, 2, QTableWidgetItem(rmap.get(name, "—")))

    def _sync(self, to_right: bool) -> None:
        if to_right:
            srcs = self.cmp_data.get("only_left", []) + self.cmp_data.get("newer_left", [])
            dst = str(self.right_dir)
        else:
            srcs = self.cmp_data.get("only_right", []) + self.cmp_data.get("newer_right", [])
            dst = str(self.left_dir)
        if not srcs:
            QMessageBox.information(self, "Sync Panes", "Nothing newer or missing to copy.")
            return
        self.bridge.start_copy(srcs, dst, overwrite=True)
        QMessageBox.information(
            self, "Sync Panes", f"Queued background copy of {len(srcs)} item(s) to {dst}."
        )
        self.accept()


class SettingsDialog(QDialog):
    def __init__(self, settings: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("AgyFiles Settings")
        self.resize(620, 560)
        self.settings = dict(settings)
        layout = QVBoxLayout(self)

        tabs = QTabWidget()
        layout.addWidget(tabs, 1)

        # --- Tab 1: General ---
        gen_w = QWidget()
        form = QFormLayout(gen_w)

        self.theme_combo = QComboBox()
        self.theme_combo.addItems(["system", "dark", "light"])
        self.theme_combo.setCurrentText(self.settings.get("theme", "system"))
        form.addRow("Theme:", self.theme_combo)

        self.date_combo = QComboBox()
        self.date_combo.addItems(["Relative", "YYYY-MM-DD HH:MM", "Locale"])
        self.date_combo.setCurrentText(self.settings.get("date_format", "YYYY-MM-DD HH:MM"))
        form.addRow("Date format:", self.date_combo)

        self.view_combo = QComboBox()
        self.view_combo.addItems(["details", "compact", "icons", "columns"])
        self.view_combo.setCurrentText(self.settings.get("default_view_mode", "details"))
        form.addRow("Default view mode:", self.view_combo)

        self.chk_hidden = QCheckBox("Show hidden files by default")
        self.chk_hidden.setChecked(bool(self.settings.get("show_hidden", False)))
        form.addRow("", self.chk_hidden)

        self.chk_icons = QCheckBox("Show file icons")
        self.chk_icons.setChecked(bool(self.settings.get("show_file_icons", True)))
        form.addRow("", self.chk_icons)

        self.chk_gitignore = QCheckBox("Respect .gitignore in search & clean")
        self.chk_gitignore.setChecked(bool(self.settings.get("respect_gitignore", True)))
        form.addRow("", self.chk_gitignore)

        self.chk_watch_fs = QCheckBox("Auto-watch filesystem changes")
        self.chk_watch_fs.setChecked(bool(self.settings.get("auto_watch_fs", True)))
        form.addRow("", self.chk_watch_fs)

        self.chk_rsync_scratch = QCheckBox("Rsync: exclude scratch/temp files")
        self.chk_rsync_scratch.setChecked(bool(self.settings.get("rsync_exclude_scratch", True)))
        form.addRow("", self.chk_rsync_scratch)

        self.ed_clean = QLineEdit(
            ", ".join(self.settings.get("smart_clean_patterns", DEFAULT_SETTINGS["smart_clean_patterns"]))
        )
        form.addRow("Smart Clean patterns:", self.ed_clean)
        tabs.addTab(gen_w, "General")

        # --- Tab 2: Toolbar & Columns ---
        ui_w = QWidget()
        ui_form = QFormLayout(ui_w)
        self.ui_checks: dict[str, QCheckBox] = {}
        ui_items = [
            ("show_toolbar_view_modes", "Show View Modes on toolbar", True),
            ("show_toolbar_split", "Show Split button on toolbar", True),
            ("show_toolbar_preview", "Show Preview button on toolbar", True),
            ("show_toolbar_console", "Show Console button on toolbar", True),
            ("show_toolbar_hidden", "Show Hidden toggle on toolbar", True),
            ("show_col_size", "Show Size column", True),
            ("show_col_modified", "Show Modified column", True),
            ("show_col_type", "Show Type column", True),
            ("show_col_perms", "Show Permissions column", False),
        ]
        for key, label, default_val in ui_items:
            chk = QCheckBox(label)
            chk.setChecked(bool(self.settings.get(key, default_val)))
            self.ui_checks[key] = chk
            ui_form.addRow("", chk)
        tabs.addTab(ui_w, "Toolbar && Columns")

        # --- Tab 3: External Tools ---
        tools_w = QWidget()
        tools_form = QFormLayout(tools_w)
        self.ed_editor = QLineEdit(self.settings.get("cmd_editor", "agemacs"))
        tools_form.addRow("Editor command:", self.ed_editor)
        self.ed_editor_exts = QLineEdit(
            ", ".join(self.settings.get("editor_extensions", ["txt", "md", "py", "rs", "json", "toml", "yaml"]))
        )
        tools_form.addRow("Editor extensions:", self.ed_editor_exts)
        self.ed_mol = QLineEdit(self.settings.get("cmd_mol", "agymolden"))
        tools_form.addRow("Molecule viewer:", self.ed_mol)
        self.ed_mol_exts = QLineEdit(
            ", ".join(self.settings.get("mol_extensions", ["xyz", "pdb", "cif", "mol", "mol2", "sdf", "log", "out"]))
        )
        tools_form.addRow("Molecule extensions:", self.ed_mol_exts)
        self.ed_search = QLineEdit(self.settings.get("cmd_search", "agydesk"))
        tools_form.addRow("AgyDesk / Search app:", self.ed_search)
        self.ed_term = QLineEdit(self.settings.get("cmd_terminal", "konsole"))
        tools_form.addRow("External terminal:", self.ed_term)
        tabs.addTab(tools_w, "External Tools")

        # --- Tab 4: Hotkeys (all 44 chorded/comma-separated hotkeys) ---
        hk_scroll = QScrollArea()
        hk_scroll.setWidgetResizable(True)
        hk_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        hk_inner = QWidget()
        hk_form = QFormLayout(hk_inner)
        saved_hk = self.settings.get("hotkeys", {})
        self.hotkey_edits: dict[str, QLineEdit] = {}
        for action_id, default_spec in DEFAULT_HOTKEYS.items():
            label = HOTKEY_LABELS.get(action_id, action_id)
            ed = QLineEdit(str(saved_hk.get(action_id, default_spec)))
            ed.setPlaceholderText(default_spec)
            self.hotkey_edits[action_id] = ed
            hk_form.addRow(f"{label}:", ed)
        hk_scroll.setWidget(hk_inner)
        tabs.addTab(hk_scroll, "Hotkeys")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(self._reset)
        layout.addWidget(buttons)

    def _reset(self) -> None:
        self.theme_combo.setCurrentText(DEFAULT_SETTINGS["theme"])
        self.date_combo.setCurrentText("YYYY-MM-DD HH:MM")
        self.view_combo.setCurrentText(DEFAULT_SETTINGS["default_view_mode"])
        self.chk_hidden.setChecked(DEFAULT_SETTINGS["show_hidden"])
        self.chk_icons.setChecked(True)
        self.chk_gitignore.setChecked(True)
        self.chk_watch_fs.setChecked(True)
        self.chk_rsync_scratch.setChecked(True)
        self.ed_clean.setText(", ".join(DEFAULT_SETTINGS["smart_clean_patterns"]))
        for key, chk in self.ui_checks.items():
            chk.setChecked(key != "show_col_perms")
        self.ed_editor.setText(DEFAULT_SETTINGS["cmd_editor"])
        self.ed_mol.setText(DEFAULT_SETTINGS["cmd_mol"])
        self.ed_search.setText(DEFAULT_SETTINGS["cmd_search"])
        self.ed_term.setText(DEFAULT_SETTINGS["cmd_terminal"])
        for action_id, ed in self.hotkey_edits.items():
            ed.setText(DEFAULT_HOTKEYS[action_id])
        for k in list(self.settings.keys()):
            if k.startswith("shortcut_") and k in DEFAULT_SETTINGS:
                self.settings[k] = DEFAULT_SETTINGS[k]

    def result_settings(self) -> dict:
        out = dict(self.settings)
        out["theme"] = self.theme_combo.currentText()
        out["date_format"] = self.date_combo.currentText()
        out["default_view_mode"] = self.view_combo.currentText()
        out["show_hidden"] = self.chk_hidden.isChecked()
        out["show_file_icons"] = self.chk_icons.isChecked()
        out["respect_gitignore"] = self.chk_gitignore.isChecked()
        out["auto_watch_fs"] = self.chk_watch_fs.isChecked()
        out["rsync_exclude_scratch"] = self.chk_rsync_scratch.isChecked()
        pats = [p.strip() for p in self.ed_clean.text().split(",") if p.strip()]
        out["smart_clean_patterns"] = pats or list(DEFAULT_SETTINGS["smart_clean_patterns"])
        for key, chk in self.ui_checks.items():
            out[key] = chk.isChecked()
        out["cmd_editor"] = self.ed_editor.text().strip() or "agemacs"
        out["editor_extensions"] = [e.strip().lstrip(".") for e in self.ed_editor_exts.text().split(",") if e.strip()]
        out["cmd_mol"] = self.ed_mol.text().strip() or "agymolden"
        out["mol_extensions"] = [e.strip().lstrip(".") for e in self.ed_mol_exts.text().split(",") if e.strip()]
        out["cmd_search"] = self.ed_search.text().strip() or "agydesk"
        out["cmd_terminal"] = self.ed_term.text().strip() or "konsole"
        hk_out: dict[str, str] = {}
        for action_id, ed in self.hotkey_edits.items():
            val = ed.text().strip()
            hk_out[action_id] = val or DEFAULT_HOTKEYS[action_id]
        out["hotkeys"] = hk_out
        return out


class AgyFilesWindow(QMainWindow):
    def __init__(self, start_dir: Optional[Path] = None, last_dir_path: Optional[Path] = None) -> None:
        super().__init__()
        self._last_dir_path = last_dir_path
        self.settings = load_settings()
        self.icon_provider = QFileIconProvider()
        self.dual_pane = False
        self.active_pane_idx = 0
        self._active_task_id: Optional[int] = None
        self._clipboard_files: list[str] = []
        self._clipboard_cut: bool = False
        self._visual_anchor: Optional[int] = None
        self._size_worker: Optional[SubfolderSizeWorker] = None
        self._tail_active: bool = False
        self._tail_path: str = ""
        self._tail_timer = QTimer(self)
        self._tail_timer.setInterval(500)
        self._tail_timer.timeout.connect(self._poll_tail_f)

        self.bridge = RustBridge(self, auto_start=True)
        self._companion_server = None
        self._start_companion_ipc()
        self.bridge.dirs_changed.connect(self._on_watched_dirs_changed)
        self.bridge.tasks_updated.connect(self._on_tasks_updated)

        self.setWindowTitle("AgyFiles")
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self.resize(1280, 780)
        if ICON_PATH.is_file():
            self.setWindowIcon(QIcon(str(ICON_PATH)))

        init_dir = start_dir if start_dir and start_dir.is_dir() else Path.home()
        self._hotkey_engine = HotkeyEngine(self.settings.get("hotkeys", {}))
        self._build_ui(init_dir)
        self._build_menus_and_toolbar()
        self._apply_shortcuts()
        apply_native_palette(QApplication.instance(), self.settings.get("theme", "system"))
        self.setPalette(QApplication.instance().palette())

        self._refresh_remote_sidebar()
        self._sync_watcher()
        self._lf_filter = LfKeyFilter(self)
        QApplication.instance().installEventFilter(self._lf_filter)
        if self.bridge.is_available():
            self.bridge.start_polling(450)

    def _build_ui(self, init_dir: Path) -> None:
        main_split = QSplitter(Qt.Orientation.Vertical, self)
        self.setCentralWidget(main_split)

        top_split = QSplitter(Qt.Orientation.Horizontal, main_split)

        # Sidebar: Places + Remote/VPN
        sidebar = QWidget()
        sb_layout = QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(4, 4, 4, 4)
        sb_layout.setSpacing(4)
        places_hdr = QHBoxLayout()
        places_hdr.addWidget(QLabel("Places"))
        places_hdr.addStretch(1)
        btn_pin = QToolButton()
        btn_pin.setText("+ Pin")
        btn_pin.setToolTip("Pin active folder to Places")
        btn_pin.setAutoRaise(True)
        btn_pin.clicked.connect(self._pin_current_place)
        places_hdr.addWidget(btn_pin)
        sb_layout.addLayout(places_hdr)

        self.places_list = QListWidget()
        self.places_list.setFrameShape(self.places_list.Shape.NoFrame)
        self.places_list.viewport().setAutoFillBackground(False)
        self.places_list.setMaximumHeight(175)
        self.places_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.places_list.customContextMenuRequested.connect(self._places_context_menu)
        self.places_list.itemClicked.connect(
            lambda it: self.active_pane().navigate(Path(it.data(Qt.ItemDataRole.UserRole)))
        )
        self._refresh_places_list()
        sb_layout.addWidget(self.places_list)

        # Collapsible Folder Tree
        tree_hdr = QHBoxLayout()
        tree_hdr.addWidget(QLabel("Folder Tree"))
        tree_hdr.addStretch(1)
        self.btn_toggle_tree = QToolButton()
        self.btn_toggle_tree.setText("▾")
        self.btn_toggle_tree.setAutoRaise(True)
        self.btn_toggle_tree.clicked.connect(self._toggle_folder_tree)
        tree_hdr.addWidget(self.btn_toggle_tree)
        sb_layout.addLayout(tree_hdr)

        self.fs_tree_model = QFileSystemModel(self)
        self.fs_tree_model.setFilter(QDir.Filter.Dirs | QDir.Filter.NoDotAndDotDot)
        self.fs_tree_model.setRootPath(str(Path.home()))
        self.folder_tree = QTreeView()
        self.folder_tree.setModel(self.fs_tree_model)
        self.folder_tree.setRootIndex(self.fs_tree_model.index(str(Path.home())))
        self.folder_tree.setHeaderHidden(True)
        for col in (1, 2, 3):
            self.folder_tree.setColumnHidden(col, True)
        self.folder_tree.setFrameShape(self.folder_tree.Shape.NoFrame)
        self.folder_tree.viewport().setAutoFillBackground(False)
        self.folder_tree.clicked.connect(
            lambda idx: self.active_pane().navigate(self.fs_tree_model.filePath(idx))
        )
        sb_layout.addWidget(self.folder_tree, 1)

        # Remote & VPNs collapsible/compact group
        remote_box = QGroupBox("Remote & VPNs")
        rb_layout = QVBoxLayout(remote_box)
        rb_layout.setContentsMargins(4, 4, 4, 4)
        rb_layout.setSpacing(3)
        rh = QHBoxLayout()
        btn_add_rem = QToolButton()
        btn_add_rem.setText("+ Add")
        btn_add_rem.setToolTip("Add SSH / SFTP / FTP / VPN remote connection")
        btn_add_rem.setAutoRaise(True)
        btn_add_rem.clicked.connect(self._add_remote_dialog)
        btn_unmount_rem = QToolButton()
        btn_unmount_rem.setText("⏏")
        btn_unmount_rem.setToolTip("Unmount selected remote")
        btn_unmount_rem.setAutoRaise(True)
        btn_unmount_rem.clicked.connect(self._unmount_selected_remote)
        btn_ref_rem = QToolButton()
        btn_ref_rem.setIcon(QIcon.fromTheme("view-refresh"))
        btn_ref_rem.setToolTip("Refresh remotes & VPNs")
        btn_ref_rem.setAutoRaise(True)
        btn_ref_rem.clicked.connect(self._refresh_remote_sidebar)
        rh.addWidget(QLabel("VPNs & SSHFS"))
        rh.addStretch(1)
        rh.addWidget(btn_add_rem)
        rh.addWidget(btn_unmount_rem)
        rh.addWidget(btn_ref_rem)
        rb_layout.addLayout(rh)

        self.remote_list = QListWidget()
        self.remote_list.setFrameShape(self.remote_list.Shape.NoFrame)
        self.remote_list.setMaximumHeight(165)
        self.remote_list.itemDoubleClicked.connect(self._on_remote_item_activated)
        rb_layout.addWidget(self.remote_list)
        sb_layout.addWidget(remote_box)

        sidebar.setMaximumWidth(240)
        top_split.addWidget(sidebar)

        # Center dual-pane splitter
        default_view = self.settings.get("default_view_mode", "details")
        self.pane_split = QSplitter(Qt.Orientation.Horizontal, top_split)
        self.panes = [
            FilePane(
                init_dir,
                self.icon_provider,
                lambda: self.settings.get("show_hidden", False),
                bridge=self.bridge,
                view_mode=default_view,
            ),
            FilePane(
                init_dir,
                self.icon_provider,
                lambda: self.settings.get("show_hidden", False),
                bridge=self.bridge,
                view_mode=default_view,
            ),
        ]
        for idx, p in enumerate(self.panes):
            p.selection_changed.connect(self._update_preview)
            p.activated_dir.connect(lambda d, i=idx: self._on_dir_changed(i, d))
            p.focused_in.connect(lambda i=idx: self._set_active_pane(i))
            p.quick_look_requested.connect(self.open_quick_look)
            p.files_drop_requested.connect(self._handle_files_dropped)
            p.file_open_requested.connect(self._open_file_external)
            p.context_requested.connect(lambda gpos, target, pane=p: self._pane_context_menu(pane, gpos, target))
            self.pane_split.addWidget(p)
        self.panes[1].hide()

        # Right Preview Pane
        self.preview_widget = QWidget()
        pv = QVBoxLayout(self.preview_widget)
        pv.setContentsMargins(4, 4, 4, 4)
        pv_hdr = QHBoxLayout()
        self.preview_title = QLabel("Preview")
        self.combo_preview_mode = QComboBox()
        self.combo_preview_mode.addItems(["Standard", "Emacs", "Vim"])
        self.combo_preview_mode.setToolTip("Preview editor keybinding mode")
        self.combo_preview_mode.setMaximumWidth(92)
        self.btn_preview_tail = QToolButton()
        self.btn_preview_tail.setText("Live Tail")
        self.btn_preview_tail.setToolTip("Watch file changes live (tail -f) [t]")
        self.btn_preview_tail.setCheckable(True)
        self.btn_preview_tail.setAutoRaise(True)
        self.btn_preview_tail.clicked.connect(self._toggle_tail_f)
        self.btn_preview_save = QToolButton()
        self.btn_preview_save.setIcon(QIcon.fromTheme("document-save"))
        self.btn_preview_save.setText("Save")
        self.btn_preview_save.setToolTip("Save preview edits to file")
        self.btn_preview_save.setAutoRaise(True)
        self.btn_preview_save.clicked.connect(self._save_preview)
        self.btn_preview_save.hide()
        self.btn_preview_save_as = QToolButton()
        self.btn_preview_save_as.setIcon(QIcon.fromTheme("document-save-as"))
        self.btn_preview_save_as.setText("Save As")
        self.btn_preview_save_as.setToolTip("Save preview contents to a new file")
        self.btn_preview_save_as.setAutoRaise(True)
        self.btn_preview_save_as.clicked.connect(self._save_preview_as)
        self.btn_preview_save_as.hide()
        pv_hdr.addWidget(self.preview_title, 1)
        pv_hdr.addWidget(self.combo_preview_mode)
        pv_hdr.addWidget(self.btn_preview_tail)
        pv_hdr.addWidget(self.btn_preview_save)
        pv_hdr.addWidget(self.btn_preview_save_as)
        pv.addLayout(pv_hdr)
        self.preview_img = QLabel()
        self.preview_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_img.hide()
        self.preview_text = QPlainTextEdit()
        self.preview_text.setReadOnly(True)
        self._preview_path: str = ""
        pv.addWidget(self.preview_img)
        pv.addWidget(self.preview_text, 1)
        self.preview_widget.setMinimumWidth(220)
        self.preview_widget.setMaximumWidth(420)
        top_split.addWidget(self.preview_widget)
        top_split.setSizes([210, 760, 300])

        # Bottom Embedded PTY Terminal (lazy spawned on F4/show!)
        self.terminal_widget = PtyTerminalWidget(init_dir, self)
        self.terminal_widget.close_requested.connect(self.toggle_terminal)
        self.terminal_widget.hide()
        # Keep alias console_widget for any callers checking visibility
        self.console_widget = self.terminal_widget
        main_split.addWidget(self.terminal_widget)

        # Bottom Task Queue status widgets
        self.task_progress = QProgressBar()
        self.task_progress.setMaximumWidth(160)
        self.task_progress.setMaximumHeight(16)
        self.task_label = QLabel("")
        self.btn_cancel_task = QToolButton()
        self.btn_cancel_task.setIcon(QIcon.fromTheme("process-stop"))
        self.btn_cancel_task.setText("Cancel")
        self.btn_cancel_task.setAutoRaise(True)
        self.btn_cancel_task.clicked.connect(self._cancel_active_task)
        for w in (self.task_label, self.task_progress, self.btn_cancel_task):
            w.hide()
            self.statusBar().addPermanentWidget(w)

        self.statusBar().showMessage("Ready (KDE Breeze Native)")

    def _build_menus_and_toolbar(self) -> None:
        mb = self.menuBar()
        m_file = mb.addMenu("&File")
        self.act_new_dir = QAction(QIcon.fromTheme("folder-new"), "New &Folder...", self)
        self.act_new_dir.triggered.connect(self._new_folder)
        m_file.addAction(self.act_new_dir)
        self.act_quit = QAction(QIcon.fromTheme("application-exit"), "&Quit", self)
        self.act_quit.setShortcut(QKeySequence("Ctrl+Q"))
        self.act_quit.triggered.connect(self.close)
        m_file.addAction(self.act_quit)

        m_edit = mb.addMenu("&Edit")
        self.act_undo = QAction(QIcon.fromTheme("edit-undo"), "&Undo", self)
        self.act_undo.triggered.connect(self._undo)
        m_edit.addAction(self.act_undo)
        self.act_redo = QAction(QIcon.fromTheme("edit-redo"), "&Redo", self)
        self.act_redo.setShortcut(QKeySequence("Ctrl+Y"))
        self.act_redo.triggered.connect(self._redo)
        m_edit.addAction(self.act_redo)
        m_edit.addSeparator()
        self.act_bulk_rename = QAction(QIcon.fromTheme("edit-rename"), "&Bulk Rename...", self)
        self.act_bulk_rename.triggered.connect(self._open_bulk_rename)
        m_edit.addAction(self.act_bulk_rename)

        m_view = mb.addMenu("&View")
        self.act_split = QAction(QIcon.fromTheme("view-split-left-right"), "Split View", self)
        self.act_split.setCheckable(True)
        self.act_split.setChecked(self.dual_pane)
        self.act_split.triggered.connect(self.toggle_dual_pane)
        m_view.addAction(self.act_split)

        self.act_preview = QAction(QIcon.fromTheme("view-preview"), "Preview Pane", self)
        self.act_preview.setCheckable(True)
        self.act_preview.setChecked(True)
        self.act_preview.triggered.connect(
            lambda: self.preview_widget.setVisible(not self.preview_widget.isVisible())
        )
        m_view.addAction(self.act_preview)

        self.act_console = QAction(QIcon.fromTheme("utilities-terminal"), "Embedded Terminal", self)
        self.act_console.setCheckable(True)
        self.act_console.setChecked(False)
        self.act_console.triggered.connect(self.toggle_terminal)
        m_view.addAction(self.act_console)

        self.act_quicklook = QAction(QIcon.fromTheme("quickopen"), "Quick Look", self)
        self.act_quicklook.triggered.connect(self.open_quick_look_selected)
        m_view.addAction(self.act_quicklook)

        self.act_location = QAction(QIcon.fromTheme("edit-rename"), "Edit Location Bar", self)
        self.act_location.triggered.connect(lambda: self.active_pane().breadcrumb.start_edit())
        m_view.addAction(self.act_location)

        m_view.addSeparator()
        view_grp = QActionGroup(self)
        for mode_key, label in (
            ("details", "Details View"),
            ("compact", "Compact View"),
            ("icons", "Icon Grid View"),
            ("columns", "Miller Columns View"),
        ):
            act = QAction(label, self)
            act.setCheckable(True)
            act.setChecked(self.active_pane().view_mode == mode_key)
            act.triggered.connect(lambda _=False, m=mode_key: self.active_pane().set_view_mode(m))
            view_grp.addAction(act)
            m_view.addAction(act)

        m_view.addSeparator()
        self.act_hidden = QAction("Show Hidden Files", self)
        self.act_hidden.setCheckable(True)
        self.act_hidden.setChecked(bool(self.settings.get("show_hidden", False)))
        self.act_hidden.setShortcut(QKeySequence("Ctrl+H"))
        self.act_hidden.triggered.connect(self._toggle_hidden)
        m_view.addAction(self.act_hidden)

        m_tools = mb.addMenu("&Tools")
        act_smart_clean = QAction(QIcon.fromTheme("edit-clear"), "Smart &Clean...", self)
        act_smart_clean.triggered.connect(self._open_smart_clean)
        m_tools.addAction(act_smart_clean)

        act_sync = QAction(QIcon.fromTheme("view-split-left-right"), "Compare / &Sync Panes...", self)
        act_sync.triggered.connect(self._open_dir_sync)
        m_tools.addAction(act_sync)

        act_quick_jump = QAction(QIcon.fromTheme("go-jump"), "&Quick-Jump (Recent & zoxide)... (Ctrl+J)", self)
        act_quick_jump.triggered.connect(self._open_quick_jump)
        m_tools.addAction(act_quick_jump)

        act_sizes = QAction(QIcon.fromTheme("view-statistics"), "Compute Subfolder &Sizes (Alt+Shift+S)", self)
        act_sizes.triggered.connect(self._compute_subfolder_sizes)
        m_tools.addAction(act_sizes)

        act_glob = QAction(QIcon.fromTheme("edit-select-all"), "Select by &Glob...", self)
        act_glob.triggered.connect(self._select_by_glob)
        m_tools.addAction(act_glob)

        act_tpl = QAction(QIcon.fromTheme("system-run"), "&Run Calculation / Template... (r)", self)
        act_tpl.triggered.connect(self._open_run_template)
        m_tools.addAction(act_tpl)

        act_chmod = QAction(QIcon.fromTheme("document-properties"), "&Permissions (chmod)... (p)", self)
        act_chmod.triggered.connect(self._open_chmod)
        m_tools.addAction(act_chmod)

        act_exec = QAction(QIcon.fromTheme("application-x-executable"), "Toggle E&xecutable (+x) (x)", self)
        act_exec.triggered.connect(self._toggle_executable)
        m_tools.addAction(act_exec)

        m_tools.addSeparator()
        act_agemacs = QAction(QIcon.fromTheme("accessories-text-editor"), "Open in agemacs (Ctrl+E)", self)
        act_agemacs.triggered.connect(self._open_in_agemacs)
        m_tools.addAction(act_agemacs)

        act_search = QAction(QIcon.fromTheme("edit-find"), "Search in AgyDesk (Ctrl+G)", self)
        act_search.triggered.connect(lambda: self._open_in_agydesk(tab="search"))
        m_tools.addAction(act_search)

        act_dups = QAction(QIcon.fromTheme("edit-copy"), "Find Duplicates in AgyDesk", self)
        act_dups.triggered.connect(lambda: self._open_in_agydesk(tab="duplicates"))
        m_tools.addAction(act_dups)

        act_bloat = QAction(QIcon.fromTheme("drive-harddisk"), "Analyze Disk Bloat in AgyDesk", self)
        act_bloat.triggered.connect(lambda: self._open_in_agydesk(tab="bloat"))
        m_tools.addAction(act_bloat)

        act_disc_vpns = QAction(QIcon.fromTheme("network-offline"), "Disconnect All VPNs & Remotes", self)
        act_disc_vpns.triggered.connect(self._disconnect_all_vpns)
        m_tools.addAction(act_disc_vpns)

        act_pop_term = QAction(QIcon.fromTheme("utilities-terminal"), "Pop Out External Terminal", self)
        act_pop_term.triggered.connect(self._pop_out_terminal)
        m_tools.addAction(act_pop_term)

        m_tools.addSeparator()
        act_exp_bak = QAction("Export Session Backup...", self)
        act_exp_bak.triggered.connect(self._export_session_backup)
        m_tools.addAction(act_exp_bak)
        act_imp_bak = QAction("Import Session Backup...", self)
        act_imp_bak.triggered.connect(self._import_session_backup)
        m_tools.addAction(act_imp_bak)

        m_tools.addSeparator()
        self.act_settings = QAction(QIcon.fromTheme("configure"), "&Settings...", self)
        self.act_settings.triggered.connect(self._open_settings)
        m_tools.addAction(self.act_settings)

        tb = QToolBar("Main Toolbar", self)
        tb.setMovable(False)
        self.addToolBar(tb)
        for icon_name, label, slot in [
            ("go-previous", "Back", lambda: self.active_pane().go_back()),
            ("go-next", "Forward", lambda: self.active_pane().go_forward()),
            ("go-up", "Up", lambda: self.active_pane().go_up()),
            ("view-refresh", "Refresh", lambda: self.active_pane().refresh()),
        ]:
            act = QAction(QIcon.fromTheme(icon_name), label, self)
            act.triggered.connect(slot)
            tb.addAction(act)
        tb.addSeparator()
        tb.addAction(self.act_new_dir)
        tb.addAction(self.act_undo)
        tb.addAction(self.act_bulk_rename)
        tb.addSeparator()
        tb.addAction(self.act_split)
        tb.addAction(self.act_preview)
        tb.addAction(self.act_console)
        tb.addAction(self.act_quicklook)
        tb.addSeparator()
        tb.addAction(act_smart_clean)
        tb.addAction(act_sync)
        tb.addAction(act_search)
        tb.addAction(self.act_settings)

    def _apply_shortcuts(self) -> None:
        self.act_split.setShortcut(QKeySequence(self.settings.get("shortcut_split", "F3")))
        self.act_preview.setShortcut(QKeySequence(self.settings.get("shortcut_preview", "F11")))
        self.act_console.setShortcut(QKeySequence(self.settings.get("shortcut_console", "F4")))
        self.act_quicklook.setShortcut(QKeySequence(self.settings.get("shortcut_quicklook", "Space")))
        self.act_location.setShortcut(QKeySequence(self.settings.get("shortcut_location", "Ctrl+L")))
        self.act_undo.setShortcut(QKeySequence(self.settings.get("shortcut_undo", "Ctrl+Z")))
        self.act_bulk_rename.setShortcut(QKeySequence(self.settings.get("shortcut_rename", "F2")))
        self.act_settings.setShortcut(QKeySequence(self.settings.get("shortcut_settings", "Ctrl+,")))

    def active_pane(self) -> FilePane:
        return self.panes[self.active_pane_idx]

    def other_pane(self) -> FilePane:
        return self.panes[1 - self.active_pane_idx]

    def _set_active_pane(self, idx: int) -> None:
        self.active_pane_idx = idx

    def toggle_dual_pane(self) -> None:
        self.dual_pane = not self.dual_pane
        self.panes[1].setVisible(self.dual_pane)
        if hasattr(self, "act_split"):
            self.act_split.setChecked(self.dual_pane)
        if not self.dual_pane:
            self.active_pane_idx = 0
        self._sync_watcher()

    def toggle_terminal(self) -> None:
        vis = not self.terminal_widget.isVisible()
        self.terminal_widget.setVisible(vis)
        if hasattr(self, "act_console"):
            self.act_console.setChecked(vis)
        if vis:
            self.terminal_widget.ensure_started()
            cur = self.active_pane().current_dir_path()
            if cur is not None:
                self.terminal_widget.sync_dir(cur)

    def open_quick_look_selected(self) -> None:
        sel = self.active_pane().selected_raw_paths()
        if sel:
            self.open_quick_look(sel[0])

    def open_quick_look(self, target: str) -> None:
        is_dark = QApplication.instance().palette().color(QPalette.ColorRole.Window).lightness() < 128
        dlg = QuickLookDialog(
            target,
            mol_cmd=self.settings.get("cmd_mol", "agymolden"),
            dark=is_dark,
            parent=self,
        )
        dlg.exec()

    def _toggle_hidden(self) -> None:
        self.settings["show_hidden"] = not self.settings.get("show_hidden", False)
        save_settings(self.settings)
        for p in self.panes:
            p.refresh()

    def _new_folder(self) -> None:
        cur = self.active_pane().current_dir_path()
        if cur is None:
            QMessageBox.information(self, "New Folder", "Cannot create folders inside a read-only archive view.")
            return
        name, ok = QInputDialog.getText(self, "New Folder", "Folder name:")
        if ok and name.strip():
            new_path = cur / name.strip()
            try:
                new_path.mkdir(parents=False, exist_ok=False)
                if self.bridge.is_available():
                    try:
                        self.bridge.undo_push("create_dir", path=str(new_path))
                    except Exception:
                        pass
                self.active_pane().refresh()
            except OSError as exc:
                QMessageBox.warning(self, "New Folder", str(exc))

    def _undo(self) -> None:
        if not self.bridge.is_available():
            return
        try:
            res = self.bridge.undo()
            if res.get("performed"):
                self.statusBar().showMessage(res.get("message") or "Undid last action", 4000)
                for p in self.panes:
                    p.refresh()
            else:
                self.statusBar().showMessage("Nothing to undo", 2500)
        except Exception as exc:
            QMessageBox.warning(self, "Undo", str(exc))

    def _redo(self) -> None:
        if not self.bridge.is_available():
            return
        try:
            res = self.bridge.redo()
            if res.get("performed"):
                self.statusBar().showMessage(res.get("message") or "Redid action", 4000)
                for p in self.panes:
                    p.refresh()
            else:
                self.statusBar().showMessage("Nothing to redo", 2500)
        except Exception as exc:
            QMessageBox.warning(self, "Redo", str(exc))

    def _open_smart_clean(self) -> None:
        cur = self.active_pane().current_dir_path()
        if cur is None or not self.bridge.is_available():
            return
        dlg = SmartCleanDialog(
            self.bridge,
            cur,
            list(self.settings.get("smart_clean_patterns", DEFAULT_SETTINGS["smart_clean_patterns"])),
            self,
        )
        dlg.exec()
        self.active_pane().refresh()

    def _open_bulk_rename(self) -> None:
        if not self.bridge.is_available():
            return
        paths = self.active_pane().selected_paths()
        if not paths:
            cur = self.active_pane().current_dir_path()
            if cur is not None:
                paths = [Path(e.path_str) for e in self.active_pane().model.entries if not e.is_virtual][:50]
        if not paths:
            QMessageBox.information(self, "Bulk Rename", "Select one or more local files/folders to rename.")
            return
        dlg = BulkRenameDialog(self.bridge, paths, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.statusBar().showMessage(f"Renamed {dlg.renamed_count} item(s)", 4000)
            self.active_pane().refresh()

    def _open_dir_sync(self) -> None:
        if not self.bridge.is_available():
            return
        if not self.dual_pane:
            self.toggle_dual_pane()
        left = self.panes[0].current_dir_path()
        right = self.panes[1].current_dir_path()
        if left is None or right is None:
            QMessageBox.information(self, "Compare Panes", "Both panes must be local folders.")
            return
        dlg = DirSyncDialog(
            self.bridge, left, right, bool(self.settings.get("show_hidden", False)), self
        )
        dlg.exec()

    def _on_dir_changed(self, idx: int, d: str) -> None:
        self.active_pane_idx = idx
        self.statusBar().showMessage(d)
        if idx == self.active_pane_idx and not is_virtual_archive_path(d):
            self.terminal_widget.sync_dir(Path(d))
        self._sync_watcher()

    def _sync_watcher(self) -> None:
        if not self.bridge.is_available():
            return
        dirs = [self.panes[0].current_dir]
        if self.dual_pane:
            dirs.append(self.panes[1].current_dir)
        try:
            self.bridge.watch_dirs(dirs)
        except Exception:
            pass

    def _on_watched_dirs_changed(self, changed: list) -> None:
        changed_set = set(changed)
        for p in self.panes:
            if p.current_dir in changed_set:
                p.refresh()

    def _on_tasks_updated(self, info: dict) -> None:
        tasks = info.get("tasks", [])
        running = [t for t in tasks if t.get("status") == "running"]
        if running:
            t = running[0]
            self._active_task_id = int(t["id"])
            total = max(1, int(t.get("total", 1)))
            done = int(t.get("done", 0))
            self.task_label.setText(f"{t.get('label', 'Task')} ({done}/{total})")
            self.task_progress.setRange(0, total)
            self.task_progress.setValue(done)
            for w in (self.task_label, self.task_progress, self.btn_cancel_task):
                w.show()
        else:
            self._active_task_id = None
            for w in (self.task_label, self.task_progress, self.btn_cancel_task):
                w.hide()
            msg = info.get("last_message")
            if msg:
                self.statusBar().showMessage(msg, 4500)
                for p in self.panes:
                    p.refresh()

    def _cancel_active_task(self) -> None:
        if self._active_task_id is not None and self.bridge.is_available():
            try:
                self.bridge.cancel_task(self._active_task_id)
            except Exception:
                pass

    def _handle_files_dropped(self, sources: list[str], dest_dir: str, action_int: int) -> None:
        if not sources or is_virtual_archive_path(dest_dir):
            return
        is_move = action_int == int(Qt.DropAction.MoveAction.value)
        if self.bridge.is_available():
            try:
                if is_move:
                    self.bridge.start_move(sources, dest_dir)
                    for s in sources:
                        sp = Path(s)
                        self.bridge.undo_push(
                            "move", from_path=str(sp), to_path=str(Path(dest_dir) / sp.name)
                        )
                else:
                    self.bridge.start_copy(sources, dest_dir)
                self.statusBar().showMessage(
                    f"{'Moving' if is_move else 'Copying'} {len(sources)} item(s) → {dest_dir}", 3500
                )
                return
            except Exception:
                pass
        # Pure Python fallback
        for s in sources:
            sp = Path(s)
            dst = Path(dest_dir) / sp.name
            if sp == dst:
                continue
            if is_move:
                shutil.move(str(sp), str(dst))
            elif sp.is_dir():
                shutil.copytree(sp, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(sp, dst)
        for p in self.panes:
            p.refresh()

    def _refresh_remote_sidebar(self) -> None:
        self.remote_list.clear()
        if not self.bridge.is_available():
            return
        try:
            for vpn in self.bridge.list_vpns():
                status = "ON" if vpn.get("active") else "OFF"
                it = QListWidgetItem(
                    QIcon.fromTheme("network-vpn"), f"[VPN {status}] {vpn['name']}"
                )
                it.setData(Qt.ItemDataRole.UserRole, {"type": "vpn", "data": vpn})
                self.remote_list.addItem(it)
            for mnt in self.bridge.list_mounts():
                status = "Mounted" if mnt.get("mounted") else "SSH"
                it = QListWidgetItem(
                    QIcon.fromTheme("folder-remote"), f"[{status}] {mnt['name']}"
                )
                it.setData(Qt.ItemDataRole.UserRole, {"type": "mount", "data": mnt})
                self.remote_list.addItem(it)
        except Exception:
            pass

    def _on_remote_item_activated(self, item: QListWidgetItem) -> None:
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(payload, dict) or not self.bridge.is_available():
            return
        kind = payload.get("type")
        data = payload.get("data", {})
        if kind == "vpn":
            name = data.get("name", "")
            try:
                if data.get("active"):
                    msg = self.bridge.disconnect_vpn(name)
                else:
                    if data.get("kind") == "custom":
                        dlg = VpnCredentialsDialog(name, data.get("username", ""), self)
                        if dlg.exec() != QDialog.DialogCode.Accepted:
                            return
                        user, pw = dlg.credentials()
                        sudo_pw = dlg.sudo_password() if hasattr(dlg, "sudo_password") else ""
                        msg = self.bridge.connect_vpn(name, username=user, vpn_pass=pw, sudo_pass=sudo_pw)
                    else:
                        msg = self.bridge.connect_vpn(name)
                self.statusBar().showMessage(msg, 4000)
            except Exception as exc:
                QMessageBox.warning(self, "VPN", str(exc))
            self._refresh_remote_sidebar()
        elif kind == "mount":
            mp = data.get("mount_point", "")
            if data.get("mounted") and mp and Path(mp).is_dir():
                self.active_pane().navigate(Path(mp))
                return
            pw = ""
            try:
                pw = self.bridge.lookup_secret(data.get("name", ""))
            except Exception:
                pass
            try:
                mp = self.bridge.mount_remote(
                    name=data.get("name", ""),
                    protocol=data.get("protocol", "sshfs"),
                    host=data.get("host", ""),
                    remote_path=data.get("remote_path", "."),
                    port=data.get("port", ""),
                    vpn_name=data.get("vpn_name", ""),
                    password=pw,
                )
                self._refresh_remote_sidebar()
                if mp and Path(mp).is_dir():
                    self.active_pane().navigate(Path(mp))
            except Exception as exc:
                dlg = SshAuthDialog(data.get("name", "Remote"), self)
                if dlg.exec() == QDialog.DialogCode.Accepted and dlg.password():
                    try:
                        mp = self.bridge.mount_remote(
                            name=data.get("name", ""),
                            protocol=data.get("protocol", "sshfs"),
                            host=data.get("host", ""),
                            remote_path=data.get("remote_path", "."),
                            port=data.get("port", ""),
                            vpn_name=data.get("vpn_name", ""),
                            password=dlg.password(),
                        )
                        self._refresh_remote_sidebar()
                        if mp and Path(mp).is_dir():
                            self.active_pane().navigate(Path(mp))
                        return
                    except Exception as exc2:
                        exc = exc2
                QMessageBox.warning(self, "Remote Mount", str(exc))

    def _open_file_external(self, raw_path: str) -> None:
        from agy_ipc import open_in_agemacs, open_in_agymolden

        p = Path(raw_path)
        ext = p.suffix.lower()
        mol_exts = {f".{e.strip().lstrip('.').lower()}" for e in self.settings.get("mol_extensions", [])} | set(MOLECULE_EXTS) | {".gro", ".pqr", ".fchk"}
        ed_exts = {f".{e.strip().lstrip('.').lower()}" for e in self.settings.get("editor_extensions", [])}
        if ext in mol_exts:
            open_in_agymolden(str(p), configured_cmd=self.settings.get("cmd_mol", "agymolden"))
            return
        if ext in ed_exts:
            open_in_agemacs(files=[str(p)], configured_cmd=self.settings.get("cmd_editor", "agemacs"))
            return
        subprocess.Popen(["xdg-open", str(p)])

    def _update_preview(self, raw_path: str) -> None:
        if is_virtual_archive_path(raw_path):
            arch_p, inner = parse_virtual_archive_path(raw_path)
            name = Path(inner).name if inner else arch_p.name
            self.preview_title.setText(name)
            self.preview_img.hide()
            try:
                raw = read_archive_member_bytes(arch_p, inner, max_bytes=8192)
                self.preview_text.setPlainText(raw.decode("utf-8", errors="replace"))
            except Exception as exc:
                self.preview_text.setPlainText(f"Archive member: {inner}\n{exc}")
            return

        path = Path(raw_path)
        self._preview_path = raw_path
        self.preview_title.setText(path.name)
        self.preview_img.hide()
        self.preview_text.setReadOnly(True)
        self.btn_preview_save.hide()
        self.btn_preview_save_as.hide()
        if path.is_dir():
            try:
                children = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
                listing = "\n".join(
                    f"{'[DIR] ' if c.is_dir() else '      '}{c.name}" for c in children[:60]
                )
                more = f"\n... (+{len(children) - 60} more)" if len(children) > 60 else ""
                self.preview_text.setPlainText(
                    f"Folder: {path}\nItems: {len(children)}\n\n{listing}{more}"
                )
            except OSError as exc:
                self.preview_text.setPlainText(f"Folder: {path}\n{exc}")
            return
        ext = path.suffix.lower()
        if ext == ".pdf":
            try:
                import tempfile
                pdftoppm_bin = shutil.which("pdftoppm")
                if not pdftoppm_bin:
                    raise FileNotFoundError("pdftoppm not found")
                with tempfile.TemporaryDirectory() as td:
                    out_prefix = Path(td) / "page"
                    subprocess.run(
                        [pdftoppm_bin, "-png", "-singlefile", "-f", "1", "-l", "1", "-r", "120", str(path), str(out_prefix)],
                        check=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=4,
                    )
                    img_p = Path(f"{out_prefix}.png")
                    if img_p.is_file():
                        pix = QPixmap(str(img_p))
                        if not pix.isNull():
                            self.preview_img.setPixmap(
                                pix.scaled(
                                    QSize(300, 360),
                                    Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation,
                                )
                            )
                            self.preview_img.show()
                            self.preview_text.setPlainText(
                                f"PDF Document\nSize: {format_size(path.stat().st_size)}"
                            )
                            return
            except Exception:
                pass
        if ext in IMAGE_EXTS:
            pix = QPixmap(str(path))
            if not pix.isNull():
                self.preview_img.setPixmap(
                    pix.scaled(
                        QSize(300, 220),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                self.preview_img.show()
                self.preview_text.setPlainText(
                    f"Image: {pix.width()} x {pix.height()} px\nSize: {format_size(path.stat().st_size)}"
                )
                return
        if is_archive_file(path):
            try:
                if self.bridge.is_available():
                    entries = self.bridge.call("archive.list", {"path": str(path)}).get("entries", [])
                else:
                    entries = []
                if not entries:
                    import zipfile
                    if path.suffix.lower() == ".zip":
                        with zipfile.ZipFile(path, "r") as zf:
                            entries = zf.namelist()[:80]
                    else:
                        from views import list_archive_dir
                        entries = [e.name for e in list_archive_dir(path, "", show_hidden=True)]
                self.preview_text.setPlainText("Archive Contents:\n" + "\n".join(entries[:80]))
            except Exception as exc:
                self.preview_text.setPlainText(f"Archive error: {exc}")
            return
        if ext in MOLECULE_EXTS:
            try:
                with path.open("rb") as fh:
                    raw = fh.read(262_144)
                text = raw.decode("utf-8", errors="replace")
                meta = parse_molecule_metadata(text, ext)
                lines = text.splitlines()[:35]
                self.preview_text.setPlainText(
                    f"Molecule ({meta['format']}) • {meta['atom_count']} atoms ({meta['formula']})\n\n"
                    + "\n".join(lines)
                )
            except OSError as exc:
                self.preview_text.setPlainText(str(exc))
            return
        try:
            file_size = path.stat().st_size
            with path.open("rb") as fh:
                raw = fh.read(65_536)
            if b"\x00" in raw[:8192]:
                self.preview_text.setPlainText(
                    f"Binary file ({format_size(file_size)})\nEditing is disabled for binary files."
                )
                return
            text = raw.decode("utf-8", errors="replace")
            if file_size > 65_536:
                self.preview_text.setPlainText(
                    text + f"\n\n--- Truncated (showing first 64 KiB of {format_size(file_size)}; read-only) ---"
                )
                return
            self.preview_text.setPlainText(text)
            self.preview_text.setReadOnly(False)
            self.btn_preview_save.show()
            self.btn_preview_save_as.show()
        except OSError as exc:
            self.preview_text.setPlainText(str(exc))

    def _save_preview_as(self) -> None:
        from PyQt6.QtWidgets import QFileDialog
        start = self._preview_path or str(self.active_pane().current_dir)
        dest, _ = QFileDialog.getSaveFileName(self, "Save Preview As", start)
        if not dest:
            return
        try:
            Path(dest).write_text(self.preview_text.toPlainText(), encoding="utf-8")
            self._preview_path = dest
            self.preview_title.setText(Path(dest).name)
            self.statusBar().showMessage(f"Saved As {Path(dest).name}", 2500)
        except OSError as exc:
            QMessageBox.warning(self, "Save Preview As", str(exc))

    def _save_preview(self) -> None:
        if not self._preview_path:
            return
        p = Path(self._preview_path)
        if not p.is_file():
            return
        try:
            p.write_text(self.preview_text.toPlainText(), encoding="utf-8")
            self.statusBar().showMessage(f"Saved {p.name}", 2500)
        except OSError as exc:
            QMessageBox.warning(self, "Save Preview", str(exc))

    def _pane_context_menu(self, pane: FilePane, global_pos, target_str: str) -> None:
        selected_raw = pane.selected_raw_paths()
        if not selected_raw and target_str:
            selected_raw = [target_str]
        if not selected_raw:
            return
        first = selected_raw[0]
        menu = QMenu(self)
        act_ql = menu.addAction(QIcon.fromTheme("quickopen"), "Quick Look (Space)")

        if is_virtual_archive_path(first):
            arch_p, _inner = parse_virtual_archive_path(first)
            act_ext = menu.addAction(QIcon.fromTheme("archive-extract"), "Extract Selected Here")
            chosen = menu.exec(global_pos)
            if chosen == act_ql:
                self.open_quick_look(first)
            elif chosen == act_ext:
                inners = [parse_virtual_archive_path(s)[1] for s in selected_raw if is_virtual_archive_path(s)]
                count = extract_archive_members(arch_p, inners, arch_p.parent)
                self.statusBar().showMessage(f"Extracted {count} file(s) to {arch_p.parent}", 4000)
            return

        target = Path(first)
        local_paths = [str(p) for p in pane.selected_paths()] or [str(target)]

        act_open_arch = None
        act_extract_arch = None
        if target.is_file() and is_archive_file(target):
            act_open_arch = menu.addAction(QIcon.fromTheme("folder-open"), "Browse Inside Archive")
            act_extract_arch = menu.addAction(QIcon.fromTheme("archive-extract"), "Extract Here (Background)")

        act_ed = menu.addAction(QIcon.fromTheme("accessories-text-editor"), "Open in Agemacs")
        act_mol = menu.addAction(QIcon.fromTheme("applications-science"), "Open in AgyMol")
        act_rename = menu.addAction(QIcon.fromTheme("edit-rename"), "Bulk Rename...")
        act_copy_other = None
        act_move_other = None
        act_rsync_other = None
        if self.dual_pane and self.other_pane().current_dir_path() is not None:
            menu.addSeparator()
            act_copy_other = menu.addAction(QIcon.fromTheme("edit-copy"), "Copy to Other Pane")
            act_move_other = menu.addAction(QIcon.fromTheme("edit-cut"), "Move to Other Pane")
            act_rsync_other = menu.addAction(QIcon.fromTheme("folder-sync"), "Rsync to Other Pane")
        act_compress = menu.addAction(QIcon.fromTheme("archive-insert"), "Compress to .tar.gz")
        menu.addSeparator()
        act_copy_path = menu.addAction(QIcon.fromTheme("edit-copy"), "Copy Path")
        act_trash = menu.addAction(QIcon.fromTheme("user-trash"), "Move to Trash")

        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen == act_ql:
            self.open_quick_look(str(target))
        elif chosen == act_open_arch:
            pane.navigate(make_virtual_archive_path(target))
        elif chosen == act_extract_arch and self.bridge.is_available():
            self.bridge.start_extract(target)
        elif chosen == act_ed:
            from agy_ipc import open_in_agemacs
            open_in_agemacs(files=local_paths, configured_cmd=self.settings.get("cmd_editor", "agemacs"))
        elif chosen == act_mol:
            from agy_ipc import open_in_agymolden
            open_in_agymolden(str(target), configured_cmd=self.settings.get("cmd_mol", "agymolden"))
        elif chosen == act_rename:
            self._open_bulk_rename()
        elif chosen == act_copy_other:
            self._handle_files_dropped(
                local_paths, self.other_pane().current_dir, int(Qt.DropAction.CopyAction.value)
            )
        elif chosen == act_move_other:
            self._handle_files_dropped(
                local_paths, self.other_pane().current_dir, int(Qt.DropAction.MoveAction.value)
            )
        elif chosen == act_rsync_other and self.bridge.is_available():
            try:
                msg = self.bridge.rsync_transfer(local_paths, self.other_pane().current_dir)
                self.statusBar().showMessage(msg, 4500)
                self.other_pane().refresh()
            except Exception as exc:
                QMessageBox.warning(self, "Rsync", str(exc))
        elif chosen == act_compress and self.bridge.is_available():
            self.bridge.start_compress(local_paths, pane.current_dir)
        elif chosen == act_copy_path:
            QApplication.clipboard().setText(str(target))
        elif chosen == act_trash:
            moved = 0
            for lp in local_paths:
                if move_to_trash(Path(lp)):
                    moved += 1
            if moved:
                self.statusBar().showMessage(f"Moved {moved} item(s) to Trash.", 3000)
                pane.refresh()

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.settings = dlg.result_settings()
            save_settings(self.settings)
            self._hotkey_engine.update_bindings(self.settings.get("hotkeys", {}))
            self._apply_shortcuts()
            apply_native_palette(QApplication.instance(), self.settings.get("theme", "system"))
            self.setPalette(QApplication.instance().palette())
            default_view = self.settings.get("default_view_mode", "details")
            for p in self.panes:
                p.set_view_mode(default_view, refresh_now=False)
                p.refresh()

    # --- Restored USER_GUIDE.md Superpowers ---

    def _move_cursor(self, delta: int) -> None:
        view = self.active_pane().active_view()
        model = view.model()
        if model is None or model.rowCount() == 0:
            return
        cur = view.currentIndex()
        row = cur.row() if cur.isValid() else 0
        nxt = max(0, min(model.rowCount() - 1, row + delta))
        idx = model.index(nxt, 0)
        flags = QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
        if self._visual_anchor is not None:
            view.setCurrentIndex(idx)
            lo, hi = min(self._visual_anchor, nxt), max(self._visual_anchor, nxt)
            sel = view.selectionModel()
            sel.clearSelection()
            for r in range(lo, hi + 1):
                sel.select(model.index(r, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        else:
            view.setCurrentIndex(idx)
            view.selectionModel().select(idx, flags)
        view.scrollTo(idx)

    def _jump_top(self) -> None:
        view = self.active_pane().active_view()
        if not isinstance(view, QAbstractItemView):
            return
        model = view.model()
        if model and model.rowCount() > 0:
            idx = model.index(0, 0)
            view.setCurrentIndex(idx)
            view.scrollTo(idx)

    def _jump_bottom(self) -> None:
        view = self.active_pane().active_view()
        if not isinstance(view, QAbstractItemView):
            return
        model = view.model()
        if model and model.rowCount() > 0:
            idx = model.index(model.rowCount() - 1, 0)
            view.setCurrentIndex(idx)
            view.scrollTo(idx)

    def _half_page(self, down: bool) -> None:
        self._move_cursor(12 if down else -12)

    def _jump_to_prefix(self, ch: str) -> None:
        view = self.active_pane().active_view()
        if not isinstance(view, QAbstractItemView):
            return
        model = view.model()
        if not model:
            return
        ch_l = ch.lower()
        for r in range(model.rowCount()):
            idx = model.index(r, 0)
            name = str(model.data(idx) or "").lower()
            if name.startswith(ch_l):
                view.setCurrentIndex(idx)
                view.scrollTo(idx)
                return

    def _cycle_focus(self, reverse: bool = False) -> None:
        targets: list[QWidget] = [self.panes[0].active_view()]
        if self.dual_pane:
            targets.append(self.panes[1].active_view())
        if self.preview_widget.isVisible():
            targets.append(self.preview_text)
        if self.terminal_widget.isVisible():
            targets.append(self.terminal_widget)
        fw = self.focusWidget()
        idx = 0
        for i, w in enumerate(targets):
            if w is fw or w.isAncestorOf(fw):
                idx = (i - 1 if reverse else i + 1) % len(targets)
                break
        targets[idx].setFocus()

    def _invert_selection(self) -> None:
        view = self.active_pane().active_view()
        if not isinstance(view, QAbstractItemView):
            return
        model = view.model()
        sel = view.selectionModel()
        if not model or not sel:
            return
        for r in range(model.rowCount()):
            idx = model.index(r, 0)
            sel.select(idx, QItemSelectionModel.SelectionFlag.Toggle | QItemSelectionModel.SelectionFlag.Rows)

    def _toggle_visual_mode(self) -> None:
        if self._visual_anchor is not None:
            self._visual_anchor = None
            self.statusBar().showMessage("Visual selection off", 2000)
        else:
            view = self.active_pane().active_view()
            if not isinstance(view, QAbstractItemView):
                return
            cur = view.currentIndex()
            self._visual_anchor = cur.row() if cur.isValid() else 0
            self.statusBar().showMessage("Visual selection ON (j/k to extend, V to exit)", 3000)

    def _select_by_glob(self) -> None:
        pat, ok = QInputDialog.getText(self, "Select by Glob", "Pattern (e.g. *.xyz, *.py):", text="*")
        if not ok or not pat.strip():
            return
        import fnmatch
        view = self.active_pane().active_view()
        if not isinstance(view, QAbstractItemView):
            return
        model = view.model()
        sel = view.selectionModel()
        if not model or not sel:
            return
        sel.clearSelection()
        count = 0
        for r in range(model.rowCount()):
            idx = model.index(r, 0)
            name = str(model.data(idx) or "")
            if fnmatch.fnmatch(name, pat.strip()):
                sel.select(idx, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
                count += 1
        self.statusBar().showMessage(f"Selected {count} item(s) matching '{pat.strip()}'", 3000)

    def _yank_files(self, cut: bool = False) -> None:
        paths = self.active_pane().selected_paths()
        if not paths:
            return
        self._clipboard_files = paths
        self._clipboard_cut = cut
        verb = "Cut" if cut else "Copied"
        self.statusBar().showMessage(f"{verb} {len(paths)} item(s) to buffer", 3000)

    def _paste_files(self) -> None:
        if not self._clipboard_files:
            return
        dest = str(self.active_pane().current_dir)
        srcs = [str(p) for p in self._clipboard_files]
        if self._clipboard_cut:
            self.bridge.start_move(srcs, dest)
            self._clipboard_files = []
            self._clipboard_cut = False
        else:
            self.bridge.start_copy(srcs, dest)

    def _transfer_to_other_pane(self, mode: str) -> None:
        paths = [str(p) for p in self.active_pane().selected_paths()]
        if not paths:
            return
        if not self.dual_pane:
            self.toggle_dual_pane()
        dest = str(self.other_pane().current_dir)
        if mode == "copy":
            self.bridge.start_copy(paths, dest)
        elif mode == "move":
            self.bridge.start_move(paths, dest)
        elif mode == "rsync":
            ans = QMessageBox.question(
                self, "Rsync to Other Pane", f"Rsync {len(paths)} item(s) to {dest}?"
            )
            if ans == QMessageBox.StandardButton.Yes:
                try:
                    self.bridge.call("remote.rsync", {"sources": paths, "dest": dest})
                    self.statusBar().showMessage(f"Rsync started to {dest}", 3000)
                except Exception as exc:
                    QMessageBox.warning(self, "Rsync", str(exc))

    def _delete_selected(self, permanent: bool = False) -> None:
        paths = [str(p) for p in self.active_pane().selected_paths()]
        if not paths:
            return
        verb = "PERMANENTLY DELETE" if permanent else "Move to Trash"
        ans = QMessageBox.question(
            self,
            verb,
            f"{verb} {len(paths)} item(s)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            self.bridge.call("clean.trash", {"paths": paths, "permanent": permanent})
            self.active_pane().refresh()
            self.statusBar().showMessage(f"{verb}: {len(paths)} item(s)", 3000)
        except Exception as exc:
            QMessageBox.warning(self, verb, str(exc))

    def _copy_selected_paths(self) -> None:
        paths = [str(p) for p in self.active_pane().selected_paths()]
        if paths:
            QApplication.clipboard().setText("\n".join(paths))
            self.statusBar().showMessage(f"Copied {len(paths)} path(s) to clipboard", 2500)

    def _open_chmod(self) -> None:
        paths = self.active_pane().selected_paths()
        if not paths:
            return
        p = Path(paths[0])
        if not p.exists():
            return
        dlg = PermissionsDialog(p, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            mode = dlg.selected_mode()
            for raw in paths:
                try:
                    os.chmod(raw, mode)
                except OSError as exc:
                    QMessageBox.warning(self, "Permissions", str(exc))
            self.active_pane().refresh()

    def _toggle_executable(self) -> None:
        paths = self.active_pane().selected_paths()
        if not paths:
            return
        import stat
        for raw in paths:
            try:
                cur = os.stat(raw).st_mode
                new_mode = cur ^ (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                os.chmod(raw, stat.S_IMODE(new_mode))
            except OSError:
                pass
        self.active_pane().refresh()
        self.statusBar().showMessage(f"Toggled +x on {len(paths)} item(s)", 2500)

    def _open_in_agemacs(self) -> None:
        from agy_ipc import open_in_agemacs

        paths = [str(p) for p in self.active_pane().selected_paths()]
        files = [p for p in paths if Path(p).is_file()]
        cfg = self.settings.get("cmd_editor", "agemacs")
        if files:
            open_in_agemacs(files=files, configured_cmd=cfg)
        else:
            open_in_agemacs(directory=str(self.active_pane().current_dir), configured_cmd=cfg)

    def _open_in_agydesk(self, tab: str = "search") -> None:
        from agy_ipc import open_in_agydesk

        open_in_agydesk(
            str(self.active_pane().current_dir),
            tab=tab,
            configured_cmd=self.settings.get("cmd_search", "agydesk"),
        )

    def _pop_out_terminal(self) -> None:
        term = self.settings.get("cmd_terminal", "konsole")
        cwd = self.active_pane().current_dir
        subprocess.Popen([term, "--workdir", cwd] if "konsole" in term else [term], cwd=cwd)

    def _open_terminal_with_selection(self) -> None:
        import shlex

        if not self.terminal_widget.isVisible():
            self.toggle_terminal()
        paths = [str(p) for p in self.active_pane().selected_paths()]
        first = shlex.quote(paths[0]) if paths else "''"
        fx = shlex.quote(" ".join(shlex.quote(p) for p in paths))
        self.terminal_widget.send_command(f"export f={first} fx={fx}")
        self.terminal_widget.setFocus()

    def _open_run_template(self) -> None:
        paths = self.active_pane().selected_paths()
        sel = str(paths[0]) if paths else ""
        try:
            res = self.bridge.call("templates.list", {})
            templates = res.get("templates", [])
        except Exception:
            templates = [{"id": "custom", "name": "Shell Command", "command": "{file}"}]
        dlg = RunTemplateDialog(templates, sel, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            cmd = dlg.command_text()
            if cmd:
                if not self.terminal_widget.isVisible():
                    self.terminal_widget.show()
                self.terminal_widget.send_command(cmd)

    def _toggle_tail_f(self) -> None:
        if self._tail_active:
            self._tail_active = False
            self._tail_timer.stop()
            self.statusBar().showMessage("tail -f stopped", 2000)
            return
        paths = self.active_pane().selected_paths()
        if not paths or not Path(paths[0]).is_file():
            return
        self._tail_path = paths[0]
        self._tail_active = True
        if not self.preview_widget.isVisible():
            self.preview_widget.show()
        self._poll_tail_f()
        self._tail_timer.start()
        self.statusBar().showMessage(f"tail -f: {Path(self._tail_path).name}", 2500)

    def _poll_tail_f(self) -> None:
        if not self._tail_active or not self._tail_path:
            return
        try:
            with open(self._tail_path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 65_536))
                raw = fh.read(65_536)
            lines = raw.decode("utf-8", errors="replace").splitlines()[-200:]
            self.preview_title.setText(f"Preview [tail -f] — {Path(self._tail_path).name}")
            self.preview_img.hide()
            self.preview_text.show()
            self.preview_text.setPlainText("\n".join(lines))
            sb = self.preview_text.verticalScrollBar()
            sb.setValue(sb.maximum())
        except OSError:
            pass

    def _open_quick_jump(self) -> None:
        cands: list[str] = list(self.settings.get("recent_dirs", []))
        try:
            out = subprocess.check_output(["zoxide", "query", "-l"], text=True, timeout=1.5)
            cands.extend([ln.strip() for ln in out.splitlines() if ln.strip()])
        except Exception:
            pass
        for i in range(self.places_list.count()):
            p = self.places_list.item(i).data(Qt.ItemDataRole.UserRole)
            if p:
                cands.append(str(p))
        dlg = QuickJumpDialog(cands, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            target = dlg.selected_path()
            if target and Path(target).is_dir():
                self.active_pane().navigate(target)

    def _compute_subfolder_sizes(self) -> None:
        cur = Path(self.active_pane().current_dir)
        if not cur.is_dir():
            return
        dirs = [p for p in cur.iterdir() if p.is_dir()]
        if not dirs:
            return
        if self._size_worker is not None and self._size_worker.isRunning():
            self._size_worker.requestInterruption()
            self._size_worker.wait(500)
        self.statusBar().showMessage(f"Computing sizes for {len(dirs)} folder(s)...")
        self._size_worker = SubfolderSizeWorker(dirs, self)
        self._size_worker.size_ready.connect(
            lambda dpath, sz: self.active_pane().model.set_dir_size(dpath, sz)
            if hasattr(self.active_pane().model, "set_dir_size")
            else None
        )
        self._size_worker.finished_all.connect(
            lambda n: self.statusBar().showMessage(f"Computed sizes for {n} folder(s)", 3000)
        )
        self._size_worker.start()

    def _add_remote_dialog(self) -> None:
        dlg = AddRemoteDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        rem = dlg.result_remote()
        if not rem["host"]:
            return
        if rem["store_password"] and rem["password"]:
            try:
                self.bridge.call("backup.store_secret", {"key": rem["name"], "secret": rem["password"]})
            except Exception:
                pass
        rem_save = {k: v for k, v in rem.items() if k != "password"}
        saved = list(self.settings.get("saved_remotes", []))
        saved.append(rem_save)
        self.settings["saved_remotes"] = saved
        save_settings(self.settings)
        if self.bridge.is_available():
            try:
                self.bridge.add_remote(
                    name=rem.get("name", rem["host"]),
                    host=rem["host"],
                    protocol=rem.get("protocol", "sshfs"),
                    remote_path=rem.get("remote_path", "."),
                    port=rem.get("port", ""),
                    vpn_name=rem.get("vpn_name") or rem.get("vpn", ""),
                )
            except Exception as exc:
                QMessageBox.warning(self, "Add Remote", str(exc))
        self._refresh_remote_sidebar()

    def _unmount_selected_remote(self) -> None:
        it = self.remote_list.currentItem()
        if it is None:
            return
        payload = it.data(Qt.ItemDataRole.UserRole) or {}
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        mp = data.get("mount_point") if isinstance(data, dict) else None
        if not mp:
            return
        try:
            self.bridge.call("remote.unmount", {"mount_point": mp})
            self._refresh_remote_sidebar()
            self.statusBar().showMessage(f"Unmounted {mp}", 3000)
        except Exception as exc:
            QMessageBox.warning(self, "Unmount", str(exc))

    def _export_session_backup(self) -> None:
        from PyQt6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getSaveFileName(self, "Export Session Backup", str(Path.home() / "agyfiles-backup.json"), "JSON / Encrypted (*.json *.enc)")
        if not path:
            return
        pw, ok = QInputDialog.getText(
            self,
            "Backup Passphrase",
            "Optional encryption passphrase (leave blank for plaintext JSON):",
            QLineEdit.EchoMode.Password,
        )
        if not ok:
            return
        try:
            self.bridge.call("backup.export", {"path": path, "passphrase": pw})
            self.statusBar().showMessage(f"Exported backup to {path}", 3000)
        except Exception as exc:
            QMessageBox.warning(self, "Export Backup", str(exc))

    def _import_session_backup(self) -> None:
        from PyQt6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(self, "Import Session Backup", str(Path.home()), "JSON / Encrypted (*.json *.enc)")
        if not path:
            return
        pw, ok = QInputDialog.getText(
            self,
            "Backup Passphrase",
            "Passphrase (leave blank if plaintext JSON):",
            QLineEdit.EchoMode.Password,
        )
        if not ok:
            return
        try:
            self.bridge.call("backup.import", {"path": path, "passphrase": pw, "apply": True})
            self._refresh_remote_sidebar()
            self.statusBar().showMessage(f"Imported backup from {path}", 3000)
        except Exception as exc:
            QMessageBox.warning(self, "Import Backup", str(exc))

    def dispatch_hotkey(self, action: str) -> bool:
        pane = self.active_pane()
        view = pane.active_view()
        if action == "dual_pane":
            self.toggle_dual_pane()
        elif action == "switch_pane":
            self._cycle_focus()
        elif action == "mark_toggle":
            if isinstance(view, QAbstractItemView):
                cur = view.currentIndex()
                sm = view.selectionModel()
                if cur.isValid() and sm is not None:
                    sm.select(cur, QItemSelectionModel.SelectionFlag.Toggle | QItemSelectionModel.SelectionFlag.Rows)
        elif action == "select_all":
            if isinstance(view, QAbstractItemView):
                view.selectAll()
        elif action == "copy_to_other":
            self._transfer_to_other_pane("copy")
        elif action == "move_to_other":
            self._transfer_to_other_pane("move")
        elif action == "sync_to_other":
            if not self.dual_pane:
                self.toggle_dual_pane()
            self._open_dir_sync()
        elif action == "run_calc":
            self._open_run_template()
        elif action == "toggle_tail":
            self._toggle_tail_f()
        elif action == "yank_path":
            self._yank_path()
        elif action == "toggle_exec":
            self._toggle_executable()
        elif action == "permissions":
            self._open_chmod()
        elif action in ("focus_filter", "jump_search"):
            pane.filter_edit.setFocus()
            pane.filter_edit.selectAll()
        elif action == "edit_path":
            pane.breadcrumb.start_edit()
        elif action == "toggle_preview":
            vis = not self.preview_widget.isVisible()
            self.preview_widget.setVisible(vis)
            self.act_preview.setChecked(vis)
        elif action == "toggle_console":
            self.toggle_terminal()
        elif action == "open_editor":
            self._open_in_agemacs()
        elif action == "open_glint":
            self._open_in_agydesk()
        elif action == "trash_delete":
            self._delete_selected()
        elif action == "undo_delete":
            self._undo()
        elif action == "new_folder":
            self._new_folder()
        elif action == "rename":
            self._open_bulk_rename()
        elif action == "toggle_hidden":
            self._toggle_hidden()
        elif action == "parent_dir":
            pane.go_up()
        elif action == "refresh":
            pane.refresh()
        elif action == "quit":
            self.close()
        elif action == "go_top":
            self._jump_top()
        elif action == "go_bottom":
            self._jump_bottom()
        elif action == "half_page_up":
            self._half_page(False)
        elif action == "half_page_down":
            self._half_page(True)
        elif action == "invert_selection":
            self._invert_selection()
        elif action == "unmark_all":
            if isinstance(view, QAbstractItemView):
                view.clearSelection()
        elif action == "yank_files":
            self._yank_files(cut=False)
        elif action == "cut_files":
            self._yank_files(cut=True)
        elif action == "paste_files":
            self._paste_files()
        elif action == "next_match":
            self._jump_match(1)
        elif action == "prev_match":
            self._jump_match(-1)
        elif action == "shell_cmd":
            self._show_shell_cmd_dialog()
        elif action == "quick_jump":
            self._open_quick_jump()
        elif action == "dir_sizes":
            self._compute_subfolder_sizes()
        elif action == "visual_select":
            self._toggle_visual_mode()
        elif action == "compare_panes":
            self._compare_panes()
        else:
            return False
        return True

    def _jump_match(self, delta: int) -> None:
        view = self.active_pane().active_view()
        if not isinstance(view, QAbstractItemView):
            return
        model = view.model()
        if not model or model.rowCount() == 0:
            return
        cur = view.currentIndex()
        row = cur.row() if cur.isValid() else 0
        nxt = (row + delta) % model.rowCount()
        idx = model.index(nxt, 0)
        view.setCurrentIndex(idx)
        view.scrollTo(idx)

    def _yank_path(self) -> None:
        paths = self.active_pane().selected_paths()
        if not paths:
            cur = self.active_pane().current_dir_path()
            if cur:
                paths = [cur]
        if paths:
            QApplication.clipboard().setText("\n".join(str(p) for p in paths))
            self.statusBar().showMessage(f"Copied {len(paths)} path(s) to clipboard", 2500)

    def _show_shell_cmd_dialog(self) -> None:
        cwd = self.active_pane().current_dir
        dlg = ShellCommandDialog(Path(cwd), self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            cmd = dlg.command()
            if not cmd:
                return
            if dlg.use_terminal():
                if not self.terminal_widget.isVisible():
                    self.toggle_terminal()
                self.terminal_widget.send_command(cmd)
            else:
                subprocess.Popen(cmd, shell=True, cwd=str(cwd), start_new_session=True)

    def _show_glob_select_dialog(self) -> None:
        self._select_by_glob()

    def _show_about_dialog(self) -> None:
        AboutDialog("0.1.0", self).exec()

    def _disconnect_all_vpns(self) -> None:
        if not self.bridge.is_available():
            return
        try:
            msg = self.bridge.call("remote.disconnect_all", {}).get("message", "Disconnected all VPNs")
            self._refresh_remote_sidebar()
            self.statusBar().showMessage(msg, 3000)
        except Exception as exc:
            QMessageBox.warning(self, "Disconnect All VPNs", str(exc))

    def _compare_panes(self) -> None:
        if not self.dual_pane:
            self.toggle_dual_pane()
        left_names = {e.name: e.size for e in self.panes[0].model.entries}
        right_names = {e.name: e.size for e in self.panes[1].model.entries}
        only_left = len([n for n in left_names if n not in right_names])
        only_right = len([n for n in right_names if n not in left_names])
        diff_size = len([n for n in left_names if n in right_names and left_names[n] != right_names[n]])
        self.statusBar().showMessage(
            f"Compare: {only_left} only left, {only_right} only right, {diff_size} size diff",
            5000,
        )

    def _start_companion_ipc(self) -> None:
        try:
            from PyQt6.QtNetwork import QLocalServer
            from agy_ipc import AGYFILES_IPC, probe_and_prepare_server

            srv = QLocalServer(self)
            srv.newConnection.connect(self._on_companion_connection)
            if probe_and_prepare_server(srv, AGYFILES_IPC):
                self._companion_server = srv
        except Exception:
            self._companion_server = None

    def _on_companion_connection(self) -> None:
        if self._companion_server is None:
            return
        import json as _json
        while self._companion_server.hasPendingConnections():
            sock = self._companion_server.nextPendingConnection()
            if sock is None:
                continue
            sock.waitForReadyRead(1000)
            raw = bytes(sock.readAll()).decode("utf-8", errors="ignore").strip()
            sock.disconnectFromServer()
            sock.deleteLater()
            if not raw:
                continue
            try:
                msg = _json.loads(raw)
            except Exception:
                msg = {"action": "reveal", "path": raw}
            if not isinstance(msg, dict):
                continue
            action = msg.get("action")
            if action == "reveal":
                target = Path(str(msg.get("path") or "")).expanduser()
                if target.is_dir():
                    self.active_pane().navigate(target)
                elif target.parent.is_dir():
                    self.active_pane().navigate(target.parent)
                    row = self.active_pane().model.row_for_name(target.name)
                    view = self.active_pane().active_view()
                    if row >= 0 and isinstance(view, QAbstractItemView):
                        idx = self.active_pane().model.index(row, 0)
                        view.setCurrentIndex(idx)
                        view.scrollTo(idx)
                if self.isMinimized():
                    self.showNormal()
                self.raise_()
                self.activateWindow()
            elif action == "compare":
                left = Path(str(msg.get("left") or ""))
                right = Path(str(msg.get("right") or ""))
                if not self.dual_pane:
                    self.toggle_dual_pane()
                if left.is_dir():
                    self.panes[0].navigate(left)
                if right.is_dir():
                    self.panes[1].navigate(right)
                if self.isMinimized():
                    self.showNormal()
                self.raise_()
                self.activateWindow()

    def _refresh_places_list(self) -> None:
        self.places_list.clear()
        defaults = [
            ("Home", "user-home", str(Path.home())),
            ("Desktop", "user-desktop", str(Path.home() / "Desktop")),
            ("Documents", "folder-documents", str(Path.home() / "Documents")),
            ("Downloads", "folder-downloads", str(Path.home() / "Downloads")),
        ]
        seen: set[str] = set()
        for label, icon_name, raw in defaults:
            if Path(raw).is_dir():
                it = QListWidgetItem(QIcon.fromTheme(icon_name), label)
                it.setData(Qt.ItemDataRole.UserRole, raw)
                self.places_list.addItem(it)
                seen.add(raw)
        for raw in self.settings.get("pinned_places", []):
            if raw not in seen and Path(raw).is_dir():
                it = QListWidgetItem(QIcon.fromTheme("folder-bookmark"), Path(raw).name or raw)
                it.setData(Qt.ItemDataRole.UserRole, raw)
                self.places_list.addItem(it)
                seen.add(raw)

    def _pin_current_place(self) -> None:
        cur = str(self.active_pane().current_dir)
        pinned = list(self.settings.get("pinned_places", []))
        if cur not in pinned:
            pinned.append(cur)
            self.settings["pinned_places"] = pinned
            save_settings(self.settings)
            self._refresh_places_list()

    def _places_context_menu(self, pos: QPoint) -> None:
        it = self.places_list.itemAt(pos)
        menu = QMenu(self)
        act_pin = menu.addAction(QIcon.fromTheme("bookmark-new"), "Pin Current Folder")
        act_rm = menu.addAction(QIcon.fromTheme("edit-delete"), "Remove from Places") if it else None
        chosen = menu.exec(self.places_list.mapToGlobal(pos))
        if chosen == act_pin:
            self._pin_current_place()
        elif act_rm is not None and chosen == act_rm and it is not None:
            raw = str(it.data(Qt.ItemDataRole.UserRole) or "")
            pinned = [p for p in self.settings.get("pinned_places", []) if p != raw]
            self.settings["pinned_places"] = pinned
            save_settings(self.settings)
            self._refresh_places_list()

    def _toggle_folder_tree(self) -> None:
        vis = not self.folder_tree.isVisible()
        self.folder_tree.setVisible(vis)
        self.btn_toggle_tree.setText("▾" if vis else "▸")

    def closeEvent(self, event) -> None:
        if self._last_dir_path is not None:
            try:
                self._last_dir_path.parent.mkdir(parents=True, exist_ok=True)
                self._last_dir_path.write_text(str(self.active_pane().current_dir), encoding="utf-8")
            except Exception:
                pass
        try:
            if self._companion_server is not None:
                self._companion_server.close()
        except Exception:
            pass
        try:
            self.terminal_widget.shutdown()
        except Exception:
            pass
        try:
            self.bridge.shutdown()
        except Exception:
            pass
        super().closeEvent(event)


def parse_cli_args(argv: list[str]) -> tuple[Optional[Path], Optional[Path]]:
    """Parse optional start_dir and --last-dir-path=PATH / --last-dir-path PATH."""
    start: Optional[Path] = None
    last_dir_path: Optional[Path] = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg.startswith("--last-dir-path="):
            val = arg.split("=", 1)[1].strip()
            if val:
                last_dir_path = Path(val)
        elif arg == "--last-dir-path" and i + 1 < len(argv):
            i += 1
            val = argv[i].strip()
            if val:
                last_dir_path = Path(val)
        elif not arg.startswith("-") and start is None and os.path.isdir(arg):
            start = Path(arg)
        i += 1
    return start, last_dir_path


def main() -> int:
    from native_style import configure_platform_env, polish_kde_hig_window

    configure_platform_env()
    app = QApplication(sys.argv)
    app.setApplicationName("agyfiles")
    app.setDesktopFileName("agyfiles")
    start, last_dir_path = parse_cli_args(sys.argv[1:])
    win = AgyFilesWindow(start, last_dir_path=last_dir_path)
    polish_kde_hig_window(win)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
