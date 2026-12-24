import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

_UI_DIR = str(Path(__file__).resolve().parent)
if _UI_DIR not in sys.path:
    sys.path.insert(0, _UI_DIR)

import agy_ipc
import agyfiles_qt
from pty_terminal import PtyTerminalWidget


class TestAgyFilesFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_dispatch_hotkey_no_attribute_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("hello", encoding="utf-8")
            win = agyfiles_qt.AgyFilesWindow(root)
            try:
                for action in (
                    "dual_pane",
                    "dual_pane",
                    "switch_pane",
                    "mark_toggle",
                    "select_all",
                    "unmark_all",
                    "invert_selection",
                    "go_top",
                    "go_bottom",
                    "half_page_up",
                    "half_page_down",
                    "next_match",
                    "prev_match",
                    "yank_path",
                    "yank_files",
                    "cut_files",
                    "toggle_preview",
                    "toggle_preview",
                    "toggle_console",
                    "toggle_console",
                    "toggle_hidden",
                    "toggle_hidden",
                    "focus_filter",
                    "edit_path",
                    "visual_select",
                    "visual_select",
                    "compare_panes",
                    "refresh",
                ):
                    self.assertTrue(win.dispatch_hotkey(action), f"Action failed: {action}")
            finally:
                win.close()

    def test_dir_model_displays_computed_dir_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "sub"
            sub.mkdir()
            win = agyfiles_qt.AgyFilesWindow(root)
            try:
                mdl = win.active_pane().model
                row = mdl.row_for_name("sub")
                self.assertGreaterEqual(row, 0)
                self.assertEqual(mdl.data(mdl.index(row, 1)), "—")
                mdl.set_dir_size(sub, 2048)
                self.assertEqual(mdl.data(mdl.index(row, 1)), "2.0 KB")
            finally:
                win.close()

    def test_pty_terminal_restart_does_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            term = PtyTerminalWidget(Path(tmp))
            try:
                with patch.object(term, "ensure_started", return_value=None):
                    term.restart()
                self.assertEqual(term.view.toPlainText(), "")
            finally:
                term.shutdown()

    def test_agy_ipc_open_in_agemacs_uses_open_dir_for_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("agy_ipc.send_ipc", return_value=True) as mock_send:
                res = agy_ipc.open_in_agemacs(directory=tmp)
                self.assertEqual(res, "ipc")
                mock_send.assert_called_once_with(
                    agy_ipc.AGEMACS_IPC, {"action": "open_dir", "dir": tmp}
                )

    def test_agyfiles_companion_ipc_reveal_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "sample.xyz"
            target.write_text("1\n\nH 0 0 0\n", encoding="utf-8")
            win = agyfiles_qt.AgyFilesWindow(Path.home())
            try:
                if win._companion_server is not None:
                    ok = agy_ipc.send_ipc(
                        agy_ipc.AGYFILES_IPC, {"action": "reveal", "path": str(target)}
                    )
                    self.assertTrue(ok)
                    for _ in range(20):
                        QApplication.processEvents()
                    self.assertEqual(win.active_pane().current_dir_path(), root)
            finally:
                win.close()


if __name__ == "__main__":
    unittest.main()
