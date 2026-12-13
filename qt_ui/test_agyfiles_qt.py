import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication, QStyleFactory

_UI_DIR = str(Path(__file__).resolve().parent)
if _UI_DIR not in sys.path:
    sys.path.insert(0, _UI_DIR)

import agyfiles_qt
from pty_terminal import PtyTerminalWidget, _MinimalVtScreen
from quick_look import QuickLookDialog, parse_molecule_metadata
from rust_bridge import RustBridge, resolve_agyfiles_binary
from views import (
    extract_archive_members,
    is_virtual_archive_path,
    make_virtual_archive_path,
)


class TestAgyFilesQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        if "Breeze" in QStyleFactory.keys():
            cls.app.setStyle("Breeze")

    def test_breeze_style_zero_qss_dirmodel_and_lazy_pty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file10.txt").write_text("hello", encoding="utf-8")
            (root / "file2.txt").write_text("world", encoding="utf-8")
            (root / "sub").mkdir()
            zpath = root / "bundle.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("inside.txt", "data")

            win = agyfiles_qt.AgyFilesWindow(root)
            self.assertEqual(self.app.style().objectName().lower(), "breeze")
            self.assertEqual(self.app.styleSheet(), "")
            # Headless safety: PTY must NEVER spawn in __init__
            self.assertFalse(win.terminal_widget.is_started())

            pane = win.active_pane()
            mdl = pane.model
            names = [mdl.entry_at(r).name for r in range(mdl.rowCount())]
            self.assertEqual(names[0], "sub")
            self.assertLess(names.index("file2.txt"), names.index("file10.txt"))

            win.toggle_dual_pane()
            self.assertTrue(win.dual_pane)
            win._update_preview(str(zpath))
            self.assertIn("inside.txt", win.preview_text.toPlainText())
            win.close()
            self.assertFalse(win.bridge.is_running())

    def test_rust_bridge_all_engines_and_auto_restart(self) -> None:
        bin_path = resolve_agyfiles_binary()
        self.assertIsNotNone(bin_path)
        bridge = RustBridge(auto_start=True)
        try:
            self.assertTrue(bridge.ping().get("ok"))

            # Test auto-restart on unexpected worker exit
            assert bridge._proc is not None
            old_pid = bridge._proc.pid
            bridge._proc.kill()
            bridge._proc.wait(timeout=2)
            pong = bridge.ping()
            self.assertTrue(pong.get("ok"))
            self.assertNotEqual(pong.get("pid"), old_pid)

            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                left = root / "left"
                right = root / "right"
                left.mkdir()
                right.mkdir()
                f_a = left / "alpha.txt"
                f_a.write_text("alpha", encoding="utf-8")
                (left / "junk.tmp").write_text("junk", encoding="utf-8")

                # 1. Remote/VPN list
                self.assertIsInstance(bridge.list_vpns(), list)
                self.assertIsInstance(bridge.list_mounts(), list)

                # 2. Git status (init quick repo)
                subprocess.run(["git", "init", str(left)], capture_output=True, check=True)
                ginfo = bridge.git_status(left)
                self.assertTrue(ginfo.get("is_repo"))
                self.assertIn(str(f_a), ginfo.get("statuses", {}))

                # 3. Smart Clean
                cands = bridge.smart_clean_scan(left, ["*.tmp"])
                self.assertEqual(len(cands), 1)
                self.assertIn("junk.tmp", cands[0]["rel_path"])

                # 4. Bulk Rename + 6. Undo/Redo
                plan = bridge.rename_plan([str(f_a)], find="alpha", replace="beta")
                self.assertEqual(plan[0]["new_name"], "beta.txt")
                self.assertEqual(bridge.rename_execute(plan), 1)
                self.assertTrue((left / "beta.txt").exists())
                self.assertTrue(bridge.undo().get("performed"))
                self.assertTrue(f_a.exists())
                self.assertTrue(bridge.redo().get("performed"))
                self.assertTrue((left / "beta.txt").exists())

                # 5. Dir Sync
                cmp_res = bridge.sync_compare(left, right)
                self.assertEqual(cmp_res["left_map"].get("beta.txt"), "OnlyHere")

                # 7. Tasks async copy
                bridge.start_copy([str(left / "beta.txt")], right)
                for _ in range(50):
                    tinfo = bridge.poll_tasks()
                    if tinfo.get("running_count", 0) == 0:
                        break
                    time.sleep(0.02)
                self.assertTrue((right / "beta.txt").exists())

                # 8. Watcher
                bridge.watch_dirs([left])
                (left / "watched_new.txt").write_text("1", encoding="utf-8")
                changed = []
                for _ in range(25):
                    time.sleep(0.03)
                    changed = bridge.poll_watched(debounce_ms=10)
                    if str(left) in changed:
                        break
                self.assertIn(str(left), changed)
        finally:
            bridge.shutdown()

    def test_breadcrumbs_view_modes_and_dnd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "folder_a"
            sub.mkdir()
            f1 = root / "sample.txt"
            f1.write_text("abc", encoding="utf-8")
            dst = root / "dest"
            dst.mkdir()

            win = agyfiles_qt.AgyFilesWindow(root)
            pane = win.active_pane()

            # Breadcrumb edit toggle
            pane.breadcrumb.start_edit()
            self.assertFalse(pane.breadcrumb.path_edit.isHidden())
            pane.breadcrumb.path_edit.setText(str(sub))
            pane.breadcrumb._commit_edit()
            self.assertEqual(pane.current_dir, str(sub.resolve()))
            self.assertTrue(pane.breadcrumb.path_edit.isHidden())

            # Switch all 4 view modes
            pane.navigate(root)
            for mode in ("details", "compact", "icons", "columns"):
                pane.set_view_mode(mode)
                self.assertEqual(pane.view_mode, mode)
            self.assertGreaterEqual(pane.miller_view.column_count(), 1)

            # Drag & Drop MIME data + dropMimeData
            pane.set_view_mode("details")
            row = pane.model.row_for_name("sample.txt")
            self.assertGreaterEqual(row, 0)
            mime = pane.model.mimeData([pane.model.index(row, 0)])
            self.assertTrue(mime.hasUrls())
            dropped: list[tuple] = []
            pane.model.files_dropped.connect(lambda s, d, a: dropped.append((s, d, a)))
            dest_row = pane.model.row_for_name("dest")
            ok = pane.model.dropMimeData(
                mime, Qt.DropAction.CopyAction, -1, -1, pane.model.index(dest_row, 0)
            )
            self.assertTrue(ok)
            self.assertEqual(len(dropped), 1)
            self.assertEqual(dropped[0][1], str(dst.resolve()))
            win.close()

    def test_virtual_archive_browsing_and_extract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zpath = root / "demo.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("docs/readme.md", "# Archive Doc\nHello")
            tpath = root / "demo.tar.gz"
            inner_src = root / "src.txt"
            inner_src.write_text("tar payload", encoding="utf-8")
            with tarfile.open(tpath, "w:gz") as tf:
                tf.add(inner_src, arcname="pkg/src.txt")

            win = agyfiles_qt.AgyFilesWindow(root)
            pane = win.active_pane()

            pane.navigate(zpath)
            self.assertTrue(is_virtual_archive_path(pane.current_dir))
            names = [pane.model.entry_at(r).name for r in range(pane.model.rowCount())]
            self.assertIn("docs", names)

            pane.navigate(make_virtual_archive_path(zpath, "docs"))
            names2 = [pane.model.entry_at(r).name for r in range(pane.model.rowCount())]
            self.assertEqual(names2, ["readme.md"])

            # Navigate up out of archive
            pane.go_up()
            pane.go_up()
            self.assertEqual(pane.current_dir, str(root.resolve()))

            # Tar.gz virtual browse & safe extract
            pane.navigate(make_virtual_archive_path(tpath, "pkg"))
            self.assertEqual(pane.model.entry_at(0).name, "src.txt")
            out_dir = root / "extracted"
            out_dir.mkdir()
            cnt = extract_archive_members(tpath, ["pkg/src.txt"], out_dir)
            self.assertEqual(cnt, 1)
            self.assertTrue((out_dir / "pkg" / "src.txt").is_file())
            win.close()

    def test_quick_look_and_molecule_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            xyz = root / "water.xyz"
            xyz.write_text("3\nwater\nO 0 0 0\nH 0.96 0 0\nH -0.24 0.93 0\n", encoding="utf-8")
            meta = parse_molecule_metadata(xyz.read_text(encoding="utf-8"), ".xyz")
            self.assertEqual(meta["atom_count"], 3)
            self.assertEqual(meta["formula"], "H2O")
            self.assertIsNotNone(meta["bbox"])

            img_p = root / "pic.png"
            img = QImage(32, 24, QImage.Format.Format_ARGB32)
            img.fill(0xFF3DAEE9)
            img.save(str(img_p))

            md_p = root / "notes.md"
            md_p.write_text("# Title\n\nBody text", encoding="utf-8")

            py_p = root / "code.py"
            py_p.write_text("def hello(x: int) -> int:\n    return x + 1\n", encoding="utf-8")

            for target, expected_idx in ((img_p, 0), (md_p, 1), (xyz, 2), (py_p, 2)):
                dlg = QuickLookDialog(target, dark=True)
                self.assertEqual(dlg.stack.currentIndex(), expected_idx)
                dlg.close()

    def test_pty_terminal_lazy_and_vt_parser(self) -> None:
        vt = _MinimalVtScreen(80, 10)
        vt.feed("hello\x1b[32m world\x1b[0m\r\nline2")
        rendered = vt.render_text()
        self.assertIn("hello world", rendered)
        self.assertIn("line2", rendered)

        with tempfile.TemporaryDirectory() as tmp:
            term = PtyTerminalWidget(Path(tmp))
            self.assertFalse(term.is_started())
            term.ensure_started()
            self.assertTrue(term.is_started())
            term.send_bytes(b"echo AGY_PTY_OK\n")
            time.sleep(0.1)
            term.shutdown()

    def test_settings_dialog_defaults_and_shortcuts(self) -> None:
        custom = dict(agyfiles_qt.DEFAULT_SETTINGS)
        custom["default_view_mode"] = "columns"
        custom["shortcut_quicklook"] = "Ctrl+Space"
        dlg = agyfiles_qt.SettingsDialog(custom)
        self.assertEqual(dlg.result_settings()["default_view_mode"], "columns")
        self.assertEqual(dlg.result_settings()["shortcut_quicklook"], "Ctrl+Space")
        dlg._reset()
        restored = dlg.result_settings()
        self.assertEqual(restored["default_view_mode"], "details")
        self.assertEqual(restored["shortcut_quicklook"], "Space")
        self.assertEqual(restored["shortcut_console"], "F4")
        dlg.close()

    def test_last_dir_path_and_superpower_dialogs(self) -> None:
        from superpowers import (
            AddRemoteDialog,
            PermissionsDialog,
            QuickJumpDialog,
            RunTemplateDialog,
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            f = tmp_p / "run.sh"
            f.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            last_file = tmp_p / "last_dir.txt"

            start, parsed_last = agyfiles_qt.parse_cli_args([str(tmp_p), f"--last-dir-path={last_file}"])
            self.assertEqual(start, tmp_p)
            self.assertEqual(parsed_last, last_file)

            win = agyfiles_qt.AgyFilesWindow(start_dir=tmp_p, last_dir_path=last_file)
            win.close()
            self.assertEqual(last_file.read_text(encoding="utf-8").strip(), str(tmp_p))

            pdlg = PermissionsDialog(f)
            self.assertEqual(len(pdlg.selected_mode().__format__("03o")), 3)
            pdlg.close()

            qdlg = QuickJumpDialog([str(tmp_p), "/tmp"])
            self.assertEqual(qdlg.selected_path(), str(tmp_p))
            qdlg.close()

            rdlg = AddRemoteDialog()
            rdlg.ed_name.setText("cluster")
            rdlg.ed_host.setText("user@cluster")
            self.assertEqual(rdlg.result_remote()["name"], "cluster")
            rdlg.close()

            tdlg = RunTemplateDialog([{"id": "sh", "name": "Shell", "command": "sh {file}"}], str(f))
            self.assertIn("run.sh", tdlg.command_text())
            tdlg.close()

    def test_preview_folder_zip_and_hotkeys(self) -> None:
        import zipfile
        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QKeyEvent

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            sub = tmp_p / "sub_dir"
            sub.mkdir()
            (sub / "inner.txt").write_text("hi", encoding="utf-8")
            zpath = tmp_p / "pack.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("hello.txt", "world")

            win = agyfiles_qt.AgyFilesWindow(start_dir=tmp_p)
            win._update_preview(str(sub))
            self.assertIn("inner.txt", win.preview_text.toPlainText())

            win._update_preview(str(zpath))
            self.assertIn("hello.txt", win.preview_text.toPlainText())

            txt_f = tmp_p / "note.txt"
            txt_f.write_text("old text", encoding="utf-8")
            win._update_preview(str(txt_f))
            self.assertFalse(win.preview_text.isReadOnly())
            win.preview_text.setPlainText("new text")
            win._save_preview()
            self.assertEqual(txt_f.read_text(encoding="utf-8"), "new text")

            view = win.active_pane().active_view()
            ev_j = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_J, Qt.KeyboardModifier.NoModifier, "j")
            QApplication.sendEvent(view, ev_j)
            self.assertEqual(view.currentIndex().row(), 1)
            # Test Ctrl+X 3 chord for Split View
            ev_cx = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_X, Qt.KeyboardModifier.ControlModifier)
            ev_3 = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_3, Qt.KeyboardModifier.NoModifier, "3")
            QApplication.sendEvent(view, ev_cx)
            QApplication.sendEvent(view, ev_3)
            self.assertTrue(win.dual_pane)
            # Test Alt+P prefix jump
            ev_ap = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_P, Qt.KeyboardModifier.AltModifier)
            QApplication.sendEvent(view, ev_ap)
            self.assertIn("pack", str(view.model().data(view.currentIndex())).lower())
            win.close()


if __name__ == "__main__":
    unittest.main()


def test_hotkey_engine_chords_and_alternatives():
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QKeyEvent
    from hotkeys import HotkeyEngine

    eng = HotkeyEngine()
    # Single key alternative: F3 -> dual_pane
    ev_f3 = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_F3, Qt.KeyboardModifier.NoModifier)
    assert eng.handle_event(ev_f3) == "dual_pane"

    # Chorded alternative: Ctrl+X then 3 -> dual_pane
    ev_cx = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_X, Qt.KeyboardModifier.ControlModifier)
    assert eng.handle_event(ev_cx) is None
    assert eng.pending_text() != ""
    ev_3 = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_3, Qt.KeyboardModifier.NoModifier)
    assert eng.handle_event(ev_3) == "dual_pane"

    # Chorded G G -> go_top
    ev_g = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_G, Qt.KeyboardModifier.NoModifier)
    assert eng.handle_event(ev_g) is None
    assert eng.handle_event(ev_g) == "go_top"

    # Bare letter ignored when in_text_input=True, but Ctrl+F still works
    ev_c = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.NoModifier)
    assert eng.handle_event(ev_c, in_text_input=True) is None
    ev_cf = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert eng.handle_event(ev_cf, in_text_input=True) == "focus_filter"


def test_dir_model_set_dir_size(tmp_path):
    from PyQt6.QtWidgets import QFileIconProvider
    from views import DirModel

    sub = tmp_path / "subdir"
    sub.mkdir()
    model = DirModel(QFileIconProvider())
    model.load_directory(str(tmp_path))
    model.set_dir_size(sub, 4096)
    row = model.row_for_name("subdir")
    assert row >= 0
    assert model.entry_at(row).size == 4096


def test_extra_dialogs_instantiate():
    from dialogs_extra import (
        AboutDialog,
        GlobSelectDialog,
        ShellCommandDialog,
        SshAuthDialog,
        VpnCredentialsDialog,
    )

    for dlg in (
        ShellCommandDialog(Path("/tmp")),
        VpnCredentialsDialog("work-vpn", "alice"),
        SshAuthDialog("cluster"),
        GlobSelectDialog(),
        AboutDialog("0.1.0"),
    ):
        assert dlg.windowTitle()
