"""Restored USER_GUIDE.md superpowers for AgyFiles Qt6.

Provides:
- Lf / Vim / Emacs keyboard navigation & chord handler (gg, yy, Shift+X, Shift+P, etc.)
- Permissions (chmod) dialog & +x executable toggle
- Quick-Jump (Ctrl+J) fuzzy dialog (recent dirs + zoxide)
- Command Template / Run Calculation dialog (r) backed by cmd_templates.rs
- Add Remote SSH/SFTP/FTP/VPN dialog (+ Add)
- Glob Select dialog
- Async SubfolderSizeWorker (Alt+Shift+S)
"""

from __future__ import annotations

import fnmatch
import os
import stat
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from PyQt6.QtCore import QEvent, QModelIndex, QObject, QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QKeyEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    from agyfiles_qt import AgyFilesWindow


class SubfolderSizeWorker(QThread):
    """Compute recursive directory sizes asynchronously without blocking the UI."""

    size_ready = pyqtSignal(str, int)
    finished_all = pyqtSignal(int)

    def __init__(self, dirs: list[Path], parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.dirs = dirs

    def run(self) -> None:
        count = 0
        for d in self.dirs:
            if self.isInterruptionRequested():
                break
            total = 0
            try:
                for root, _dnames, fnames in os.walk(d, followlinks=False):
                    if self.isInterruptionRequested():
                        break
                    for fn in fnames:
                        try:
                            total += os.lstat(os.path.join(root, fn)).st_size
                        except OSError:
                            pass
            except OSError:
                pass
            self.size_ready.emit(str(d), total)
            count += 1
        self.finished_all.emit(count)


class PermissionsDialog(QDialog):
    """KDE-styled chmod dialog with octal input and rwx checkboxes."""

    def __init__(self, target: Path, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.target = target
        self.setWindowTitle(f"Permissions — {target.name}")
        self.resize(340, 240)
        mode = stat.S_IMODE(target.stat().st_mode)

        vbox = QVBoxLayout(self)
        vbox.setContentsMargins(11, 11, 11, 11)
        vbox.setSpacing(6)

        grid_box = QGroupBox("Access Bits")
        grid = QGridLayout(grid_box)
        self._checks: dict[int, QCheckBox] = {}
        roles = [
            ("Owner", (stat.S_IRUSR, stat.S_IWUSR, stat.S_IXUSR)),
            ("Group", (stat.S_IRGRP, stat.S_IWGRP, stat.S_IXGRP)),
            ("Others", (stat.S_IROTH, stat.S_IWOTH, stat.S_IXOTH)),
        ]
        for col, h in enumerate(["Read", "Write", "Execute"], start=1):
            grid.addWidget(QLabel(h), 0, col)
        for row, (label, bits) in enumerate(roles, start=1):
            grid.addWidget(QLabel(label), row, 0)
            for col, bit in enumerate(bits, start=1):
                cb = QCheckBox()
                cb.setChecked(bool(mode & bit))
                cb.stateChanged.connect(self._sync_octal_from_checks)
                self._checks[bit] = cb
                grid.addWidget(cb, row, col)
        vbox.addWidget(grid_box)

        oct_row = QHBoxLayout()
        oct_row.addWidget(QLabel("Octal:"))
        self.octal_edit = QLineEdit(f"{mode:03o}")
        self.octal_edit.setMaxLength(4)
        self.octal_edit.textEdited.connect(self._sync_checks_from_octal)
        oct_row.addWidget(self.octal_edit, 1)
        vbox.addLayout(oct_row)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        vbox.addWidget(btns)

    def _sync_octal_from_checks(self) -> None:
        val = 0
        for bit, cb in self._checks.items():
            if cb.isChecked():
                val |= bit
        self.octal_edit.blockSignals(True)
        self.octal_edit.setText(f"{val:03o}")
        self.octal_edit.blockSignals(False)

    def _sync_checks_from_octal(self, text: str) -> None:
        try:
            val = int(text.strip(), 8)
        except ValueError:
            return
        for bit, cb in self._checks.items():
            cb.blockSignals(True)
            cb.setChecked(bool(val & bit))
            cb.blockSignals(False)

    def selected_mode(self) -> int:
        try:
            return int(self.octal_edit.text().strip(), 8)
        except ValueError:
            return 0o644


class QuickJumpDialog(QDialog):
    """Ctrl+J Quick-Jump fuzzy dialog combining recent dirs, zoxide, and Places."""

    def __init__(self, candidates: list[str], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Quick-Jump (Recent & zoxide)")
        self.resize(560, 380)
        self._all = list(dict.fromkeys(candidates))

        vbox = QVBoxLayout(self)
        vbox.setContentsMargins(11, 11, 11, 11)
        vbox.setSpacing(6)

        self.query = QLineEdit()
        self.query.setPlaceholderText("Type to fuzzy-filter directories...")
        self.query.textChanged.connect(self._filter)
        vbox.addWidget(self.query)

        self.list_w = QListWidget()
        self.list_w.itemDoubleClicked.connect(lambda _it: self.accept())
        vbox.addWidget(self.list_w, 1)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        vbox.addWidget(btns)
        self._filter("")
        self.query.setFocus()

    def _filter(self, text: str) -> None:
        q = text.strip().lower()
        self.list_w.clear()
        for c in self._all:
            if not q or q in c.lower():
                self.list_w.addItem(QListWidgetItem(QIcon.fromTheme("folder"), c))
        if self.list_w.count() > 0:
            self.list_w.setCurrentRow(0)

    def selected_path(self) -> Optional[str]:
        it = self.list_w.currentItem()
        return it.text() if it is not None else None


class AddRemoteDialog(QDialog):
    """+ Add Remote SSH/SFTP/FTP/VPN connection dialog."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add Remote Connection (SSH / SFTP / FTP)")
        self.resize(440, 290)

        vbox = QVBoxLayout(self)
        vbox.setContentsMargins(11, 11, 11, 11)
        vbox.setSpacing(6)

        form = QFormLayout()
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("e.g. work-cluster")
        self.cb_proto = QComboBox()
        self.cb_proto.addItems(["sftp", "ftp"])
        self.ed_host = QLineEdit()
        self.ed_host.setPlaceholderText("user@host")
        self.ed_path = QLineEdit(".")
        self.sp_port = QSpinBox()
        self.sp_port.setRange(1, 65535)
        self.sp_port.setValue(22)
        self.ed_vpn = QLineEdit()
        self.ed_vpn.setPlaceholderText("Optional VPN name / tailscale / command")
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_pass.setPlaceholderText("Optional (leave blank for SSH keys / prompt)")
        self.chk_store = QCheckBox("Store password for this connection")

        form.addRow("Name:", self.ed_name)
        form.addRow("Protocol:", self.cb_proto)
        form.addRow("Host (user@host):", self.ed_host)
        form.addRow("Remote Path:", self.ed_path)
        form.addRow("Port:", self.sp_port)
        form.addRow("VPN / Pre-connect:", self.ed_vpn)
        form.addRow("Password:", self.ed_pass)
        form.addRow("", self.chk_store)
        vbox.addLayout(form)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        vbox.addWidget(btns)

    def result_remote(self) -> dict:
        return {
            "name": self.ed_name.text().strip() or self.ed_host.text().strip(),
            "protocol": self.cb_proto.currentText(),
            "host": self.ed_host.text().strip(),
            "remote_path": self.ed_path.text().strip() or ".",
            "port": int(self.sp_port.value()),
            "vpn": self.ed_vpn.text().strip(),
            "password": self.ed_pass.text(),
            "store_password": self.chk_store.isChecked(),
        }


class RunTemplateDialog(QDialog):
    """Run Calculation / Command Template dialog backed by cmd_templates.rs."""

    def __init__(
        self,
        templates: list[dict],
        selected_file: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Run Calculation / Command Template")
        self.resize(500, 300)
        self._templates = templates

        vbox = QVBoxLayout(self)
        vbox.setContentsMargins(11, 11, 11, 11)
        vbox.setSpacing(6)

        form = QFormLayout()
        self.cb_tpl = QComboBox()
        for tpl in templates:
            self.cb_tpl.addItem(tpl.get("name", tpl.get("id", "Template")), tpl)
        self.cb_tpl.currentIndexChanged.connect(self._update_preview)
        self.ed_file = QLineEdit(selected_file)
        self.ed_cmd = QLineEdit()
        form.addRow("Template:", self.cb_tpl)
        form.addRow("Target File:", self.ed_file)
        form.addRow("Command:", self.ed_cmd)
        vbox.addLayout(form)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        vbox.addWidget(btns)
        self._update_preview()

    def _update_preview(self) -> None:
        tpl = self.cb_tpl.currentData() or {}
        raw = tpl.get("command", "")
        fname = self.ed_file.text().strip()
        stem = Path(fname).stem if fname else ""
        self.ed_cmd.setText(raw.replace("{file}", fname).replace("{stem}", stem))

    def command_text(self) -> str:
        return self.ed_cmd.text().strip()


class LfKeyFilter(QObject):
    """EventFilter implementing lf / Vim / Emacs keybindings for AgyFilesWindow."""

    def __init__(self, win: "AgyFilesWindow") -> None:
        super().__init__(win)
        self.win = win
        self._pending_chord: str = ""
        self._chord_timer = QTimer(self)
        self._chord_timer.setSingleShot(True)
        self._chord_timer.timeout.connect(lambda: setattr(self, "_pending_chord", ""))

    def _in_text_input(self) -> bool:
        fw = self.win.focusWidget()
        return isinstance(fw, (QLineEdit, QPlainTextEdit, QTextEdit))

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.KeyPress or not isinstance(event, QKeyEvent):
            return False
        if not isinstance(obj, QWidget):
            return False

        key = event.key()
        mods = event.modifiers()
        text = event.text()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)

        # Focus cycle works even from terminal/preview
        if key == Qt.Key.Key_Tab and (mods & Qt.KeyboardModifier.ControlModifier):
            self.win._cycle_focus(reverse=bool(mods & Qt.KeyboardModifier.ShiftModifier))
            return True

        if self._in_text_input():
            return False

        # Always let Qt handle native Shift+Arrow / Shift+Home / Shift+End region selection
        _nav_keys = (
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
            Qt.Key.Key_Home,
            Qt.Key.Key_End,
            Qt.Key.Key_PageUp,
            Qt.Key.Key_PageDown,
        )
        if shift and not ctrl and not alt and key in _nav_keys:
            return False

        # Fast-path Ctrl+X 3 chord
        if self._pending_chord == "ctrl+x" and (text == "3" or key == Qt.Key.Key_3):
            self._pending_chord = ""
            self._chord_timer.stop()
            self.win.toggle_dual_pane()
            return True

        if ctrl and not alt and key == Qt.Key.Key_X:
            self._pending_chord = "ctrl+x"
            self._chord_timer.start(1200)
            self.win.statusBar().showMessage("Chord: Ctrl+X ...", 1200)
            return True

        # Configurable chorded hotkey engine
        if hasattr(self.win, "_hotkey_engine") and hasattr(self.win, "dispatch_hotkey"):
            action = self.win._hotkey_engine.handle_event(
                event, in_text_input=False
            )
            if action is not None and self.win.dispatch_hotkey(action):
                return True
            if self.win._hotkey_engine.pending_text():
                self.win.statusBar().showMessage(
                    f"Chord: {self.win._hotkey_engine.pending_text()} ...", 1200
                )
                return True

        pane = self.win.active_pane()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)

        # Two-key chords: gg, yy, Ctrl+X 3
        if self._pending_chord:
            ch = self._pending_chord
            self._pending_chord = ""
            self._chord_timer.stop()
            if ch == "g" and text == "g":
                self.win._jump_top()
                return True
            if ch == "y" and text == "y":
                self.win._yank_files(cut=False)
                return True
            if ch == "ctrl+x" and (text == "3" or key == Qt.Key.Key_3):
                self.win.toggle_dual_pane()
                return True

        if ctrl and not alt and key == Qt.Key.Key_X:
            self._pending_chord = "ctrl+x"
            self._chord_timer.start(1200)
            self.win.statusBar().showMessage("Chord: Ctrl+X ...", 1200)
            return True

        if not ctrl and not alt and not shift and text in ("g", "y"):
            if text == "g":
                self._pending_chord = "g"
                self._chord_timer.start(600)
                return True
            # 'y' alone copies path after chord timeout or immediately if not followed by 'y'
            self._pending_chord = "y"
            self._chord_timer.start(350)
            return False

        # Alt+<letter/digit> jump
        if alt and not ctrl:
            ch_jump = ""
            if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
                ch_jump = chr(key).lower()
            elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
                ch_jump = chr(key)
            elif text and text.isalnum():
                ch_jump = text.lower()
            if ch_jump:
                self.win._jump_to_prefix(ch_jump)
                return True

        # Ctrl shortcuts
        if ctrl and not alt:
            if key == Qt.Key.Key_U:
                self.win._half_page(down=False)
                return True
            if key == Qt.Key.Key_D:
                self.win._half_page(down=True)
                return True
            if key == Qt.Key.Key_A:
                pane.active_view().selectAll()
                return True
            if key == Qt.Key.Key_F:
                pane.filter_edit.setFocus()
                return True
            if key == Qt.Key.Key_E:
                self.win._open_in_agemacs()
                return True
            if key == Qt.Key.Key_G:
                self.win._open_in_agydesk()
                return True
            if key == Qt.Key.Key_J:
                self.win._open_quick_jump()
                return True

        if alt and shift and key == Qt.Key.Key_S:
            self.win._compute_subfolder_sizes()
            return True
        if alt and shift and key == Qt.Key.Key_C:
            self.win._open_dir_sync()
            return True
        if alt and key == Qt.Key.Key_Up:
            pane.go_up()
            return True

        # Single-key lf bindings
        if not ctrl and not alt:
            if key == Qt.Key.Key_F5:
                pane.refresh()
                return True
            if key == Qt.Key.Key_F10:
                self.win._new_folder()
                return True
            if key == Qt.Key.Key_Delete:
                self.win._delete_selected(permanent=shift)
                return True
            if (
                key == Qt.Key.Key_Backspace
                or (not shift and text == "h")
                or (not shift and key == Qt.Key.Key_Left and pane.view_mode not in ("icons", "compact"))
            ):
                pane.go_up()
                return True
            if text == "j":
                self.win._move_cursor(1)
                return True
            if text == "k":
                self.win._move_cursor(-1)
                return True
            if (
                (not shift and text == "l")
                or (not shift and key == Qt.Key.Key_Right and pane.view_mode not in ("icons", "compact"))
            ):
                idx = pane.active_view().currentIndex()
                if idx.isValid():
                    pane._on_model_activated(idx)
                return True
            if text == "G" and shift:
                self.win._jump_bottom()
                return True
            if text == "/":
                pane.filter_edit.setFocus()
                pane.filter_edit.selectAll()
                return True
            if text == "v" and not shift:
                self.win._invert_selection()
                return True
            if text == "V" and shift:
                self.win._toggle_visual_mode()
                return True
            if text == "u":
                pane.active_view().clearSelection()
                return True
            if text == "X" and shift:
                self.win._yank_files(cut=True)
                return True
            if text == "P" and shift:
                self.win._paste_files()
                return True
            if text == "c":
                self.win._transfer_to_other_pane(mode="copy")
                return True
            if text == "m":
                self.win._transfer_to_other_pane(mode="move")
                return True
            if text == "s":
                self.win._transfer_to_other_pane(mode="rsync")
                return True
            if text == "d":
                self.win._delete_selected(permanent=False)
                return True
            if text == "z":
                self.win._undo()
                return True
            if text == "y":
                self.win._copy_selected_paths()
                return True
            if text == "p":
                self.win._open_chmod()
                return True
            if text == "x":
                self.win._toggle_executable()
                return True
            if text == "$":
                self.win._open_terminal_with_selection()
                return True
            if text == "r":
                self.win._open_run_template()
                return True
            if text == "t":
                self.win._toggle_tail_f()
                return True

        return False
