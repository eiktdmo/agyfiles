#!/usr/bin/env python3
"""AgyFiles — 100% Native KDE Plasma 6 Dolphin-grade Qt6 File Manager."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

_UI_DIR = str(Path(__file__).resolve().parent)
if _UI_DIR not in sys.path:
    sys.path.insert(0, _UI_DIR)

from PyQt6.QtCore import QDir, QEvent, QItemSelectionModel, QModelIndex, QSize, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QCursor, QFileSystemModel, QIcon, QKeySequence, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFileIconProvider,
    QFormLayout,
    QFrame,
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
    QSlider,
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

from devices import (
    DeviceEntry,
    discover_all_devices,
    find_best_photo_dir,
    is_device_or_fuse_mount,
    is_iphone_path,
    mount_device,
    mount_kio_url,
    unmount_device,
)

from dialogs_extra import (
    AboutDialog,
    GlobSelectDialog,
    ShellCommandDialog,
    SshAuthDialog,
    VpnCredentialsDialog,
)
from hotkeys import DEFAULT_HOTKEYS, HOTKEY_LABELS, HotkeyEngine
from photo_tools import (
    empty_trash,
    execute_import_by_date,
    expand_live_photo_pairs,
    is_trash_path,
    plan_import_by_date,
    plan_import_by_date_detailed,
    restore_trash_files,
    supports_browsable_trash,
    trash_files_dir,
)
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
    DROP_ACTION_ASK,
    DirModel,
    FileDropListView,
    FileDropTreeView,
    IMAGE_EXTS as VIEW_IMAGE_EXTS,
    MEDIA_EXTS,
    MillerColumnsView,
    PhotoGridView,
    ROLE_ENTRY_SIZE,
    extract_archive_members,
    filter_valid_drop_sources,
    format_size,
    is_archive_file,
    is_virtual_archive_path,
    load_oriented_pixmap,
    make_virtual_archive_path,
    parent_of_virtual_archive,
    parse_virtual_archive_path,
    read_archive_member_bytes,
    resolve_drop_action,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path.home() / ".config" / "agyfiles" / "qt_settings.json"
ICON_PATH = ROOT_DIR / "assets" / "icon-256.png"

DEFAULT_SETTINGS: dict = {
    "theme": "system",
    "show_hidden": False,
    "default_view_mode": "details",
    "icon_grid_size": 128,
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
    "cmd_pdf": "agypdf",
    "cmd_ops": "agyops",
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
                act = resolve_drop_action(event.modifiers())
                self.files_dropped_on_tab.emit(sources, idx, act)
                event.accept()
                return
        super().dropEvent(event)


class _PlacesDropList(QListWidget):
    """Places sidebar list that accepts file drops onto any bookmarked folder."""

    files_dropped_on_dir = pyqtSignal(list, str, int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        it = self.itemAt(event.position().toPoint())
        if it is not None and event.mimeData().hasUrls():
            dest = str(it.data(Qt.ItemDataRole.UserRole) or "")
            if dest and os.path.isdir(dest):
                self.setCurrentItem(it)
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event) -> None:
        it = self.itemAt(event.position().toPoint())
        if it is not None and event.mimeData().hasUrls():
            dest = str(it.data(Qt.ItemDataRole.UserRole) or "")
            sources = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if dest and os.path.isdir(dest) and sources:
                act = resolve_drop_action(event.modifiers())
                self.files_dropped_on_dir.emit(sources, dest, act)
                event.accept()
                return
        event.ignore()


class _FolderTreeDropView(QTreeView):
    """Sidebar folder tree that accepts file drops onto any folder row."""

    files_dropped_on_dir = pyqtSignal(list, str, int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        idx = self.indexAt(event.position().toPoint())
        mdl = self.model()
        if idx.isValid() and mdl is not None and hasattr(mdl, "filePath") and event.mimeData().hasUrls():
            dest = mdl.filePath(idx)
            if dest and os.path.isdir(dest):
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event) -> None:
        idx = self.indexAt(event.position().toPoint())
        mdl = self.model()
        if idx.isValid() and mdl is not None and hasattr(mdl, "filePath") and event.mimeData().hasUrls():
            dest = mdl.filePath(idx)
            sources = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if dest and os.path.isdir(dest) and sources:
                act = resolve_drop_action(event.modifiers())
                self.files_dropped_on_dir.emit(sources, dest, act)
                event.accept()
                return
        event.ignore()


class FilePane(QWidget):
    """Dolphin-style file pane with Tabs, BreadcrumbBar, Git badge, and 4 switchable views."""

    selection_changed = pyqtSignal(str)
    selection_summary_changed = pyqtSignal()
    activated_dir = pyqtSignal(str)
    focused_in = pyqtSignal()
    quick_look_requested = pyqtSignal(str)
    files_drop_requested = pyqtSignal(list, str, int)
    file_open_requested = pyqtSignal(str)
    context_requested = pyqtSignal(object, str)
    move_to_requested = pyqtSignal()
    copy_to_requested = pyqtSignal()
    delete_requested = pyqtSignal()
    import_by_date_requested = pyqtSignal()
    restore_trash_requested = pyqtSignal()
    empty_trash_requested = pyqtSignal()
    eject_device_requested = pyqtSignal(str)
    zoom_changed = pyqtSignal(int)
    git_status_ready = pyqtSignal(int, str, str, dict)

    def __init__(
        self,
        start_dir: Path,
        icon_provider: QFileIconProvider,
        get_hidden,
        bridge: Optional[RustBridge] = None,
        view_mode: str = "details",
        icon_grid_size: int = 128,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.icon_provider = icon_provider
        self.get_hidden = get_hidden
        self.bridge = bridge
        self.view_mode = view_mode if view_mode in ("details", "compact", "icons", "columns") else "details"
        self._icon_grid_size = max(48, min(256, int(icon_grid_size)))
        self._git_gen = 0
        self.git_status_ready.connect(self._on_git_status_ready)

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
        self.breadcrumb.files_dropped.connect(self.files_drop_requested.emit)
        self.path_edit = self.breadcrumb.path_edit

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter...")
        self.filter_edit.setMaximumWidth(160)
        self.filter_edit.textChanged.connect(
            lambda t="": self.model.set_filter_text(t)
            if hasattr(self.model, "set_filter_text") and self.view_mode != "columns"
            else self.refresh(refresh_git=False)
        )

        self.btn_media_filter = QToolButton()
        self.btn_media_filter.setText("Photos Only")
        self.btn_media_filter.setCheckable(True)
        self.btn_media_filter.setAutoRaise(True)
        self.btn_media_filter.setToolTip("Show only photos and videos (hide .AAE sidecars and other files)")
        self.btn_media_filter.toggled.connect(self._on_media_filter_toggled)

        nav.addWidget(self.breadcrumb, 1)
        nav.addWidget(self.filter_edit)
        nav.addWidget(self.btn_media_filter)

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

        # Device / iPhone banner (shown automatically on KIO-Fuse / GVFS / iFuse mounts)
        self.device_banner = QFrame()
        self.device_banner.setFrameShape(QFrame.Shape.StyledPanel)
        db_row = QHBoxLayout(self.device_banner)
        db_row.setContentsMargins(6, 3, 6, 3)
        db_row.setSpacing(6)
        self.lbl_device_banner = QLabel("Removable Device")
        self.btn_device_dcim = QToolButton()
        self.btn_device_dcim.setText("Photos (DCIM) Grid")
        self.btn_device_dcim.setAutoRaise(True)
        self.btn_device_dcim.clicked.connect(self._open_device_dcim_grid)
        self.btn_device_flat = QToolButton()
        self.btn_device_flat.setText("All Subfolders")
        self.btn_device_flat.setCheckable(True)
        self.btn_device_flat.setAutoRaise(True)
        self.btn_device_flat.toggled.connect(self._on_recursive_media_toggled)
        self.chk_pair_live = QCheckBox("Pair Live Photos")
        self.chk_pair_live.setChecked(True)
        self.chk_pair_live.setToolTip("Automatically include matching .MOV clips when moving, copying, or deleting iPhone photos")
        self.btn_device_import = QToolButton()
        self.btn_device_import.setText("Import by Date…")
        self.btn_device_import.setAutoRaise(True)
        self.btn_device_import.clicked.connect(self.import_by_date_requested.emit)
        self.btn_device_eject = QToolButton()
        self.btn_device_eject.setText("Eject")
        self.btn_device_eject.setAutoRaise(True)
        self.btn_device_eject.clicked.connect(lambda: self.eject_device_requested.emit(self.current_dir))
        db_row.addWidget(self.lbl_device_banner)
        db_row.addStretch(1)
        db_row.addWidget(self.btn_device_dcim)
        db_row.addWidget(self.btn_device_flat)
        db_row.addWidget(self.chk_pair_live)
        db_row.addWidget(self.btn_device_import)
        db_row.addWidget(self.btn_device_eject)
        self.device_banner.hide()
        vbox.addWidget(self.device_banner)

        # Trash banner (shown automatically when browsing Trash)
        self.trash_banner = QFrame()
        self.trash_banner.setFrameShape(QFrame.Shape.StyledPanel)
        tb_row = QHBoxLayout(self.trash_banner)
        tb_row.setContentsMargins(6, 3, 6, 3)
        tb_row.setSpacing(6)
        tb_row.addWidget(QLabel("Trash"))
        tb_row.addStretch(1)
        self.btn_trash_restore = QToolButton()
        self.btn_trash_restore.setText("Restore Selected")
        self.btn_trash_restore.setAutoRaise(True)
        self.btn_trash_restore.clicked.connect(self.restore_trash_requested.emit)
        self.btn_trash_empty = QToolButton()
        self.btn_trash_empty.setText("Empty Trash")
        self.btn_trash_empty.setAutoRaise(True)
        self.btn_trash_empty.clicked.connect(self.empty_trash_requested.emit)
        tb_row.addWidget(self.btn_trash_restore)
        tb_row.addWidget(self.btn_trash_empty)
        self.trash_banner.hide()
        vbox.addWidget(self.trash_banner)

        # Contextual selection action bar (shown when 1+ items selected)
        self.selection_bar = QFrame()
        self.selection_bar.setFrameShape(QFrame.Shape.StyledPanel)
        sb_row = QHBoxLayout(self.selection_bar)
        sb_row.setContentsMargins(6, 3, 6, 3)
        sb_row.setSpacing(6)
        self.lbl_sel_summary = QLabel("")
        self.btn_sel_move = QToolButton()
        self.btn_sel_move.setText("Move To…")
        self.btn_sel_move.setAutoRaise(True)
        self.btn_sel_move.clicked.connect(self.move_to_requested.emit)
        self.btn_sel_copy = QToolButton()
        self.btn_sel_copy.setText("Copy To…")
        self.btn_sel_copy.setAutoRaise(True)
        self.btn_sel_copy.clicked.connect(self.copy_to_requested.emit)
        self.btn_sel_delete = QToolButton()
        self.btn_sel_delete.setText("Trash")
        self.btn_sel_delete.setAutoRaise(True)
        self.btn_sel_delete.clicked.connect(self.delete_requested.emit)
        self.btn_sel_ql = QToolButton()
        self.btn_sel_ql.setText("Quick Look")
        self.btn_sel_ql.setAutoRaise(True)
        self.btn_sel_ql.clicked.connect(self._quick_look_first_selected)
        self.btn_sel_clear = QToolButton()
        self.btn_sel_clear.setText("Clear")
        self.btn_sel_clear.setAutoRaise(True)
        self.btn_sel_clear.clicked.connect(self.clear_selection)
        sb_row.addWidget(self.lbl_sel_summary)
        sb_row.addStretch(1)
        sb_row.addWidget(self.btn_sel_move)
        sb_row.addWidget(self.btn_sel_copy)
        sb_row.addWidget(self.btn_sel_delete)
        sb_row.addWidget(self.btn_sel_ql)
        sb_row.addWidget(self.btn_sel_clear)
        self.selection_bar.hide()
        vbox.addWidget(self.selection_bar)

        # Shared DirModel
        thumb_fn = (
            (lambda p, sz: self.bridge.generate_thumbnail(p, sz))
            if self.bridge and self.bridge.is_available()
            else None
        )
        self.model = DirModel(self.icon_provider, self, thumb_fn=thumb_fn)
        self.model.set_icon_size(self._icon_grid_size)
        self.model.files_dropped.connect(self.files_drop_requested.emit)

        self.view_stack = QStackedWidget()

        # 0: Details (FileDropTreeView)
        self.tree = FileDropTreeView()
        self.tree.setModel(self.model)
        self.tree.setFrameShape(QFrame.Shape.NoFrame)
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
        self.tree.selectionModel().selectionChanged.connect(lambda _s, _d: self._on_selection_changed())
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(
            lambda pos: self._emit_context(self.tree, pos)
        )
        self.tree.installEventFilter(self)
        self.view_stack.addWidget(self.tree)

        # 1: Compact (FileDropListView in ListMode, wrapping)
        self.compact_view = FileDropListView()
        self.compact_view.setModel(self.model)
        self.compact_view.setModelColumn(0)
        self.compact_view.setFrameShape(QFrame.Shape.NoFrame)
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
        self.compact_view.selectionModel().selectionChanged.connect(lambda _s, _d: self._on_selection_changed())
        self.compact_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.compact_view.customContextMenuRequested.connect(
            lambda pos: self._emit_context(self.compact_view, pos)
        )
        self.compact_view.installEventFilter(self)
        self.view_stack.addWidget(self.compact_view)

        # 2: Icon Grid (PhotoGridView with Dolphin selection badges & EXIF thumbnails)
        self.icon_view = PhotoGridView()
        self.icon_view.setModel(self.model)
        self.icon_view.setModelColumn(0)
        self.icon_view.apply_icon_size(self._icon_grid_size)
        self.icon_view.zoom_delta.connect(self._on_icon_zoom_delta)
        self.icon_view.activated.connect(self._on_model_activated)
        self.icon_view.selectionModel().currentChanged.connect(self._on_current_changed)
        self.icon_view.selectionModel().selectionChanged.connect(lambda _s, _d: self._on_selection_changed())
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
        self.miller_view.files_dropped.connect(self.files_drop_requested.emit)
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

    def set_icon_size(self, px: int) -> None:
        px = max(48, min(256, int(px)))
        self._icon_grid_size = px
        self.icon_view.apply_icon_size(px)

    def _on_icon_zoom_delta(self, delta: int) -> None:
        new_sz = max(48, min(256, self._icon_grid_size + delta))
        if new_sz != self._icon_grid_size:
            self.set_icon_size(new_sz)
            self.zoom_changed.emit(new_sz)

    def _on_media_filter_toggled(self, checked: bool) -> None:
        self.model.set_media_only(checked)
        self._on_selection_changed()

    def _on_recursive_media_toggled(self, checked: bool) -> None:
        self.model.set_recursive_media(checked)
        self._on_selection_changed()

    def _open_device_dcim_grid(self) -> None:
        best = find_best_photo_dir(self.current_dir)
        self.set_view_mode("icons", refresh_now=False)
        if str(best) != self.current_dir:
            self.navigate(best)
        else:
            self.icon_view.prefetch_visible()

    def _quick_look_first_selected(self) -> None:
        sel = self.selected_raw_paths()
        if sel:
            self.quick_look_requested.emit(sel[0])

    def clear_selection(self) -> None:
        view = self.active_view()
        if isinstance(view, QAbstractItemView):
            view.clearSelection()
        self._on_selection_changed()

    def selection_stats(self) -> tuple[int, int]:
        """Return (selected_count, total_bytes_of_selected)."""
        if self.view_mode == "columns":
            sel = self.miller_view.selected_paths()
            return len(sel), 0
        view = self.tree if self.view_mode == "details" else (
            self.compact_view if self.view_mode == "compact" else self.icon_view
        )
        sm = view.selectionModel()
        if sm is None:
            return 0, 0
        rows = sorted({idx.row() for idx in sm.selectedIndexes()})
        total = 0
        for r in rows:
            entry = self.model.entry_at(r)
            if entry is not None:
                total += entry.size
        return len(rows), total

    def _on_selection_changed(self) -> None:
        count, total_bytes = self.selection_stats()
        if count > 0:
            self.lbl_sel_summary.setText(f"{count} selected ({format_size(total_bytes)})")
            on_dev = is_device_or_fuse_mount(self.current_dir)
            self.btn_sel_delete.setText("Delete from Device" if on_dev else "Trash")
            self.selection_bar.show()
        else:
            self.selection_bar.hide()
        self.selection_summary_changed.emit()

    def _update_device_banner(self) -> None:
        if is_virtual_archive_path(self.current_dir):
            self.device_banner.hide()
            self.trash_banner.hide()
            return
        self.trash_banner.setVisible(is_trash_path(self.current_dir))
        if is_device_or_fuse_mount(self.current_dir):
            if is_iphone_path(self.current_dir):
                self.lbl_device_banner.setText("iPhone Storage")
                self.btn_device_dcim.show()
                self.chk_pair_live.show()
            else:
                self.lbl_device_banner.setText("Removable Device")
                self.btn_device_dcim.hide()
                self.chk_pair_live.hide()
            self.device_banner.show()
        else:
            self.device_banner.hide()

    def set_view_mode(self, mode: str, refresh_now: bool = True) -> None:
        if mode not in ("details", "compact", "icons", "columns"):
            mode = "details"
        self.view_mode = mode
        for key, btn in self.view_buttons.items():
            btn.setChecked(key == mode)
        idx_map = {"details": 0, "compact": 1, "icons": 2, "columns": 3}
        self.view_stack.setCurrentIndex(idx_map[mode])
        self.model.set_thumbnails_enabled(mode == "icons")
        if mode == "icons":
            QTimer.singleShot(0, self.icon_view.prefetch_visible)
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
        if raw.startswith(("afc://", "mtp://", "camera://")):
            mp, err = mount_kio_url(raw)
            if not mp:
                QMessageBox.warning(self, "Mount Device", err or f"Could not mount {raw}")
                return
            raw = mp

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
        self._update_device_banner()
        self.refresh()
        self._on_selection_changed()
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
        self._git_gen += 1
        gen = self._git_gen
        target_dir = self.current_dir
        self.git_branch = ""
        self.git_statuses = {}
        self.lbl_git.hide()
        if is_virtual_archive_path(target_dir) or is_device_or_fuse_mount(target_dir):
            return
        if not (self.bridge and self.bridge.is_available()):
            return
        bridge = self.bridge

        def _git_bg() -> None:
            branch = ""
            statuses: dict[str, str] = {}
            try:
                info = bridge.git_status(target_dir)
                if info.get("is_repo"):
                    branch = info.get("branch", "")
                    statuses = info.get("statuses", {}) or {}
            except Exception:
                return
            try:
                self.git_status_ready.emit(gen, target_dir, branch, statuses)
            except RuntimeError:
                pass

        threading.Thread(target=_git_bg, daemon=True).start()

    def _on_git_status_ready(self, gen: int, target_dir: str, branch: str, statuses: dict) -> None:
        if gen != self._git_gen or target_dir != self.current_dir:
            return
        self.git_branch = branch
        self.git_statuses = statuses or {}
        if self.git_branch:
            self.lbl_git.setText(f"git: {self.git_branch}")
            self.lbl_git.show()
        else:
            self.lbl_git.hide()
        self.model.apply_git_statuses(self.git_statuses)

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
        self.ed_pdf = QLineEdit(self.settings.get("cmd_pdf", "agypdf"))
        tools_form.addRow("PDF reader (AgyPDF):", self.ed_pdf)
        self.ed_ops = QLineEdit(self.settings.get("cmd_ops", "agyops"))
        tools_form.addRow("Cluster/VPN hub (AgyOps):", self.ed_ops)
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
        out["cmd_pdf"] = self.ed_pdf.text().strip() or "agypdf"
        out["cmd_ops"] = self.ed_ops.text().strip() or "agyops"
        hk_out: dict[str, str] = {}
        for action_id, ed in self.hotkey_edits.items():
            val = ed.text().strip()
            hk_out[action_id] = val or DEFAULT_HOTKEYS[action_id]
        out["hotkeys"] = hk_out
        return out


class ImportByDateDialog(QDialog):
    """Non-blocking background photo/video import dialog with live progress, cancel, and dedup."""

    _phase_sig = pyqtSignal(str)
    _progress_sig = pyqtSignal(int, int, str)
    _finished_sig = pyqtSignal(dict)
    import_finished = pyqtSignal(dict)

    def __init__(
        self,
        sources: list[str],
        default_dest: str,
        pair_live_photos: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import Photos by Date")
        self.setMinimumWidth(520)
        self._sources = list(sources)
        self._running = False
        self._phase_text = "Preparing"
        self._cancel_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self.last_summary: Optional[dict] = None

        vbox = QVBoxLayout(self)
        self.lbl_info = QLabel(
            f"{len(self._sources)} file(s) queued for import into YYYY/YYYY-MM folders."
        )
        vbox.addWidget(self.lbl_info)

        dest_row = QHBoxLayout()
        dest_row.addWidget(QLabel("Destination:"))
        self.ed_dest = QLineEdit(default_dest)
        self.btn_browse = QPushButton("Browse…")
        self.btn_browse.clicked.connect(self._browse_dest)
        dest_row.addWidget(self.ed_dest, 1)
        dest_row.addWidget(self.btn_browse)
        vbox.addLayout(dest_row)

        self.chk_pair_live = QCheckBox("Pair Live Photos (include matching .MOV clips)")
        self.chk_pair_live.setChecked(pair_live_photos)
        self.chk_skip_existing = QCheckBox(
            "Skip already-imported files (matching name, size & checksum)"
        )
        self.chk_skip_existing.setChecked(True)
        self.chk_delete_originals = QCheckBox("Delete verified originals after import (Move)")
        self.chk_delete_originals.setChecked(False)
        self.chk_delete_originals.setToolTip(
            "Originals are deleted only after confirming the copied file size matches exactly."
        )
        vbox.addWidget(self.chk_pair_live)
        vbox.addWidget(self.chk_skip_existing)
        vbox.addWidget(self.chk_delete_originals)

        self.lbl_status = QLabel("Ready.")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        vbox.addWidget(self.lbl_status)
        vbox.addWidget(self.progress_bar)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_start = QPushButton("Start Import")
        self.btn_start.setDefault(True)
        self.btn_start.clicked.connect(self.start_import)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        btn_row.addWidget(self.btn_start)
        btn_row.addWidget(self.btn_cancel)
        vbox.addLayout(btn_row)

        self._phase_sig.connect(self._on_phase)
        self._progress_sig.connect(self._on_progress)
        self._finished_sig.connect(self._on_finished)

    def _browse_dest(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Import Photos Into (YYYY/YYYY-MM)", self.ed_dest.text().strip() or str(Path.home())
        )
        if chosen:
            self.ed_dest.setText(chosen)

    def _set_controls_enabled(self, enabled: bool) -> None:
        self.ed_dest.setEnabled(enabled)
        self.btn_browse.setEnabled(enabled)
        self.chk_pair_live.setEnabled(enabled)
        self.chk_skip_existing.setEnabled(enabled)
        self.chk_delete_originals.setEnabled(enabled)
        self.btn_start.setEnabled(enabled)

    def _on_phase(self, text: str) -> None:
        self._phase_text = text
        self.lbl_status.setText(text)

    def _on_progress(self, done: int, total: int, name: str) -> None:
        hi = max(total, 1)
        self.progress_bar.setMaximum(hi)
        self.progress_bar.setValue(min(done, hi))
        if name:
            self.lbl_status.setText(f"{self._phase_text} ({done}/{total}) — {name}")

    def start_import(self) -> None:
        if self._running:
            return
        dest_str = self.ed_dest.text().strip()
        if not dest_str:
            self.lbl_status.setText("Please choose a destination folder.")
            return
        pair_live = self.chk_pair_live.isChecked()
        skip_existing = self.chk_skip_existing.isChecked()
        delete_orig = self.chk_delete_originals.isChecked()
        sources = list(self._sources)

        self._running = True
        self._cancel_event.clear()
        self._set_controls_enabled(False)
        self.btn_cancel.setText("Cancel Import")
        self.btn_cancel.setEnabled(True)
        self.progress_bar.setValue(0)

        def _worker() -> None:
            self._phase_sig.emit("Scanning EXIF dates & checking existing files…")
            plan_res = plan_import_by_date_detailed(
                sources,
                Path(dest_str),
                pair_live_photos=pair_live,
                skip_existing=skip_existing,
                progress_cb=lambda d, t, n: self._progress_sig.emit(d, t, n),
                cancel_flag=self._cancel_event.is_set,
            )
            skipped_count = len(plan_res["skipped"])
            plan = plan_res["plan"]
            if plan_res["cancelled"] or not plan:
                self._finished_sig.emit(
                    {
                        "copied": 0,
                        "deleted": 0,
                        "skipped": skipped_count,
                        "errors": [],
                        "cancelled": bool(plan_res["cancelled"]),
                        "dest": dest_str,
                    }
                )
                return

            self._phase_sig.emit(f"Importing {len(plan)} new file(s)…")
            exec_res = execute_import_by_date(
                plan,
                delete_originals=delete_orig,
                progress_cb=lambda d, t, n: self._progress_sig.emit(d, t, n),
                cancel_flag=self._cancel_event.is_set,
            )
            exec_res["skipped"] = skipped_count
            exec_res["dest"] = dest_str
            self._finished_sig.emit(exec_res)

        self._worker_thread = threading.Thread(target=_worker, daemon=True)
        self._worker_thread.start()

    def _on_cancel_clicked(self) -> None:
        if self._running:
            self._cancel_event.set()
            self.btn_cancel.setEnabled(False)
            self.lbl_status.setText("Cancelling after current file…")
            return
        if self.last_summary is not None:
            self.accept()
        else:
            self.reject()

    def _on_finished(self, summary: dict) -> None:
        self._running = False
        self.last_summary = summary
        self._set_controls_enabled(True)
        self.btn_cancel.setText("Close")
        self.btn_cancel.setEnabled(True)
        if not summary.get("cancelled"):
            self.progress_bar.setMaximum(max(self.progress_bar.maximum(), 1))
            self.progress_bar.setValue(self.progress_bar.maximum())

        prefix = "Cancelled" if summary.get("cancelled") else "Done"
        parts = [f"{summary['copied']} imported"]
        if summary.get("skipped"):
            parts.append(f"{summary['skipped']} skipped")
        if summary.get("deleted"):
            parts.append(f"{summary['deleted']} original(s) deleted")
        if summary.get("errors"):
            parts.append(f"{len(summary['errors'])} error(s)")
        self.lbl_status.setText(f"{prefix}: {', '.join(parts)}.")
        self.import_finished.emit(summary)

    def closeEvent(self, event) -> None:
        if self._running:
            self._cancel_event.set()
            if self._worker_thread is not None:
                self._worker_thread.join(timeout=0.5)
        super().closeEvent(event)


class AgyFilesWindow(QMainWindow):
    devices_refreshed = pyqtSignal(list)
    device_mount_done = pyqtSignal(object, str, str)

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
        self._device_scan_in_flight = False
        self._devices_timer = QTimer(self)
        self._devices_timer.setInterval(5000)
        self._devices_timer.timeout.connect(self._refresh_devices_async)
        self._view_mode_actions: dict[str, QAction] = {}
        self.devices_refreshed.connect(self._on_devices_refreshed)
        self.device_mount_done.connect(self._on_device_mount_done)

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
        QTimer.singleShot(80, self._refresh_devices_async)
        self._devices_timer.start()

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

        self.places_list = _PlacesDropList()
        self.places_list.files_dropped_on_dir.connect(self._handle_files_dropped)
        self.places_list.setFrameShape(self.places_list.Shape.NoFrame)
        self.places_list.setIconSize(QSize(20, 20))
        self.places_list.viewport().setAutoFillBackground(False)
        self.places_list.setMaximumHeight(200)
        self.places_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.places_list.customContextMenuRequested.connect(self._places_context_menu)
        self.places_list.itemClicked.connect(
            lambda it: self.active_pane().navigate(Path(it.data(Qt.ItemDataRole.UserRole)))
        )
        self._refresh_places_list()
        sb_layout.addWidget(self.places_list)

        # Devices (iPhone / USB / MTP / Camera)
        dev_hdr = QHBoxLayout()
        dev_hdr.addWidget(QLabel("Devices"))
        dev_hdr.addStretch(1)
        btn_ref_dev = QToolButton()
        btn_ref_dev.setIcon(QIcon.fromTheme("view-refresh"))
        btn_ref_dev.setToolTip("Scan for connected iPhones and USB devices")
        btn_ref_dev.setAutoRaise(True)
        btn_ref_dev.clicked.connect(self._refresh_devices_async)
        dev_hdr.addWidget(btn_ref_dev)
        sb_layout.addLayout(dev_hdr)

        self.devices_list = QListWidget()
        self.devices_list.setFrameShape(self.devices_list.Shape.NoFrame)
        self.devices_list.setIconSize(QSize(20, 20))
        self.devices_list.viewport().setAutoFillBackground(False)
        self.devices_list.setMaximumHeight(110)
        self.devices_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.devices_list.customContextMenuRequested.connect(self._devices_context_menu)
        self.devices_list.itemClicked.connect(self._on_device_item_clicked)
        sb_layout.addWidget(self.devices_list)

        # Collapsible Folder Tree (lazy-initialized on first expand for fast startup)
        tree_hdr = QHBoxLayout()
        tree_hdr.addWidget(QLabel("Folder Tree"))
        tree_hdr.addStretch(1)
        self.btn_toggle_tree = QToolButton()
        self.btn_toggle_tree.setText("▸")
        self.btn_toggle_tree.setAutoRaise(True)
        self.btn_toggle_tree.clicked.connect(self._toggle_folder_tree)
        tree_hdr.addWidget(self.btn_toggle_tree)
        sb_layout.addLayout(tree_hdr)

        self.fs_tree_model: Optional[QFileSystemModel] = None
        self.folder_tree = _FolderTreeDropView()
        self.folder_tree.files_dropped_on_dir.connect(self._handle_files_dropped)
        self.folder_tree.setHeaderHidden(True)
        self.folder_tree.setFrameShape(self.folder_tree.Shape.NoFrame)
        self.folder_tree.viewport().setAutoFillBackground(False)
        self.folder_tree.hide()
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
        btn_open_ops = QToolButton()
        btn_open_ops.setText("AgyOps")
        btn_open_ops.setToolTip("Open AgyOps multi-cluster HPC & VPN control center")
        btn_open_ops.setAutoRaise(True)
        btn_open_ops.clicked.connect(self._open_in_agyops)
        rh.addWidget(QLabel("VPNs & SSHFS"))
        rh.addStretch(1)
        rh.addWidget(btn_open_ops)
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
        init_icon_sz = max(48, min(256, int(self.settings.get("icon_grid_size", 128))))
        self.pane_split = QSplitter(Qt.Orientation.Horizontal, top_split)
        self.panes = [
            FilePane(
                init_dir,
                self.icon_provider,
                lambda: self.settings.get("show_hidden", False),
                bridge=self.bridge,
                view_mode=default_view,
                icon_grid_size=init_icon_sz,
            ),
            FilePane(
                init_dir,
                self.icon_provider,
                lambda: self.settings.get("show_hidden", False),
                bridge=self.bridge,
                view_mode=default_view,
                icon_grid_size=init_icon_sz,
            ),
        ]
        for idx, p in enumerate(self.panes):
            p.selection_changed.connect(self._update_preview)
            p.selection_summary_changed.connect(self._update_status_summary)
            p.activated_dir.connect(lambda d, i=idx: self._on_dir_changed(i, d))
            p.focused_in.connect(lambda i=idx: self._set_active_pane(i))
            p.quick_look_requested.connect(self.open_quick_look)
            p.files_drop_requested.connect(self._handle_files_dropped)
            p.file_open_requested.connect(self._open_file_external)
            p.context_requested.connect(lambda gpos, target, pane=p: self._pane_context_menu(pane, gpos, target))
            p.move_to_requested.connect(self._move_selected_to_folder)
            p.copy_to_requested.connect(self._copy_selected_to_folder)
            p.delete_requested.connect(lambda: self._delete_selected(permanent=False))
            p.import_by_date_requested.connect(self._open_import_by_date)
            p.restore_trash_requested.connect(self._restore_selected_trash)
            p.empty_trash_requested.connect(self._empty_trash)
            p.eject_device_requested.connect(self._eject_device_by_path)
            p.zoom_changed.connect(self._set_icon_zoom_all)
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

        # Dolphin-style Icon Size Zoom Slider on the right of the status bar
        self.zoom_widget = QWidget()
        zl = QHBoxLayout(self.zoom_widget)
        zl.setContentsMargins(6, 0, 4, 0)
        zl.setSpacing(4)
        self.btn_zoom_out = QToolButton()
        self.btn_zoom_out.setText("−")
        self.btn_zoom_out.setAutoRaise(True)
        self.btn_zoom_out.setToolTip("Smaller icons (Ctrl+-)")
        self.btn_zoom_out.clicked.connect(lambda: self._step_icon_zoom(-16))
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(48, 256)
        self.zoom_slider.setSingleStep(16)
        self.zoom_slider.setPageStep(32)
        self.zoom_slider.setFixedWidth(110)
        self.zoom_slider.setValue(init_icon_sz)
        self.zoom_slider.setToolTip("Icon grid size")
        self.zoom_slider.valueChanged.connect(self._set_icon_zoom_all)
        self.btn_zoom_in = QToolButton()
        self.btn_zoom_in.setText("+")
        self.btn_zoom_in.setAutoRaise(True)
        self.btn_zoom_in.setToolTip("Larger icons (Ctrl++)")
        self.btn_zoom_in.clicked.connect(lambda: self._step_icon_zoom(16))
        self.lbl_zoom_px = QLabel(f"{init_icon_sz} px")
        self.lbl_zoom_px.setMinimumWidth(44)
        zl.addWidget(self.btn_zoom_out)
        zl.addWidget(self.zoom_slider)
        zl.addWidget(self.btn_zoom_in)
        zl.addWidget(self.lbl_zoom_px)
        self.statusBar().addPermanentWidget(self.zoom_widget)

        self._update_status_summary()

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
        self._view_mode_actions = {}
        for mode_key, label, icon_name in (
            ("icons", "Icon Grid View", "view-list-icons"),
            ("compact", "Compact View", "view-list-text"),
            ("details", "Details View", "view-list-details"),
            ("columns", "Miller Columns View", "view-file-columns"),
        ):
            act = QAction(QIcon.fromTheme(icon_name), label, self)
            act.setCheckable(True)
            act.setChecked(self.active_pane().view_mode == mode_key)
            act.triggered.connect(lambda _=False, m=mode_key: self._set_active_view_mode(m))
            view_grp.addAction(act)
            m_view.addAction(act)
            self._view_mode_actions[mode_key] = act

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
        for mode_key in ("icons", "compact", "details", "columns"):
            tb.addAction(self._view_mode_actions[mode_key])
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
        if not hasattr(self, "_act_zoom_in"):
            self._act_zoom_in = QAction(self)
            self._act_zoom_in.setShortcuts([QKeySequence("Ctrl++"), QKeySequence("Ctrl+=")])
            self._act_zoom_in.triggered.connect(lambda: self._step_icon_zoom(16))
            self.addAction(self._act_zoom_in)
            self._act_zoom_out = QAction(self)
            self._act_zoom_out.setShortcut(QKeySequence("Ctrl+-"))
            self._act_zoom_out.triggered.connect(lambda: self._step_icon_zoom(-16))
            self.addAction(self._act_zoom_out)
            self._act_zoom_reset = QAction(self)
            self._act_zoom_reset.setShortcut(QKeySequence("Ctrl+0"))
            self._act_zoom_reset.triggered.connect(lambda: self._set_icon_zoom_all(128))
            self.addAction(self._act_zoom_reset)

    def _set_active_view_mode(self, mode: str) -> None:
        self.active_pane().set_view_mode(mode)
        for key, act in self._view_mode_actions.items():
            act.setChecked(key == mode)

    def _step_icon_zoom(self, delta: int) -> None:
        self._set_icon_zoom_all(int(self.zoom_slider.value()) + delta)

    def _set_icon_zoom_all(self, px: int) -> None:
        px = max(48, min(256, int(px)))
        if hasattr(self, "zoom_slider") and self.zoom_slider.value() != px:
            self.zoom_slider.blockSignals(True)
            self.zoom_slider.setValue(px)
            self.zoom_slider.blockSignals(False)
        if hasattr(self, "lbl_zoom_px"):
            self.lbl_zoom_px.setText(f"{px} px")
        for p in self.panes:
            p.set_icon_size(px)
        self.settings["icon_grid_size"] = px
        save_settings(self.settings)

    def _update_status_summary(self) -> None:
        pane = self.active_pane()
        total_items = pane.model.rowCount()
        sel_count, sel_bytes = pane.selection_stats()
        if sel_count > 0:
            self.statusBar().showMessage(
                f"{total_items} items • {sel_count} selected ({format_size(sel_bytes)})"
            )
        else:
            self.statusBar().showMessage(f"{total_items} items")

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
        pane = self.active_pane()
        siblings = [e.path_str for e in pane.model.entries if not e.is_dir]
        if target not in siblings:
            siblings = [target]
        dlg = QuickLookDialog(
            target,
            mol_cmd=self.settings.get("cmd_mol", "agymolden"),
            dark=is_dark,
            parent=self,
            siblings=siblings,
        )
        dlg.toggle_select_requested.connect(self._toggle_select_path)
        dlg.delete_requested.connect(lambda p: self._delete_paths_list([p], permanent=False))
        dlg.exec()

    def _toggle_select_path(self, raw_path: str) -> None:
        pane = self.active_pane()
        view = pane.active_view()
        if not isinstance(view, QAbstractItemView):
            return
        row = pane.model._row_by_path.get(raw_path)
        if row is not None and view.selectionModel() is not None:
            idx = pane.model.index(row, 0)
            view.selectionModel().select(idx, QItemSelectionModel.SelectionFlag.Toggle)
            pane._on_selection_changed()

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

    def _prompt_drop_action(self, sources: list[str], dest_dir: str) -> Optional[int]:
        """Show Dolphin-style Move / Copy / Cancel menu at cursor on plain drop."""
        menu = QMenu(self)
        n = len(sources)
        lbl = f"{n} item(s)"
        act_move = menu.addAction(QIcon.fromTheme("edit-cut"), f"Move Here ({lbl})")
        act_copy = menu.addAction(QIcon.fromTheme("edit-copy"), f"Copy Here ({lbl})")
        menu.addSeparator()
        act_cancel = menu.addAction(QIcon.fromTheme("dialog-cancel"), "Cancel")
        chosen = menu.exec(QCursor.pos())
        if chosen == act_move:
            return int(Qt.DropAction.MoveAction.value)
        if chosen == act_copy:
            return int(Qt.DropAction.CopyAction.value)
        if chosen == act_cancel or chosen is None:
            return None
        return None

    def _handle_files_dropped(self, sources: list[str], dest_dir: str, action_int: int) -> None:
        sources = filter_valid_drop_sources(sources, dest_dir, action_int)
        if not sources:
            return
        if action_int == DROP_ACTION_ASK:
            chosen = self._prompt_drop_action(sources, dest_dir)
            if chosen is None:
                return
            action_int = chosen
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
        from agy_ipc import open_in_agemacs, open_in_agymolden, open_in_agypdf

        p = Path(raw_path)
        ext = p.suffix.lower()
        if ext == ".pdf":
            try:
                open_in_agypdf(str(p), configured_cmd=self.settings.get("cmd_pdf", "agypdf"))
                return
            except Exception:
                pass
        mol_exts = {f".{e.strip().lstrip('.').lower()}" for e in self.settings.get("mol_extensions", [])} | set(MOLECULE_EXTS) | {".gro", ".pqr", ".fchk"}
        ed_exts = {f".{e.strip().lstrip('.').lower()}" for e in self.settings.get("editor_extensions", [])}
        if ext in mol_exts:
            open_in_agymolden(str(p), configured_cmd=self.settings.get("cmd_mol", "agymolden"))
            return
        if ext in ed_exts:
            open_in_agemacs(files=[str(p)], configured_cmd=self.settings.get("cmd_editor", "agemacs"))
            return
        subprocess.Popen(["xdg-open", str(p)])

    def _open_in_agyops(self) -> None:
        from agy_ipc import open_in_agyops

        try:
            open_in_agyops("show", configured_cmd=self.settings.get("cmd_ops", "agyops"))
        except Exception as exc:
            QMessageBox.warning(self, "AgyOps", str(exc))

    def _maybe_expand_live_photos(self, paths: list[str]) -> list[str]:
        pane = self.active_pane()
        if pane.chk_pair_live.isChecked() and is_iphone_path(pane.current_dir):
            return expand_live_photo_pairs(paths)
        return paths

    def _open_import_by_date(self) -> None:
        pane = self.active_pane()
        sources = [str(p) for p in pane.selected_paths() if p.is_file()]
        if not sources:
            sources = [
                e.path_str
                for e in pane.model.entries
                if not e.is_dir and not e.is_virtual and Path(e.name).suffix.lower() in MEDIA_EXTS
            ]
        if not sources:
            QMessageBox.information(
                self, "Import by Date", "No photos or videos selected in this folder."
            )
            return
        dlg = ImportByDateDialog(
            sources,
            default_dest=str(Path.home() / "Pictures"),
            pair_live_photos=pane.chk_pair_live.isChecked(),
            parent=self,
        )

        def _done(summary: dict) -> None:
            dest = summary.get("dest", "")
            parts = [f"Imported {summary['copied']} file(s)"]
            if summary.get("skipped"):
                parts.append(f"skipped {summary['skipped']}")
            if summary.get("errors"):
                parts.append(f"{len(summary['errors'])} error(s)")
            msg = ", ".join(parts) + (f" → {dest}" if dest else "")
            if summary.get("cancelled"):
                msg = f"Import cancelled ({msg})"
            self.statusBar().showMessage(msg, 6000)
            for p in self.panes:
                p.refresh()
            if summary.get("errors"):
                QMessageBox.warning(self, "Import by Date", "\n".join(summary["errors"][:10]))

        dlg.import_finished.connect(_done)
        dlg.exec()

    def _restore_selected_trash(self) -> None:
        paths = [str(p) for p in self.active_pane().selected_paths()]
        if not paths:
            QMessageBox.information(self, "Restore from Trash", "Select one or more trashed items to restore.")
            return
        restored, errs = restore_trash_files(paths)
        if errs:
            QMessageBox.warning(self, "Restore from Trash", "\n".join(errs[:10]))
        self.active_pane().refresh()
        self.statusBar().showMessage(f"Restored {restored} item(s) from Trash.", 3500)

    def _empty_trash(self) -> None:
        ans = QMessageBox.question(
            self,
            "Empty Trash",
            "Permanently delete all items in Trash?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        removed, errs = empty_trash()
        if errs:
            QMessageBox.warning(self, "Empty Trash", "\n".join(errs[:10]))
        self.active_pane().refresh()
        self.statusBar().showMessage(f"Emptied Trash ({removed} item(s) deleted).", 3500)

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
        if ext in VIEW_IMAGE_EXTS:
            pix = load_oriented_pixmap(str(path), 300, 220)
            if not pix.isNull():
                self.preview_img.setPixmap(pix)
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
        act_move_to = menu.addAction(QIcon.fromTheme("edit-cut"), "Move To…")
        act_copy_to = menu.addAction(QIcon.fromTheme("edit-copy"), "Copy To…")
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
        on_dev = any(is_device_or_fuse_mount(lp) for lp in local_paths)
        act_trash = None
        act_del_perm = None
        if on_dev:
            act_del_perm = menu.addAction(QIcon.fromTheme("edit-delete"), "Delete from Device (Permanent)")
        else:
            act_trash = menu.addAction(QIcon.fromTheme("user-trash"), "Move to Trash")
            act_del_perm = menu.addAction(QIcon.fromTheme("edit-delete"), "Delete Permanently")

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
        elif chosen == act_move_to:
            self._move_selected_to_folder(local_paths)
        elif chosen == act_copy_to:
            self._copy_selected_to_folder(local_paths)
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
            self._delete_paths_list(local_paths, permanent=False)
        elif chosen == act_del_perm:
            self._delete_paths_list(local_paths, permanent=True)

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

    def _smart_dest_dir(self, paths: list[str]) -> str:
        pics = Path.home() / "Pictures"
        media_hits = sum(1 for p in paths if Path(p).suffix.lower() in MEDIA_EXTS)
        if (any(is_iphone_path(p) for p in paths) or (paths and media_hits * 2 >= len(paths))) and pics.is_dir():
            return str(pics)
        cur = self.active_pane().current_dir_path()
        if cur is not None and cur.parent.is_dir():
            return str(cur.parent)
        return str(Path.home())

    def _move_selected_to_folder(self, paths: Optional[list[str]] = None) -> None:
        targets = paths if paths is not None else [str(p) for p in self.active_pane().selected_paths()]
        if not targets:
            return
        targets = self._maybe_expand_live_photos(targets)
        dest = QFileDialog.getExistingDirectory(
            self, f"Move {len(targets)} item(s) to Folder", self._smart_dest_dir(targets)
        )
        if not dest:
            return
        self._handle_files_dropped(targets, dest, int(Qt.DropAction.MoveAction.value))

    def _copy_selected_to_folder(self, paths: Optional[list[str]] = None) -> None:
        targets = paths if paths is not None else [str(p) for p in self.active_pane().selected_paths()]
        if not targets:
            return
        targets = self._maybe_expand_live_photos(targets)
        dest = QFileDialog.getExistingDirectory(
            self, f"Copy {len(targets)} item(s) to Folder", self._smart_dest_dir(targets)
        )
        if not dest:
            return
        self._handle_files_dropped(targets, dest, int(Qt.DropAction.CopyAction.value))

    def _delete_paths_list(self, paths: list[str], permanent: bool = False) -> None:
        if not paths:
            return
        on_device = any(is_device_or_fuse_mount(p) for p in paths)
        eff_perm = permanent or on_device
        total_bytes = 0
        for p in paths:
            try:
                if os.path.isfile(p):
                    total_bytes += os.path.getsize(p)
            except OSError:
                pass
        sample = "\n".join(f"  • {Path(p).name}" for p in paths[:5])
        if len(paths) > 5:
            sample += f"\n  … and {len(paths) - 5} more"
        if on_device and not permanent:
            verb = "Delete from Device (Permanent)"
            prompt = (
                f"iPhone / removable device storage does not support Trash.\n"
                f"Permanently delete {len(paths)} item(s) ({format_size(total_bytes)})?\n\n{sample}"
            )
        elif eff_perm:
            verb = "PERMANENTLY DELETE"
            prompt = f"Permanently delete {len(paths)} item(s) ({format_size(total_bytes)})?\n\n{sample}"
        else:
            verb = "Move to Trash"
            prompt = f"Move {len(paths)} item(s) ({format_size(total_bytes)}) to Trash?\n\n{sample}"

        ans = QMessageBox.question(
            self,
            verb,
            prompt,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        if self.bridge.is_available():
            try:
                self.bridge.call("clean.trash", {"paths": paths, "permanent": eff_perm})
                self.active_pane().refresh()
                self.statusBar().showMessage(f"{verb}: {len(paths)} item(s)", 3000)
                return
            except Exception as exc:
                if not eff_perm:
                    fb = QMessageBox.question(
                        self,
                        "Trash Failed",
                        f"Could not move items to Trash:\n{exc}\n\nPermanently delete instead?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    )
                    if fb == QMessageBox.StandardButton.Yes:
                        self._delete_paths_list(paths, permanent=True)
                    return
                QMessageBox.warning(self, verb, str(exc))
                return

        removed = 0
        for p in paths:
            try:
                if eff_perm:
                    if os.path.isdir(p) and not os.path.islink(p):
                        shutil.rmtree(p)
                    else:
                        os.unlink(p)
                    removed += 1
                elif move_to_trash(Path(p)):
                    removed += 1
            except OSError as exc:
                QMessageBox.warning(self, verb, f"{Path(p).name}: {exc}")
        if removed:
            self.active_pane().refresh()
            self.statusBar().showMessage(f"{verb}: {removed} item(s)", 3000)

    def _delete_selected(self, permanent: bool = False) -> None:
        paths = [str(p) for p in self.active_pane().selected_paths()]
        if paths:
            paths = self._maybe_expand_live_photos(paths)
        self._delete_paths_list(paths, permanent=permanent)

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
            if action in ("reveal", "open"):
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
            elif action == "open_tab":
                raw_p = str(msg.get("path") or "").strip()
                if raw_p:
                    target = Path(raw_p).expanduser()
                    if target.is_dir() and str(target.resolve()) != self.active_pane().current_dir:
                        self.active_pane().add_tab(target)
                    elif target.parent.is_dir():
                        self.active_pane().navigate(target.parent)
                if self.isMinimized():
                    self.showNormal()
                self.raise_()
                self.activateWindow()
            elif action == "focus":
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
            ("Pictures", "folder-pictures", str(Path.home() / "Pictures")),
            ("Videos", "folder-videos", str(Path.home() / "Videos")),
        ]
        if supports_browsable_trash():
            defaults.append(("Trash", "user-trash", str(trash_files_dir())))
        seen: set[str] = set()
        for label, icon_name, raw in defaults:
            if label == "Trash" or Path(raw).is_dir():
                if label == "Trash":
                    try:
                        Path(raw).mkdir(parents=True, exist_ok=True)
                    except OSError:
                        continue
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

    def _refresh_devices_async(self) -> None:
        if self._device_scan_in_flight:
            return
        self._device_scan_in_flight = True

        def _worker() -> None:
            try:
                devs = discover_all_devices()
            except Exception:
                devs = []
            finally:
                self._device_scan_in_flight = False
            try:
                self.devices_refreshed.emit(devs)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_devices_refreshed(self, devs: list) -> None:
        self.devices_list.clear()
        for dev in devs:
            icon_name = (
                "phone"
                if dev.kind == "iphone"
                else ("camera-photo" if dev.kind == "camera" else "drive-removable-media")
            )
            ic = QIcon.fromTheme(icon_name)
            if ic.isNull():
                ic = QIcon.fromTheme("drive-removable-media")
            suffix = "" if dev.mounted else " (Click to mount)"
            it = QListWidgetItem(ic, f"{dev.name}{suffix}")
            it.setData(Qt.ItemDataRole.UserRole, dev)
            it.setToolTip(dev.mount_point or dev.kio_url or dev.udid or dev.name)
            self.devices_list.addItem(it)

    def _on_device_item_clicked(self, item: QListWidgetItem) -> None:
        dev = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(dev, DeviceEntry):
            return
        if dev.mounted and dev.mount_point and Path(dev.mount_point).is_dir():
            if dev.kind == "iphone":
                dest = find_best_photo_dir(dev.mount_point)
                self.active_pane().set_view_mode("icons", refresh_now=False)
                self.active_pane().navigate(dest)
            else:
                self.active_pane().navigate(dev.mount_point)
            return

        self.statusBar().showMessage(f"Mounting {dev.name}…")

        def _mount_bg() -> None:
            mp, err = mount_device(dev)
            try:
                self.device_mount_done.emit(dev, mp or "", err or "")
            except RuntimeError:
                pass

        threading.Thread(target=_mount_bg, daemon=True).start()

    def _on_device_mount_done(self, dev: DeviceEntry, mp: str, err: str) -> None:
        self._refresh_devices_async()
        if not mp:
            QMessageBox.information(self, f"Connect {dev.name}", err or f"Could not mount {dev.name}.")
            self.statusBar().showMessage(f"Failed to mount {dev.name}", 4000)
            return
        dest = find_best_photo_dir(mp) if dev.kind == "iphone" else Path(mp)
        if dev.kind == "iphone":
            self._set_active_view_mode("icons")
            if self.zoom_slider.value() < 128:
                self._set_icon_zoom_all(128)
        self.active_pane().navigate(dest)
        self.statusBar().showMessage(f"Connected {dev.name} → {dest}", 4500)

    def _devices_context_menu(self, pos) -> None:
        it = self.devices_list.itemAt(pos)
        if it is None:
            return
        dev = it.data(Qt.ItemDataRole.UserRole)
        if not isinstance(dev, DeviceEntry):
            return
        menu = QMenu(self)
        act_photos = menu.addAction(QIcon.fromTheme("view-list-icons"), "Open Photos (Icon Grid)")
        act_root = menu.addAction(QIcon.fromTheme("folder-open"), "Open Root Folder")
        act_eject = menu.addAction(QIcon.fromTheme("media-eject"), "Unmount / Eject") if dev.mounted else None
        chosen = menu.exec(self.devices_list.mapToGlobal(pos))
        if chosen == act_photos:
            self._on_device_item_clicked(it)
        elif chosen == act_root and dev.mounted and dev.mount_point:
            self.active_pane().navigate(dev.mount_point)
        elif act_eject is not None and chosen == act_eject:
            ok, msg = unmount_device(dev)
            self.statusBar().showMessage(msg, 4500)
            if not ok:
                QMessageBox.warning(self, "Unmount Device", msg)
            self._refresh_devices_async()

    def _eject_device_by_path(self, current_path: str) -> None:
        for i in range(self.devices_list.count()):
            dev = self.devices_list.item(i).data(Qt.ItemDataRole.UserRole)
            if isinstance(dev, DeviceEntry) and dev.mount_point and current_path.startswith(dev.mount_point):
                ok, msg = unmount_device(dev)
                self.statusBar().showMessage(msg, 4500)
                if not ok:
                    QMessageBox.warning(self, "Eject Device", msg)
                elif current_path.startswith(dev.mount_point):
                    self.active_pane().navigate(Path.home())
                self._refresh_devices_async()
                return
        self.statusBar().showMessage("No ejectable device matched the current folder.", 3000)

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

    def _ensure_folder_tree_loaded(self) -> None:
        if self.fs_tree_model is not None:
            return
        mdl = QFileSystemModel(self)
        mdl.setFilter(QDir.Filter.Dirs | QDir.Filter.NoDotAndDotDot)
        mdl.setRootPath(str(Path.home()))
        self.fs_tree_model = mdl
        self.folder_tree.setModel(mdl)
        self.folder_tree.setRootIndex(mdl.index(str(Path.home())))
        for col in (1, 2, 3):
            self.folder_tree.setColumnHidden(col, True)
        self.folder_tree.clicked.connect(
            lambda idx: self.active_pane().navigate(self.fs_tree_model.filePath(idx))
            if self.fs_tree_model is not None
            else None
        )

    def _toggle_folder_tree(self) -> None:
        vis = not self.folder_tree.isVisible()
        if vis:
            self._ensure_folder_tree_loaded()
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
            self._devices_timer.stop()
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
        elif not arg.startswith("-") and start is None:
            if os.path.isdir(arg):
                start = Path(arg)
            elif arg.startswith(("afc://", "mtp://", "camera://")):
                mp, _err = mount_kio_url(arg)
                if mp and os.path.isdir(mp):
                    start = find_best_photo_dir(mp) if arg.startswith("afc://") else Path(mp)
        i += 1
    return start, last_dir_path


def has_new_window_flag(argv: list[str]) -> bool:
    return "--new-window" in argv


def main() -> int:
    from native_style import configure_platform_env, polish_kde_hig_window

    configure_platform_env()
    start, last_dir_path = parse_cli_args(sys.argv[1:])
    # Single-instance fast path: reuse running AgyFiles (<30 ms) unless --new-window or --last-dir-path
    if not has_new_window_flag(sys.argv[1:]) and last_dir_path is None:
        try:
            from agy_ipc import AGYFILES_IPC, send_ipc

            payload = {"action": "open_tab", "path": str(start) if start else ""}
            if send_ipc(AGYFILES_IPC, payload):
                return 0
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("agyfiles")
    app.setDesktopFileName("agyfiles")
    win = AgyFilesWindow(start, last_dir_path=last_dir_path)
    polish_kde_hig_window(win)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
