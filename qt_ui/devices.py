"""iPhone, MTP, camera, and removable device discovery & mounting for AgyFiles.

Uses KDE Plasma's native KIO-Fuse (`org.kde.KIOFuse`) for `afc://<udid>/` mounting,
with `ifuse` and `gio mount` fallbacks. Discovery uses `libimobiledevice-1.0.so.6`
(via ctypes), `idevice_id`, Apple USB sysfs entries, and mounted FUSE paths.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_DEVICE_FSTYPES = {
    "fuse.kio-fuse",
    "fuse.ifuse",
    "fuse.gvfsd-fuse",
    "fuse.jmtpfs",
    "fuse.simple-mtpfs",
}

_MEDIA_EXTS = {
    ".png", ".jpg", ".jpeg", ".jfif", ".gif", ".webp", ".bmp", ".svg",
    ".heic", ".heif", ".avif", ".tif", ".tiff", ".dng", ".cr2", ".cr3",
    ".nef", ".arw", ".raf", ".jxl", ".mov", ".mp4", ".m4v", ".mkv",
    ".webm", ".avi", ".3gp",
}


@dataclass
class DeviceEntry:
    id: str
    name: str
    kind: str  # "iphone", "mtp", "camera", "usb"
    udid: str = ""
    kio_url: str = ""
    mount_point: str = ""
    mounted: bool = False
    dcim_path: str = ""
    backend: str = ""


def _device_mount_base() -> Path:
    cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(cache) if cache else (Path.home() / ".cache")
    return base / "agyfiles_mounts" / "devices"


def _parse_proc_mounts() -> list[tuple[str, str, str]]:
    """Return list of (device, mount_point, fstype) from /proc/mounts."""
    if not sys.platform.startswith("linux"):
        return []
    out: list[tuple[str, str, str]] = []
    try:
        with open("/proc/mounts", "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 3:
                    dev = parts[0]
                    mp = parts[1].replace("\\040", " ")
                    fstype = parts[2]
                    out.append((dev, mp, fstype))
    except OSError:
        pass
    return out


def is_device_or_fuse_mount(path: str | Path) -> bool:
    """Return True if *path* lives on a KIO-Fuse, GVFS, iFuse, or MTP mount."""
    s = str(path).replace("\\", "/")
    if (
        (s.startswith("/run/user/") and ("/kio-fuse-" in s or "/gvfs/" in s))
        or "/agyfiles_mounts/devices/" in s
    ):
        return True

    best_len = 0
    best_fstype = ""
    for _dev, mp, fstype in _parse_proc_mounts():
        if (s == mp or s.startswith(mp.rstrip("/") + "/")) and len(mp) >= best_len:
            best_len = len(mp)
            best_fstype = fstype
    return best_fstype in _DEVICE_FSTYPES


def _find_dcim_dir(mount_root: Path) -> Optional[Path]:
    try:
        for child in mount_root.iterdir():
            if child.is_dir() and child.name.lower() == "dcim":
                return child
    except OSError:
        pass
    return None


def is_iphone_path(path: str | Path) -> bool:
    """Return True if *path* appears to be inside an iPhone / AFC storage mount."""
    s = str(path).replace("\\", "/")
    if "/afc/" in s and "/kio-fuse-" in s:
        return True
    if "afc:host=" in s and "/gvfs/" in s:
        return True
    if "/agyfiles_mounts/devices/iphone_" in s:
        return True
    if is_device_or_fuse_mount(s):
        p = Path(s)
        cur = p if p.is_dir() else p.parent
        for candidate in (cur, *list(cur.parents)[:3]):
            if candidate.name.lower() == "dcim":
                return True
            if _find_dcim_dir(candidate) is not None:
                return True
    return False


def find_best_photo_dir(mount_root: str | Path) -> Path:
    """Return the best starting photo directory inside a device mount."""
    root = Path(mount_root)
    if not root.is_dir():
        return root
    dcim = _find_dcim_dir(root)
    if dcim is None:
        return root
    try:
        children = [c for c in dcim.iterdir() if not c.name.startswith(".")]
    except OSError:
        return dcim
    dirs = [c for c in children if c.is_dir()]
    direct_media = [c for c in children if c.is_file() and c.suffix.lower() in _MEDIA_EXTS]
    if len(dirs) == 1 and not direct_media:
        return dirs[0]
    return dcim


def _discover_iphones_ctypes() -> list[tuple[str, str]]:
    """Query connected iPhones directly via libimobiledevice-1.0 shared library."""
    lib_name = ctypes.util.find_library("imobiledevice-1.0") or ctypes.util.find_library(
        "imobiledevice"
    )
    if not lib_name:
        return []
    try:
        lib = ctypes.CDLL(lib_name)
    except OSError:
        return []

    found: list[tuple[str, str]] = []
    try:
        devices_ptr = ctypes.POINTER(ctypes.c_char_p)()
        count = ctypes.c_int(0)
        rc = lib.idevice_get_device_list(ctypes.byref(devices_ptr), ctypes.byref(count))
        if rc != 0 or count.value <= 0 or not devices_ptr:
            return []

        udids: list[str] = []
        for i in range(count.value):
            raw = devices_ptr[i]
            if raw:
                udids.append(raw.decode("utf-8", errors="ignore").strip())
        try:
            lib.idevice_device_list_free(devices_ptr)
        except Exception:
            pass

        for udid in udids:
            if not udid:
                continue
            name = "iPhone"
            dev_h = ctypes.c_void_p()
            ld_h = ctypes.c_void_p()
            name_ptr = ctypes.c_char_p()
            try:
                if lib.idevice_new(ctypes.byref(dev_h), udid.encode("utf-8")) == 0 and dev_h:
                    if (
                        lib.lockdownd_client_new(
                            dev_h, ctypes.byref(ld_h), b"agyfiles"
                        )
                        == 0
                        and ld_h
                    ):
                        if (
                            lib.lockdownd_get_device_name(ld_h, ctypes.byref(name_ptr)) == 0
                            and name_ptr.value
                        ):
                            decoded = name_ptr.value.decode("utf-8", errors="ignore").strip()
                            if decoded:
                                name = decoded
            except Exception:
                pass
            finally:
                if ld_h:
                    try:
                        lib.lockdownd_client_free(ld_h)
                    except Exception:
                        pass
                if dev_h:
                    try:
                        lib.idevice_free(dev_h)
                    except Exception:
                        pass
            found.append((udid, name))
    except Exception:
        return []
    return found


def _discover_iphones_cli() -> list[tuple[str, str]]:
    if not shutil.which("idevice_id"):
        return []
    try:
        res = subprocess.run(
            ["idevice_id", "-l"], capture_output=True, text=True, timeout=3
        )
        if res.returncode != 0:
            return []
        udids = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    except Exception:
        return []

    out: list[tuple[str, str]] = []
    has_info = shutil.which("ideviceinfo") is not None
    for udid in udids:
        name = "iPhone"
        if has_info:
            try:
                info = subprocess.run(
                    ["ideviceinfo", "-u", udid, "-k", "DeviceName"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                if info.returncode == 0 and info.stdout.strip():
                    name = info.stdout.strip()
            except Exception:
                pass
        out.append((udid, name))
    return out


def _discover_iphones_sysfs() -> list[tuple[str, str]]:
    sys_usb = Path("/sys/bus/usb/devices")
    if not sys_usb.is_dir():
        return []
    out: list[tuple[str, str]] = []
    try:
        for dev_dir in sys_usb.iterdir():
            vid_f = dev_dir / "idVendor"
            pid_f = dev_dir / "idProduct"
            if not vid_f.is_file() or not pid_f.is_file():
                continue
            vid = vid_f.read_text(encoding="utf-8", errors="ignore").strip().lower()
            pid = pid_f.read_text(encoding="utf-8", errors="ignore").strip().lower()
            if vid == "05ac" and pid.startswith("12"):
                serial_f = dev_dir / "serial"
                prod_f = dev_dir / "product"
                serial = (
                    serial_f.read_text(encoding="utf-8", errors="ignore").strip()
                    if serial_f.is_file()
                    else dev_dir.name
                )
                prod = (
                    prod_f.read_text(encoding="utf-8", errors="ignore").strip()
                    if prod_f.is_file()
                    else "iPhone"
                )
                out.append((serial, prod or "iPhone"))
    except OSError:
        pass
    return out


def discover_iphone_udids() -> list[tuple[str, str]]:
    """Return list of (udid, friendly_name) for connected iPhones/iOS devices."""
    for fn in (_discover_iphones_ctypes, _discover_iphones_cli, _discover_iphones_sysfs):
        res = fn()
        if res:
            return res
    return []


def discover_mounted_devices() -> list[DeviceEntry]:
    """Scan KIO-Fuse, GVFS, iFuse, and removable media mount directories."""
    devices: list[DeviceEntry] = []
    seen_mps: set[str] = set()
    uid = os.getuid() if hasattr(os, "getuid") else 0
    user = os.environ.get("USER", "")
    run_user = Path(f"/run/user/{uid}")

    def _add_mount(
        mp: Path,
        *,
        kind: str,
        name: str,
        backend: str,
        udid: str = "",
        kio_url: str = "",
    ) -> None:
        mp_str = str(mp)
        if mp_str in seen_mps or not mp.is_dir():
            return
        seen_mps.add(mp_str)
        dcim = _find_dcim_dir(mp)
        devices.append(
            DeviceEntry(
                id=f"{kind}:{udid or mp_str}",
                name=name,
                kind=kind,
                udid=udid,
                kio_url=kio_url,
                mount_point=mp_str,
                mounted=True,
                dcim_path=str(dcim) if dcim is not None else "",
                backend=backend,
            )
        )

    # 1. Linux: KIO-Fuse, GVFS, iFuse, and removable USB media
    if sys.platform.startswith("linux"):
        if run_user.is_dir():
            try:
                for root in run_user.glob("kio-fuse-*"):
                    if not root.is_dir():
                        continue
                    for proto, kind in (("afc", "iphone"), ("mtp", "mtp"), ("camera", "camera")):
                        proto_dir = root / proto
                        if proto_dir.is_dir():
                            for child in proto_dir.iterdir():
                                if child.is_dir():
                                    udid = child.name if kind == "iphone" else ""
                                    label = "iPhone" if kind == "iphone" else child.name
                                    _add_mount(
                                        child,
                                        kind=kind,
                                        name=label,
                                        backend="kio-fuse",
                                        udid=udid,
                                        kio_url=f"{proto}://{child.name}/",
                                    )
            except OSError:
                pass

            gvfs_dir = run_user / "gvfs"
            if gvfs_dir.is_dir():
                try:
                    for child in gvfs_dir.iterdir():
                        if not child.is_dir():
                            continue
                        cname = child.name
                        if cname.startswith("afc:host="):
                            udid = cname.split("afc:host=", 1)[1].split(",", 1)[0]
                            _add_mount(
                                child,
                                kind="iphone",
                                name="iPhone",
                                backend="gvfs",
                                udid=udid,
                                kio_url=f"afc://{udid}/",
                            )
                        elif cname.startswith("gphoto2:host="):
                            _add_mount(child, kind="camera", name=cname, backend="gvfs")
                        elif cname.startswith("mtp:host="):
                            _add_mount(child, kind="mtp", name=cname, backend="gvfs")
                except OSError:
                    pass

        dev_base = _device_mount_base()
        if dev_base.is_dir():
            mounted_set = {mp for _d, mp, _fs in _parse_proc_mounts()}
            try:
                for child in dev_base.iterdir():
                    if child.is_dir() and str(child) in mounted_set:
                        udid = child.name.removeprefix("iphone_") if child.name.startswith("iphone_") else ""
                        _add_mount(
                            child,
                            kind="iphone" if udid else "usb",
                            name="iPhone" if udid else child.name,
                            backend="ifuse" if udid else "fuse",
                            udid=udid,
                        )
            except OSError:
                pass

        if user:
            for base in (Path(f"/media/{user}"), Path(f"/run/media/{user}")):
                if base.is_dir():
                    try:
                        for child in base.iterdir():
                            if child.is_dir():
                                _add_mount(child, kind="usb", name=child.name, backend="usb")
                    except OSError:
                        pass

    elif sys.platform == "darwin":
        volumes = Path("/Volumes")
        if volumes.is_dir():
            try:
                for child in volumes.iterdir():
                    if child.is_dir() and not child.is_symlink():
                        _add_mount(child, kind="usb", name=child.name, backend="macos")
            except OSError:
                pass

    elif sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            for code in range(ord("A"), ord("Z") + 1):
                root = f"{chr(code)}:\\"
                if kernel32.GetDriveTypeW(root) == 2:  # DRIVE_REMOVABLE
                    _add_mount(Path(root), kind="usb", name=root, backend="windows")
        except Exception:
            pass

    return devices


def discover_all_devices() -> list[DeviceEntry]:
    """Merge live connected iPhones with already-mounted KIO-Fuse/GVFS/iFuse/USB devices."""
    mounted = discover_mounted_devices()
    by_udid: dict[str, DeviceEntry] = {}
    others: list[DeviceEntry] = []

    for dev in mounted:
        if dev.udid:
            by_udid[dev.udid] = dev
        else:
            others.append(dev)

    result: list[DeviceEntry] = []
    for udid, friendly in discover_iphone_udids():
        if udid in by_udid:
            existing = by_udid.pop(udid)
            if existing.name == "iPhone" and friendly:
                existing.name = friendly
            result.append(existing)
        else:
            result.append(
                DeviceEntry(
                    id=f"iphone:{udid}",
                    name=friendly or "iPhone",
                    kind="iphone",
                    udid=udid,
                    kio_url=f"afc://{udid}/",
                    mount_point="",
                    mounted=False,
                    dcim_path="",
                    backend="kio-fuse",
                )
            )

    result.extend(by_udid.values())
    result.extend(others)
    return result


def _is_trust_error(msg: str) -> bool:
    low = msg.lower()
    return any(
        tok in low
        for tok in ("trust", "pair", "locked", "passcode", "permission denied", "invalidhostid", "password")
    )


def _friendly_trust_message() -> str:
    return (
        "Unlock your iPhone, tap 'Trust This Computer' on the iPhone screen, "
        "and try again."
    )


def _parse_dbus_mount_path(output: str) -> Optional[str]:
    text = output.strip()
    if not text:
        return None
    if text.startswith("/"):
        return text.splitlines()[0].strip()
    m = re.search(r'string\s+"(/[^"]+)"', text)
    if m:
        return m.group(1)
    m2 = re.search(r"'(/[^']+)'", text)
    if m2:
        return m2.group(1)
    m3 = re.search(r'"(/[^"]+)"', text)
    if m3:
        return m3.group(1)
    return None


def mount_kio_url(url: str, timeout: float = 12.0) -> tuple[Optional[str], str]:
    """Mount a KIO URL (e.g. `afc://<udid>/`) via KDE `org.kde.KIOFuse`."""
    attempts: list[list[str]] = []
    if shutil.which("qdbus6"):
        attempts.append(
            [
                "qdbus6",
                "org.kde.KIOFuse",
                "/org/kde/KIOFuse",
                "org.kde.KIOFuse.VFS.mountUrl",
                url,
            ]
        )
    if shutil.which("gdbus"):
        attempts.append(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.kde.KIOFuse",
                "--object-path",
                "/org/kde/KIOFuse",
                "--method",
                "org.kde.KIOFuse.VFS.mountUrl",
                url,
            ]
        )
    if shutil.which("dbus-send"):
        attempts.append(
            [
                "dbus-send",
                "--session",
                "--print-reply",
                "--type=method_call",
                "--dest=org.kde.KIOFuse",
                "/org/kde/KIOFuse",
                "org.kde.KIOFuse.VFS.mountUrl",
                f"string:{url}",
            ]
        )

    if not attempts:
        return None, "No D-Bus CLI tool found (qdbus6, gdbus, or dbus-send)."

    last_err = ""
    for cmd in attempts:
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            if res.returncode == 0:
                mp = _parse_dbus_mount_path(res.stdout)
                if mp:
                    return mp, ""
            else:
                err = (res.stderr or res.stdout or "").strip()
                if err:
                    last_err = err
                    if _is_trust_error(err):
                        return None, _friendly_trust_message()
        except subprocess.TimeoutExpired:
            last_err = "Timed out waiting for KIO-Fuse."
        except Exception as exc:
            last_err = str(exc)

    if _is_trust_error(last_err):
        return None, _friendly_trust_message()
    return None, last_err or f"Failed to mount {url} via KIO-Fuse."


def mount_device(device: DeviceEntry) -> tuple[Optional[str], str]:
    """Mount a DeviceEntry and return `(mount_point, error_message)`."""
    if device.mounted and device.mount_point and Path(device.mount_point).is_dir():
        return device.mount_point, ""

    if device.kind == "iphone" and device.udid:
        # 1. KDE native KIO-Fuse
        kio_url = device.kio_url or f"afc://{device.udid}/"
        mp, err = mount_kio_url(kio_url)
        if mp:
            return mp, ""
        if _is_trust_error(err):
            return None, _friendly_trust_message()

        # 2. ifuse fallback
        if shutil.which("ifuse"):
            short = re.sub(r"[^A-Za-z0-9_-]", "", device.udid)[:16] or "device"
            target = _device_mount_base() / f"iphone_{short}"
            try:
                target.mkdir(parents=True, exist_ok=True)
                res = subprocess.run(
                    ["ifuse", "--udid", device.udid, str(target)],
                    capture_output=True,
                    text=True,
                    timeout=12,
                )
                if res.returncode == 0 and target.is_dir():
                    return str(target), ""
                if_err = (res.stderr or res.stdout or "").strip()
                if _is_trust_error(if_err):
                    return None, _friendly_trust_message()
                if if_err:
                    err = if_err
            except Exception as exc:
                err = str(exc)

        # 3. gio mount fallback
        if shutil.which("gio"):
            try:
                subprocess.run(
                    ["gio", "mount", f"afc://{device.udid}/"],
                    capture_output=True,
                    text=True,
                    timeout=12,
                )
                uid = os.getuid() if hasattr(os, "getuid") else 0
                gvfs = Path(f"/run/user/{uid}/gvfs")
                if gvfs.is_dir():
                    matches = sorted(gvfs.glob(f"afc:host={device.udid}*"))
                    if matches:
                        return str(matches[0]), ""
            except Exception:
                pass

        return (
            None,
            err
            or (
                "Could not mount iPhone. Make sure it is unlocked and trusted, "
                "or install: sudo apt install kio-fuse kio-extras (or ifuse libimobiledevice-utils)"
            ),
        )

    if device.kio_url:
        return mount_kio_url(device.kio_url)

    return None, "Device does not have a supported mount method."


def unmount_device(device: DeviceEntry) -> tuple[bool, str]:
    """Safely unmount a mounted device entry."""
    mp = device.mount_point
    if not mp:
        return True, "Device is not mounted."

    if device.backend == "kio-fuse":
        return (
            True,
            "KIO-Fuse manages this mount automatically; you can safely unplug once transfers finish.",
        )

    if device.backend == "ifuse":
        for tool in ("fusermount3", "fusermount"):
            if shutil.which(tool):
                res = subprocess.run([tool, "-u", mp], capture_output=True, text=True, timeout=8)
                if res.returncode == 0:
                    return True, f"Unmounted {device.name}."
                return False, (res.stderr or res.stdout or f"Failed to unmount {mp}").strip()
        return False, "fusermount3 / fusermount not found."

    if device.backend == "gvfs":
        if shutil.which("gio"):
            res = subprocess.run(["gio", "mount", "-u", mp], capture_output=True, text=True, timeout=8)
            if res.returncode == 0:
                return True, f"Unmounted {device.name}."
            return False, (res.stderr or res.stdout or f"Failed to unmount {mp}").strip()
        return False, "gio not found."

    if device.backend == "macos":
        if shutil.which("diskutil"):
            res = subprocess.run(
                ["diskutil", "unmount", mp], capture_output=True, text=True, timeout=8
            )
            if res.returncode == 0:
                return True, f"Unmounted {device.name}."
            return False, (res.stderr or res.stdout or f"Failed to unmount {mp}").strip()
        return False, "diskutil not found."

    if device.backend == "usb":
        if shutil.which("udisksctl") and shutil.which("findmnt"):
            fm = subprocess.run(
                ["findmnt", "-n", "-o", "SOURCE", "--target", mp],
                capture_output=True, text=True, timeout=4,
            )
            dev_node = fm.stdout.strip()
            if fm.returncode == 0 and dev_node.startswith("/dev/"):
                res = subprocess.run(
                    ["udisksctl", "unmount", "-b", dev_node], capture_output=True, text=True, timeout=8
                )
                if res.returncode == 0:
                    return True, f"Unmounted {device.name}."
        if shutil.which("gio"):
            res = subprocess.run(["gio", "mount", "-u", mp], capture_output=True, text=True, timeout=8)
            if res.returncode == 0:
                return True, f"Unmounted {device.name}."
        return False, f"Could not unmount {device.name}."

    return False, f"Unsupported backend for unmount: {device.backend}"
