"""Additional dialogs for AgyFiles Qt6 parity with the Rust egui version."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QTextEdit,
    QVBoxLayout,
)


class ShellCommandDialog(QDialog):
    """Run an arbitrary shell command in the active pane's directory (Shift+4 / $)."""

    def __init__(self, cwd: Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Run Shell Command")
        self.resize(480, 140)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Directory: {cwd}"))
        self.ed_cmd = QLineEdit()
        self.ed_cmd.setPlaceholderText("e.g. ls -la | head, git status, python3 script.py")
        layout.addWidget(self.ed_cmd)
        self.chk_terminal = QCheckBox("Run in embedded terminal")
        self.chk_terminal.setChecked(True)
        layout.addWidget(self.chk_terminal)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.ed_cmd.setFocus()

    def command(self) -> str:
        return self.ed_cmd.text().strip()

    def use_terminal(self) -> bool:
        return self.chk_terminal.isChecked()


class VpnCredentialsDialog(QDialog):
    """Prompt for VPN username / password."""

    def __init__(self, vpn_name: str, default_user: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"VPN Credentials: {vpn_name}")
        self.resize(380, 150)
        form = QFormLayout(self)
        self.ed_user = QLineEdit(default_user)
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_sudo = QLineEdit()
        self.ed_sudo.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_sudo.setPlaceholderText("Optional (if VPN uses sudo)")
        form.addRow("Username:", self.ed_user)
        form.addRow("Password / OTP:", self.ed_pass)
        form.addRow("Sudo Password:", self.ed_sudo)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def credentials(self) -> tuple[str, str]:
        return self.ed_user.text().strip(), self.ed_pass.text()

    def sudo_password(self) -> str:
        return self.ed_sudo.text()


class SshAuthDialog(QDialog):
    """Prompt for SSH / Remote password or key passphrase."""

    def __init__(self, target_name: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"SSH Authentication: {target_name}")
        self.resize(380, 130)
        form = QFormLayout(self)
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Password / Passphrase:", self.ed_pass)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def password(self) -> str:
        return self.ed_pass.text()


class GlobSelectDialog(QDialog):
    """Select files matching a glob pattern."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Select by Glob Pattern")
        self.resize(380, 120)
        form = QFormLayout(self)
        self.ed_pat = QLineEdit("*")
        self.ed_pat.setPlaceholderText("e.g. *.py, *.xyz, test_*")
        form.addRow("Pattern:", self.ed_pat)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.ed_pat.selectAll()

    def pattern(self) -> str:
        return self.ed_pat.text().strip()


class AboutDialog(QDialog):
    """About AgyFiles dialog."""

    def __init__(self, version: str = "0.1.0", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("About AgyFiles")
        self.resize(440, 300)
        layout = QVBoxLayout(self)
        title = QLabel(f"<h3>AgyFiles (Qt6) v{version}</h3>")
        layout.addWidget(title)
        info = QTextEdit()
        info.setReadOnly(True)
        info.setPlainText(
            "Fast dual-pane file manager with embedded PTY terminal, "
            "live preview (images, PDFs, syntax, molecules, tail -f), "
            "remote SSHFS/FTP/VPN management, Smart Clean, Bulk Rename, "
            "and Directory Sync.\n\n"
            "Key Shortcuts:\n"
            "  F3 / Ctrl+X 3 : Dual Pane\n"
            "  F4            : Embedded Terminal\n"
            "  F11           : Preview Pane\n"
            "  Ctrl+J        : Quick Jump\n"
            "  Ctrl+F        : Filter / Search\n"
            "  Slash (/)     : Jump Search\n"
            "  Shift+4 ($)   : Shell Command\n"
            "  Alt+Shift+C   : Compare Panes\n"
            "  Alt+Shift+S   : Calculate Dir Sizes\n"
            "  P             : Permissions (chmod)\n"
            "  R             : Run File / Calculation\n"
        )
        layout.addWidget(info, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
