"""Persistent JSON-RPC bridge to the `agyfiles --worker` Rust backend."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

ROOT_DIR = Path(__file__).resolve().parent.parent
UI_DIR = Path(__file__).resolve().parent


def resolve_agyfiles_binary() -> Optional[Path]:
    """Resolve the Rust `agyfiles` binary in priority order:
    1. AGYFILES_BIN env var
    2. ROOT_DIR/target/release/agyfiles(.exe)
    3. Sibling binary next to agyfiles_qt.py / installed bundle
    4. shutil.which("agyfiles")
    """
    exe = "agyfiles.exe" if sys.platform == "win32" else "agyfiles"

    env_bin = os.environ.get("AGYFILES_BIN", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file():
            return p

    release_bin = ROOT_DIR / "target" / "release" / exe
    if release_bin.is_file():
        return release_bin

    sibling_bin = UI_DIR / exe
    if sibling_bin.is_file():
        return sibling_bin

    which_bin = shutil.which("agyfiles")
    if which_bin:
        return Path(which_bin)

    return None


class RustBridgeError(RuntimeError):
    """Raised when the Rust worker reports an error or is unavailable."""


class RustBridge(QObject):
    """Thread-safe persistent JSON-RPC client managing `agyfiles --worker`."""

    dirs_changed = pyqtSignal(list)
    tasks_updated = pyqtSignal(dict)
    worker_restarted = pyqtSignal()

    def __init__(self, parent: Optional[QObject] = None, auto_start: bool = True) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._next_id = 1
        self._closing = False
        self._watched_dirs: list[str] = []
        self._binary_path = resolve_agyfiles_binary()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(400)
        self._poll_timer.timeout.connect(self._on_poll_tick)

        if auto_start and self._binary_path is not None:
            try:
                self._ensure_process()
            except Exception:
                pass

    @property
    def binary_path(self) -> Optional[Path]:
        return self._binary_path

    def is_available(self) -> bool:
        if self._binary_path is None:
            self._binary_path = resolve_agyfiles_binary()
        return self._binary_path is not None and self._binary_path.is_file()

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _ensure_process(self) -> subprocess.Popen[str]:
        if self._closing:
            raise RustBridgeError("RustBridge is shutting down")
        if self._proc is not None:
            if self._proc.poll() is None:
                return self._proc
            was_started_before = True
            self._terminate_proc_locked()
        else:
            was_started_before = False
        if self._binary_path is None:
            self._binary_path = resolve_agyfiles_binary()
        if self._binary_path is None or not self._binary_path.is_file():
            raise RustBridgeError("agyfiles binary not found")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        self._proc = subprocess.Popen(
            [str(self._binary_path), "--worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )
        if was_started_before:
            # Re-register watched directories after an unexpected worker restart
            if self._watched_dirs:
                try:
                    self._send_locked("watcher.watch", {"dirs": self._watched_dirs})
                except Exception:
                    pass
            self.worker_restarted.emit()
        return self._proc

    def _send_locked(self, method: str, params: Optional[dict[str, Any]] = None) -> Any:
        proc = self._ensure_process()
        assert proc.stdin is not None and proc.stdout is not None
        req_id = self._next_id
        self._next_id += 1
        payload = json.dumps({"id": req_id, "method": method, "params": params or {}})
        try:
            proc.stdin.write(payload + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
        except (BrokenPipeError, OSError) as exc:
            # Retry once after restarting worker
            self._terminate_proc_locked()
            proc = self._ensure_process()
            assert proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write(payload + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
            except Exception as exc2:
                raise RustBridgeError(f"Worker communication failed: {exc2}") from exc

        if not line:
            self._terminate_proc_locked()
            proc = self._ensure_process()
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(payload + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
            if not line:
                raise RustBridgeError("Worker closed stdout unexpectedly")

        try:
            resp = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RustBridgeError(f"Invalid JSON from worker: {exc}") from exc

        if not resp.get("ok", False):
            raise RustBridgeError(resp.get("error") or f"RPC error in {method}")
        return resp.get("result")

    def call(self, method: str, params: Optional[dict[str, Any]] = None) -> Any:
        with self._lock:
            return self._send_locked(method, params)

    def _terminate_proc_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass

    def start_polling(self, interval_ms: int = 400) -> None:
        self._poll_timer.setInterval(max(150, interval_ms))
        if not self._poll_timer.isActive():
            self._poll_timer.start()

    def stop_polling(self) -> None:
        if self._poll_timer.isActive():
            self._poll_timer.stop()

    def _on_poll_tick(self) -> None:
        if self._closing or not self.is_available():
            return
        try:
            changed = self.poll_watched()
            if changed:
                self.dirs_changed.emit(changed)
        except Exception:
            pass
        try:
            tasks_info = self.poll_tasks()
            if tasks_info.get("running_count", 0) > 0 or tasks_info.get("last_message"):
                self.tasks_updated.emit(tasks_info)
        except Exception:
            pass

    def shutdown(self) -> None:
        self._closing = True
        self.stop_polling()
        with self._lock:
            self._terminate_proc_locked()

    # ---- High-level engine helpers ----

    def ping(self) -> dict[str, Any]:
        return self.call("ping")

    # 1. Remote & VPN
    def list_vpns(self) -> list[dict[str, Any]]:
        return self.call("remote.list_vpns").get("vpns", [])

    def connect_vpn(
        self, name: str, username: str = "", vpn_pass: str = "", sudo_pass: str = ""
    ) -> str:
        return self.call(
            "remote.connect_vpn",
            {"name": name, "username": username, "vpn_pass": vpn_pass, "sudo_pass": sudo_pass},
        ).get("message", "")

    def disconnect_vpn(self, name: str) -> str:
        return self.call("remote.disconnect_vpn", {"name": name}).get("message", "")

    def list_mounts(self) -> list[dict[str, Any]]:
        return self.call("remote.list_mounts").get("mounts", [])

    def mount_remote(
        self,
        name: str,
        protocol: str = "sshfs",
        host: str = "",
        remote_path: str = ".",
        port: str = "",
        vpn_name: str = "",
        password: str = "",
    ) -> str:
        params: dict[str, Any] = {
            "name": name,
            "protocol": protocol,
            "host": host or name,
            "remote_path": remote_path,
            "port": port,
            "vpn_name": vpn_name,
        }
        if password:
            params["password"] = password
        return self.call("remote.mount", params).get("mount_point", "")

    def unmount_remote(self, mount_point: str) -> str:
        return self.call("remote.unmount", {"mount_point": mount_point}).get("message", "")

    def rsync_transfer(
        self, sources: list[str], dest_dir: str, exclude_scratch: bool = True
    ) -> str:
        return self.call(
            "remote.rsync",
            {"sources": sources, "dest_dir": dest_dir, "exclude_scratch": exclude_scratch},
        ).get("message", "")

    # 2. Git status
    def git_status(self, directory: str | Path) -> dict[str, Any]:
        return self.call("git.status", {"dir": str(directory)})

    # 3. Smart clean
    def smart_clean_scan(
        self, root: str | Path, patterns: Optional[list[str]] = None
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"root": str(root)}
        if patterns:
            params["patterns"] = patterns
        return self.call("clean.scan", params).get("candidates", [])

    def smart_clean_trash(self, paths: list[str], permanent: bool = False) -> int:
        return int(self.call("clean.trash", {"paths": paths, "permanent": permanent}).get("removed", 0))

    # 4. Bulk rename
    def rename_plan(
        self,
        paths: list[str],
        mode: str = "find_replace",
        find: str = "",
        replace: str = "",
        use_regex: bool = False,
        case_sensitive: bool = False,
        pattern: str = "{name}_{###}.{ext}",
        start: int = 1,
        step: int = 1,
    ) -> list[dict[str, Any]]:
        return self.call(
            "rename.plan",
            {
                "paths": paths,
                "mode": mode,
                "find": find,
                "replace": replace,
                "use_regex": use_regex,
                "case_sensitive": case_sensitive,
                "pattern": pattern,
                "start": start,
                "step": step,
            },
        ).get("items", [])

    def rename_execute(self, items: list[dict[str, Any]]) -> int:
        return int(self.call("rename.execute", {"items": items}).get("renamed", 0))

    # 5. Dir sync
    def sync_compare(
        self, left_dir: str | Path, right_dir: str | Path, show_hidden: bool = False
    ) -> dict[str, Any]:
        return self.call(
            "sync.compare",
            {"left_dir": str(left_dir), "right_dir": str(right_dir), "show_hidden": show_hidden},
        )

    # 6. Undo / Redo
    def undo_push(
        self, kind: str, *, from_path: str = "", to_path: str = "", path: str = ""
    ) -> None:
        self.call("undo.push", {"kind": kind, "from": from_path, "to": to_path, "path": path})

    def undo(self) -> dict[str, Any]:
        return self.call("undo.undo")

    def redo(self) -> dict[str, Any]:
        return self.call("undo.redo")

    # 7. Tasks
    def start_copy(
        self, sources: list[str], dest_dir: str | Path, overwrite: bool = False
    ) -> int:
        return int(
            self.call(
                "tasks.start_copy",
                {"sources": sources, "dest_dir": str(dest_dir), "overwrite": overwrite},
            ).get("id", 0)
        )

    def start_move(
        self, sources: list[str], dest_dir: str | Path, overwrite: bool = False
    ) -> int:
        return int(
            self.call(
                "tasks.start_move",
                {"sources": sources, "dest_dir": str(dest_dir), "overwrite": overwrite},
            ).get("id", 0)
        )

    def start_compress(self, sources: list[str], dest_dir: str | Path) -> int:
        return int(
            self.call(
                "tasks.start_compress", {"sources": sources, "dest_dir": str(dest_dir)}
            ).get("id", 0)
        )

    def start_extract(self, archive_path: str | Path) -> int:
        return int(
            self.call("tasks.start_extract", {"archive_path": str(archive_path)}).get("id", 0)
        )

    def poll_tasks(self) -> dict[str, Any]:
        return self.call("tasks.poll")

    def cancel_task(self, task_id: int) -> None:
        self.call("tasks.cancel", {"id": task_id})

    def clear_finished_tasks(self) -> None:
        self.call("tasks.clear_finished")

    # 8. Watcher
    def watch_dirs(self, dirs: list[str | Path]) -> None:
        clean = [str(d) for d in dirs if d and not str(d).startswith("archive://")]
        self._watched_dirs = clean
        if self.is_available():
            self.call("watcher.watch", {"dirs": clean})

    def poll_watched(self, debounce_ms: int = 120) -> list[str]:
        return self.call("watcher.poll", {"debounce_ms": debounce_ms}).get("changed", [])

    # Auxiliary helpers
    def generate_thumbnail(self, path: str | Path, size: int = 96) -> Optional[str]:
        return self.call("thumb.generate", {"path": str(path), "size": size}).get("thumb_path")

    def highlight_line(self, line: str, dark: bool = True) -> list[dict[str, str]]:
        return self.call("console.highlight_line", {"line": line, "dark": dark}).get("spans", [])

    def list_templates(self) -> list[dict[str, Any]]:
        return self.call("templates.list").get("templates", [])

    def render_template(self, template: str, values: dict[str, str]) -> dict[str, Any]:
        return self.call("templates.render", {"template": template, "values": values})
