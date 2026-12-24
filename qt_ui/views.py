"""Dolphin-grade navigation & virtualized views for AgyFiles (BreadcrumbBar, DirModel, MillerColumnsView, Virtual Archives)."""

from __future__ import annotations

import os
import re
import stat
import tarfile
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import (
    QAbstractItemModel,
    QFileInfo,
    QMimeData,
    QModelIndex,
    QObject,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QIcon, QImage, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileIconProvider,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QListView,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

ARCHIVE_SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}


def natural_key(text: str) -> list:
    return [int(c) if c.isdigit() else c.lower() for c in re.split(r"(\d+)", text)]


def format_size(size: int) -> str:
    val = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{int(val)} B" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def is_archive_file(path: Path) -> bool:
    return path.name.lower().endswith(ARCHIVE_SUFFIXES)


def is_virtual_archive_path(raw: str) -> bool:
    return raw.startswith("archive://") and "!" in raw


def make_virtual_archive_path(archive_path: Path, inner: str = "") -> str:
    clean_inner = inner.strip("/")
    base = f"archive://{archive_path.resolve()}!"
    return f"{base}/{clean_inner}" if clean_inner else f"{base}/"


def parse_virtual_archive_path(raw: str) -> tuple[Path, str]:
    body = raw[len("archive://") :]
    arch_str, inner = body.split("!", 1)
    return Path(arch_str), inner.strip("/")


def parent_of_virtual_archive(raw: str) -> str:
    arch_path, inner = parse_virtual_archive_path(raw)
    if not inner:
        return str(arch_path.parent)
    if "/" in inner:
        parent_inner = inner.rsplit("/", 1)[0]
        return make_virtual_archive_path(arch_path, parent_inner)
    return make_virtual_archive_path(arch_path, "")


@dataclass
class DirEntryData:
    name: str
    path_str: str
    is_dir: bool
    size: int
    modified_ts: float
    modified_str: str
    kind: str
    perms: str
    git_badge: str = ""
    is_virtual: bool = False


def list_archive_dir(
    archive_path: Path, inner_dir: str, show_hidden: bool = False
) -> list[DirEntryData]:
    prefix = inner_dir.strip("/")
    prefix_slash = f"{prefix}/" if prefix else ""
    seen_dirs: set[str] = set()
    entries: list[DirEntryData] = []
    seen_files: set[str] = set()

    def _add_member(raw_name: str, is_dir_flag: bool, size: int, mtime: float) -> None:
        clean = raw_name.lstrip("./").rstrip("/")
        if not clean:
            return
        if prefix_slash:
            if not clean.startswith(prefix_slash):
                return
            rel = clean[len(prefix_slash) :]
        else:
            rel = clean
        if not rel:
            return
        if "/" in rel:
            child_dir = rel.split("/", 1)[0]
            if not show_hidden and child_dir.startswith("."):
                return
            if child_dir not in seen_dirs:
                seen_dirs.add(child_dir)
                child_inner = f"{prefix_slash}{child_dir}"
                entries.append(
                    DirEntryData(
                        name=child_dir,
                        path_str=make_virtual_archive_path(archive_path, child_inner),
                        is_dir=True,
                        size=0,
                        modified_ts=mtime,
                        modified_str="—",
                        kind="Folder",
                        perms="drwxr-xr-x",
                        is_virtual=True,
                    )
                )
            return

        if not show_hidden and rel.startswith("."):
            return
        if is_dir_flag:
            if rel not in seen_dirs:
                seen_dirs.add(rel)
                child_inner = f"{prefix_slash}{rel}"
                entries.append(
                    DirEntryData(
                        name=rel,
                        path_str=make_virtual_archive_path(archive_path, child_inner),
                        is_dir=True,
                        size=0,
                        modified_ts=mtime,
                        modified_str="—",
                        kind="Folder",
                        perms="drwxr-xr-x",
                        is_virtual=True,
                    )
                )
        elif rel not in seen_files and rel not in seen_dirs:
            seen_files.add(rel)
            child_inner = f"{prefix_slash}{rel}"
            ext = Path(rel).suffix.lstrip(".").upper() or "File"
            mstr = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M") if mtime > 0 else "—"
            entries.append(
                DirEntryData(
                    name=rel,
                    path_str=make_virtual_archive_path(archive_path, child_inner),
                    is_dir=False,
                    size=size,
                    modified_ts=mtime,
                    modified_str=mstr,
                    kind=ext,
                    perms="-rw-r--r--",
                    is_virtual=True,
                )
            )

    low = archive_path.name.lower()
    if low.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                try:
                    dt = datetime(*info.date_time).timestamp()
                except Exception:
                    dt = 0.0
                _add_member(info.filename, info.is_dir(), info.file_size, dt)
    else:
        with tarfile.open(archive_path, "r:*") as tf:
            for member in tf.getmembers():
                _add_member(member.name, member.isdir(), member.size, float(member.mtime))

    return entries


def read_archive_member_bytes(
    archive_path: Path, inner_path: str, max_bytes: int = 2_000_000
) -> bytes:
    target = inner_path.strip("/").lstrip("./")
    low = archive_path.name.lower()
    if low.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for name in zf.namelist():
                if name.strip("/").lstrip("./") == target:
                    with zf.open(name, "r") as fh:
                        return fh.read(max_bytes)
            raise FileNotFoundError(f"Archive member not found: {target}")
    with tarfile.open(archive_path, "r:*") as tf:
        for member in tf.getmembers():
            if member.name.strip("/").lstrip("./") == target:
                fh = tf.extractfile(member)
                if fh is None:
                    raise IsADirectoryError(target)
                return fh.read(max_bytes)
        raise FileNotFoundError(f"Archive member not found: {target}")


def extract_archive_members(
    archive_path: Path, inner_paths: list[str], dest_dir: Path
) -> int:
    """Safely extract selected virtual member paths (files or subdirs) into dest_dir."""
    dest_root = dest_dir.resolve()
    targets = [p.strip("/").lstrip("./") for p in inner_paths if p.strip("/")]
    extracted = 0

    def _safe_dest(rel: str) -> Optional[Path]:
        clean = os.path.normpath(rel).lstrip("/\\")
        if clean.startswith("..") or clean == ".":
            return None
        out = (dest_root / clean).resolve()
        if out != dest_root and dest_root not in out.parents:
            return None
        return out

    def _matches(member_clean: str) -> bool:
        if not targets:
            return True
        return any(member_clean == t or member_clean.startswith(t + "/") for t in targets)

    low = archive_path.name.lower()
    if low.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                clean = info.filename.strip("/").lstrip("./")
                if not clean or not _matches(clean):
                    continue
                out = _safe_dest(clean)
                if out is None:
                    continue
                if info.is_dir():
                    out.mkdir(parents=True, exist_ok=True)
                else:
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src_f, open(out, "wb") as dst_f:
                        dst_f.write(src_f.read())
                    extracted += 1
    else:
        with tarfile.open(archive_path, "r:*") as tf:
            for member in tf.getmembers():
                clean = member.name.strip("/").lstrip("./")
                if not clean or not _matches(clean):
                    continue
                out = _safe_dest(clean)
                if out is None:
                    continue
                if member.isdir():
                    out.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    fh = tf.extractfile(member)
                    if fh is not None:
                        out.parent.mkdir(parents=True, exist_ok=True)
                        with open(out, "wb") as dst_f:
                            dst_f.write(fh.read())
                        extracted += 1
    return extracted


class _ThumbSignal(QObject):
    ready = pyqtSignal(str, QIcon)


class _ThumbTask(QRunnable):
    def __init__(
        self,
        path_str: str,
        size: int,
        thumb_fn: Optional[Callable[[str, int], Optional[str]]],
        signal_obj: _ThumbSignal,
    ) -> None:
        super().__init__()
        self.path_str = path_str
        self.size = size
        self.thumb_fn = thumb_fn
        self.signal_obj = signal_obj

    def run(self) -> None:
        try:
            img_path = self.path_str
            if self.thumb_fn is not None:
                generated = self.thumb_fn(self.path_str, self.size)
                if generated and Path(generated).is_file():
                    img_path = generated
            img = QImage(img_path)
            if not img.isNull():
                scaled = img.scaled(
                    self.size,
                    self.size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                pix = QPixmap.fromImage(scaled)
                if not pix.isNull():
                    self.signal_obj.ready.emit(self.path_str, QIcon(pix))
        except Exception:
            pass


class DirModel(QAbstractItemModel):
    """Virtualized QAbstractItemModel backing Details, Compact, Icon Grid, and Miller Columns."""

    files_dropped = pyqtSignal(list, str, int)
    HEADERS = ["Name", "Size", "Type", "Modified", "Permissions", "Git"]

    def __init__(
        self,
        icon_provider: QFileIconProvider,
        parent: Optional[QObject] = None,
        thumb_fn: Optional[Callable[[str, int], Optional[str]]] = None,
    ) -> None:
        super().__init__(parent)
        self.icon_provider = icon_provider
        self.thumb_fn = thumb_fn
        self.current_path: str = ""
        self.entries: list[DirEntryData] = []
        self._thumbs: dict[str, QIcon] = {}
        self._pending_thumbs: set[str] = set()
        self._enable_thumbs = False
        self._sort_col = 0
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._thumb_sig = _ThumbSignal(self)
        self._thumb_sig.ready.connect(self._on_thumb_ready)

    def set_thumbnails_enabled(self, enabled: bool) -> None:
        self._enable_thumbs = enabled
        if enabled:
            self._schedule_thumbs()

    def _on_thumb_ready(self, path_str: str, icon: QIcon) -> None:
        self._thumbs[path_str] = icon
        self._pending_thumbs.discard(path_str)
        for row, entry in enumerate(self.entries):
            if entry.path_str == path_str:
                idx = self.index(row, 0)
                self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])
                break

    def _schedule_thumbs(self) -> None:
        if not self._enable_thumbs:
            return
        pool = QThreadPool.globalInstance()
        for entry in self.entries[:250]:
            if entry.is_dir or entry.is_virtual:
                continue
            ext = Path(entry.name).suffix.lower()
            if ext in IMAGE_EXTS and entry.path_str not in self._thumbs and entry.path_str not in self._pending_thumbs:
                self._pending_thumbs.add(entry.path_str)
                pool.start(_ThumbTask(entry.path_str, 64, self.thumb_fn, self._thumb_sig))

    def load_directory(
        self,
        raw_path: str,
        show_hidden: bool = False,
        filter_text: str = "",
        git_statuses: Optional[dict[str, str]] = None,
    ) -> None:
        self.beginResetModel()
        self.current_path = raw_path
        self.entries = []
        flt = filter_text.strip().lower()
        git_map = git_statuses or {}

        items: list[DirEntryData] = []
        if is_virtual_archive_path(raw_path):
            arch_path, inner = parse_virtual_archive_path(raw_path)
            try:
                items = list_archive_dir(arch_path, inner, show_hidden=show_hidden)
            except Exception:
                items = []
        else:
            p = Path(raw_path)
            try:
                raw_entries = list(p.iterdir())
            except OSError:
                raw_entries = []
            for entry in raw_entries:
                name = entry.name
                if not show_hidden and name.startswith("."):
                    continue
                try:
                    is_dir = entry.is_dir()
                    st = entry.stat()
                    sz = 0 if is_dir else st.st_size
                    mts = st.st_mtime
                    mstr = datetime.fromtimestamp(mts).strftime("%Y-%m-%d %H:%M")
                    perms = stat.filemode(st.st_mode)
                except OSError:
                    is_dir = entry.is_dir()
                    sz, mts, mstr, perms = 0, 0.0, "—", "—"
                kind = "Folder" if is_dir else (entry.suffix.lstrip(".").upper() or "File")
                if not is_dir and is_archive_file(entry):
                    kind = f"Archive ({kind})"
                full_str = str(entry)
                badge = git_map.get(full_str, "")
                if is_dir and not badge:
                    prefix = full_str.rstrip("/") + "/"
                    if any(k.startswith(prefix) for k in git_map):
                        badge = "*"
                items.append(
                    DirEntryData(
                        name=name,
                        path_str=full_str,
                        is_dir=is_dir,
                        size=sz,
                        modified_ts=mts,
                        modified_str=mstr,
                        kind=kind,
                        perms=perms,
                        git_badge=badge,
                        is_virtual=False,
                    )
                )

        self._all_entries = list(items)
        if flt:
            self.entries = [e for e in self._all_entries if flt in e.name.lower()]
        else:
            self.entries = list(self._all_entries)
        self._apply_sort()
        self.endResetModel()
        self._schedule_thumbs()

    def set_filter_text(self, filter_text: str) -> None:
        """Filter already-loaded directory entries in memory (zero disk I/O)."""
        flt = filter_text.strip().lower()
        base = getattr(self, "_all_entries", self.entries)
        self.beginResetModel()
        self.entries = [e for e in base if not flt or flt in e.name.lower()]
        self._apply_sort()
        self.endResetModel()

    def _apply_sort(self) -> None:
        reverse = self._sort_order == Qt.SortOrder.DescendingOrder
        col = self._sort_col

        def _key(e: DirEntryData):
            if col == 1:
                primary = e.size
            elif col == 2:
                primary = e.kind.lower()
            elif col == 3:
                primary = e.modified_ts
            elif col == 4:
                primary = e.perms
            elif col == 5:
                primary = e.git_badge
            else:
                primary = natural_key(e.name)
            return primary

        dirs = [e for e in self.entries if e.is_dir]
        files = [e for e in self.entries if not e.is_dir]
        dirs.sort(key=_key, reverse=reverse)
        files.sort(key=_key, reverse=reverse)
        self.entries = dirs + files

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        self.layoutAboutToBeChanged.emit()
        self._sort_col = column
        self._sort_order = order
        self._apply_sort()
        self.layoutChanged.emit()

    def entry_at(self, row: int) -> Optional[DirEntryData]:
        if 0 <= row < len(self.entries):
            return self.entries[row]
        return None

    def row_for_name(self, name: str) -> int:
        for idx, e in enumerate(self.entries):
            if e.name == name:
                return idx
        return -1

    def set_dir_size(self, dpath: str | Path, size: int) -> None:
        target = str(dpath)
        for idx, e in enumerate(self.entries):
            if str(e.path_str) == target:
                e.size = size
                tl = self.index(idx, 1)
                self.dataChanged.emit(tl, tl, [Qt.ItemDataRole.DisplayRole])
                break

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self.entries)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self.HEADERS)

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:
        if parent.isValid() or row < 0 or row >= len(self.entries) or column < 0 or column >= len(self.HEADERS):
            return QModelIndex()
        return self.createIndex(row, column)

    def parent(self, child: QModelIndex = QModelIndex()) -> QModelIndex:
        return QModelIndex()

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        entry = self.entry_at(index.row())
        if entry is None:
            return None
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return entry.name
            if col == 1:
                if entry.is_dir:
                    return format_size(entry.size) if entry.size > 0 else "—"
                return format_size(entry.size)
            if col == 2:
                return entry.kind
            if col == 3:
                return entry.modified_str
            if col == 4:
                return entry.perms
            if col == 5:
                return entry.git_badge
        elif role == Qt.ItemDataRole.DecorationRole and col == 0:
            if self._enable_thumbs and entry.path_str in self._thumbs:
                return self._thumbs[entry.path_str]
            if entry.is_virtual:
                return QIcon.fromTheme("folder" if entry.is_dir else "text-x-generic")
            return self.icon_provider.icon(QFileInfo(entry.path_str))
        elif role == Qt.ItemDataRole.UserRole:
            return entry.path_str
        elif role == Qt.ItemDataRole.ForegroundRole and col == 5 and entry.git_badge:
            badge_colors = {
                "M": "#e5a50a",
                "A": "#2ec27e",
                "?": "#62a0ea",
                "D": "#e01b24",
                "R": "#c061cb",
                "!": "#ff7800",
                "*": "#9a9996",
            }
            if entry.git_badge in badge_colors:
                return QColor(badge_colors[entry.git_badge])
        elif role == Qt.ItemDataRole.ToolTipRole:
            return f"{entry.path_str}\n{entry.kind} • {format_size(entry.size) if not entry.is_dir else 'Folder'}"
        return None

    # ---- Drag & Drop ----
    def supportedDropActions(self) -> Qt.DropAction:
        return Qt.DropAction.CopyAction | Qt.DropAction.MoveAction

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        base = super().flags(index)
        if not index.isValid():
            return base | Qt.ItemFlag.ItemIsDropEnabled
        entry = self.entry_at(index.row())
        if entry is None:
            return base
        if not entry.is_virtual:
            base |= Qt.ItemFlag.ItemIsDragEnabled
            if entry.is_dir:
                base |= Qt.ItemFlag.ItemIsDropEnabled
        return base

    def mimeTypes(self) -> list[str]:
        return ["text/uri-list"]

    def mimeData(self, indexes: list[QModelIndex]) -> QMimeData:
        mime = QMimeData()
        urls: list[QUrl] = []
        seen_rows: set[int] = set()
        for idx in indexes:
            if not idx.isValid() or idx.row() in seen_rows:
                continue
            seen_rows.add(idx.row())
            entry = self.entry_at(idx.row())
            if entry and not entry.is_virtual:
                urls.append(QUrl.fromLocalFile(entry.path_str))
        mime.setUrls(urls)
        return mime

    def dropMimeData(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex,
    ) -> bool:
        if action == Qt.DropAction.IgnoreAction or not data.hasUrls():
            return False
        if is_virtual_archive_path(self.current_path):
            return False

        dest_dir = self.current_path
        if parent.isValid():
            target = self.entry_at(parent.row())
            if target and target.is_dir and not target.is_virtual:
                dest_dir = target.path_str

        sources: list[str] = []
        for url in data.urls():
            if url.isLocalFile():
                local = url.toLocalFile()
                if local:
                    sources.append(local)
        if not sources:
            return False

        act_int = int(Qt.DropAction.MoveAction.value if action == Qt.DropAction.MoveAction else Qt.DropAction.CopyAction.value)
        self.files_dropped.emit(sources, dest_dir, act_int)
        return True


class BreadcrumbBar(QWidget):
    """Dolphin KUrlNavigator-style clickable breadcrumb bar with '>' subdir dropdowns and Ctrl+L edit mode."""

    path_requested = pyqtSignal(str)

    def __init__(self, get_hidden: Callable[[], bool], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.get_hidden = get_hidden
        self._current_path = ""
        self._editing = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        self.crumbs_scroll = QScrollArea()
        self.crumbs_scroll.setWidgetResizable(True)
        self.crumbs_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.crumbs_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.crumbs_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.crumbs_scroll.setMaximumHeight(30)

        self.segments_widget = QWidget()
        self.segments_layout = QHBoxLayout(self.segments_widget)
        self.segments_layout.setContentsMargins(0, 0, 0, 0)
        self.segments_layout.setSpacing(1)
        self.crumbs_scroll.setWidget(self.segments_widget)

        self.path_edit = QLineEdit()
        self.path_edit.hide()
        self.path_edit.returnPressed.connect(self._commit_edit)

        self.btn_toggle_edit = QToolButton()
        self.btn_toggle_edit.setIcon(QIcon.fromTheme("edit-rename"))
        self.btn_toggle_edit.setToolTip("Edit location path (Ctrl+L)")
        self.btn_toggle_edit.setAutoRaise(True)
        self.btn_toggle_edit.clicked.connect(self.toggle_edit)

        layout.addWidget(self.crumbs_scroll, 1)
        layout.addWidget(self.path_edit, 1)
        layout.addWidget(self.btn_toggle_edit)

    def keyPressEvent(self, event) -> None:
        if self._editing and event.key() == Qt.Key.Key_Escape:
            self.set_editing(False)
            event.accept()
            return
        super().keyPressEvent(event)

    def start_edit(self) -> None:
        self.set_editing(True)

    def toggle_edit(self) -> None:
        self.set_editing(not self._editing)

    def set_editing(self, editing: bool) -> None:
        self._editing = editing
        self.crumbs_scroll.setVisible(not editing)
        self.path_edit.setVisible(editing)
        if editing:
            self.path_edit.setText(self._current_path)
            self.path_edit.setFocus()
            self.path_edit.selectAll()

    def _commit_edit(self) -> None:
        text = self.path_edit.text().strip()
        self.set_editing(False)
        if text:
            self.path_requested.emit(text)

    def _clear_segments(self) -> None:
        while self.segments_layout.count():
            item = self.segments_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _build_segments(self, raw_path: str) -> list[tuple[str, str]]:
        if is_virtual_archive_path(raw_path):
            arch_path, inner = parse_virtual_archive_path(raw_path)
            segs = self._build_segments(str(arch_path))
            segs.append((f"{arch_path.name}!", make_virtual_archive_path(arch_path, "")))
            if inner:
                accum = ""
                for part in inner.split("/"):
                    accum = f"{accum}/{part}" if accum else part
                    segs.append((part, make_virtual_archive_path(arch_path, accum)))
            return segs

        p = Path(raw_path)
        parts = p.parts
        if not parts:
            return [(raw_path, raw_path)]
        segs: list[tuple[str, str]] = []
        acc = Path(parts[0])
        segs.append((parts[0] if parts[0] != "/" else "/", str(acc)))
        for part in parts[1:]:
            acc = acc / part
            segs.append((part, str(acc)))
        return segs

    def _list_subdirs_for_target(self, target: str) -> list[tuple[str, str]]:
        show_hidden = self.get_hidden()
        if is_virtual_archive_path(target):
            arch_path, inner = parse_virtual_archive_path(target)
            try:
                entries = list_archive_dir(arch_path, inner, show_hidden=show_hidden)
                return [(e.name, e.path_str) for e in entries if e.is_dir]
            except Exception:
                return []
        p = Path(target)
        try:
            dirs = [
                d
                for d in p.iterdir()
                if d.is_dir() and (show_hidden or not d.name.startswith("."))
            ]
            dirs.sort(key=lambda d: natural_key(d.name))
            return [(d.name, str(d)) for d in dirs[:60]]
        except OSError:
            return []

    def _open_subdir_menu(self, btn: QToolButton, target: str) -> None:
        menu = QMenu(self)
        subdirs = self._list_subdirs_for_target(target)
        if not subdirs:
            act = menu.addAction("(No subfolders)")
            act.setEnabled(False)
        else:
            for name, full in subdirs:
                act = menu.addAction(QIcon.fromTheme("folder"), name)
                act.triggered.connect(lambda _=False, dest=full: self.path_requested.emit(dest))
        menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))

    def set_path(self, raw_path: str) -> None:
        self._current_path = raw_path
        self.path_edit.setText(raw_path)
        self._clear_segments()
        segs = self._build_segments(raw_path)
        for idx, (label, target) in enumerate(segs):
            btn = QToolButton()
            btn.setText(label)
            btn.setAutoRaise(True)
            if idx == len(segs) - 1:
                f = btn.font()
                f.setBold(True)
                btn.setFont(f)
            btn.clicked.connect(lambda _=False, dest=target: self.path_requested.emit(dest))
            self.segments_layout.addWidget(btn)

            sep = QToolButton()
            sep.setText("›")
            sep.setAutoRaise(True)
            sep.setMaximumWidth(18)
            sep.setToolTip(f"Subfolders of {label}")
            sep.clicked.connect(lambda _=False, b=sep, dest=target: self._open_subdir_menu(b, dest))
            self.segments_layout.addWidget(sep)

        self.segments_layout.addStretch(1)


class MillerColumnsView(QWidget):
    """Horizontal cascading Miller Columns browser backed by DirModel."""

    selection_changed = pyqtSignal(str)
    directory_changed = pyqtSignal(str)
    file_activated = pyqtSignal(str)
    context_menu_requested = pyqtSignal(object, str)

    def __init__(
        self,
        icon_provider: QFileIconProvider,
        get_hidden: Callable[[], bool],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.icon_provider = icon_provider
        self.get_hidden = get_hidden
        self._columns: list[tuple[str, QListView, DirModel]] = []
        self._current_dir = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.container = QWidget()
        self.hbox = QHBoxLayout(self.container)
        self.hbox.setContentsMargins(2, 2, 2, 2)
        self.hbox.setSpacing(2)
        self.hbox.addStretch(1)
        self.scroll.setWidget(self.container)
        outer.addWidget(self.scroll)

    def column_count(self) -> int:
        return len(self._columns)

    def _clear_columns_from(self, idx: int) -> None:
        while len(self._columns) > idx:
            _path, lv, _mdl = self._columns.pop()
            self.hbox.removeWidget(lv)
            lv.deleteLater()

    def _build_chain(self, target_raw: str) -> list[str]:
        if is_virtual_archive_path(target_raw):
            arch_path, inner = parse_virtual_archive_path(target_raw)
            chain = [str(arch_path.parent), make_virtual_archive_path(arch_path, "")]
            if inner:
                acc = ""
                for part in inner.split("/"):
                    acc = f"{acc}/{part}" if acc else part
                    chain.append(make_virtual_archive_path(arch_path, acc))
            return chain[-4:]

        p = Path(target_raw).resolve()
        chain = [str(p)]
        cur = p
        for _ in range(3):
            if cur.parent == cur:
                break
            cur = cur.parent
            chain.append(str(cur))
        chain.reverse()
        return chain

    def set_directory(self, raw_path: str, filter_text: str = "", git_statuses: Optional[dict[str, str]] = None) -> None:
        self._current_dir = raw_path
        chain = self._build_chain(raw_path)
        self._clear_columns_from(0)

        # Remove trailing stretch before adding columns
        if self.hbox.count() > 0:
            last = self.hbox.takeAt(self.hbox.count() - 1)
            del last

        for col_idx, dir_str in enumerate(chain):
            mdl = DirModel(self.icon_provider, self)
            mdl.load_directory(
                dir_str,
                show_hidden=self.get_hidden(),
                filter_text=filter_text if col_idx == len(chain) - 1 else "",
                git_statuses=git_statuses if col_idx == len(chain) - 1 else None,
            )
            lv = QListView()
            lv.setModel(mdl)
            lv.setModelColumn(0)
            lv.setMinimumWidth(200)
            lv.setMaximumWidth(280)
            lv.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            lv.setAlternatingRowColors(True)
            lv.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
            lv.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            lv.customContextMenuRequested.connect(
                lambda pos, view=lv, m=mdl: self._on_context(view, m, pos)
            )
            lv.clicked.connect(lambda index, c=col_idx, m=mdl: self._on_clicked(c, m, index))
            lv.doubleClicked.connect(lambda index, m=mdl: self._on_double_clicked(m, index))
            lv.selectionModel().currentChanged.connect(
                lambda cur, _prev, m=mdl: self._on_current_changed(m, cur)
            )
            self.hbox.addWidget(lv)
            self._columns.append((dir_str, lv, mdl))

            # Highlight child folder in parent column
            if col_idx + 1 < len(chain):
                next_name = Path(chain[col_idx + 1]).name
                if is_virtual_archive_path(chain[col_idx + 1]):
                    arch_p, inner = parse_virtual_archive_path(chain[col_idx + 1])
                    next_name = inner.split("/")[-1] if inner else arch_p.name
                row = mdl.row_for_name(next_name)
                if row >= 0:
                    lv.setCurrentIndex(mdl.index(row, 0))

        self.hbox.addStretch(1)
        if self._columns:
            self.scroll.ensureWidgetVisible(self._columns[-1][1])

    def _on_current_changed(self, mdl: DirModel, index: QModelIndex) -> None:
        if not index.isValid():
            return
        entry = mdl.entry_at(index.row())
        if entry:
            self.selection_changed.emit(entry.path_str)

    def _on_clicked(self, col_idx: int, mdl: DirModel, index: QModelIndex) -> None:
        entry = mdl.entry_at(index.row())
        if entry is None:
            return
        self.selection_changed.emit(entry.path_str)
        if entry.is_dir:
            self.directory_changed.emit(entry.path_str)
        elif not entry.is_virtual and is_archive_file(Path(entry.path_str)):
            # Single click selects; double click opens virtual archive
            pass

    def _on_double_clicked(self, mdl: DirModel, index: QModelIndex) -> None:
        entry = mdl.entry_at(index.row())
        if entry is None:
            return
        if entry.is_dir:
            self.directory_changed.emit(entry.path_str)
        elif not entry.is_virtual and is_archive_file(Path(entry.path_str)):
            self.directory_changed.emit(make_virtual_archive_path(Path(entry.path_str)))
        else:
            self.file_activated.emit(entry.path_str)

    def _on_context(self, view: QListView, mdl: DirModel, pos) -> None:
        idx = view.indexAt(pos)
        if not idx.isValid():
            return
        entry = mdl.entry_at(idx.row())
        if entry:
            self.context_menu_requested.emit(view.viewport().mapToGlobal(pos), entry.path_str)

    def selected_paths(self) -> list[str]:
        if not self._columns:
            return []
        _p, lv, mdl = self._columns[-1]
        out = []
        for idx in lv.selectionModel().selectedRows(0):
            e = mdl.entry_at(idx.row())
            if e:
                out.append(e.path_str)
        return out
