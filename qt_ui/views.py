"""Dolphin-grade navigation & virtualized views for AgyFiles (BreadcrumbBar, DirModel, MillerColumnsView, Virtual Archives)."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import (
    QAbstractItemModel,
    QFileInfo,
    QItemSelectionModel,
    QMimeData,
    QModelIndex,
    QObject,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QFont, QIcon, QImage, QImageReader, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileIconProvider,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QListView,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from devices import is_device_or_fuse_mount

ARCHIVE_SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")

_BASE_IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".jfif", ".gif", ".webp", ".bmp", ".svg", ".svgz",
    ".heic", ".heif", ".avif", ".avifs", ".tif", ".tiff", ".dng", ".cr2", ".cr3",
    ".nef", ".arw", ".raf", ".jxl", ".psd", ".psb", ".xcf", ".kra", ".ora",
    ".exr", ".hdr", ".qoi", ".tga", ".ico", ".icns", ".jp2", ".j2k",
}


def _build_image_exts() -> set[str]:
    exts = set(_BASE_IMAGE_EXTS)
    excluded = {".aae", ".txt", ".md", ".pdf", ".mov", ".mp4", ".m4v", ".xml", ".json"}
    try:
        for raw_fmt in QImageReader.supportedImageFormats():
            fmt = bytes(raw_fmt).decode("ascii", errors="ignore").strip().lower()
            if fmt and fmt.isalnum():
                ext = f".{fmt}"
                if ext not in excluded:
                    exts.add(ext)
    except Exception:
        pass
    return exts


IMAGE_EXTS = _build_image_exts()
VIDEO_EXTS = {
    ".mov", ".mp4", ".m4v", ".mkv", ".webm", ".avi", ".3gp",
    ".flv", ".wmv", ".ts", ".mts", ".ogv", ".mpeg", ".mpg",
}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS
PDF_EXTS = {".pdf"}
ZIP_THUMB_EXTS = {
    ".odt", ".ods", ".odp", ".odg", ".docx", ".pptx", ".xlsx",
    ".epub", ".cbz", ".kra", ".ora",
}
AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".ogg", ".opus", ".aac"}
TEXT_PREVIEW_EXTS = {
    ".txt", ".md", ".markdown", ".rst", ".py", ".rs", ".c", ".h", ".cpp", ".hpp",
    ".cc", ".java", ".js", ".ts", ".jsx", ".tsx", ".html", ".htm", ".css", ".scss",
    ".json", ".toml", ".yaml", ".yml", ".xml", ".ini", ".cfg", ".conf", ".sh",
    ".bash", ".zsh", ".fish", ".tex", ".bib", ".cls", ".sty", ".typ", ".csv",
    ".tsv", ".sql", ".log", ".env", ".cmake", ".mk", ".xyz", ".pdb", ".cif",
    ".mol", ".mol2", ".sdf", ".molden", ".inp", ".out", ".com", ".gjf", ".slurm",
    ".pbs", ".qsub", ".gro", ".pqr", ".fchk", ".desktop",
}
EXTENSIONLESS_TEXT_NAMES = {
    "readme", "license", "makefile", "dockerfile", "changelog",
    "authors", "todo", "cmakelists",
}

ROLE_IS_VIDEO = int(Qt.ItemDataRole.UserRole) + 1
ROLE_IS_IMAGE = int(Qt.ItemDataRole.UserRole) + 2
ROLE_HAS_THUMB = int(Qt.ItemDataRole.UserRole) + 3
ROLE_ENTRY_SIZE = int(Qt.ItemDataRole.UserRole) + 4


def _thumb_cache_dir() -> Path:
    cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(cache) if cache else (Path.home() / ".cache")
    d = base / "agyfiles" / "thumbs"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return d


def _thumb_bucket(px: int) -> int:
    return 128 if px <= 128 else 256


def _thumb_cache_path(path_str: str, mtime_ns: int, size: int, bucket: int) -> Path:
    ext = Path(path_str).suffix.lower()
    out_ext = ".png" if ext in (".png", ".svg", ".webp", ".gif") else ".jpg"
    key = f"{path_str}|{mtime_ns}|{size}|{bucket}".encode("utf-8", errors="ignore")
    digest = hashlib.sha1(key).hexdigest()
    return _thumb_cache_dir() / f"{digest}{out_ext}"


def load_oriented_image(path_str: str, max_px: int) -> Optional[QImage]:
    """Load an image on any thread with EXIF auto-transform and bounded decode size."""
    try:
        reader = QImageReader(path_str)
        reader.setAutoTransform(True)
        orig = reader.size()
        if orig.isValid() and (orig.width() > max_px or orig.height() > max_px):
            scaled_sz = orig.scaled(QSize(max_px, max_px), Qt.AspectRatioMode.KeepAspectRatio)
            reader.setScaledSize(scaled_sz)
        img = reader.read()
        if img.isNull():
            return None

        if img.width() > max_px or img.height() > max_px:
            img = img.scaled(
                max_px,
                max_px,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        return img
    except Exception:
        return None



def load_oriented_pixmap(path_str: str, max_w: int, max_h: int) -> QPixmap:
    """GUI-thread helper returning an EXIF-oriented, aspect-fit QPixmap."""
    img = load_oriented_image(path_str, max(max_w, max_h))
    if img is None or img.isNull():
        return QPixmap()
    pix = QPixmap.fromImage(img)
    if pix.width() > max_w or pix.height() > max_h:
        return pix.scaled(
            QSize(max_w, max_h),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return pix


def _generate_video_thumb(path_str: str, cache_dst: Path, bucket: int) -> Optional[QImage]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None

    for seek in ("00:00:01", "0"):
        try:
            res = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-loglevel",
                    "error",
                    "-ss",
                    seek,
                    "-i",
                    path_str,
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale={bucket}:{bucket}:force_original_aspect_ratio=decrease",
                    str(cache_dst),
                ],
                capture_output=True,
                timeout=6,
            )
            if res.returncode == 0 and cache_dst.is_file() and cache_dst.stat().st_size > 0:
                img = QImage(str(cache_dst))
                if not img.isNull():
                    return img
        except Exception:
            continue
    return None


def _generate_pdf_thumb(path_str: str, cache_dst: Path, bucket: int) -> Optional[QImage]:
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        try:
            with tempfile.TemporaryDirectory() as td:
                prefix = str(Path(td) / "page")
                res = subprocess.run(
                    [
                        pdftoppm,
                        "-png",
                        "-singlefile",
                        "-f",
                        "1",
                        "-l",
                        "1",
                        "-scale-to",
                        str(bucket),
                        path_str,
                        prefix,
                    ],
                    capture_output=True,
                    timeout=6,
                )
                out_png = Path(f"{prefix}.png")
                if res.returncode == 0 and out_png.is_file():
                    img = QImage(str(out_png))
                    if not img.isNull():
                        img.save(str(cache_dst), "JPEG", 85)
                        return img
        except Exception:
            pass
    try:
        import pypdfium2 as pdfium  # type: ignore

        doc = pdfium.PdfDocument(path_str)
        if len(doc) > 0:
            page = doc[0]
            bmp = page.render(scale=max(0.25, bucket / 792.0))
            pil_img = bmp.to_pil()
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
                tmp_p = Path(tf.name)
            try:
                pil_img.save(str(tmp_p), "JPEG", quality=85)
                img = QImage(str(tmp_p))
                if not img.isNull():
                    img.save(str(cache_dst), "JPEG", 85)
                    return img
            finally:
                tmp_p.unlink(missing_ok=True)
    except Exception:
        pass
    return None


def _extract_xml_text_snippet(raw_xml: bytes) -> Optional[str]:
    try:
        text = raw_xml.decode("utf-8", errors="ignore")
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"[ \t\r]+", " ", text)
        text = re.sub(r"\n\s*\n+", "\n", text).strip()
        if not text:
            return None
        lines: list[str] = []
        for chunk in re.split(r"[\n]|(?<=[\.\!\?])\s+", text):
            c = chunk.strip()
            if c:
                lines.append(c[:36])
            if len(lines) >= 14:
                break
        return "\n".join(lines) if lines else None
    except Exception:
        return None


def _generate_zip_doc_thumb(
    path_str: str, cache_dst: Path, bucket: int
) -> tuple[Optional[QImage], Optional[str]]:
    try:
        p = Path(path_str)
        if p.stat().st_size > 50 * 1024 * 1024:
            return None, None
        ext = p.suffix.lower()
        with zipfile.ZipFile(p, "r") as zf:
            names = zf.namelist()
            name_lower = {n.lower(): n for n in names}
            candidates = [
                "thumbnails/thumbnail.png",
                "docprops/thumbnail.jpeg",
                "docprops/thumbnail.png",
                "docprops/thumbnail.jpg",
                "preview.png",
                "mergedimage.png",
            ]
            chosen: Optional[str] = None
            for cand in candidates:
                if cand in name_lower:
                    chosen = name_lower[cand]
                    break
            if chosen is None and ext in (".epub", ".cbz"):
                img_entries = [
                    n for n in names if Path(n).suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".gif")
                ]
                covers = [n for n in img_entries if "cover" in n.lower()]
                pool = sorted(covers, key=natural_key) if covers else sorted(img_entries, key=natural_key)
                if pool:
                    chosen = pool[0]

            if chosen is not None:
                info = zf.getinfo(chosen)
                if info.file_size <= 8 * 1024 * 1024:
                    data = zf.read(chosen)
                    img = QImage.fromData(data)
                    if not img.isNull():
                        scaled = img.scaled(
                            bucket,
                            bucket,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                        scaled.save(str(cache_dst), "JPEG", 85)
                        return scaled, None

            # XML text-snippet fallback for .docx / .odt
            for xml_member in ("word/document.xml", "content.xml"):
                if xml_member in name_lower:
                    snippet = _extract_xml_text_snippet(zf.read(name_lower[xml_member])[:65_536])
                    if snippet:
                        return None, snippet
    except Exception:
        pass
    return None, None


def _generate_audio_art_thumb(path_str: str, cache_dst: Path, bucket: int) -> Optional[QImage]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    try:
        res = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-i",
                path_str,
                "-an",
                "-frames:v",
                "1",
                "-vf",
                f"scale={bucket}:{bucket}:force_original_aspect_ratio=decrease",
                str(cache_dst),
            ],
            capture_output=True,
            timeout=3,
        )
        if res.returncode == 0 and cache_dst.is_file() and cache_dst.stat().st_size > 0:
            img = QImage(str(cache_dst))
            if not img.isNull():
                return img
    except Exception:
        pass
    return None


def _read_text_preview_snippet(path_str: str) -> Optional[str]:
    try:
        with open(path_str, "rb") as fh:
            raw = fh.read(2048)
        if not raw or b"\x00" in raw:
            return None
        text = raw.decode("utf-8", errors="replace").replace("\t", "  ").replace("\r\n", "\n")
        lines = [ln[:36] for ln in text.splitlines()[:14]]
        if not any(ln.strip() for ln in lines):
            return None
        return "\n".join(lines)
    except Exception:
        return None


def _collect_folder_preview_images(dir_path: str, bucket: int) -> list[QImage]:
    if is_device_or_fuse_mount(dir_path):
        return []
    images: list[QImage] = []
    sub_px = max(48, bucket // 2)
    try:
        for idx, child in enumerate(Path(dir_path).iterdir()):
            if idx >= 24 or len(images) >= 4:
                break
            if child.name.startswith(".") or not child.is_file():
                continue
            if child.suffix.lower() in IMAGE_EXTS:
                img = load_oriented_image(str(child), sub_px)
                if img is not None and not img.isNull():
                    images.append(img)
    except OSError:
        pass
    return images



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
    ready = pyqtSignal(int, str, QImage)
    text_ready = pyqtSignal(int, str, str, str)
    folder_ready = pyqtSignal(int, str, list)
    failed = pyqtSignal(int, str)


class _ThumbTask(QRunnable):
    def __init__(
        self,
        gen: int,
        get_gen: Callable[[], int],
        path_str: str,
        mtime_ns: int,
        file_size: int,
        bucket: int,
        kind: str,
        thumb_fn: Optional[Callable[[str, int], Optional[str]]],
        signal_obj: _ThumbSignal,
    ) -> None:
        super().__init__()
        self.gen = gen
        self.get_gen = get_gen
        self.path_str = path_str
        self.mtime_ns = mtime_ns
        self.file_size = file_size
        self.bucket = bucket
        self.kind = kind  # "image", "video", "pdf", "zipdoc", "audio", "text", "folder"
        self.thumb_fn = thumb_fn
        self.signal_obj = signal_obj

    def run(self) -> None:
        if self.gen != self.get_gen():
            return
        try:
            if self.kind == "folder":
                imgs = _collect_folder_preview_images(self.path_str, self.bucket)
                if self.gen != self.get_gen():
                    return
                if imgs:
                    self.signal_obj.folder_ready.emit(self.gen, self.path_str, imgs)
                else:
                    self.signal_obj.failed.emit(self.gen, self.path_str)
                return

            if self.kind == "text":
                snippet = _read_text_preview_snippet(self.path_str)
                if self.gen != self.get_gen():
                    return
                if snippet:
                    badge = Path(self.path_str).suffix.lstrip(".").upper() or "TXT"
                    self.signal_obj.text_ready.emit(self.gen, self.path_str, snippet, badge[:5])
                else:
                    self.signal_obj.failed.emit(self.gen, self.path_str)
                return

            cache_dst = _thumb_cache_path(self.path_str, self.mtime_ns, self.file_size, self.bucket)
            if cache_dst.is_file():
                cached = QImage(str(cache_dst))
                if not cached.isNull():
                    self.signal_obj.ready.emit(self.gen, self.path_str, cached)
                    return

            if self.kind == "video":
                img = _generate_video_thumb(self.path_str, cache_dst, self.bucket)
                if img is not None and not img.isNull():
                    self.signal_obj.ready.emit(self.gen, self.path_str, img)
                else:
                    self.signal_obj.failed.emit(self.gen, self.path_str)
                return

            if self.kind == "pdf":
                img = _generate_pdf_thumb(self.path_str, cache_dst, self.bucket)
                if img is not None and not img.isNull():
                    self.signal_obj.ready.emit(self.gen, self.path_str, img)
                else:
                    self.signal_obj.failed.emit(self.gen, self.path_str)
                return

            if self.kind == "zipdoc":
                img, snippet = _generate_zip_doc_thumb(self.path_str, cache_dst, self.bucket)
                if img is not None and not img.isNull():
                    self.signal_obj.ready.emit(self.gen, self.path_str, img)
                elif snippet:
                    badge = Path(self.path_str).suffix.lstrip(".").upper() or "DOC"
                    self.signal_obj.text_ready.emit(self.gen, self.path_str, snippet, badge[:5])
                else:
                    self.signal_obj.failed.emit(self.gen, self.path_str)
                return

            if self.kind == "audio":
                img = _generate_audio_art_thumb(self.path_str, cache_dst, self.bucket)
                if img is not None and not img.isNull():
                    self.signal_obj.ready.emit(self.gen, self.path_str, img)
                else:
                    self.signal_obj.failed.emit(self.gen, self.path_str)
                return

            # Default: image
            img = load_oriented_image(self.path_str, self.bucket)
            if img is None and self.thumb_fn is not None:
                generated = self.thumb_fn(self.path_str, self.bucket)
                if generated and Path(generated).is_file():
                    img = load_oriented_image(generated, self.bucket)

            if img is not None and not img.isNull():
                try:
                    fmt = "PNG" if cache_dst.suffix.lower() == ".png" else "JPEG"
                    img.save(str(cache_dst), fmt, 85 if fmt == "JPEG" else -1)
                except Exception:
                    pass
                if self.gen == self.get_gen():
                    self.signal_obj.ready.emit(self.gen, self.path_str, img)
            else:
                self.signal_obj.failed.emit(self.gen, self.path_str)
        except Exception:
            self.signal_obj.failed.emit(self.gen, self.path_str)


class DirModel(QAbstractItemModel):
    """Virtualized QAbstractItemModel backing Details, Compact, Icon Grid, and Miller Columns."""

    files_dropped = pyqtSignal(list, str, int)
    HEADERS = ["Name", "Size", "Type", "Modified", "Permissions", "Git"]
    LRU_MAX = 1500
    RECURSIVE_MAX = 20_000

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
        self._all_entries: list[DirEntryData] = []
        self._row_by_path: dict[str, int] = {}
        self._thumbs: OrderedDict[str, QIcon] = OrderedDict()
        self._pending_thumbs: set[str] = set()
        self._failed_thumbs: set[str] = set()
        self._thumb_gen = 0
        self._icon_size = 128
        self._enable_thumbs = False
        self._media_only = False
        self._recursive_media = False
        self._show_hidden = False
        self._filter_text = ""
        self._git_statuses: dict[str, str] = {}
        self._sort_col = 0
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._thumb_pool = QThreadPool(self)
        self._thumb_pool.setMaxThreadCount(4)
        self._thumb_sig = _ThumbSignal(self)
        self._thumb_sig.ready.connect(self._on_thumb_ready)
        self._thumb_sig.text_ready.connect(self._on_text_thumb_ready)
        self._thumb_sig.folder_ready.connect(self._on_folder_thumb_ready)
        self._thumb_sig.failed.connect(self._on_thumb_failed)

    def _rebuild_row_index(self) -> None:
        self._row_by_path = {e.path_str: idx for idx, e in enumerate(self.entries)}

    def set_thumbnails_enabled(self, enabled: bool) -> None:
        self._enable_thumbs = enabled
        if enabled:
            self.request_thumbs_for_range(0, min(len(self.entries), 60))

    def set_icon_size(self, px: int) -> None:
        px = max(48, min(256, int(px)))
        old_bucket = _thumb_bucket(self._icon_size)
        self._icon_size = px
        new_bucket = _thumb_bucket(px)
        if new_bucket != old_bucket:
            self._thumb_gen += 1
            self._thumbs.clear()
            self._pending_thumbs.clear()
            self._failed_thumbs.clear()
            if self.entries:
                tl = self.index(0, 0)
                br = self.index(len(self.entries) - 1, 0)
                self.dataChanged.emit(tl, br, [Qt.ItemDataRole.DecorationRole])
                if self._enable_thumbs:
                    self.request_thumbs_for_range(0, min(len(self.entries), 60))

    def set_media_only(self, enabled: bool) -> None:
        if self._media_only == enabled:
            return
        self._media_only = enabled
        if self.current_path:
            self.load_directory(
                self.current_path,
                show_hidden=self._show_hidden,
                filter_text=self._filter_text,
                git_statuses=self._git_statuses,
            )

    def set_recursive_media(self, enabled: bool) -> None:
        if self._recursive_media == enabled:
            return
        self._recursive_media = enabled
        if self.current_path:
            self.load_directory(
                self.current_path,
                show_hidden=self._show_hidden,
                filter_text=self._filter_text,
                git_statuses=self._git_statuses,
            )

    def _store_thumb_icon(self, path_str: str, icon: QIcon) -> None:
        self._thumbs[path_str] = icon
        self._thumbs.move_to_end(path_str)
        while len(self._thumbs) > self.LRU_MAX:
            self._thumbs.popitem(last=False)
        row = self._row_by_path.get(path_str)
        if row is not None and 0 <= row < len(self.entries):
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole, ROLE_HAS_THUMB])

    def _on_thumb_failed(self, gen: int, path_str: str) -> None:
        if gen != self._thumb_gen:
            return
        self._pending_thumbs.discard(path_str)
        self._failed_thumbs.add(path_str)

    def _on_thumb_ready(self, gen: int, path_str: str, img: QImage) -> None:
        if gen != self._thumb_gen:
            return
        self._pending_thumbs.discard(path_str)
        if img.isNull():
            self._failed_thumbs.add(path_str)
            return
        pix = QPixmap.fromImage(img)
        if pix.isNull():
            self._failed_thumbs.add(path_str)
            return
        self._store_thumb_icon(path_str, QIcon(pix))

    def _on_text_thumb_ready(self, gen: int, path_str: str, snippet: str, badge: str) -> None:
        if gen != self._thumb_gen:
            return
        self._pending_thumbs.discard(path_str)
        bucket = _thumb_bucket(self._icon_size)
        w = max(64, int(bucket * 0.80))
        h = bucket
        pix = QPixmap(w, h)
        pal = QApplication.palette()
        is_dark = pal.color(pal.ColorRole.Window).lightness() < 128
        bg = QColor("#25292e" if is_dark else "#fbfbfb")
        border = QColor("#454b52" if is_dark else "#cfd4da")
        fg = QColor("#dce1e7" if is_dark else "#2c3136")
        pix.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        card = QRect(1, 1, w - 2, h - 2)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(card, 4, 4)

        font = QFont("Monospace")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPixelSize(max(6, h // 18))
        painter.setFont(font)
        painter.setPen(fg)
        text_rect = card.adjusted(6, 6, -6, -20)
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
            snippet,
        )

        # Extension pill badge
        pill_w = min(w - 10, max(26, len(badge) * 7 + 10))
        pill_h = max(14, h // 9)
        pill = QRect(card.right() - pill_w - 4, card.bottom() - pill_h - 4, pill_w, pill_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(pal.color(pal.ColorRole.Highlight))
        painter.drawRoundedRect(pill, 3, 3)
        bf = painter.font()
        bf.setBold(True)
        bf.setPixelSize(max(7, pill_h - 5))
        painter.setFont(bf)
        painter.setPen(pal.color(pal.ColorRole.HighlightedText))
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, badge)
        painter.end()
        self._store_thumb_icon(path_str, QIcon(pix))

    def _on_folder_thumb_ready(self, gen: int, path_str: str, qimages: list) -> None:
        if gen != self._thumb_gen:
            return
        self._pending_thumbs.discard(path_str)
        if not qimages:
            self._failed_thumbs.add(path_str)
            return
        bucket = _thumb_bucket(self._icon_size)
        base_ic = QIcon.fromTheme("folder")
        pix = base_ic.pixmap(bucket, bucket)
        if pix.isNull():
            pix = QPixmap(bucket, bucket)
            pix.fill(Qt.GlobalColor.transparent)
        else:
            pix = pix.copy()

        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        inner_x = int(bucket * 0.14)
        inner_y = int(bucket * 0.34)
        inner_w = int(bucket * 0.72)
        inner_h = int(bucket * 0.50)
        gap = max(2, bucket // 40)
        cell_w = (inner_w - gap) // 2
        cell_h = (inner_h - gap) // 2
        slots = [
            QRect(inner_x, inner_y, cell_w, cell_h),
            QRect(inner_x + cell_w + gap, inner_y, cell_w, cell_h),
            QRect(inner_x, inner_y + cell_h + gap, cell_w, cell_h),
            QRect(inner_x + cell_w + gap, inner_y + cell_h + gap, cell_w, cell_h),
        ]
        for slot, img in zip(slots, qimages[:4]):
            if isinstance(img, QImage) and not img.isNull():
                sub = QPixmap.fromImage(img).scaled(
                    slot.size(),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                sx = max(0, (sub.width() - slot.width()) // 2)
                sy = max(0, (sub.height() - slot.height()) // 2)
                painter.drawPixmap(slot, sub, QRect(sx, sy, slot.width(), slot.height()))
        painter.end()
        self._store_thumb_icon(path_str, QIcon(pix))

    def _preview_kind_for_entry(self, entry: DirEntryData) -> Optional[str]:
        if entry.is_virtual:
            return None
        if entry.is_dir:
            if not is_device_or_fuse_mount(self.current_path):
                return "folder"
            return None
        ext = Path(entry.name).suffix.lower()
        if ext in IMAGE_EXTS:
            return "image"
        if ext in VIDEO_EXTS:
            return "video"
        if ext in PDF_EXTS:
            return "pdf"
        if ext in ZIP_THUMB_EXTS:
            return "zipdoc"
        if ext in AUDIO_EXTS:
            if not is_device_or_fuse_mount(self.current_path):
                return "audio"
            return None
        if ext in TEXT_PREVIEW_EXTS:
            return "text"
        stem_low = entry.name.lower()
        if not ext and stem_low in EXTENSIONLESS_TEXT_NAMES:
            return "text"
        if not ext and 0 < entry.size <= 2 * 1024 * 1024:
            return "text"
        return None

    def _schedule_thumb_entry(self, entry: DirEntryData) -> None:
        if not self._enable_thumbs:
            return
        kind = self._preview_kind_for_entry(entry)
        if kind is None:
            return
        if (
            entry.path_str in self._thumbs
            or entry.path_str in self._pending_thumbs
            or entry.path_str in self._failed_thumbs
        ):
            return
        self._pending_thumbs.add(entry.path_str)
        mtime_ns = int(entry.modified_ts * 1_000_000_000)
        bucket = _thumb_bucket(self._icon_size)
        task = _ThumbTask(
            gen=self._thumb_gen,
            get_gen=lambda: self._thumb_gen,
            path_str=entry.path_str,
            mtime_ns=mtime_ns,
            file_size=entry.size,
            bucket=bucket,
            kind=kind,
            thumb_fn=self.thumb_fn,
            signal_obj=self._thumb_sig,
        )
        self._thumb_pool.start(task)

    def request_thumbs_for_range(self, start_row: int, end_row: int) -> None:
        if not self._enable_thumbs or not self.entries:
            return
        lo = max(0, start_row)
        hi = min(len(self.entries), end_row)
        for row in range(lo, hi):
            self._schedule_thumb_entry(self.entries[row])

    def _collect_recursive_media(self, root: Path, show_hidden: bool) -> list[DirEntryData]:
        items: list[DirEntryData] = []
        root_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            cur_p = Path(dirpath)
            depth = len(cur_p.parts) - root_depth
            if not show_hidden:
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            if depth >= 3:
                dirnames[:] = []
            for fn in filenames:
                if not show_hidden and fn.startswith("."):
                    continue
                ext = Path(fn).suffix.lower()
                if ext not in MEDIA_EXTS:
                    continue
                full = cur_p / fn
                try:
                    st = full.stat()
                    sz = st.st_size
                    mts = st.st_mtime
                    mstr = datetime.fromtimestamp(mts).strftime("%Y-%m-%d %H:%M")
                    perms = stat.filemode(st.st_mode)
                except OSError:
                    sz, mts, mstr, perms = 0, 0.0, "—", "—"
                items.append(
                    DirEntryData(
                        name=fn,
                        path_str=str(full),
                        is_dir=False,
                        size=sz,
                        modified_ts=mts,
                        modified_str=mstr,
                        kind=ext.lstrip(".").upper() or "File",
                        perms=perms,
                        git_badge="",
                        is_virtual=False,
                    )
                )
                if len(items) >= self.RECURSIVE_MAX:
                    return items
        return items

    def load_directory(
        self,
        raw_path: str,
        show_hidden: bool = False,
        filter_text: str = "",
        git_statuses: Optional[dict[str, str]] = None,
    ) -> None:
        self._thumb_gen += 1
        self._pending_thumbs.clear()
        self._failed_thumbs.clear()
        self._show_hidden = show_hidden
        self._filter_text = filter_text
        self._git_statuses = git_statuses or {}
        if not is_virtual_archive_path(raw_path):
            self._thumb_pool.setMaxThreadCount(2 if is_device_or_fuse_mount(raw_path) else 4)

        self.beginResetModel()
        self.current_path = raw_path
        self.entries = []
        flt = filter_text.strip().lower()
        git_map = self._git_statuses

        items: list[DirEntryData] = []
        if is_virtual_archive_path(raw_path):
            arch_path, inner = parse_virtual_archive_path(raw_path)
            try:
                items = list_archive_dir(arch_path, inner, show_hidden=show_hidden)
            except Exception:
                items = []
        elif self._recursive_media:
            items = self._collect_recursive_media(Path(raw_path), show_hidden=show_hidden)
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
                if self._media_only and not is_dir and entry.suffix.lower() not in MEDIA_EXTS:
                    continue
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
        self._rebuild_row_index()
        self.endResetModel()
        if self._enable_thumbs:
            self.request_thumbs_for_range(0, min(len(self.entries), 60))

    def set_filter_text(self, filter_text: str) -> None:
        """Filter already-loaded directory entries in memory (zero disk I/O)."""
        self._filter_text = filter_text
        flt = filter_text.strip().lower()
        base = getattr(self, "_all_entries", self.entries)
        self.beginResetModel()
        self.entries = [e for e in base if not flt or flt in e.name.lower()]
        self._apply_sort()
        self._rebuild_row_index()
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
        self._rebuild_row_index()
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

    def apply_git_statuses(self, git_statuses: dict[str, str]) -> None:
        """Update Git badge column (col 5) in-place without resetting model or selection."""
        self._git_statuses = dict(git_statuses or {})
        def _badge_for(e: DirEntryData) -> str:
            b = self._git_statuses.get(e.path_str, "")
            if e.is_dir and not b:
                prefix = e.path_str.rstrip("/") + "/"
                if any(k.startswith(prefix) for k in self._git_statuses):
                    b = "*"
            return b

        for e in self._all_entries:
            e.git_badge = _badge_for(e)
        for e in self.entries:
            e.git_badge = _badge_for(e)
        if self.entries:
            tl = self.index(0, 5)
            br = self.index(len(self.entries) - 1, 5)
            self.dataChanged.emit(
                tl, br, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ForegroundRole]
            )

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
            if self._enable_thumbs and not entry.is_virtual:
                cached = self._thumbs.get(entry.path_str)
                if cached is not None:
                    self._thumbs.move_to_end(entry.path_str)
                    return cached
                self._schedule_thumb_entry(entry)
            if entry.is_virtual:
                return QIcon.fromTheme("folder" if entry.is_dir else "text-x-generic")
            return self.icon_provider.icon(QFileInfo(entry.path_str))
        elif role == Qt.ItemDataRole.UserRole:
            return entry.path_str
        elif role == ROLE_IS_VIDEO:
            return (not entry.is_dir) and (Path(entry.name).suffix.lower() in VIDEO_EXTS)
        elif role == ROLE_IS_IMAGE:
            return (not entry.is_dir) and (Path(entry.name).suffix.lower() in IMAGE_EXTS)
        elif role == ROLE_HAS_THUMB:
            return entry.path_str in self._thumbs
        elif role == ROLE_ENTRY_SIZE:
            return entry.size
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
    def supportedDragActions(self) -> Qt.DropAction:
        return Qt.DropAction.CopyAction | Qt.DropAction.MoveAction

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


DROP_ACTION_ASK = 0


def resolve_drop_action(modifiers: Qt.KeyboardModifier) -> int:
    """Dolphin-style drop modifier mapping: Shift=Move, Ctrl=Copy, plain=Ask."""
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        return int(Qt.DropAction.MoveAction.value)
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        return int(Qt.DropAction.CopyAction.value)
    return DROP_ACTION_ASK


def filter_valid_drop_sources(sources: list[str], dest_dir: str, action_int: int) -> list[str]:
    """Filter out invalid, self/descendant, or same-folder no-op drag sources."""
    if not sources or not dest_dir or is_virtual_archive_path(dest_dir):
        return []
    dst = Path(dest_dir)
    try:
        dst_res = dst.resolve()
    except OSError:
        dst_res = dst

    valid: list[str] = []
    for raw in sources:
        if not raw:
            continue
        src = Path(raw)
        if not src.exists():
            continue
        try:
            src_res = src.resolve()
        except OSError:
            src_res = src
        if src.is_dir() and (dst_res == src_res or src_res in dst_res.parents):
            continue
        if action_int in (DROP_ACTION_ASK, int(Qt.DropAction.MoveAction.value)):
            if src_res.parent == dst_res:
                continue
        valid.append(raw)
    return valid


def _extract_local_urls(event) -> list[str]:
    md = event.mimeData()
    if md is None or not md.hasUrls():
        return []
    return [u.toLocalFile() for u in md.urls() if u.isLocalFile() and u.toLocalFile()]


def _handle_view_drop(view: QAbstractItemView, event) -> bool:
    mdl = view.model()
    if mdl is None or not hasattr(mdl, "files_dropped"):
        return False
    cur_path = getattr(mdl, "current_path", "")
    if not cur_path or is_virtual_archive_path(cur_path):
        return False
    sources = _extract_local_urls(event)
    if not sources:
        return False
    dest_dir = cur_path
    idx = view.indexAt(event.position().toPoint())
    if idx.isValid() and hasattr(mdl, "entry_at"):
        entry = mdl.entry_at(idx.row())
        if entry is not None and entry.is_dir and not entry.is_virtual:
            dest_dir = entry.path_str
    act = resolve_drop_action(event.modifiers())
    valid = filter_valid_drop_sources(sources, dest_dir, act)
    if not valid:
        event.ignore()
        return True
    mdl.files_dropped.emit(valid, dest_dir, act)
    event.accept()
    return True


class FileDropTreeView(QTreeView):
    """QTreeView with Dolphin-style Shift=Move / Ctrl=Copy / Plain=Ask drop handling."""

    def dragEnterEvent(self, event) -> None:
        if _extract_local_urls(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if _extract_local_urls(event):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if not _handle_view_drop(self, event):
            super().dropEvent(event)


class FileDropListView(QListView):
    """QListView with Dolphin-style Shift=Move / Ctrl=Copy / Plain=Ask drop handling."""

    def dragEnterEvent(self, event) -> None:
        if _extract_local_urls(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if _extract_local_urls(event):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if not _handle_view_drop(self, event):
            super().dropEvent(event)


class _BreadcrumbDropButton(QToolButton):
    """Clickable breadcrumb segment that also accepts file drops."""

    files_dropped = pyqtSignal(list, str, int)

    def __init__(self, target_path: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._target_path = target_path
        self.setAcceptDrops(not is_virtual_archive_path(target_path))

    def dragEnterEvent(self, event) -> None:
        if not is_virtual_archive_path(self._target_path) and _extract_local_urls(event):
            self.setDown(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.setDown(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self.setDown(False)
        sources = _extract_local_urls(event)
        if sources and not is_virtual_archive_path(self._target_path):
            act = resolve_drop_action(event.modifiers())
            valid = filter_valid_drop_sources(sources, self._target_path, act)
            if valid:
                self.files_dropped.emit(valid, self._target_path, act)
                event.accept()
                return
        event.ignore()


class BreadcrumbBar(QWidget):
    """Dolphin KUrlNavigator-style clickable breadcrumb bar with '>' subdir dropdowns and Ctrl+L edit mode."""

    path_requested = pyqtSignal(str)
    files_dropped = pyqtSignal(list, str, int)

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
            btn = _BreadcrumbDropButton(target)
            btn.setText(label)
            btn.setAutoRaise(True)
            if idx == len(segs) - 1:
                f = btn.font()
                f.setBold(True)
                btn.setFont(f)
            btn.clicked.connect(lambda _=False, dest=target: self.path_requested.emit(dest))
            btn.files_dropped.connect(self.files_dropped.emit)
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
    files_dropped = pyqtSignal(list, str, int)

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
            lv = FileDropListView()
            lv.setModel(mdl)
            lv.setModelColumn(0)
            lv.setDragEnabled(True)
            lv.setAcceptDrops(True)
            lv.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
            mdl.files_dropped.connect(self.files_dropped.emit)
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


class PhotoGridDelegate(QStyledItemDelegate):
    """Dolphin-native photo grid cell delegate with selection badge & video marker."""

    BADGE_SIZE = 22
    BADGE_MARGIN = 6

    @staticmethod
    def selection_badge_rect(option_rect: QRect) -> QRect:
        m = PhotoGridDelegate.BADGE_MARGIN
        s = PhotoGridDelegate.BADGE_SIZE
        return QRect(option_rect.left() + m, option_rect.top() + m, s, s)

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        rect = option.rect.adjusted(4, 4, -4, -4)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        pal = option.palette

        # Cell highlight / hover background using native palette (zero QSS)
        if selected:
            bg = QColor(pal.color(pal.ColorRole.Highlight))
            bg.setAlpha(72)
            border = QColor(pal.color(pal.ColorRole.Highlight))
            painter.setBrush(bg)
            painter.setPen(QPen(border, 1.5))
            painter.drawRoundedRect(rect, 6, 6)
        elif hovered:
            bg = QColor(pal.color(pal.ColorRole.Highlight))
            bg.setAlpha(28)
            painter.setBrush(bg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 6, 6)

        # Geometry: thumbnail box above, 2-line elided filename below
        label_h = 34
        thumb_area = rect.adjusted(6, 6, -6, -(label_h + 4))
        label_rect = QRect(rect.left() + 4, rect.bottom() - label_h, rect.width() - 8, label_h)

        icon = index.data(Qt.ItemDataRole.DecorationRole)
        has_thumb = bool(index.data(ROLE_HAS_THUMB))
        is_video = bool(index.data(ROLE_IS_VIDEO))

        if isinstance(icon, QIcon) and not icon.isNull():
            avail_sz = thumb_area.size()
            if avail_sz.width() > 4 and avail_sz.height() > 4:
                pix = icon.pixmap(avail_sz)
                if not pix.isNull():
                    scaled = pix.scaled(
                        avail_sz,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    px = thumb_area.left() + (thumb_area.width() - scaled.width()) // 2
                    py = thumb_area.top() + (thumb_area.height() - scaled.height()) // 2
                    dst = QRect(px, py, scaled.width(), scaled.height())
                    if has_thumb:
                        border_col = QColor(pal.color(pal.ColorRole.Mid))
                        border_col.setAlpha(110)
                        painter.setPen(QPen(border_col, 1))
                        painter.setBrush(Qt.BrushStyle.NoBrush)
                        painter.drawRoundedRect(dst.adjusted(-1, -1, 1, 1), 3, 3)
                    painter.drawPixmap(dst, scaled)

                    if is_video and dst.width() >= 28 and dst.height() >= 28:
                        vr = QRect(dst.right() - 22, dst.bottom() - 20, 20, 18)
                        painter.setPen(Qt.PenStyle.NoPen)
                        painter.setBrush(QColor(0, 0, 0, 175))
                        painter.drawRoundedRect(vr, 4, 4)
                        painter.setPen(QColor(255, 255, 255))
                        vf = painter.font()
                        vf.setPointSize(max(7, vf.pointSize() - 1))
                        painter.setFont(vf)
                        painter.drawText(vr, Qt.AlignmentFlag.AlignCenter, "▶")

        # Filename (up to 2 lines, centered)
        name = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        painter.setPen(pal.color(pal.ColorRole.Text))
        painter.drawText(
            label_rect,
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
            name,
        )

        # Dolphin-style top-left circular selection badge on selected or hovered cells
        if selected or hovered:
            badge_r = self.selection_badge_rect(option.rect)
            if selected:
                painter.setBrush(pal.color(pal.ColorRole.Highlight))
                painter.setPen(QPen(QColor(255, 255, 255, 210), 1.5))
                painter.drawEllipse(badge_r)
                painter.setPen(pal.color(pal.ColorRole.HighlightedText))
                bf = painter.font()
                bf.setBold(True)
                painter.setFont(bf)
                painter.drawText(badge_r, Qt.AlignmentFlag.AlignCenter, "✓")
            else:
                painter.setBrush(QColor(0, 0, 0, 120))
                painter.setPen(QPen(QColor(255, 255, 255, 200), 1.5))
                painter.drawEllipse(badge_r)
                painter.setPen(QColor(255, 255, 255))
                painter.drawText(badge_r, Qt.AlignmentFlag.AlignCenter, "+")

        painter.restore()


class PhotoGridView(QListView):
    """High-performance icon grid with Dolphin selection badges, Ctrl+Wheel zoom, and viewport prefetch."""

    zoom_delta = pyqtSignal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setWrapping(True)
        self.setUniformItemSizes(True)
        self.setWordWrap(True)
        self.setSpacing(8)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setItemDelegate(PhotoGridDelegate(self))
        self.apply_icon_size(128)

        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setSingleShot(True)
        self._prefetch_timer.setInterval(40)
        self._prefetch_timer.timeout.connect(self.prefetch_visible)
        self.verticalScrollBar().valueChanged.connect(lambda _v: self._prefetch_timer.start())

    def apply_icon_size(self, px: int) -> None:
        px = max(48, min(256, int(px)))
        self.setIconSize(QSize(px, px))
        self.setGridSize(QSize(px + 28, px + 48))
        mdl = self.model()
        if mdl is not None and hasattr(mdl, "set_icon_size"):
            mdl.set_icon_size(px)

    def prefetch_visible(self) -> None:
        mdl = self.model()
        if mdl is None or not hasattr(mdl, "request_thumbs_for_range"):
            return
        vp = self.viewport().rect()
        if vp.isEmpty():
            return
        first_idx = self.indexAt(vp.topLeft())
        if not first_idx.isValid():
            first_idx = self.indexAt(vp.center())
        start = first_idx.row() if first_idx.isValid() else 0
        last_idx = self.indexAt(vp.bottomRight())
        end = (last_idx.row() + 24) if last_idx.isValid() else min(mdl.rowCount(), start + 64)
        mdl.request_thumbs_for_range(start, end)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._prefetch_timer.start()

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta_y = event.angleDelta().y()
            if delta_y != 0:
                self.zoom_delta.emit(16 if delta_y > 0 else -16)
                event.accept()
                return
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            mdl = self.model()
            if not self.currentIndex().isValid() and mdl is not None and mdl.rowCount() > 0:
                idx0 = mdl.index(0, 0)
                self.setCurrentIndex(idx0)
                sm = self.selectionModel()
                if sm is not None:
                    sm.select(idx0, QItemSelectionModel.SelectionFlag.ClearAndSelect)
                event.accept()
                return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event) -> None:
        if _extract_local_urls(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if _extract_local_urls(event):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if not _handle_view_drop(self, event):
            super().dropEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            idx = self.indexAt(pos)
            if idx.isValid():
                badge_rect = PhotoGridDelegate.selection_badge_rect(self.visualRect(idx))
                if badge_rect.contains(pos):
                    sm = self.selectionModel()
                    if sm is not None:
                        sm.select(idx, QItemSelectionModel.SelectionFlag.Toggle)
                        sm.setCurrentIndex(idx, QItemSelectionModel.SelectionFlag.NoUpdate)
                        event.accept()
                        return
        super().mousePressEvent(event)
