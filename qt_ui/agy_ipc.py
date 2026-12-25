"""Companion IPC bridge for the 4-app AgyApps suite:
agyfiles <-> agydesk <-> agemacs <-> agymolden.

Uses QLocalServer / QLocalSocket (JSON-line payloads) so opening files or
directories reuses running instances instead of spawning duplicate windows,
with clean subprocess fallback when an app is not yet running.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtNetwork import QLocalServer, QLocalSocket

AGEMACS_IPC = "agemacs_companion_ipc"
AGYMOLDEN_IPC = "agymolden_companion_ipc"
AGYDESK_IPC = "agydesk_companion_ipc"
AGYFILES_IPC = "agyfiles_companion_ipc"
AGYPDF_IPC = "agypdf_companion_ipc"
AGYOPS_IPC = "agyops_companion_ipc"

_AGYAPPS_ROOT = Path(__file__).resolve().parent.parent.parent


def ipc_server_name(base: str) -> str:
    if hasattr(os, "getuid"):
        return f"{base}_{os.getuid()}"
    return base


def clean_subprocess_env() -> dict[str, str]:
    """Return an environment stripped of AppImage / PyInstaller / Qt / venv variables."""
    env = os.environ.copy()
    for var in (
        "APPIMAGE",
        "APPDIR",
        "OWD",
        "ARGV0",
        "PYTHONHOME",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "QT_QPA_PLATFORM",
        "PYOPENGL_PLATFORM",
        "QT_SCALE_FACTOR",
        "QT_SCREEN_SCALE_FACTORS",
        "QT_AUTO_SCREEN_SCALE_FACTOR",
        "QT_ENABLE_HIGHDPI_SCALING",
        "QT_SCALE_FACTOR_ROUNDING_POLICY",
        "QT_PLUGIN_PATH",
        "_AGYMOLDEN_LIBSTDCPP_CHECKED",
        "_MEIPASS",
        "_MEIPASS2",
    ):
        env.pop(var, None)
    if "_AGYMOLDEN_ORIG_LD_PRELOAD" in env:
        orig_preload = env.pop("_AGYMOLDEN_ORIG_LD_PRELOAD")
        if orig_preload:
            env["LD_PRELOAD"] = orig_preload
        else:
            env.pop("LD_PRELOAD", None)
    if "LD_LIBRARY_PATH_ORIG" in env:
        env["LD_LIBRARY_PATH"] = env.pop("LD_LIBRARY_PATH_ORIG")
    elif "LD_LIBRARY_PATH" in env:
        parts = [p for p in env["LD_LIBRARY_PATH"].split(os.pathsep) if "/tmp/.mount_" not in p]
        if parts:
            env["LD_LIBRARY_PATH"] = os.pathsep.join(parts)
        else:
            env.pop("LD_LIBRARY_PATH", None)
    if "XDG_DATA_DIRS" in env:
        parts = [p for p in env["XDG_DATA_DIRS"].split(os.pathsep) if "/tmp/.mount_" not in p]
        if parts:
            env["XDG_DATA_DIRS"] = os.pathsep.join(parts)
        else:
            env.pop("XDG_DATA_DIRS", None)
    return env


def send_ipc(server_name: str, payload: dict[str, Any], timeout_ms: int = 250) -> bool:
    """Send a JSON payload to a running companion app's QLocalServer."""
    candidates = [ipc_server_name(server_name)]
    if candidates[0] != server_name:
        candidates.append(server_name)
    data = (json.dumps(payload) + "\n").encode("utf-8")
    for cand in candidates:
        sock = QLocalSocket()
        try:
            sock.connectToServer(cand)
            if not sock.waitForConnected(timeout_ms):
                continue
            sock.write(data)
            sock.flush()
            sock.waitForBytesWritten(timeout_ms)
            sock.disconnectFromServer()
            if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
                sock.waitForDisconnected(80)
            return True
        except Exception:
            continue
        finally:
            sock.abort()
            sock.deleteLater()
    return False


def probe_and_prepare_server(server: QLocalServer, server_name: str) -> bool:
    """Remove stale socket if no live instance responds, then listen."""
    target_name = ipc_server_name(server_name)
    probe = QLocalSocket()
    probe.connectToServer(target_name)
    live = probe.waitForConnected(80)
    probe.abort()
    probe.deleteLater()
    if not live:
        QLocalServer.removeServer(target_name)
    return server.listen(target_name)


def resolve_app_cmd(app_name: str, configured: str = "") -> list[str]:
    """Resolve an AgyApp launch command, checking configured cmd, PATH, and sibling repos."""
    cand = (configured or "").strip()
    if cand:
        found = shutil.which(cand)
        if found:
            return [found]
        p = Path(cand).expanduser()
        if p.is_file():
            return [str(p)]

    found = shutil.which(app_name)
    if found:
        return [found]

    # Sibling repo fallbacks in /home/.../Programs/agyapps/
    if app_name == "agemacs":
        launcher = _AGYAPPS_ROOT / "agemacs" / "agemacs"
        if launcher.is_file() and os.access(launcher, os.X_OK):
            return [str(launcher)]
        script = _AGYAPPS_ROOT / "agemacs" / "editor.py"
        venv_py = _AGYAPPS_ROOT / "agemacs" / ".venv" / "bin" / "python"
        if script.is_file():
            py = str(venv_py) if venv_py.is_file() else sys.executable
            return [py, str(script)]
    elif app_name == "agydesk":
        script = _AGYAPPS_ROOT / "agydesk" / "qt_ui" / "agydesk_qt.py"
        if script.is_file():
            return [sys.executable, str(script)]
    elif app_name == "agymolden":
        venv_bin = _AGYAPPS_ROOT / "agymolden" / ".venv" / "bin" / "agymolden"
        if venv_bin.is_file():
            return [str(venv_bin)]
    elif app_name == "agyfiles":
        script = _AGYAPPS_ROOT / "agyfiles" / "qt_ui" / "agyfiles_qt.py"
        if script.is_file():
            return [sys.executable, str(script)]
    elif app_name == "agypdf":
        venv_bin = _AGYAPPS_ROOT / "agypdf" / ".venv" / "bin" / "agypdf"
        if venv_bin.is_file():
            return [str(venv_bin)]
    elif app_name == "agyops":
        venv_bin = _AGYAPPS_ROOT / "agyops" / ".venv" / "bin" / "agyops"
        if venv_bin.is_file():
            return [str(venv_bin)]

    return [cand or app_name]


def open_in_agemacs(
    files: Optional[list[str]] = None,
    directory: Optional[str] = None,
    line: Optional[int] = None,
    configured_cmd: str = "agemacs",
) -> str:
    """Open files or a directory in running Agemacs via IPC, or spawn it."""
    clean_files = [str(f) for f in (files or []) if Path(f).is_file()]
    if clean_files:
        payload: dict[str, Any] = {"action": "open", "files": clean_files}
        if line is not None:
            payload["line"] = int(line)
        if send_ipc(AGEMACS_IPC, payload):
            return "ipc"
        cmd = resolve_app_cmd("agemacs", configured_cmd) + clean_files
    elif directory and Path(directory).is_dir():
        if send_ipc(AGEMACS_IPC, {"action": "open_dir", "dir": str(directory)}):
            return "ipc"
        cmd = resolve_app_cmd("agemacs", configured_cmd) + [str(directory)]
    else:
        return "noop"

    subprocess.Popen(cmd, env=clean_subprocess_env(), start_new_session=True)
    return "spawn"


def open_in_agymolden(file_path: str, configured_cmd: str = "agymolden") -> str:
    """Open a molecular/chemistry file in running AgyMolden via IPC, or spawn it."""
    p = str(file_path)
    if send_ipc(AGYMOLDEN_IPC, {"action": "open", "file": p}):
        return "ipc"
    cmd = resolve_app_cmd("agymolden", configured_cmd) + [p]
    subprocess.Popen(cmd, env=clean_subprocess_env(), start_new_session=True)
    return "spawn"


def open_in_agydesk(
    root_dir: str,
    tab: str = "search",
    query: str = "",
    configured_cmd: str = "agydesk",
) -> str:
    """Open AgyDesk scoped to *root_dir* (and optional tab/query) via IPC, or spawn it."""
    payload: dict[str, Any] = {"action": "search", "root": str(root_dir), "tab": tab}
    if query:
        payload["query"] = query
    if send_ipc(AGYDESK_IPC, payload):
        return "ipc"
    cmd = resolve_app_cmd("agydesk", configured_cmd) + [str(root_dir), "--tab", tab]
    if query:
        cmd.extend(["--query", query])
    subprocess.Popen(cmd, env=clean_subprocess_env(), start_new_session=True)
    return "spawn"


def reveal_in_agyfiles(path: str, configured_cmd: str = "agyfiles") -> str:
    """Reveal a file or directory in running AgyFiles via IPC, or spawn it."""
    p = Path(path)
    if send_ipc(AGYFILES_IPC, {"action": "reveal", "path": str(p)}):
        return "ipc"
    target_dir = str(p if p.is_dir() else p.parent)
    cmd = resolve_app_cmd("agyfiles", configured_cmd) + [target_dir]
    subprocess.Popen(cmd, env=clean_subprocess_env(), start_new_session=True)
    return "spawn"


def open_in_agypdf(pdf_path: str, configured_cmd: str = "agypdf") -> str:
    """Open a PDF in running AgyPDF via IPC, or spawn it."""
    p = str(pdf_path)
    if send_ipc(AGYPDF_IPC, {"action": "open", "files": [p]}):
        return "ipc"
    cmd = resolve_app_cmd("agypdf", configured_cmd) + [p]
    subprocess.Popen(cmd, env=clean_subprocess_env(), start_new_session=True)
    return "spawn"


def open_in_agyops(action: str = "show", configured_cmd: str = "agyops") -> str:
    """Focus running AgyOps via IPC, or spawn it."""
    if send_ipc(AGYOPS_IPC, {"action": action}):
        return "ipc"
    cmd = resolve_app_cmd("agyops", configured_cmd)
    subprocess.Popen(cmd, env=clean_subprocess_env(), start_new_session=True)
    return "spawn"
