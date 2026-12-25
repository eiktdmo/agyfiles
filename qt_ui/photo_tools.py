"""iPhone Live Photo pairing, EXIF date import, and Freedesktop Trash helpers for AgyFiles."""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote

_LIVE_PHOTO_STILL_EXTS = {".heic", ".heif", ".jpg", ".jpeg"}


def expand_live_photo_pairs(paths: list[str]) -> list[str]:
    """Expand still photos to include matching sibling `.MOV`/`.mov` Live Photo clips."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        if not raw or raw in seen:
            continue
        seen.add(raw)
        out.append(raw)
        p = Path(raw)
        if p.suffix.lower() not in _LIVE_PHOTO_STILL_EXTS:
            continue
        parent = p.parent
        if not parent.is_dir():
            continue
        stem_low = p.stem.lower()
        # Fast exact-case checks first, then case-insensitive fallback
        matched: Optional[Path] = None
        for ext in (".MOV", ".mov"):
            cand = parent / f"{p.stem}{ext}"
            if cand.is_file():
                matched = cand
                break
        if matched is None:
            try:
                for child in parent.iterdir():
                    if child.is_file() and child.suffix.lower() == ".mov" and child.stem.lower() == stem_low:
                        matched = child
                        break
            except OSError:
                pass
        if matched is not None:
            m_str = str(matched)
            if m_str not in seen:
                seen.add(m_str)
                out.append(m_str)
    return out


def _parse_exif_dt_str(raw: bytes) -> Optional[datetime]:
    txt = raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    if len(txt) < 19:
        return None
    try:
        return datetime.strptime(txt[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def _read_tiff_datetime(data: bytes, tiff_start: int) -> Optional[datetime]:
    if tiff_start + 8 > len(data):
        return None
    order_bytes = data[tiff_start : tiff_start + 2]
    if order_bytes == b"II":
        endian = "<"
    elif order_bytes == b"MM":
        endian = ">"
    else:
        return None

    magic = struct.unpack_from(f"{endian}H", data, tiff_start + 2)[0]
    if magic != 42:
        return None
    ifd0_off = struct.unpack_from(f"{endian}I", data, tiff_start + 4)[0]

    def _scan_ifd(rel_off: int) -> tuple[dict[int, bytes], Optional[int]]:
        abs_off = tiff_start + rel_off
        if abs_off + 2 > len(data):
            return {}, None
        count = struct.unpack_from(f"{endian}H", data, abs_off)[0]
        tags: dict[int, bytes] = {}
        exif_ptr: Optional[int] = None
        for i in range(min(count, 128)):
            ent = abs_off + 2 + i * 12
            if ent + 12 > len(data):
                break
            tag, typ, cnt, val_field = struct.unpack_from(f"{endian}HHII", data, ent)
            if tag == 0x8769:  # ExifIFDPointer
                exif_ptr = val_field
            elif tag in (0x9003, 0x9004, 0x0132) and typ == 2 and cnt >= 19:
                str_off = tiff_start + val_field
                if str_off + min(cnt, 32) <= len(data):
                    tags[tag] = data[str_off : str_off + min(cnt, 32)]
        return tags, exif_ptr

    ifd0_tags, exif_ptr = _scan_ifd(ifd0_off)
    if exif_ptr is not None:
        exif_tags, _ = _scan_ifd(exif_ptr)
        for t in (0x9003, 0x9004):
            if t in exif_tags:
                dt = _parse_exif_dt_str(exif_tags[t])
                if dt is not None:
                    return dt
    if 0x0132 in ifd0_tags:
        return _parse_exif_dt_str(ifd0_tags[0x0132])
    return None


def read_exif_datetime(path: Path) -> datetime:
    """Read EXIF DateTimeOriginal (JPEG/HEIC/TIFF) or fall back to file mtime."""
    try:
        with path.open("rb") as fh:
            data = fh.read(131_072)
        if data[:2] in (b"II", b"MM"):
            dt = _read_tiff_datetime(data, 0)
            if dt is not None:
                return dt
        idx = data.find(b"Exif\x00\x00")
        if idx != -1:
            dt = _read_tiff_datetime(data, idx + 6)
            if dt is not None:
                return dt
    except OSError:
        pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return datetime.now()


def _file_fingerprint(path: Path, size: int) -> Optional[bytes]:
    """Fast O(1) SHA-256 fingerprint: full read <=512KB, sampled start/mid/end windows above."""
    chunk = 65_536
    h = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            if size <= 524_288:
                while True:
                    buf = fh.read(chunk)
                    if not buf:
                        break
                    h.update(buf)
            else:
                h.update(str(size).encode("ascii"))
                for off in (0, max(0, (size - chunk) // 2), max(0, size - chunk)):
                    fh.seek(off)
                    h.update(fh.read(chunk))
        return h.digest()
    except OSError:
        return None


def files_have_same_content(src: Path, dst: Path) -> bool:
    """Return True if *src* and *dst* have identical size and content fingerprint."""
    try:
        src_sz = src.stat().st_size
        dst_sz = dst.stat().st_size
    except OSError:
        return False
    if src_sz != dst_sz:
        return False
    if src_sz == 0:
        return True
    fp_src = _file_fingerprint(src, src_sz)
    fp_dst = _file_fingerprint(dst, dst_sz)
    return fp_src is not None and fp_src == fp_dst


def _find_matching_existing(folder: Path, filename: str, src: Path) -> Optional[Path]:
    target = folder / filename
    if target.is_file() and files_have_same_content(src, target):
        return target
    stem = target.stem
    suffix = target.suffix
    for idx in range(1, 51):
        cand = folder / f"{stem}_{idx}{suffix}"
        if not cand.exists():
            continue
        if cand.is_file() and files_have_same_content(src, cand):
            return cand
    return None


def _unique_dest_path(target: Path, reserved: set[str]) -> Path:
    cand = target
    idx = 1
    while str(cand) in reserved or cand.exists():
        cand = target.with_name(f"{target.stem}_{idx}{target.suffix}")
        idx += 1
    reserved.add(str(cand))
    return cand


def plan_import_by_date_detailed(
    sources: list[str],
    dest_root: Path,
    pair_live_photos: bool = True,
    skip_existing: bool = False,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_flag: Optional[Callable[[], bool]] = None,
) -> dict:
    """Build collision-safe `(src, dest_root/YYYY/YYYY-MM/name)` plan with optional dedup."""
    expanded = expand_live_photo_pairs(sources) if pair_live_photos else list(dict.fromkeys(sources))
    reserved: set[str] = set()
    stem_dates: dict[tuple[str, str], datetime] = {}
    plan: list[tuple[Path, Path]] = []
    skipped: list[Path] = []
    cancelled = False
    total = len(expanded)

    for idx, raw in enumerate(expanded):
        if cancel_flag is not None and cancel_flag():
            cancelled = True
            break
        src = Path(raw)
        if progress_cb is not None:
            progress_cb(idx, total, src.name)
        if not src.is_file():
            continue
        key = (str(src.parent), src.stem.lower())
        if src.suffix.lower() in _LIVE_PHOTO_STILL_EXTS:
            dt = read_exif_datetime(src)
            stem_dates[key] = dt
        elif src.suffix.lower() == ".mov" and key in stem_dates:
            # Keep Live Photo .MOV clip in the exact same YYYY/YYYY-MM folder as its still photo
            dt = stem_dates[key]
        else:
            dt = read_exif_datetime(src)

        folder = dest_root / f"{dt.year:04d}" / f"{dt.year:04d}-{dt.month:02d}"
        if skip_existing and _find_matching_existing(folder, src.name, src) is not None:
            skipped.append(src)
            continue
        dst = _unique_dest_path(folder / src.name, reserved)
        plan.append((src, dst))

    if not cancelled and progress_cb is not None:
        progress_cb(total, total, "")
    return {"plan": plan, "skipped": skipped, "cancelled": cancelled}


def plan_import_by_date(
    sources: list[str],
    dest_root: Path,
    pair_live_photos: bool = True,
    skip_existing: bool = False,
) -> list[tuple[Path, Path]]:
    """Build collision-safe `(src, dest_root/YYYY/YYYY-MM/name)` import plan."""
    return plan_import_by_date_detailed(
        sources,
        dest_root,
        pair_live_photos=pair_live_photos,
        skip_existing=skip_existing,
    )["plan"]


def execute_import_by_date(
    plan: list[tuple[Path, Path]],
    delete_originals: bool = False,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_flag: Optional[Callable[[], bool]] = None,
) -> dict:
    """Copy planned files, verify sizes before optional delete, and return summary dict."""
    total = len(plan)
    copied = 0
    deleted = 0
    errors: list[str] = []
    cancelled = False

    for idx, (src, dst) in enumerate(plan):
        if cancel_flag is not None and cancel_flag():
            cancelled = True
            break
        if progress_cb is not None:
            progress_cb(idx, total, src.name)
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(dst))
            src_sz = src.stat().st_size
            dst_sz = dst.stat().st_size
            if dst_sz != src_sz:
                errors.append(f"{src.name}: size mismatch ({dst_sz} != {src_sz}); original kept")
                continue
            copied += 1
            if delete_originals:
                try:
                    src.unlink()
                    deleted += 1
                except OSError as exc:
                    errors.append(f"{src.name}: copied OK, failed to delete original: {exc}")
        except OSError as exc:
            errors.append(f"{src.name}: {exc}")
        if progress_cb is not None:
            progress_cb(idx + 1, total, src.name)

    if progress_cb is not None:
        progress_cb(copied, total, "")
    return {
        "copied": copied,
        "deleted": deleted,
        "errors": errors,
        "cancelled": cancelled,
    }


# ------------------------------------------------------------------
# Freedesktop Trash helpers
# ------------------------------------------------------------------


def supports_browsable_trash() -> bool:
    return sys.platform != "win32"


def trash_base_dir() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
    return base / "Trash"


def trash_files_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / ".Trash"
    return trash_base_dir() / "files"


def trash_info_dir() -> Path:
    return trash_base_dir() / "info"


def is_trash_path(path: str | Path) -> bool:
    if not supports_browsable_trash():
        return False
    try:
        p = Path(path).resolve()
        tf = trash_files_dir().resolve()
        return p == tf or tf in p.parents
    except OSError:
        return False


def parse_trashinfo_orig_path(trash_file: Path) -> Optional[Path]:
    info_path = trash_info_dir() / f"{trash_file.name}.trashinfo"
    if not info_path.is_file():
        return None
    try:
        for line in info_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("Path="):
                raw = unquote(line[5:].strip())
                orig = Path(raw)
                return orig if orig.is_absolute() else (Path.home() / orig)
    except OSError:
        return None
    return None


def restore_trash_files(paths: list[str | Path]) -> tuple[int, list[str]]:
    if not sys.platform.startswith("linux"):
        return 0, ["Restore from Trash is only supported on Linux Freedesktop Trash."]
    restored = 0
    errors: list[str] = []
    reserved: set[str] = set()
    for raw in paths:
        src = Path(raw)
        orig = parse_trashinfo_orig_path(src)
        if orig is None:
            errors.append(f"{src.name}: missing .trashinfo metadata")
            continue
        try:
            orig.parent.mkdir(parents=True, exist_ok=True)
            dst = _unique_dest_path(orig, reserved)
            shutil.move(str(src), str(dst))
            info_p = trash_info_dir() / f"{src.name}.trashinfo"
            info_p.unlink(missing_ok=True)
            restored += 1
        except OSError as exc:
            errors.append(f"{src.name}: {exc}")
    return restored, errors


def empty_trash() -> tuple[int, list[str]]:
    if not supports_browsable_trash():
        return 0, ["Empty Trash from folder view is not supported on Windows."]
    removed = 0
    errors: list[str] = []
    dirs = (trash_files_dir(),) if sys.platform == "darwin" else (trash_files_dir(), trash_info_dir())
    for d in dirs:
        if not d.is_dir():
            continue
        for child in list(d.iterdir()):
            try:
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
                if d == trash_files_dir():
                    removed += 1
            except OSError as exc:
                errors.append(f"{child.name}: {exc}")
    return removed, errors
