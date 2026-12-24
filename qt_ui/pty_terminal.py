"""Real embedded interactive PTY terminal widget for AgyFiles (lazy-spawned for headless safety)."""

from __future__ import annotations

import os
import re
import signal
import struct
import subprocess
import sys
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QIcon, QKeyEvent, QTextCursor
from PyQt6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    import fcntl
    import pty
    import termios
    HAS_UNIX_PTY = True
except ImportError:
    HAS_UNIX_PTY = False

try:
    import pyte  # type: ignore
    HAS_PYTE = True
except ImportError:
    HAS_PYTE = False


class _MinimalVtScreen:
    """Lightweight ANSI/VT100 screen buffer fallback when `pyte` is not installed."""

    _OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
    _CHARSET_RE = re.compile(r"\x1b[()][A-Za-z0-9]")

    def __init__(self, cols: int = 100, rows: int = 18) -> None:
        self.cols = max(20, cols)
        self.rows = max(4, rows)
        self.lines: list[list[str]] = [[" "] * self.cols for _ in range(self.rows)]
        self.scrollback: list[str] = []
        self.cx = 0
        self.cy = 0
        self._buf = ""

    def resize(self, cols: int, rows: int) -> None:
        self.cols = max(20, cols)
        self.rows = max(4, rows)
        new_lines = [[" "] * self.cols for _ in range(self.rows)]
        for r in range(min(self.rows, len(self.lines))):
            for c in range(min(self.cols, len(self.lines[r]))):
                new_lines[r][c] = self.lines[r][c]
        self.lines = new_lines
        self.cx = min(self.cx, self.cols - 1)
        self.cy = min(self.cy, self.rows - 1)

    def _newline(self) -> None:
        self.cy += 1
        if self.cy >= self.rows:
            top = "".join(self.lines.pop(0)).rstrip()
            self.scrollback.append(top)
            if len(self.scrollback) > 300:
                self.scrollback.pop(0)
            self.lines.append([" "] * self.cols)
            self.cy = self.rows - 1

    def feed(self, text: str) -> None:
        data = self._buf + text
        self._buf = ""
        data = self._OSC_RE.sub("", data)
        data = self._CHARSET_RE.sub("", data)

        i = 0
        n = len(data)
        while i < n:
            ch = data[i]
            if ch == "\x1b":
                if i + 1 >= n:
                    self._buf = data[i:]
                    break
                nxt = data[i + 1]
                if nxt == "[":
                    # Parse CSI sequence
                    j = i + 2
                    while j < n and not ("@" <= data[j] <= "~"):
                        j += 1
                    if j >= n:
                        self._buf = data[i:]
                        break
                    params_str = data[i + 2 : j]
                    cmd = data[j]
                    self._handle_csi(params_str, cmd)
                    i = j + 1
                    continue
                if nxt == "]":
                    # Incomplete OSC sequence
                    self._buf = data[i:]
                    break
                i += 2
                continue
            if ch == "\r":
                self.cx = 0
            elif ch == "\n":
                self._newline()
            elif ch == "\b":
                if self.cx > 0:
                    self.cx -= 1
            elif ch == "\t":
                self.cx = min(self.cols - 1, ((self.cx // 8) + 1) * 8)
            elif ch == "\x07":
                pass
            elif ord(ch) >= 32:
                if self.cx >= self.cols:
                    self.cx = 0
                    self._newline()
                self.lines[self.cy][self.cx] = ch
                self.cx += 1
            i += 1

    def _handle_csi(self, params_str: str, cmd: str) -> None:
        clean = params_str.lstrip("?>=")
        parts = [int(p) if p.isdigit() else 0 for p in clean.split(";")] if clean else []

        def p0(default: int = 1) -> int:
            return parts[0] if parts and parts[0] > 0 else default

        if cmd in ("H", "f"):
            row = (parts[0] if len(parts) >= 1 and parts[0] > 0 else 1) - 1
            col = (parts[1] if len(parts) >= 2 and parts[1] > 0 else 1) - 1
            self.cy = max(0, min(self.rows - 1, row))
            self.cx = max(0, min(self.cols - 1, col))
        elif cmd == "A":
            self.cy = max(0, self.cy - p0())
        elif cmd == "B":
            self.cy = min(self.rows - 1, self.cy + p0())
        elif cmd == "C":
            self.cx = min(self.cols - 1, self.cx + p0())
        elif cmd == "D":
            self.cx = max(0, self.cx - p0())
        elif cmd == "G":
            self.cx = max(0, min(self.cols - 1, p0() - 1))
        elif cmd == "J":
            mode = parts[0] if parts else 0
            if mode == 2:
                self.lines = [[" "] * self.cols for _ in range(self.rows)]
                self.cx = 0
                self.cy = 0
            elif mode == 0:
                for c in range(self.cx, self.cols):
                    self.lines[self.cy][c] = " "
                for r in range(self.cy + 1, self.rows):
                    self.lines[r] = [" "] * self.cols
        elif cmd == "K":
            mode = parts[0] if parts else 0
            if mode == 0:
                for c in range(self.cx, self.cols):
                    self.lines[self.cy][c] = " "
            elif mode == 1:
                for c in range(0, self.cx + 1):
                    self.lines[self.cy][c] = " "
            elif mode == 2:
                self.lines[self.cy] = [" "] * self.cols

    def render_text(self) -> str:
        body = ["".join(row).rstrip() for row in self.lines]
        while body and not body[-1]:
            body.pop()
        combined = self.scrollback[-120:] + body
        return "\n".join(combined)


class _TerminalOutputView(QPlainTextEdit):
    """Read-only monospace view that forwards keyboard events directly to the PTY."""

    raw_input = pyqtSignal(bytes)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        font = QFont("Monospace")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(10)
        self.setFont(font)
        self.setUndoRedoEnabled(False)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)

        if ctrl:
            if key == Qt.Key.Key_C:
                if self.textCursor().hasSelection():
                    self.copy()
                else:
                    self.raw_input.emit(b"\x03")
                event.accept()
                return
            if key == Qt.Key.Key_D:
                self.raw_input.emit(b"\x04")
                event.accept()
                return
            if key == Qt.Key.Key_L:
                self.raw_input.emit(b"\x0c")
                event.accept()
                return
            if key == Qt.Key.Key_Z:
                self.raw_input.emit(b"\x1a")
                event.accept()
                return

        special = {
            Qt.Key.Key_Return: b"\r",
            Qt.Key.Key_Enter: b"\r",
            Qt.Key.Key_Backspace: b"\x7f",
            Qt.Key.Key_Tab: b"\t",
            Qt.Key.Key_Escape: b"\x1b",
            Qt.Key.Key_Up: b"\x1b[A",
            Qt.Key.Key_Down: b"\x1b[B",
            Qt.Key.Key_Right: b"\x1b[C",
            Qt.Key.Key_Left: b"\x1b[D",
            Qt.Key.Key_Home: b"\x1b[H",
            Qt.Key.Key_End: b"\x1b[F",
            Qt.Key.Key_Delete: b"\x1b[3~",
        }
        if key in special:
            self.raw_input.emit(special[key])
            event.accept()
            return

        txt = event.text()
        if txt:
            self.raw_input.emit(txt.encode("utf-8", errors="ignore"))
            event.accept()
            return
        super().keyPressEvent(event)


class PtyTerminalWidget(QWidget):
    """Embedded interactive PTY terminal with lazy spawning and directory sync."""

    _bytes_received = pyqtSignal(bytes)
    close_requested = pyqtSignal()

    def __init__(self, initial_dir: Path, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.cwd = initial_dir if initial_dir.is_dir() else Path.home()
        self._started = False
        self._closing = False
        self._master_fd: Optional[int] = None
        self._proc: Optional[subprocess.Popen] = None
        self._reader_thread = None

        self._cols = 100
        self._rows = 14
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(30)
        self._render_timer.timeout.connect(self._flush_render)
        if HAS_PYTE:
            self._pyte_screen = pyte.Screen(self._cols, self._rows)
            self._pyte_stream = pyte.Stream(self._pyte_screen)
            self._vt = None
        else:
            self._pyte_screen = None
            self._pyte_stream = None
            self._vt = _MinimalVtScreen(self._cols, self._rows)

        vbox = QVBoxLayout(self)
        vbox.setContentsMargins(4, 2, 4, 4)
        vbox.setSpacing(3)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        self.lbl_title = QLabel(f"Terminal ({self.cwd})")
        self.chk_sync = QCheckBox("Sync with active folder")
        self.chk_sync.setChecked(True)

        btn_ctrl_c = QToolButton()
        btn_ctrl_c.setText("Ctrl+C")
        btn_ctrl_c.setAutoRaise(True)
        btn_ctrl_c.clicked.connect(lambda: self.send_bytes(b"\x03"))

        btn_clear = QToolButton()
        btn_clear.setText("Clear")
        btn_clear.setAutoRaise(True)
        btn_clear.clicked.connect(lambda: self.send_bytes(b"\x0c"))

        btn_close = QToolButton()
        btn_close.setIcon(QIcon.fromTheme("window-close"))
        btn_close.setToolTip("Hide Terminal (F4)")
        btn_close.setAutoRaise(True)
        btn_close.clicked.connect(self.close_requested.emit)

        hdr.addWidget(self.lbl_title, 1)
        hdr.addWidget(self.chk_sync)
        hdr.addWidget(btn_ctrl_c)
        hdr.addWidget(btn_clear)
        hdr.addWidget(btn_close)
        vbox.addLayout(hdr)

        self.view = _TerminalOutputView(self)
        self.view.setMaximumHeight(220)
        self.view.raw_input.connect(self.send_bytes)
        vbox.addWidget(self.view, 1)

        self._bytes_received.connect(self._on_bytes)

    def is_started(self) -> bool:
        return self._started

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._closing and not self._started:
            QTimer.singleShot(0, self.ensure_started)

    def ensure_started(self) -> None:
        if self._started or self._closing:
            return
        self._started = True
        self._spawn_shell()
        self.view.setFocus()

    def _spawn_shell(self) -> None:
        import threading

        cwd = str(self.cwd if self.cwd.is_dir() else Path.home())
        env = os.environ.copy()
        env.setdefault("TERM", "xterm-256color")

        if HAS_UNIX_PTY:
            shell = env.get("SHELL") or "/bin/bash"
            if not Path(shell).exists():
                shell = "/bin/sh"
            master_fd, slave_fd = pty.openpty()
            try:
                winsz = struct.pack("HHHH", self._rows, self._cols, 0, 0)
                fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, winsz)
            except Exception:
                pass

            self._proc = subprocess.Popen(
                [shell, "-i"],
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=cwd,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
            os.close(slave_fd)
            self._master_fd = master_fd

            def _read_pty() -> None:
                while not self._closing and self._master_fd is not None:
                    try:
                        chunk = os.read(master_fd, 4096)
                        if not chunk:
                            break
                        self._bytes_received.emit(chunk)
                    except OSError:
                        break

            self._reader_thread = threading.Thread(target=_read_pty, daemon=True)
            self._reader_thread.start()
        else:
            # Windows / pipe fallback
            shell_cmd = ["cmd.exe"] if sys.platform == "win32" else ["/bin/sh"]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            self._proc = subprocess.Popen(
                shell_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=cwd,
                env=env,
                creationflags=creationflags,
            )

            def _read_pipe() -> None:
                assert self._proc is not None and self._proc.stdout is not None
                while not self._closing:
                    chunk = self._proc.stdout.read(1024)
                    if not chunk:
                        break
                    self._bytes_received.emit(chunk)

            self._reader_thread = threading.Thread(target=_read_pipe, daemon=True)
            self._reader_thread.start()

    def _on_bytes(self, data: bytes) -> None:
        text = data.decode("utf-8", errors="replace")
        if self._pyte_stream is not None and self._pyte_screen is not None:
            self._pyte_stream.feed(text)
        elif self._vt is not None:
            self._vt.feed(text)
        else:
            self._pending_raw = getattr(self, "_pending_raw", "") + text
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _flush_render(self) -> None:
        if self._pyte_stream is not None and self._pyte_screen is not None:
            rendered = "\n".join(line.rstrip() for line in self._pyte_screen.display).rstrip()
        elif self._vt is not None:
            rendered = self._vt.render_text()
        else:
            rendered = getattr(self, "_pending_raw", "")
            self._pending_raw = ""
        self.view.setPlainText(rendered)
        cursor = self.view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.view.setTextCursor(cursor)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        try:
            fm = self.view.fontMetrics()
            cw = max(1, fm.horizontalAdvance("M"))
            ch = max(1, fm.lineSpacing())
            cols = max(20, (self.view.viewport().width() - 8) // cw)
            rows = max(4, (self.view.viewport().height() - 8) // ch)
            if cols == self._cols and rows == self._rows:
                return
            self._cols = cols
            self._rows = rows
            if self._pyte_screen is not None and hasattr(self._pyte_screen, "resize"):
                self._pyte_screen.resize(rows, cols)
            if HAS_UNIX_PTY and self._master_fd is not None:
                fcntl.ioctl(
                    self._master_fd,
                    termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0),
                )
        except Exception:
            pass

    def send_bytes(self, data: bytes) -> None:
        if not self._started or self._closing:
            return
        if self._master_fd is not None:
            try:
                os.write(self._master_fd, data)
            except OSError:
                pass
        elif self._proc is not None and self._proc.stdin is not None:
            try:
                self._proc.stdin.write(data)
                self._proc.stdin.flush()
            except OSError:
                pass

    def send_command(self, cmd: str) -> None:
        self.ensure_started()
        text = cmd.rstrip("\r\n") + "\n"
        self.send_bytes(text.encode("utf-8"))

    def restart(self) -> None:
        self.shutdown()
        self._closing = False
        self._started = False
        self._vt = _MinimalVtScreen()
        if getattr(self, "_pyte_screen", None) is not None:
            try:
                self._pyte_screen.reset()
            except Exception:
                pass
        self.view.setPlainText("")
        self.ensure_started()

    def sync_dir(self, directory: Path) -> None:
        if not directory.is_dir():
            return
        self.cwd = directory
        self.lbl_title.setText(f"Terminal ({directory})")
        if self._started and self.chk_sync.isChecked():
            if HAS_UNIX_PTY and self._master_fd is not None and self._proc is not None:
                try:
                    if os.tcgetpgrp(self._master_fd) != os.getpgid(self._proc.pid):
                        return
                except OSError:
                    pass
            escaped = str(directory).replace("'", "'\\''")
            self.send_bytes(f" cd '{escaped}'\n".encode("utf-8"))

    def shutdown(self) -> None:
        self._closing = True
        if self._master_fd is not None:
            fd = self._master_fd
            self._master_fd = None
            try:
                os.close(fd)
            except OSError:
                pass
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                if HAS_UNIX_PTY and hasattr(os, "killpg"):
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
                proc.wait(timeout=1.2)
            except Exception:
                try:
                    if HAS_UNIX_PTY and hasattr(os, "killpg"):
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
