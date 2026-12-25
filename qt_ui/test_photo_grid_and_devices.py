"""Regression tests for PhotoGridView, DirModel media/thumbnails, QuickLook lightbox, and iPhone devices."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PyQt6.QtCore import QEvent, QPoint, QSize, Qt
from PyQt6.QtGui import QImage, QKeyEvent
from PyQt6.QtWidgets import QApplication, QFileIconProvider, QMessageBox, QStyleFactory

_UI_DIR = str(Path(__file__).resolve().parent)
if _UI_DIR not in sys.path:
    sys.path.insert(0, _UI_DIR)

import agyfiles_qt
import devices
from quick_look import QuickLookDialog
from views import DirModel, PhotoGridDelegate, PhotoGridView


class TestPhotoGridAndDevices(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        if "Breeze" in QStyleFactory.keys():
            cls.app.setStyle("Breeze")

    def test_device_path_detection_and_best_photo_dir(self) -> None:
        self.assertTrue(devices.is_device_or_fuse_mount("/run/user/1000/kio-fuse-abc/afc/00008110/DCIM"))
        self.assertTrue(devices.is_device_or_fuse_mount("/run/user/1000/gvfs/afc:host=00008110/DCIM"))
        self.assertTrue(devices.is_device_or_fuse_mount("/home/u/.cache/agyfiles_mounts/devices/iphone_abc/DCIM"))
        self.assertFalse(devices.is_device_or_fuse_mount("/home/u/Pictures"))

        self.assertTrue(devices.is_iphone_path("/run/user/1000/kio-fuse-abc/afc/00008110/DCIM"))
        self.assertTrue(devices.is_iphone_path("/run/user/1000/gvfs/afc:host=00008110"))
        self.assertTrue(devices.is_iphone_path("/home/u/.cache/agyfiles_mounts/devices/iphone_00008110/DCIM"))
        self.assertFalse(devices.is_iphone_path("/home/u/Documents"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # No DCIM -> root
            self.assertEqual(devices.find_best_photo_dir(root), root)
            # DCIM with single subfolder 100APPLE -> 100APPLE
            sub1 = root / "DCIM" / "100APPLE"
            sub1.mkdir(parents=True)
            self.assertEqual(devices.find_best_photo_dir(root), sub1)
            # DCIM with two subfolders -> DCIM
            sub2 = root / "DCIM" / "101APPLE"
            sub2.mkdir(parents=True)
            self.assertEqual(devices.find_best_photo_dir(root), root / "DCIM")

    def test_mount_kio_url_parsing_and_trust_error(self) -> None:
        mock_ok = MagicMock(returncode=0, stdout="/run/user/1000/kio-fuse-xyz/afc/00008110/\n", stderr="")
        with patch("devices.shutil.which", side_effect=lambda t: f"/usr/bin/{t}" if t == "qdbus6" else None):
            with patch("devices.subprocess.run", return_value=mock_ok):
                mp, err = devices.mount_kio_url("afc://00008110/")
                self.assertEqual(mp, "/run/user/1000/kio-fuse-xyz/afc/00008110/")
                self.assertEqual(err, "")

        mock_trust = MagicMock(returncode=1, stdout="", stderr="Error: Device is locked; please trust this computer")
        with patch("devices.shutil.which", side_effect=lambda t: f"/usr/bin/{t}" if t == "gdbus" else None):
            with patch("devices.subprocess.run", return_value=mock_trust):
                mp, err = devices.mount_kio_url("afc://00008110/")
                self.assertIsNone(mp)
                self.assertIn("Trust This Computer", err)

        self.assertEqual(
            devices._parse_dbus_mount_path("method return\n   string \"/run/user/1000/kio-fuse-1/afc/u\"\n"),
            "/run/user/1000/kio-fuse-1/afc/u",
        )
        self.assertEqual(
            devices._parse_dbus_mount_path("('/run/user/1000/kio-fuse-1/afc/u',)"),
            "/run/user/1000/kio-fuse-1/afc/u",
        )

    def test_discover_all_devices_deduplicates_udid(self) -> None:
        mounted = [
            devices.DeviceEntry(
                id="iphone:UDID1",
                name="iPhone",
                kind="iphone",
                udid="UDID1",
                kio_url="afc://UDID1/",
                mount_point="/run/user/1000/kio-fuse-x/afc/UDID1",
                mounted=True,
                backend="kio-fuse",
            )
        ]
        with patch("devices.discover_mounted_devices", return_value=mounted):
            with patch("devices.discover_iphone_udids", return_value=[("UDID1", "Andres iPhone"), ("UDID2", "Work iPhone")]):
                all_devs = devices.discover_all_devices()
                self.assertEqual(len(all_devs), 2)
                by_id = {d.udid: d for d in all_devs}
                self.assertTrue(by_id["UDID1"].mounted)
                self.assertEqual(by_id["UDID1"].name, "Andres iPhone")
                self.assertFalse(by_id["UDID2"].mounted)

    def test_media_only_and_recursive_media_flatten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a1 = root / "100APPLE"
            a2 = root / "101APPLE"
            a1.mkdir()
            a2.mkdir()
            (a1 / "IMG_0001.JPG").write_bytes(b"jpg1")
            (a1 / "IMG_0001.AAE").write_bytes(b"xml")
            (a2 / "IMG_0002.HEIC").write_bytes(b"heic2")
            (a2 / "CLIP_0003.MOV").write_bytes(b"mov3")
            (a2 / "notes.txt").write_text("hi", encoding="utf-8")

            mdl = DirModel(QFileIconProvider())
            mdl.set_media_only(True)
            mdl.load_directory(str(a1))
            names = [e.name for e in mdl.entries]
            self.assertEqual(names, ["IMG_0001.JPG"])

            mdl.set_recursive_media(True)
            mdl.load_directory(str(root))
            rec_names = sorted(e.name for e in mdl.entries)
            self.assertEqual(rec_names, ["CLIP_0003.MOV", "IMG_0001.JPG", "IMG_0002.HEIC"])
            # Real paths preserved for Move/Delete
            for e in mdl.entries:
                self.assertTrue(Path(e.path_str).is_file())

    def test_photo_grid_view_zoom_and_lru_uncapped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img = QImage(32, 32, QImage.Format.Format_ARGB32)
            img.fill(0xFF3DAEE9)
            sample = root / "base.png"
            img.save(str(sample))
            for i in range(300):
                (root / f"img_{i:03d}.png").write_bytes(sample.read_bytes())

            mdl = DirModel(QFileIconProvider())
            mdl.load_directory(str(root))
            self.assertEqual(mdl.rowCount(), 301)

            view = PhotoGridView()
            view.setModel(mdl)
            view.apply_icon_size(128)
            self.assertEqual(view.iconSize(), QSize(128, 128))
            view.apply_icon_size(256)
            self.assertEqual(view.iconSize(), QSize(256, 256))
            view.apply_icon_size(48)
            self.assertEqual(view.iconSize(), QSize(48, 48))

    def test_quick_look_siblings_navigation_and_signals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / "a.png"
            p2 = root / "b.png"
            for p, col in ((p1, 0xFFFF0000), (p2, 0xFF00FF00)):
                im = QImage(24, 24, QImage.Format.Format_ARGB32)
                im.fill(col)
                im.save(str(p))

            dlg = QuickLookDialog(p1, dark=True, siblings=[str(p1), str(p2)])
            self.assertEqual(dlg.stack.currentIndex(), 0)
            self.assertEqual(dlg._lbl_sibling.text(), "1 / 2")

            toggled: list[str] = []
            deleted: list[str] = []
            dlg.toggle_select_requested.connect(toggled.append)
            dlg.delete_requested.connect(deleted.append)

            dlg.keyPressEvent(
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
            )
            self.assertEqual(dlg.target_str, str(p2))
            self.assertEqual(dlg._lbl_sibling.text(), "2 / 2")

            dlg.keyPressEvent(
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_M, Qt.KeyboardModifier.NoModifier, "m")
            )
            self.assertEqual(toggled, [str(p2)])

            dlg.keyPressEvent(
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
            )
            self.assertEqual(deleted, [str(p2)])
            self.assertEqual(dlg.target_str, str(p1))
            dlg.close()

    def test_window_selection_bar_zoom_slider_and_device_delete_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f1 = root / "photo.png"
            im = QImage(24, 24, QImage.Format.Format_ARGB32)
            im.fill(0xFF3DAEE9)
            im.save(str(f1))

            win = agyfiles_qt.AgyFilesWindow(root)
            try:
                self.assertEqual(self.app.style().objectName().lower(), "breeze")
                self.assertEqual(self.app.styleSheet(), "")

                pane = win.active_pane()
                self.assertTrue(pane.selection_bar.isHidden())
                pane.set_view_mode("icons")
                pane.icon_view.selectionModel().select(
                    pane.model.index(0, 0),
                    pane.icon_view.selectionModel().SelectionFlag.Select,
                )
                self.assertFalse(pane.selection_bar.isHidden())
                self.assertIn("1 selected", pane.lbl_sel_summary.text())

                win.zoom_slider.setValue(192)
                self.assertEqual(pane.icon_view.iconSize(), QSize(192, 192))

                pane.clear_selection()
                self.assertTrue(pane.selection_bar.isHidden())

                # Verify deleting a device/FUSE path prompts permanent delete instead of Trash
                with patch("agyfiles_qt.is_device_or_fuse_mount", return_value=True):
                    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as mock_q:
                        win._delete_paths_list([str(f1)], permanent=False)
                        mock_q.assert_called_once()
                        self.assertIn("Device", mock_q.call_args[0][1])
            finally:
                win.close()

    def test_shift_arrow_region_selection_in_grid_and_details(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(6):
                (root / f"file_{i}.txt").write_text(f"line {i}", encoding="utf-8")

            win = agyfiles_qt.AgyFilesWindow(root)
            try:
                pane = win.active_pane()
                pane.set_view_mode("icons")
                view = pane.icon_view
                view.resize(900, 400)
                idx0 = pane.model.index(0, 0)
                view.setCurrentIndex(idx0)
                view.selectionModel().select(idx0, view.selectionModel().SelectionFlag.ClearAndSelect)

                # Shift+Right twice selects a contiguous region {0, 1, 2} without navigating
                for _ in range(2):
                    ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
                    QApplication.sendEvent(view, ev)
                sel_rows = {i.row() for i in view.selectionModel().selectedIndexes()}
                self.assertEqual(sel_rows, {0, 1, 2})
                self.assertEqual(pane.current_dir, str(root.resolve()))

                # Plain Right in icons mode moves tile focus without opening/navigating
                ev_r = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
                QApplication.sendEvent(view, ev_r)
                self.assertEqual(pane.current_dir, str(root.resolve()))

                # Details mode Shift+Down selects contiguous rows, Shift+Left never calls go_up
                pane.set_view_mode("details")
                tree = pane.tree
                t0 = pane.model.index(0, 0)
                tree.setCurrentIndex(t0)
                tree.selectionModel().select(
                    t0,
                    tree.selectionModel().SelectionFlag.ClearAndSelect
                    | tree.selectionModel().SelectionFlag.Rows,
                )
                for _ in range(2):
                    ev_d = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
                    QApplication.sendEvent(tree, ev_d)
                d_rows = {i.row() for i in tree.selectionModel().selectedRows(0)}
                self.assertEqual(d_rows, {0, 1, 2})

                ev_sl = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
                QApplication.sendEvent(tree, ev_sl)
                self.assertEqual(pane.current_dir, str(root.resolve()))
            finally:
                win.close()

    def test_all_file_previews_text_odf_docx_binary_and_folder(self) -> None:
        import zipfile
        from views import (
            IMAGE_EXTS,
            _collect_folder_preview_images,
            _generate_zip_doc_thumb,
            _read_text_preview_snippet,
        )

        self.assertIn(".heic", IMAGE_EXTS)
        self.assertIn(".svg", IMAGE_EXTS)
        self.assertNotIn(".txt", IMAGE_EXTS)
        self.assertNotIn(".aae", IMAGE_EXTS)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Text/code snippet & main-thread card renderer
            py_f = root / "hello.py"
            py_f.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
            snippet = _read_text_preview_snippet(str(py_f))
            self.assertIsNotNone(snippet)
            self.assertIn("def greet", snippet)

            # 2. Binary file rejected
            bin_f = root / "data.bin"
            bin_f.write_bytes(b"\x00\x01\x02\x03")
            self.assertIsNone(_read_text_preview_snippet(str(bin_f)))

            # 3. ODT with embedded Thumbnails/thumbnail.png
            im = QImage(32, 32, QImage.Format.Format_ARGB32)
            im.fill(0xFF3DAEE9)
            png_p = root / "t.png"
            im.save(str(png_p))
            odt_p = root / "doc.odt"
            with zipfile.ZipFile(odt_p, "w") as zf:
                zf.writestr("Thumbnails/thumbnail.png", png_p.read_bytes())
            img_out, snip_out = _generate_zip_doc_thumb(str(odt_p), root / "odt_cache.jpg", 128)
            self.assertIsNotNone(img_out)
            self.assertFalse(img_out.isNull())
            self.assertIsNone(snip_out)

            # 4. DOCX with word/document.xml text snippet fallback
            docx_p = root / "doc.docx"
            with zipfile.ZipFile(docx_p, "w") as zf:
                zf.writestr("word/document.xml", "<w:document><w:p>Hello World Document</w:p></w:document>")
            img_out2, snip_out2 = _generate_zip_doc_thumb(str(docx_p), root / "docx_cache.jpg", 128)
            self.assertIsNone(img_out2)
            self.assertIsNotNone(snip_out2)
            self.assertIn("Hello World", snip_out2)

            # 5. Local folder collage image collection
            sub = root / "photos"
            sub.mkdir()
            (sub / "a.png").write_bytes(png_p.read_bytes())
            (sub / "b.png").write_bytes(png_p.read_bytes())
            folder_imgs = _collect_folder_preview_images(str(sub), 128)
            self.assertEqual(len(folder_imgs), 2)

            # Verify DirModel main-thread renderers produce cached QIcons
            mdl = DirModel(QFileIconProvider())
            mdl.load_directory(str(root))
            mdl._on_text_thumb_ready(mdl._thumb_gen, str(py_f), snippet, "PY")
            self.assertIn(str(py_f), mdl._thumbs)
            self.assertFalse(mdl._thumbs[str(py_f)].isNull())
            mdl._on_folder_thumb_ready(mdl._thumb_gen, str(sub), folder_imgs)
            self.assertIn(str(sub), mdl._thumbs)
            self.assertFalse(mdl._thumbs[str(sub)].isNull())

    def test_drop_action_resolution_and_self_drop_guards(self) -> None:
        from views import DROP_ACTION_ASK, filter_valid_drop_sources, resolve_drop_action

        self.assertEqual(resolve_drop_action(Qt.KeyboardModifier.ShiftModifier), int(Qt.DropAction.MoveAction.value))
        self.assertEqual(resolve_drop_action(Qt.KeyboardModifier.ControlModifier), int(Qt.DropAction.CopyAction.value))
        self.assertEqual(resolve_drop_action(Qt.KeyboardModifier.NoModifier), DROP_ACTION_ASK)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "folder"
            child = folder / "child"
            other = root / "other"
            child.mkdir(parents=True)
            other.mkdir()
            f = root / "note.txt"
            f.write_text("hi", encoding="utf-8")

            # Cannot drop folder into itself or descendant
            self.assertEqual(filter_valid_drop_sources([str(folder)], str(folder), DROP_ACTION_ASK), [])
            self.assertEqual(filter_valid_drop_sources([str(folder)], str(child), DROP_ACTION_ASK), [])
            # Cannot move/ask file into its own parent folder
            self.assertEqual(filter_valid_drop_sources([str(f)], str(root), DROP_ACTION_ASK), [])
            self.assertEqual(
                filter_valid_drop_sources([str(f)], str(root), int(Qt.DropAction.MoveAction.value)), []
            )
            # Valid move/ask/copy to another folder
            self.assertEqual(filter_valid_drop_sources([str(f)], str(other), DROP_ACTION_ASK), [str(f)])
            self.assertEqual(
                filter_valid_drop_sources([str(f)], str(root), int(Qt.DropAction.CopyAction.value)), [str(f)]
            )

    def test_dolphin_drop_popup_and_sidebar_breadcrumb_drop_targets(self) -> None:
        from views import DROP_ACTION_ASK

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / "dest"
            dest.mkdir()
            f = root / "pic.png"
            f.write_bytes(b"png")

            win = agyfiles_qt.AgyFilesWindow(root)
            try:
                pane = win.active_pane()
                self.assertTrue(win.places_list.acceptDrops())
                self.assertTrue(win.folder_tree.acceptDrops())
                self.assertTrue(pane.icon_view.acceptDrops())
                self.assertTrue(pane.tree.acceptDrops())
                self.assertTrue(pane.compact_view.acceptDrops())
                self.assertEqual(
                    pane.model.supportedDragActions(),
                    Qt.DropAction.CopyAction | Qt.DropAction.MoveAction,
                )

                # Cancel popup -> file stays put
                with patch.object(win, "_prompt_drop_action", return_value=None) as mock_pop:
                    win._handle_files_dropped([str(f)], str(dest), DROP_ACTION_ASK)
                    mock_pop.assert_called_once()
                    self.assertTrue(f.exists())
                    self.assertFalse((dest / "pic.png").exists())

                # Copy popup -> delegates to bridge.start_copy
                with patch.object(win, "_prompt_drop_action", return_value=int(Qt.DropAction.CopyAction.value)):
                    with patch.object(win.bridge, "is_available", return_value=True):
                        with patch.object(win.bridge, "start_copy") as mock_cp:
                            win._handle_files_dropped([str(f)], str(dest), DROP_ACTION_ASK)
                            mock_cp.assert_called_once_with([str(f)], str(dest))

                # Move popup -> delegates to bridge.start_move
                with patch.object(win, "_prompt_drop_action", return_value=int(Qt.DropAction.MoveAction.value)):
                    with patch.object(win.bridge, "is_available", return_value=True):
                        with patch.object(win.bridge, "start_move") as mock_mv:
                            with patch.object(win.bridge, "undo_push"):
                                win._handle_files_dropped([str(f)], str(dest), DROP_ACTION_ASK)
                                mock_mv.assert_called_once_with([str(f)], str(dest))
            finally:
                win.close()

    def test_lazy_folder_tree_and_async_git_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f1 = root / "tracked.py"
            f1.write_text("x = 1\n", encoding="utf-8")

            win = agyfiles_qt.AgyFilesWindow(root)
            try:
                # Folder Tree starts collapsed with lazy model
                self.assertIsNone(win.fs_tree_model)
                self.assertTrue(win.folder_tree.isHidden())

                win._toggle_folder_tree()
                self.assertIsNotNone(win.fs_tree_model)
                self.assertFalse(win.folder_tree.isHidden())

                # apply_git_statuses updates col 5 in-place without clearing selection
                pane = win.active_pane()
                view = pane.tree
                idx0 = pane.model.index(0, 0)
                view.selectionModel().select(
                    idx0,
                    view.selectionModel().SelectionFlag.ClearAndSelect
                    | view.selectionModel().SelectionFlag.Rows,
                )
                pane.model.apply_git_statuses({str(f1): "M"})
                self.assertEqual(pane.model.data(pane.model.index(0, 5)), "M")
                self.assertEqual(len(view.selectionModel().selectedRows(0)), 1)
            finally:
                win.close()

    def test_event_driven_bridge_pushes_watcher_without_timer(self) -> None:
        import time
        from rust_bridge import RustBridge

        bridge = RustBridge(auto_start=True)
        try:
            if not bridge.is_available():
                self.skipTest("agyfiles worker binary unavailable")
            bridge.start_polling()
            self.assertFalse(bridge._poll_timer.isActive())
            received: list[list] = []
            bridge.dirs_changed.connect(received.append)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                bridge.watch_dirs([root])
                (root / "event_push.txt").write_text("ok", encoding="utf-8")
                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline and not received:
                    QApplication.processEvents()
                    time.sleep(0.02)
                self.assertTrue(any(str(root) in batch for batch in received))
        finally:
            bridge.shutdown()

    def test_live_photo_pairing_and_exif_import_by_date(self) -> None:
        import struct
        from datetime import datetime
        from photo_tools import (
            execute_import_by_date,
            expand_live_photo_pairs,
            plan_import_by_date,
            read_exif_datetime,
        )

        # Minimal valid little-endian TIFF/EXIF blob with ExifIFD -> DateTimeOriginal
        dt_bytes = b"2026:07:14 10:20:30\x00"
        hdr = b"Exif\x00\x00" + b"II" + struct.pack("<HI", 42, 8)
        ifd0 = struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 26) + struct.pack("<I", 0)
        exif_ifd = struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(dt_bytes), 44) + struct.pack("<I", 0)
        exif_jpeg = hdr + ifd0 + exif_ifd + dt_bytes

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "DCIM"
            dst_dir = root / "Pictures"
            src_dir.mkdir()
            dst_dir.mkdir()
            photo = src_dir / "IMG_0001.JPG"
            clip = src_dir / "IMG_0001.MOV"
            photo.write_bytes(exif_jpeg)
            clip.write_bytes(b"MOV_DATA_12345")

            paired = expand_live_photo_pairs([str(photo)])
            self.assertEqual(paired, [str(photo), str(clip)])
            self.assertEqual(read_exif_datetime(photo), datetime(2026, 7, 14, 10, 20, 30))

            plan = plan_import_by_date([str(photo)], dst_dir, pair_live_photos=True)
            self.assertEqual(len(plan), 2)
            self.assertEqual(plan[0][1], dst_dir / "2026" / "2026-07" / "IMG_0001.JPG")
            self.assertEqual(plan[1][1], dst_dir / "2026" / "2026-07" / "IMG_0001.MOV")

            res = execute_import_by_date(plan, delete_originals=True)
            self.assertEqual(res["copied"], 2)
            self.assertEqual(res["deleted"], 2)
            self.assertEqual(res["errors"], [])
            self.assertFalse(photo.exists())
            self.assertFalse(clip.exists())
            self.assertEqual((dst_dir / "2026" / "2026-07" / "IMG_0001.MOV").read_bytes(), b"MOV_DATA_12345")

    def test_trash_restore_and_empty_helpers(self) -> None:
        from photo_tools import empty_trash, restore_trash_files, trash_files_dir, trash_info_dir

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            xdg_data = root / "data"
            orig = root / "important.txt"
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(xdg_data)}):
                tf = trash_files_dir()
                ti = trash_info_dir()
                tf.mkdir(parents=True)
                ti.mkdir(parents=True)
                trashed = tf / "important.txt"
                trashed.write_text("saved content", encoding="utf-8")
                (ti / "important.txt.trashinfo").write_text(
                    f"[Trash Info]\nPath={orig}\nDeletionDate=2026-12-25T03:00:00\n",
                    encoding="utf-8",
                )
                restored, errs = restore_trash_files([trashed])
                self.assertEqual(restored, 1)
                self.assertEqual(errs, [])
                self.assertTrue(orig.is_file())
                self.assertEqual(orig.read_text(encoding="utf-8"), "saved content")

                # Empty trash removes remaining entries
                (tf / "junk.tmp").write_text("x", encoding="utf-8")
                (ti / "junk.tmp.trashinfo").write_text("[Trash Info]\nPath=/tmp/junk.tmp\n", encoding="utf-8")
                removed, errs2 = empty_trash()
                self.assertEqual(removed, 1)
                self.assertEqual(errs2, [])
                self.assertEqual(list(tf.iterdir()), [])
                self.assertEqual(list(ti.iterdir()), [])

    def test_agypdf_agyops_ipc_and_single_instance_open_tab(self) -> None:
        import agy_ipc

        with patch("agy_ipc.send_ipc", return_value=True) as mock_send:
            self.assertEqual(agy_ipc.open_in_agypdf("/tmp/paper.pdf"), "ipc")
            mock_send.assert_called_once_with(
                agy_ipc.AGYPDF_IPC, {"action": "open", "files": ["/tmp/paper.pdf"]}
            )

        with patch("agy_ipc.send_ipc", return_value=True) as mock_send:
            self.assertEqual(agy_ipc.open_in_agyops("show"), "ipc")
            mock_send.assert_called_once_with(agy_ipc.AGYOPS_IPC, {"action": "show"})

        self.assertTrue(agyfiles_qt.has_new_window_flag(["--new-window", "/tmp"]))
        self.assertFalse(agyfiles_qt.has_new_window_flag(["/tmp"]))

    def test_cross_os_devices_and_trash_guards(self) -> None:
        import photo_tools
        from photo_tools import is_trash_path, supports_browsable_trash, trash_files_dir

        self.assertTrue(
            devices.is_device_or_fuse_mount(r"\run\user\1000\kio-fuse-abc\afc\00008110\DCIM")
        )
        self.assertTrue(
            devices.is_iphone_path(r"\run\user\1000\gvfs\afc:host=00008110\DCIM")
        )

        with tempfile.TemporaryDirectory() as tmp:
            fake_vol = Path(tmp) / "Volumes"
            usb_dir = fake_vol / "MY_USB"
            usb_dir.mkdir(parents=True)
            with patch.object(devices.sys, "platform", "darwin"):
                orig_path = devices.Path
                with patch.object(
                    devices,
                    "Path",
                    lambda p: fake_vol if str(p) == "/Volumes" else orig_path(p),
                ):
                    devs = devices.discover_mounted_devices()
                self.assertEqual(len(devs), 1)
                self.assertEqual(devs[0].name, "MY_USB")
                self.assertEqual(devs[0].backend, "macos")
            with patch.object(photo_tools.sys, "platform", "darwin"):
                self.assertEqual(trash_files_dir(), Path.home() / ".Trash")
                self.assertTrue(supports_browsable_trash())
            with patch.object(photo_tools.sys, "platform", "win32"):
                self.assertFalse(supports_browsable_trash())
                self.assertFalse(is_trash_path(tmp))
            with patch.object(devices.sys, "platform", "win32"):
                win_devs = devices.discover_mounted_devices()
                self.assertIsInstance(win_devs, list)

    def test_files_have_same_content_small_and_large(self) -> None:
        from photo_tools import files_have_same_content

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "a.bin"
            b = root / "b.bin"
            c = root / "c.bin"
            a.write_bytes(b"hello world")
            b.write_bytes(b"hello world")
            c.write_bytes(b"hello world!")
            self.assertTrue(files_have_same_content(a, b))
            self.assertFalse(files_have_same_content(a, c))

            # > 512 KB sampled fingerprint check (differs only in middle window)
            base = bytearray(b"A" * 600_000)
            mid_mod = bytearray(base)
            mid_mod[300_000] = ord("B")
            la = root / "la.mov"
            lb = root / "lb.mov"
            lc = root / "lc.mov"
            la.write_bytes(base)
            lb.write_bytes(base)
            lc.write_bytes(mid_mod)
            self.assertTrue(files_have_same_content(la, lb))
            self.assertFalse(files_have_same_content(la, lc))

    def test_incremental_import_skips_already_imported_and_handles_collisions(self) -> None:
        import struct
        from photo_tools import execute_import_by_date, plan_import_by_date_detailed

        dt_bytes = b"2026:07:14 10:20:30\x00"
        hdr = b"Exif\x00\x00" + b"II" + struct.pack("<HI", 42, 8)
        ifd0 = struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 26) + struct.pack("<I", 0)
        exif_ifd = struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(dt_bytes), 44) + struct.pack("<I", 0)
        exif_jpeg = hdr + ifd0 + exif_ifd + dt_bytes

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "DCIM"
            dst = root / "Pictures"
            src.mkdir()
            dst.mkdir()
            photo = src / "IMG_0001.JPG"
            clip = src / "IMG_0001.MOV"
            photo.write_bytes(exif_jpeg)
            clip.write_bytes(b"MOV_DATA_12345")

            res1 = plan_import_by_date_detailed([str(photo)], dst, pair_live_photos=True, skip_existing=True)
            self.assertEqual(len(res1["plan"]), 2)
            self.assertEqual(res1["skipped"], [])
            execute_import_by_date(res1["plan"], delete_originals=False)

            # Re-running skips both identical files
            res2 = plan_import_by_date_detailed([str(photo)], dst, pair_live_photos=True, skip_existing=True)
            self.assertEqual(res2["plan"], [])
            self.assertEqual(len(res2["skipped"]), 2)

            # Different content with same filename is NOT skipped -> planned as _1
            photo.write_bytes(exif_jpeg + b"NEW_DATA")
            res3 = plan_import_by_date_detailed([str(photo)], dst, pair_live_photos=False, skip_existing=True)
            self.assertEqual(len(res3["plan"]), 1)
            self.assertEqual(res3["plan"][0][1].name, "IMG_0001_1.JPG")
            execute_import_by_date(res3["plan"], delete_originals=False)

            # Now the collision sibling is recognized and skipped too
            res4 = plan_import_by_date_detailed([str(photo)], dst, pair_live_photos=False, skip_existing=True)
            self.assertEqual(res4["plan"], [])
            self.assertEqual(len(res4["skipped"]), 1)

    def test_import_by_date_cancellation_and_background_dialog(self) -> None:
        import struct
        import time
        from photo_tools import execute_import_by_date, plan_import_by_date

        dt_bytes = b"2026:07:14 10:20:30\x00"
        hdr = b"Exif\x00\x00" + b"II" + struct.pack("<HI", 42, 8)
        ifd0 = struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 26) + struct.pack("<I", 0)
        exif_ifd = struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(dt_bytes), 44) + struct.pack("<I", 0)
        exif_jpeg = hdr + ifd0 + exif_ifd + dt_bytes

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "DCIM"
            dst = root / "Pictures"
            src.mkdir()
            dst.mkdir()
            p1 = src / "IMG_0001.JPG"
            p2 = src / "IMG_0001.MOV"
            p1.write_bytes(exif_jpeg)
            p2.write_bytes(b"MOV_DATA_999")

            # Cancellation test
            cancel_dst = root / "CancelDst"
            cancel_dst.mkdir()
            plan = plan_import_by_date([str(p1)], cancel_dst, pair_live_photos=True)
            calls = [0]

            def _cancel() -> bool:
                calls[0] += 1
                return calls[0] >= 2

            c_res = execute_import_by_date(plan, delete_originals=False, cancel_flag=_cancel)
            self.assertTrue(c_res["cancelled"])
            self.assertEqual(c_res["copied"], 1)

            # Background ImportByDateDialog test: run 1 copies 2, run 2 skips 2
            dlg = agyfiles_qt.ImportByDateDialog([str(p1)], default_dest=str(dst), pair_live_photos=True)
            results: list[dict] = []
            dlg.import_finished.connect(results.append)

            dlg.start_import()
            deadline = time.monotonic() + 5.0
            while len(results) < 1 and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["copied"], 2)
            self.assertEqual(results[0]["skipped"], 0)

            dlg.start_import()
            deadline = time.monotonic() + 5.0
            while len(results) < 2 and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.assertEqual(len(results), 2)
            self.assertEqual(results[1]["copied"], 0)
            self.assertEqual(results[1]["skipped"], 2)
            dlg.close()


if __name__ == "__main__":
    unittest.main()
