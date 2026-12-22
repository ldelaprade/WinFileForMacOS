import os
import errno
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import (
    QDir, QEvent, QEventLoop, QFileInfo, QMimeData, QPoint, QPointF, QSettings, Qt, QTimer, QUrl,
)
from PySide6.QtGui import (
    QAction, QColor, QContextMenuEvent, QIcon, QMouseEvent, QPixmap, QStandardItem,
    QStandardItemModel, QTextDocument,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFileSystemModel, QListWidget, QListWidgetItem,
    QMenu, QMenuBar, QMessageBox, QStyle, QTreeView, QWidget,
)

from src.airs_vfs.drive import DriveError
from src.dialogs import ApplicationChooserDialog, CustomToolsDialog
from src.dragdrop_views import ConfirmingDropTreeView, FileDragListWidget
from src.file_explorer import ExplorerWindow, _DiskUnmountWorker, _VfsUnmountWorker
from src.network_panel import NetworkTrafficWidget, _parse_macos_network_services
from src.version import APP_VERSION
from src.windows_applications import ApplicationDiscovery, WindowsApplication


class FileExplorerOpenTests(unittest.TestCase):
    def test_file_filter_matches_wildcards_and_multiple_patterns(self):
        window = MagicMock()
        window._file_filter = "*"
        self.assertTrue(ExplorerWindow._matches_file_filter(window, "README"))
        self.assertTrue(ExplorerWindow._matches_file_filter(window, "folder"))

        for filter_text, matching_name, excluded_name in (
            ("*.txt", "notes.txt", "photo.png"),
            ("*.png *.jpg", "photo.jpg", "photo.gif"),
            ("report-?.txt", "report-1.txt", "report-10.txt"),
            ("*.*", "README", "not-hidden-by-special-case"),
        ):
            with self.subTest(filter_text=filter_text):
                window._file_filter = filter_text
                self.assertTrue(ExplorerWindow._matches_file_filter(window, matching_name))
                if filter_text != "*.*":
                    self.assertFalse(ExplorerWindow._matches_file_filter(window, excluded_name))

    def test_filter_text_change_refreshes_visible_views(self):
        window = MagicMock()
        window._showing_this_pc = False
        window._view_mode = "thumbnail"
        window.current_path.return_value = "/current"
        ExplorerWindow._on_filter_changed(window, " *.txt ")
        self.assertEqual(window._file_filter, "*.txt")
        window._apply_file_visibility.assert_called_once_with("/current")
        window._populate_thumbnail_view.assert_called_once_with("/current")
        window._update_status.assert_called_once_with()

    def test_address_bar_tracks_navigation_and_this_pc(self):
        window = MagicMock()
        window.address_bar = MagicMock()
        window._showing_this_pc = False
        window.current_path.return_value = "/current"
        window._computer_name = "This Computer"

        ExplorerWindow._sync_address_bar(window)
        window.address_bar.setText.assert_called_once_with("/current")

        window.address_bar.reset_mock()
        ExplorerWindow._sync_address_bar(window, "/next")
        window.address_bar.setText.assert_called_once_with("/next")

        window.address_bar.reset_mock()
        window._showing_this_pc = True
        ExplorerWindow._sync_address_bar(window)
        window.address_bar.setText.assert_called_once_with("This Computer")

    def test_help_menu_opens_github_project_and_reports_browser_failure(self):
        QApplication.instance() or QApplication([])
        window = MagicMock()
        menu_bar = QMenuBar()
        window.menuBar.return_value = menu_bar
        window.new_window_action = QAction("New Window", menu_bar)
        window.close_window_action = QAction("Close Window", menu_bar)
        window._open_github_project.side_effect = (
            lambda: ExplorerWindow._open_github_project(window)
        )
        ExplorerWindow._setup_menus(window)
        self.assertEqual([action.text() for action in menu_bar.actions()], ["&File", "&Help"])
        file_actions = menu_bar.actions()[0].menu().actions()
        self.assertIs(file_actions[0], window.new_window_action)
        self.assertIs(file_actions[-1], window.close_window_action)
        help_actions = menu_bar.actions()[1].menu().actions()
        self.assertEqual([action.text() for action in help_actions], ["Github"])
        for opened in (True, False):
            with self.subTest(opened=opened), \
                    patch("src.file_explorer.QDesktopServices.openUrl", return_value=opened) as open_url, \
                    patch("src.file_explorer.QMessageBox.warning") as warning:
                help_actions[0].trigger()
                open_url.assert_called_once_with(QUrl("https://github.com/ldelaprade/WinFileForMacOS"))
                self.assertEqual(warning.call_count, 0 if opened else 1)
        menu_bar.close()

    def test_network_traffic_excludes_loopback_interfaces(self):
        self.assertTrue(NetworkTrafficWidget._is_loopback_interface("lo0"))
        self.assertTrue(NetworkTrafficWidget._is_loopback_interface("Loopback Pseudo-Interface 1"))
        self.assertFalse(NetworkTrafficWidget._is_loopback_interface("en0"))

    def test_macos_network_service_parser_skips_disabled_services(self):
        output = (
            "An Internet connection is not available for some services.\n"
            "*Bluetooth PAN\n"
            "Wi-Fi\n"
            "Ethernet\n"
        )
        self.assertEqual(
            _parse_macos_network_services(output),
            ["Wi-Fi", "Ethernet"],
        )

    def test_network_traffic_widget_tracks_download_and_upload_rates(self):
        app = QApplication.instance() or QApplication([])
        with patch.object(
            NetworkTrafficWidget,
            "_network_totals",
            side_effect=[(100, 200), (1300, 2200)],
        ):
            widget = NetworkTrafficWidget()
            widget._timer.stop()
            widget._sample()

            self.assertEqual(widget._download_bps, 1200)
            self.assertEqual(widget._upload_bps, 2000)
            self.assertIn("1.2 KB /s", widget.toolTip())
            self.assertIn("2.0 KB /s", widget.toolTip())
            tooltip = QTextDocument()
            tooltip.setHtml(widget.toolTip())
            self.assertIn("Download: 1.2 KB /s", tooltip.toPlainText())
            self.assertIn("Upload: 2.0 KB /s", tooltip.toPlainText())
            for label, color in (("Download:", "#2f80ed"), ("Upload:", "#2e8b57")):
                cursor = tooltip.find(label)
                self.assertFalse(cursor.isNull())
                self.assertEqual(cursor.charFormat().foreground().color(), QColor(color))
            widget.close()
            app.processEvents()

    def test_file_list_drop_routes_local_files_to_transfer_handler(self):
        QApplication.instance() or QApplication([])
        view = ConfirmingDropTreeView()
        source_path = "/tmp/source.txt"
        mime_data = QMimeData()
        mime_data.setUrls([QUrl.fromLocalFile(source_path)])
        event = MagicMock()
        event.mimeData.return_value = mime_data
        event.position.return_value = QPointF(0, 0)
        event.proposedAction.return_value = Qt.DropAction.CopyAction
        event.dropAction.return_value = Qt.DropAction.CopyAction
        transfer = MagicMock(return_value=True)
        view.set_file_drop_callback(transfer)

        view.dropEvent(event)

        transfer.assert_called_once_with("", [source_path], False)
        event.acceptProposedAction.assert_called_once()
        event.ignore.assert_not_called()
        view.close()

    def test_file_views_suppress_control_left_context_menu_but_keep_right_click(self):
        app = QApplication.instance() or QApplication([])
        position = QPoint(5, 5)
        for view_type in (ConfirmingDropTreeView, FileDragListWidget):
            with self.subTest(view_type=view_type):
                view = view_type()
                view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                requests = []
                view.customContextMenuRequested.connect(requests.append)

                control_press = QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    QPointF(position),
                    QPointF(position),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.ControlModifier,
                )
                view.mousePressEvent(control_press)
                control_context = QContextMenuEvent(
                    QContextMenuEvent.Reason.Mouse,
                    position,
                    position,
                    Qt.KeyboardModifier.ControlModifier,
                )
                app.sendEvent(view.viewport(), control_context)
                self.assertEqual(requests, [])

                right_press = QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    QPointF(position),
                    QPointF(position),
                    Qt.MouseButton.RightButton,
                    Qt.MouseButton.RightButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                view.mousePressEvent(right_press)
                right_context = QContextMenuEvent(
                    QContextMenuEvent.Reason.Mouse,
                    position,
                    position,
                    Qt.KeyboardModifier.NoModifier,
                )
                app.sendEvent(view.viewport(), right_context)
                self.assertEqual(len(requests), 1)
                view.close()

    def test_view_modes_share_one_splitter_pane_and_preserve_divider(self):
        app = QApplication.instance() or QApplication([])
        with patch.object(ExplorerWindow, "_load_favorite_paths", return_value=[]), \
                patch.object(ExplorerWindow, "_save_favorite_paths"), \
                patch.object(ExplorerWindow, "_refresh_machine_tree"), \
                patch.object(ExplorerWindow, "_setup_menus"), \
                patch.object(ExplorerWindow, "_setup_toolbar"), \
                patch.object(ExplorerWindow, "_setup_statusbar"), \
                patch.object(ExplorerWindow, "_setup_shortcuts"), \
                patch.object(ExplorerWindow, "navigate_to"), \
                patch.object(ExplorerWindow, "_populate_thumbnail_view"), \
                patch.object(ExplorerWindow, "_update_status"):
            window = ExplorerWindow()
            try:
                self.assertEqual(window.windowTitle(), f"RetroFile Manager v{APP_VERSION}")
                self.assertEqual(
                    window.list_view.selectionMode(),
                    QAbstractItemView.SelectionMode.ExtendedSelection,
                )
                self.assertEqual(
                    window.thumbnail_view.selectionMode(),
                    QAbstractItemView.SelectionMode.ExtendedSelection,
                )
                window.show()
                app.processEvents()
                self.assertEqual(window.splitter.count(), 2)
                self.assertEqual(window.content_stack.indexOf(window.thumbnail_view), 2)
                window.splitter.setSizes([380, 820])
                sizes = window.splitter.sizes()
                for mode in ("thumbnail", "list", "thumbnail"):
                    window.set_view_mode(mode)
                    app.processEvents()
                    active = window.thumbnail_view if mode == "thumbnail" else window.list_view
                    inactive = window.list_view if mode == "thumbnail" else window.thumbnail_view
                    self.assertIs(window.content_stack.currentWidget(), active)
                    self.assertTrue(active.isVisible())
                    self.assertFalse(inactive.isVisible())
                    self.assertEqual(window.splitter.sizes(), sizes)
                    window.splitter.moveSplitter(450, 1)
                    app.processEvents()
                    self.assertFalse(inactive.isVisible())
                    self.assertTrue(active.isVisible())
                    sizes = window.splitter.sizes()
            finally:
                window.close()

    def test_listing_diagnostics_reports_names_without_changing_contents(self):
        from src.main import write_listing_diagnostics

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "folder"
            folder.mkdir()
            document = folder / "real.doc"
            document.write_bytes(b"keep this")
            output = Path(directory) / "report.json"
            with patch("src.main._loaded_windows_modules", return_value=[]):
                write_listing_diagnostics(str(folder), str(output))
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["python_entries"], ["real.doc"])
            self.assertEqual([entry["name"] for entry in report["qt_entries"]], ["real.doc"])
            self.assertEqual(document.read_bytes(), b"keep this")
            self.assertFalse(any(entry["exists"] for entry in report["reported_paths"]))

    def test_late_rows_in_current_folder_reapply_visibility(self):
        window = MagicMock()
        window._showing_this_pc = False
        window.current_path.return_value = "J:/"
        parent = window.list_view.rootIndex.return_value
        ExplorerWindow._on_file_rows_inserted(window, parent, 0, 1)
        window._apply_file_visibility.assert_called_once_with("J:/")
        window._apply_file_visibility.reset_mock()
        ExplorerWindow._on_file_rows_inserted(window, object(), 0, 1)
        window._apply_file_visibility.assert_not_called()

    def test_hidden_rows_are_excluded_from_file_operation_selection(self):
        window = MagicMock()
        window._view_mode = "details"
        visible, hidden = MagicMock(), MagicMock()
        visible.row.return_value = 0
        hidden.row.return_value = 1
        window.list_view.selectionModel.return_value.selectedRows.return_value = [visible, hidden]
        window.list_view.isRowHidden.side_effect = lambda row, _parent: row == 1
        self.assertEqual(ExplorerWindow.selected_indexes(window), [visible])

    def test_real_windows_files_are_not_hidden_by_name_and_case(self):
        window = MagicMock()
        window.fs_model.rowCount.return_value = 1
        window.fs_model.fileName.return_value = "ZZZZZ4270261263.doc"
        window._is_hidden_path.return_value = False
        entry = MagicMock()
        entry.name = "zzzzz4270261263.DOC"
        with patch("src.file_explorer.sys.platform", "win32"), \
                patch("src.file_explorer.is_network_path", return_value=False), \
                patch("src.file_explorer.os.scandir") as scan:
            scan.return_value.__enter__.return_value = [entry]
            ExplorerWindow._apply_file_visibility(window, "J:/")
        self.assertFalse(window.list_view.setRowHidden.call_args.args[2])

    def test_visibility_does_not_treat_failed_or_network_scans_as_empty(self):
        for network in (False, True):
            window = MagicMock()
            window.fs_model.rowCount.return_value = 1
            window._is_hidden_path.return_value = False
            with patch("src.file_explorer.sys.platform", "win32"), \
                    patch("src.file_explorer.is_network_path", return_value=network), \
                    patch("src.file_explorer.os.scandir", side_effect=PermissionError()) as scan:
                ExplorerWindow._apply_file_visibility(window, "J:/")
            self.assertFalse(window.list_view.setRowHidden.call_args.args[2])
            self.assertEqual(scan.called, not network)

    def test_windows_listing_hides_model_entries_absent_from_directory_enumeration(self):
        for show_hidden in (False, True):
            with self.subTest(show_hidden=show_hidden):
                window = MagicMock()
                window._show_hidden = show_hidden
                root = window.list_view.rootIndex.return_value
                names = ["real.doc", "ZZZZZ1802596832.doc", "ZZZZZ4270261263.doc"]
                window.fs_model.rowCount.return_value = len(names)
                window.fs_model.index.side_effect = lambda row, _column, _root: row
                window.fs_model.fileName.side_effect = lambda index: names[index]
                window.fs_model.filePath.side_effect = lambda index: "J:/" + names[index]
                window._is_hidden_path.return_value = False
                with patch("src.file_explorer.sys.platform", "win32"), \
                        patch("src.file_explorer.is_network_path", return_value=False), \
                        patch("src.file_explorer.os.scandir") as scan:
                    scan.return_value.__enter__.return_value = [MagicMock(name="entry")]
                    scan.return_value.__enter__.return_value[0].name = "real.doc"
                    ExplorerWindow._apply_file_visibility(window, "J:/")
                self.assertEqual(window.list_view.setRowHidden.call_args_list, [
                    unittest.mock.call(0, root, False),
                    unittest.mock.call(1, root, True),
                    unittest.mock.call(2, root, True),
                ])

    def test_navigation_to_reused_removable_root_removes_cached_files(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            document = Path(directory) / "old.doc"
            document.write_text("old contents")
            model = QFileSystemModel()
            model.setOption(QFileSystemModel.Option.DontWatchForChanges, True)
            model.setFilter(QDir.AllEntries | QDir.NoDotAndDotDot)
            window = MagicMock()
            window.fs_model = model
            window._rescan_directory = lambda path: ExplorerWindow._rescan_directory(window, path)
            window._showing_this_pc = False
            window._is_app_bundle.return_value = False
            window._view_mode = "details"
            window.current_path.return_value = directory

            def wait_for_listing(action):
                loop = QEventLoop()
                loaded = []

                def on_loaded(path):
                    if os.path.normcase(os.path.realpath(path)) == os.path.normcase(os.path.realpath(directory)):
                        loaded.append(path)
                        loop.quit()

                timer = QTimer()
                timer.setSingleShot(True)
                timer.timeout.connect(loop.quit)
                model.directoryLoaded.connect(on_loaded)
                timer.start(2000)
                action()
                loop.exec()
                timer.stop()
                model.directoryLoaded.disconnect(on_loaded)
                self.assertTrue(loaded, "Directory was not reloaded")

            wait_for_listing(lambda: model.setRootPath(directory))
            self.assertEqual(model.rowCount(model.index(directory)), 1)
            document.unlink()
            with patch("src.file_explorer.sys.platform", "win32"), patch(
                "src.file_explorer.DriveReportWidget.is_removable_windows_volume", return_value=True
            ):
                wait_for_listing(lambda: ExplorerWindow._navigate_now(window, directory, False))
            self.assertEqual(model.rowCount(model.index(directory)), 0)

    def test_copy_paths_updates_internal_and_system_clipboards(self):
        paths = ["/work/notes.txt", "/work/Project Folder"]
        window = MagicMock()
        clipboard = MagicMock()

        with patch("src.file_explorer.QApplication.clipboard", return_value=clipboard):
            ExplorerWindow._copy_paths(window, paths)

        self.assertEqual(window._clipboard_paths, paths)
        self.assertEqual(window._clipboard_mode, "copy")
        mime_data = clipboard.setMimeData.call_args.args[0]
        self.assertEqual([url.toLocalFile() for url in mime_data.urls()], paths)
        self.assertEqual(mime_data.text(), "\n".join(paths))

    def test_copy_drop_prompts_once_for_all_conflicts(self):
        responses = (
            (QMessageBox.StandardButton.Yes, "replacement"),
            (QMessageBox.StandardButton.No, "original"),
            (QMessageBox.StandardButton.Cancel, "original"),
        )
        for response, expected_conflict_contents in responses:
            with self.subTest(response=response), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source_dir = root / "source"
                destination_dir = root / "destination"
                source_dir.mkdir()
                destination_dir.mkdir()
                source_paths = []
                for name in ("first.txt", "second.txt"):
                    source = source_dir / name
                    source.write_text("replacement", encoding="utf-8")
                    source_paths.append(str(source))
                    (destination_dir / name).write_text("original", encoding="utf-8")
                fresh_source = source_dir / "fresh.txt"
                fresh_source.write_text("fresh", encoding="utf-8")
                source_paths.append(str(fresh_source))

                window = MagicMock()
                with patch(
                    "src.file_explorer.QMessageBox.question",
                    return_value=response,
                ) as question:
                    handled = ExplorerWindow._handle_thumbnail_drop(
                        window, str(destination_dir), source_paths, False
                    )

                question.assert_called_once()
                self.assertIn("File(s) already exist. Replace", question.call_args.args[2])
                for name in ("first.txt", "second.txt"):
                    self.assertEqual(
                        (destination_dir / name).read_text(encoding="utf-8"),
                        expected_conflict_contents,
                    )
                self.assertEqual(
                    (destination_dir / "fresh.txt").exists(),
                    response != QMessageBox.StandardButton.Cancel,
                )
                self.assertEqual(handled, response != QMessageBox.StandardButton.Cancel)
                self.assertEqual(
                    window.refresh.called,
                    response != QMessageBox.StandardButton.Cancel,
                )

    def test_application_trash_action_platform_and_bundle_gating(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / "Example.app"
            app.mkdir()
            for platform, expected in (("darwin", True), ("linux", False), ("win32", False)):
                with self.subTest(platform=platform), patch("src.file_explorer.sys.platform", platform):
                    self.assertEqual(ExplorerWindow._is_app_bundle(str(app)), expected)
            with patch("src.file_explorer.sys.platform", "darwin"):
                self.assertFalse(ExplorerWindow._is_app_bundle(directory))

    def test_system_application_is_protected_without_stat(self):
        self.assertTrue(ExplorerWindow._application_is_protected("/System/Applications/Example.app"))

    def test_application_trash_menu_protected_and_unprotected(self):
        for protected in (False, True):
            window = MagicMock()
            window._is_app_bundle.return_value = True
            window._application_is_protected.return_value = protected
            menu = MagicMock()
            ExplorerWindow._add_application_trash_action(window, menu, "/Applications/Example.app")
            menu.addAction.return_value.setEnabled.assert_called_once_with(not protected)
            menu.addAction.call_args.args[1]()
            window._trash_application.assert_called_once_with("/Applications/Example.app")

    def test_application_trash_rejects_protected_or_missing_bundle(self):
        for missing in (False, True):
            window = MagicMock()
            window._is_app_bundle.return_value = not missing
            window._application_is_protected.return_value = not missing
            with patch("src.file_explorer.QMessageBox.warning") as warning, \
                    patch("src.file_explorer.move_items_to_trash") as trash:
                ExplorerWindow._trash_application(window, "/Applications/Example.app")
            warning.assert_called_once()
            trash.assert_not_called()

    def test_application_trash_confirmation_cancel_errors_and_success(self):
        path = "/Applications/Example.app"
        for accepted, failures in ((False, []), (True, []), (True, ["Permission denied"])):
            with self.subTest(accepted=accepted, failures=failures):
                window = MagicMock()
                window._is_app_bundle.return_value = True
                window._application_is_protected.return_value = False
                window._trash_mode_enabled = False
                with patch("src.file_explorer.DeleteConfirmDialog") as dialog, \
                        patch("src.file_explorer.move_items_to_trash", return_value=failures) as trash, \
                        patch("src.file_explorer.delete_items") as delete, \
                        patch("src.file_explorer.QMessageBox.warning") as warning:
                    dialog.return_value.exec.return_value = QDialog.Accepted if accepted else QDialog.Rejected
                    ExplorerWindow._trash_application(window, path)
                self.assertIn("user data will be retained", dialog.call_args.args[0])
                self.assertIn("vendor's uninstaller", dialog.call_args.args[0])
                delete.assert_not_called()
                if accepted:
                    trash.assert_called_once_with([path])
                    window.refresh.assert_called_once()
                else:
                    trash.assert_not_called()
                    window.refresh.assert_not_called()
                self.assertEqual(warning.called, bool(failures))
                self.assertEqual(window.status.showMessage.called, accepted and not failures)

    def test_custom_tool_passes_target_as_one_argument(self):
        for target in ("/work/current folder", "/work/file name;echo.txt"):
            with self.subTest(target=target):
                with patch("src.file_explorer.subprocess.Popen") as popen:
                    ExplorerWindow._run_custom_tool(
                        MagicMock(), '"/Applications/My Tool/bin/tool" --mode "read only"',
                        target, "/work",
                    )
                self.assertEqual(popen.call_args.args[0], [
                    "/Applications/My Tool/bin/tool", "--mode", "read only", target,
                ])
                self.assertEqual(popen.call_args.kwargs["cwd"], "/work")
                self.assertNotIn("shell", popen.call_args.kwargs)

    def test_custom_tool_reports_invalid_or_missing_command(self):
        for command, error in (("", None), ("missing-tool", FileNotFoundError("not found"))):
            with self.subTest(command=command):
                with patch("src.file_explorer.subprocess.Popen", side_effect=error), \
                        patch("src.file_explorer.QMessageBox.warning") as warning:
                    ExplorerWindow._run_custom_tool(MagicMock(), command, "/work", "/work")
                warning.assert_called_once()

    def test_custom_tool_reports_unclosed_posix_quote(self):
        with patch("src.file_explorer.sys.platform", "darwin"), \
                patch("src.file_explorer.subprocess.Popen") as popen, \
                patch("src.file_explorer.QMessageBox.warning") as warning:
            ExplorerWindow._run_custom_tool(MagicMock(), '"unclosed', "/work", "/work")
        popen.assert_not_called()
        warning.assert_called_once()

    def test_custom_tool_preserves_windows_paths(self):
        with patch("src.file_explorer.sys.platform", "win32"), \
                patch("src.file_explorer.subprocess.Popen") as popen:
            ExplorerWindow._run_custom_tool(
                MagicMock(), r'"C:\Program Files\Editor\editor.exe" --reuse-window',
                r"C:\Work\file name.txt", r"C:\Work",
            )
        self.assertEqual(popen.call_args.args[0], [
            r"C:\Program Files\Editor\editor.exe", "--reuse-window", r"C:\Work\file name.txt",
        ])

    def test_custom_tools_settings_ignore_invalid_entries(self):
        window = MagicMock()
        for stored, expected in (
            ('[{"name":"Editor","command":"code"}]', [{"name": "Editor", "command": "code"}]),
            ('[{"name":"Broken"}, null, {"name":1,"command":"code"}]', []),
            ('{"name":"wrong shape"}', []), ("invalid json", []),
        ):
            with self.subTest(stored=stored):
                window._settings.value.return_value = stored
                self.assertEqual(ExplorerWindow._custom_tools(window), expected)

    def test_unsubst_confirmation_choices(self):
        for answer in (QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No,
                       QMessageBox.StandardButton.Cancel):
            with self.subTest(answer=answer):
                window = MagicMock()
                window._vfs_drives = {"S": "target"}
                with patch("src.file_explorer.QMessageBox.question", return_value=answer):
                    ExplorerWindow._unsubst_drive(window, "S", "target")
                if answer == QMessageBox.StandardButton.Cancel:
                    window._start_unsubst.assert_not_called()
                    window.show_this_pc.assert_not_called()
                    self.assertIn("S", window._vfs_drives)
                else:
                    window._start_unsubst.assert_called_once_with(
                        "S", "target", answer == QMessageBox.StandardButton.Yes,
                    )
                    window.show_this_pc.assert_not_called()
                    self.assertIn("S", window._vfs_drives)

    def test_unsubst_failure_keeps_drive_state(self):
        window = MagicMock()
        window._vfs_drives = {"S": "target"}
        progress = window._unsubst_progress
        with patch("src.file_explorer.QMessageBox.warning") as warning:
            ExplorerWindow._on_unsubst_completed(window, "denied", False)
        warning.assert_called_once()
        progress.close.assert_called_once()
        self.assertIsNone(window._unsubst_worker)
        self.assertIsNone(window._unsubst_progress)
        window.show_this_pc.assert_not_called()
        self.assertIn("S", window._vfs_drives)

    def test_unsubst_success_closes_progress_and_refreshes_drives(self):
        window = MagicMock()
        window._vfs_drives = {"S": "target"}
        window._unsubst_worker.drive_letter = "S"
        progress = window._unsubst_progress
        ExplorerWindow._on_unsubst_completed(window, "S", True)
        progress.close.assert_called_once()
        self.assertIsNone(window._unsubst_worker)
        self.assertIsNone(window._unsubst_progress)
        self.assertNotIn("S", window._vfs_drives)
        window.show_this_pc.assert_called_once()

    def test_unsubst_shows_busy_dialog_before_starting_worker(self):
        for delete_contents in (False, True):
            with self.subTest(delete_contents=delete_contents):
                window = MagicMock()
                window._vfs_worker = None
                window._unsubst_worker = None
                with patch("src.file_explorer.QProgressDialog") as dialog:
                    progress = dialog.return_value
                    window._vfs_thread_pool.start.side_effect = lambda worker: progress.show.assert_called_once()
                    ExplorerWindow._start_unsubst(window, "S", "target", delete_contents)
                self.assertEqual(dialog.call_args.args[2:4], (0, 0))
                self.assertEqual("Deleting contents" in dialog.call_args.args[0], delete_contents)
                progress.setCancelButton.assert_called_once_with(None)
                self.assertIs(window._unsubst_progress, progress)
                self.assertEqual(window._unsubst_worker.delete_contents, delete_contents)
                window._vfs_thread_pool.start.assert_called_once_with(window._unsubst_worker)

    def test_unsubst_worker_emits_completion_for_both_modes_and_errors(self):
        for delete_contents in (False, True):
            for error in (None, DriveError("denied"), OSError("unavailable")):
                with self.subTest(delete_contents=delete_contents, error=error):
                    worker = _VfsUnmountWorker("S", "target", delete_contents)
                    completed = MagicMock()
                    worker.signals.completed.connect(completed)
                    with patch("src.file_explorer.unmount_drive", side_effect=error) as unmount:
                        worker.run()
                    unmount.assert_called_once_with(
                        "S", delete_contents=delete_contents, expected_target="target",
                    )
                    completed.assert_called_once_with("S" if error is None else str(error), error is None)

    def test_unsubst_does_not_start_during_another_vfs_operation(self):
        for mounting in (False, True):
            window = MagicMock()
            window._vfs_worker = object() if mounting else None
            window._unsubst_worker = None if mounting else object()
            with patch("src.file_explorer.QMessageBox.information") as information, \
                    patch("src.file_explorer.QProgressDialog") as dialog:
                ExplorerWindow._start_unsubst(window, "S", "target", False)
            information.assert_called_once()
            dialog.assert_not_called()
            window._vfs_thread_pool.start.assert_not_called()

    def test_unsubst_menu_only_appears_for_mapped_drive_roots(self):
        window = MagicMock()
        window.drive_report.substituted_drives = {"S": "target"}
        for path, expected in (("S:/", True), ("s:\\", True), ("C:/", False),
                               ("S:/nested", False)):
            with self.subTest(path=path):
                menu = MagicMock()
                ExplorerWindow._add_unsubst_action(window, menu, path)
                self.assertEqual(menu.addAction.called, expected)
                if expected:
                    self.assertEqual(menu.addAction.call_args.args[0], "Unsubst...")
                    menu.addAction.call_args.args[1]()
                    window._unsubst_drive.assert_called_with("S", "target")

    def test_unmount_menu_only_appears_for_removable_macos_volumes(self):
        path = "/Volumes/USB"
        for removable in (False, True):
            with self.subTest(removable=removable):
                menu = MagicMock()
                window = MagicMock()
                with patch("src.file_explorer.sys.platform", "darwin"), patch(
                    "src.file_explorer.DriveReportWidget.is_removable_macos_volume",
                    return_value=removable,
                ):
                    ExplorerWindow._add_unmount_drive_action(window, menu, path)
                self.assertEqual(menu.addAction.called, removable)
                if removable:
                    self.assertEqual(menu.addAction.call_args.args[0], "Unmount Drive")
                    menu.addAction.call_args.args[1]()
                    window._unmount_drive.assert_called_once_with(path)

    def test_linux_eject_menu_only_appears_for_removable_volumes(self):
        path = "/media/user/USB"
        for device in (None, "/dev/sdb"):
            with self.subTest(device=device):
                menu = MagicMock()
                window = MagicMock()
                with patch("src.file_explorer.sys.platform", "linux"), patch(
                    "src.file_explorer.DriveReportWidget.linux_removable_device",
                    return_value=device,
                ):
                    ExplorerWindow._add_unmount_drive_action(window, menu, path)
                self.assertEqual(menu.addAction.called, device is not None)
                if device:
                    self.assertEqual(menu.addAction.call_args.args[0], "Eject Drive")
                    menu.addAction.call_args.args[1]()
                    window._unmount_drive.assert_called_once_with(path)

    def test_disk_unmount_worker_runs_diskutil_and_reports_result(self):
        path = "/Volumes/USB Stick"
        worker = _DiskUnmountWorker(path)
        completed = MagicMock()
        worker.signals.completed.connect(completed)
        with patch("src.file_explorer.sys.platform", "darwin"), \
            patch("src.file_explorer.subprocess.run") as run:
            worker.run()
        run.assert_called_once_with(
            ["diskutil", "unmount", path],
            capture_output=True,
            check=True,
            text=True,
            timeout=15,
        )
        completed.assert_called_once_with(path, True)

    def test_linux_eject_worker_powers_off_removable_parent_disk(self):
        path = "/media/user/USB"
        worker = _DiskUnmountWorker(path)
        completed = MagicMock()
        worker.signals.completed.connect(completed)
        with patch("src.file_explorer.sys.platform", "linux"), patch(
            "src.file_explorer.DriveReportWidget.linux_removable_device_info",
            return_value=("/dev/sdb", ["/dev/sdc1"]),
        ), patch("src.file_explorer.subprocess.run") as run:
            worker.run()
        self.assertEqual(
            run.call_args_list,
            [
                unittest.mock.call(
                    ["udisksctl", "unmount", "--block-device", "/dev/sdc1"],
                    capture_output=True,
                    check=True,
                    text=True,
                    timeout=30,
                ),
                unittest.mock.call(
                    ["udisksctl", "power-off", "--block-device", "/dev/sdb"],
                    capture_output=True,
                    check=True,
                    text=True,
                    timeout=30,
                ),
            ],
        )
        completed.assert_called_once_with(path, True)

    def test_linux_eject_worker_refuses_unrecognized_device(self):
        worker = _DiskUnmountWorker("/media/user/USB")
        completed = MagicMock()
        worker.signals.completed.connect(completed)
        with patch("src.file_explorer.sys.platform", "linux"), patch(
            "src.file_explorer.DriveReportWidget.linux_removable_device_info", return_value=None
        ), patch("src.file_explorer.subprocess.run") as run:
            worker.run()
        run.assert_not_called()
        self.assertFalse(completed.call_args.args[1])
        self.assertIn("removable Linux drive", completed.call_args.args[0])

    def test_linux_eject_worker_does_not_power_off_when_unmount_fails(self):
        path = "/media/user/USB"
        worker = _DiskUnmountWorker(path)
        completed = MagicMock()
        worker.signals.completed.connect(completed)
        error = subprocess.CalledProcessError(1, "udisksctl", stderr="device is busy")
        with patch("src.file_explorer.sys.platform", "linux"), patch(
            "src.file_explorer.DriveReportWidget.linux_removable_device_info",
            return_value=("/dev/sdb", ["/dev/sdb1"]),
        ), patch("src.file_explorer.subprocess.run", side_effect=error) as run:
            worker.run()
        run.assert_called_once()
        completed.assert_called_once_with("device is busy", False)

    def test_disk_unmount_worker_reports_system_error(self):
        worker = _DiskUnmountWorker("/Volumes/USB")
        completed = MagicMock()
        worker.signals.completed.connect(completed)
        with patch("src.file_explorer.sys.platform", "darwin"), patch(
            "src.file_explorer.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, "diskutil", stderr="resource busy"),
        ):
            worker.run()
        completed.assert_called_once_with("resource busy", False)

    def test_windows_eject_menu_targets_drive_and_disables_while_busy(self):
        for busy in (False, True):
            window = MagicMock()
            window._disk_unmount_worker = object() if busy else None
            menu = MagicMock()
            with patch("src.file_explorer.sys.platform", "win32"), patch(
                "src.file_explorer.DriveReportWidget.is_removable_windows_volume", return_value=True
            ):
                ExplorerWindow._add_unmount_drive_action(window, menu, "J:/")
            self.assertEqual(menu.addAction.call_args.args[0], "Eject Drive")
            menu.addAction.return_value.setEnabled.assert_called_once_with(not busy)
            menu.addAction.call_args.args[1]()
            window._unmount_drive.assert_called_once_with("J:/")

    def test_windows_eject_worker_reports_success_and_failure(self):
        for error in (None, OSError("drive is in use")):
            worker = _DiskUnmountWorker("J:/")
            completed = MagicMock()
            worker.signals.completed.connect(completed)
            with patch("src.file_explorer.sys.platform", "win32"), patch(
                "src.file_explorer.DriveReportWidget.eject_windows_volume", side_effect=error
            ) as eject, patch("src.file_explorer.subprocess.run") as run:
                worker.run()
            eject.assert_called_once_with("J:/")
            run.assert_not_called()
            completed.assert_called_once_with("drive is in use" if error else "J:/", error is None)

    def test_windows_eject_leaves_drive_before_starting_worker(self):
        window = MagicMock()
        window._disk_unmount_worker = None
        window.current_path.return_value = "J:/folder"
        with patch("src.file_explorer.sys.platform", "win32"):
            ExplorerWindow._unmount_drive(window, "J:/")
        window.navigate_to.assert_called_once_with(str(Path.home()), record_history=True)
        window._disk_unmount_thread_pool.start.assert_called_once_with(window._disk_unmount_worker)

    def test_eject_completion_refreshes_only_on_success(self):
        for success in (False, True):
            window = MagicMock()
            window._disk_unmount_worker = _DiskUnmountWorker("J:/")
            with patch("src.file_explorer.sys.platform", "win32"), \
                    patch("src.file_explorer.QMessageBox.warning") as warning:
                ExplorerWindow._on_disk_unmount_completed(window, "drive is in use", success)
            self.assertIsNone(window._disk_unmount_worker)
            self.assertEqual(window.refresh.called, success)
            self.assertEqual(warning.called, not success)
            if success:
                window.status.showMessage.assert_called_once_with("Ejected J:/", 3000)

    @unittest.skipIf(os.name == "nt", "POSIX execute permissions are required")
    def test_open_launches_executable_file(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "tool"
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o755)

            custom_library_path = str(Path(directory) / "custom-libraries")
            with patch.dict(
                os.environ,
                {
                    "LD_LIBRARY_PATH": os.pathsep.join(
                        ("/snap/core20/current/lib/x86_64-linux-gnu", custom_library_path)
                    )
                },
            ):
                with (
                    patch("src.file_explorer.subprocess.Popen") as popen,
                    patch("src.file_explorer.QDesktopServices.openUrl") as open_url,
                ):
                    ExplorerWindow._open_file(object(), str(executable))

            popen.assert_called_once()
            self.assertEqual(popen.call_args.args[0], [str(executable)])
            self.assertEqual(popen.call_args.kwargs["cwd"], directory)
            self.assertEqual(
                popen.call_args.kwargs["env"]["LD_LIBRARY_PATH"], custom_library_path
            )
            open_url.assert_not_called()

    def test_open_uses_desktop_association_for_non_executable_file(self):
        with tempfile.TemporaryDirectory() as directory:
            document = Path(directory) / "notes.txt"
            document.write_text("notes\n")

            with (
                patch("src.file_explorer.subprocess.Popen") as popen,
                patch("src.file_explorer.QDesktopServices.openUrl") as open_url,
            ):
                ExplorerWindow._open_file(object(), str(document))

            popen.assert_not_called()
            self.assertEqual(open_url.call_args.args[0].toLocalFile(), str(document))

    def test_windows_open_elevation_retry_and_cancellation(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "setup with spaces.exe"
            executable.write_bytes(b"test")
            executable.chmod(0o755)
            elevation_error = OSError("requires elevation")
            elevation_error.winerror = 740
            uac_cancelled = OSError("cancelled")
            uac_cancelled.winerror = 1223
            launch_error = OSError("elevated launch failed")

            for choice, retry_error in (
                ("run", None), ("cancel", None),
                ("run", uac_cancelled), ("run", launch_error),
            ):
                with self.subTest(choice=choice, retry_error=retry_error), \
                        patch("src.file_explorer.sys.platform", "win32"), \
                        patch("src.file_explorer.subprocess.Popen", side_effect=elevation_error), \
                        patch("src.file_explorer.os.startfile", create=True, side_effect=retry_error) as startfile, \
                        patch("src.file_explorer.QMessageBox") as message_box:
                    dialog = message_box.return_value
                    run_button = dialog.addButton.return_value
                    dialog.clickedButton.return_value = (
                        run_button if choice == "run" else object()
                    )

                    ExplorerWindow._open_file(object(), str(executable))

                    dialog.addButton.assert_called_once_with(
                        "Run as admin", message_box.ButtonRole.AcceptRole,
                    )
                    if choice == "run":
                        startfile.assert_called_once_with(
                            str(executable), "runas", cwd=directory,
                        )
                    else:
                        startfile.assert_not_called()
                    if retry_error is launch_error:
                        message_box.critical.assert_called_once()
                    else:
                        message_box.critical.assert_not_called()

    def test_windows_open_elevation_dialog_has_safe_default(self):
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        observed = {}
        elevation_error = OSError("requires elevation")
        elevation_error.winerror = 740

        def cancel_dialog():
            dialog = app.activeModalWidget()
            observed["text"] = dialog.text()
            observed["buttons"] = [button.text() for button in dialog.buttons()]
            observed["default"] = dialog.defaultButton().text()
            dialog.button(QMessageBox.StandardButton.Cancel).click()

        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "setup.exe"
            executable.write_bytes(b"test")
            executable.chmod(0o755)
            with patch("src.file_explorer.sys.platform", "win32"), \
                    patch("src.file_explorer.subprocess.Popen", side_effect=elevation_error), \
                    patch("src.file_explorer.os.startfile", create=True) as startfile:
                QTimer.singleShot(0, cancel_dialog)
                ExplorerWindow._open_file(window, str(executable))
            startfile.assert_not_called()
        self.assertIn("administrator privileges", observed["text"])
        self.assertIn("administrator password", observed["text"])
        self.assertIn("Run as admin", observed["buttons"])
        self.assertEqual(observed["default"], "Cancel")
        window.close()

    def test_windows_open_other_errors_do_not_request_elevation(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "setup.exe"
            executable.write_bytes(b"test")
            executable.chmod(0o755)
            with patch("src.file_explorer.sys.platform", "win32"), \
                    patch("src.file_explorer.subprocess.Popen", side_effect=OSError("denied")), \
                    patch("src.file_explorer.os.startfile", create=True) as startfile, \
                    patch("src.file_explorer.QMessageBox") as message_box:
                ExplorerWindow._open_file(object(), str(executable))
            message_box.assert_not_called()
            message_box.critical.assert_called_once()
            startfile.assert_not_called()

    @unittest.skipIf(os.name == "nt", "POSIX execute permissions are required")
    def test_open_executable_format_error_uses_file_association(self):
        with tempfile.TemporaryDirectory() as directory:
            movie = Path(directory) / "movie.AVI"
            movie.write_bytes(b"not an executable")
            movie.chmod(0o755)
            with patch("src.file_explorer.QDesktopServices.openUrl", return_value=True) as open_url, \
                    patch("src.file_explorer.QMessageBox.critical") as error:
                ExplorerWindow._open_file(object(), str(movie))
            self.assertEqual(open_url.call_args.args[0].toLocalFile(), str(movie))
            error.assert_not_called()

    @unittest.skipIf(os.name == "nt", "POSIX execute permissions are required")
    def test_open_other_launch_errors_are_not_hidden(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "tool"
            executable.write_text("test")
            executable.chmod(0o755)
            with patch("src.file_explorer.subprocess.Popen", side_effect=OSError(errno.EACCES, "denied")), \
                    patch("src.file_explorer.QDesktopServices.openUrl") as open_url, \
                    patch("src.file_explorer.QMessageBox.critical") as error:
                ExplorerWindow._open_file(object(), str(executable))
            open_url.assert_not_called()
            error.assert_called_once()

    @unittest.skipIf(os.name == "nt", "POSIX execute permissions are required")
    def test_open_format_fallback_reports_failed_association(self):
        with tempfile.TemporaryDirectory() as directory:
            movie = Path(directory) / "movie.AVI"
            movie.write_bytes(b"not an executable")
            movie.chmod(0o755)
            with patch("src.file_explorer.QDesktopServices.openUrl", return_value=False), \
                    patch("src.file_explorer.QMessageBox.critical") as error:
                ExplorerWindow._open_file(object(), str(movie))
            error.assert_called_once()

    def test_edit_history_persists_per_extension_and_tracks_recent_use(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = str(Path(directory) / "settings.ini")
            window = MagicMock()
            window._settings = QSettings(settings_path, QSettings.Format.IniFormat)
            window._recent_edit_applications.side_effect = (
                lambda path: ExplorerWindow._recent_edit_applications(window, path)
            )
            with patch("src.file_explorer.platform.system", return_value="Linux"), \
                    patch("src.file_explorer.subprocess.Popen") as popen:
                for app in ("/apps/Paint", "/apps/Gimp", "/apps/Third", "/apps/Fourth"):
                    ExplorerWindow._launch_edit_application(window, "/files/image.PNG", app)
                self.assertEqual(
                    ExplorerWindow._recent_edit_applications(window, "/files/other.png"),
                    ["/apps/Fourth", "/apps/Third", "/apps/Gimp"],
                )
                ExplorerWindow._launch_edit_application(window, "/files/image.png", "/apps/Gimp")
                ExplorerWindow._launch_edit_application(window, "/files/report.pdf", "/apps/Pdf")
                ExplorerWindow._launch_edit_application(window, "/files/README", "/apps/Text")
                popen.assert_called_with(["/apps/Text", "/files/README"])

            restored = MagicMock()
            restored._settings = QSettings(settings_path, QSettings.Format.IniFormat)
            self.assertEqual(
                ExplorerWindow._recent_edit_applications(restored, "/files/image.png"),
                ["/apps/Gimp", "/apps/Fourth", "/apps/Third"],
            )
            self.assertEqual(
                ExplorerWindow._recent_edit_applications(restored, "/files/other.pdf"), ["/apps/Pdf"]
            )
            self.assertEqual(ExplorerWindow._recent_edit_applications(restored, "/files/README"), [])
            self.assertEqual(ExplorerWindow._recent_edit_applications(restored, "/files/note.txt"), [])

    def test_edit_menu_first_use_and_recent_app_actions_target_clicked_file(self):
        app = QApplication.instance() or QApplication([])
        window = MagicMock()
        path = "/files/image.png"
        window._recent_edit_applications.return_value = []
        menu = QMenu()
        ExplorerWindow._add_edit_action(window, menu, path)
        self.assertEqual(menu.actions()[0].text(), "Edit")
        self.assertIsNone(menu.actions()[0].menu())
        menu.actions()[0].trigger()
        window._choose_edit_application.assert_called_once_with(path)

        window._recent_edit_applications.return_value = ["/Applications/Gimp.app", "/Applications/Paint.app"]
        menu = QMenu()
        ExplorerWindow._add_edit_action(window, menu, path)
        submenu = menu.actions()[0].menu()
        self.assertEqual([action.text() for action in submenu.actions()], ["Gimp", "Paint", "", "Other..."])
        submenu.actions()[1].trigger()
        window._launch_edit_application.assert_called_once_with(path, "/Applications/Paint.app")
        submenu.actions()[-1].trigger()
        self.assertEqual(window._choose_edit_application.call_count, 2)
        app.processEvents()

    def test_edit_chooser_selects_application_or_cancels(self):
        window = MagicMock()
        path = "/files/note.txt"
        for system in ("Darwin", "Linux"):
            with self.subTest(system=system), \
                    patch("src.file_explorer.platform.system", return_value=system), \
                    patch("src.file_explorer.QFileDialog.getOpenFileName",
                          return_value=("/apps/Editor", "")) as chooser:
                ExplorerWindow._choose_edit_application(window, path)
                chooser.assert_called_once()
                window._launch_edit_application.assert_called_once_with(path, "/apps/Editor")
                window._launch_edit_application.reset_mock()
        with patch("src.file_explorer.platform.system", return_value="Linux"), \
                patch("src.file_explorer.QFileDialog.getOpenFileName", return_value=("", "")):
            ExplorerWindow._choose_edit_application(window, path)
        window._launch_edit_application.assert_not_called()

    def test_windows_edit_chooser_lists_path_executables_and_launches_selection(self):
        window = MagicMock()
        path = r"C:\files\image.png"
        applications = [r"C:\Windows\mspaint.exe", r"C:\Windows\notepad.exe"]
        with patch("src.file_explorer.platform.system", return_value="Windows"), \
                patch.object(
                    ExplorerWindow,
                    "_windows_path_executables",
                    return_value=applications,
                ) as loader, \
                patch("src.file_explorer.ApplicationChooserDialog") as chooser:
            chooser.return_value.exec.return_value = QDialog.Accepted
            chooser.return_value.selected_application.return_value = applications[1]
            ExplorerWindow._choose_edit_application(window, path)
        chooser.assert_called_once_with(loader, window)
        loader.assert_not_called()
        window._launch_edit_application.assert_called_once_with(path, applications[1])

    def test_windows_edit_chooser_cancels_without_launching(self):
        window = MagicMock()
        with patch("src.file_explorer.platform.system", return_value="Windows"), \
                patch.object(
                    ExplorerWindow,
                    "_windows_path_executables",
                    return_value=["mspaint.exe"],
                ), \
                patch("src.file_explorer.ApplicationChooserDialog") as chooser:
            chooser.return_value.exec.return_value = QDialog.Rejected
            ExplorerWindow._choose_edit_application(window, r"C:\files\image.png")
        window._launch_edit_application.assert_not_called()

    def _application_chooser(self, applications, installed=()):
        with patch("src.dialogs.QThreadPool.globalInstance"):
            dialog = ApplicationChooserDialog(lambda: applications)
        dialog._applications_loaded(ApplicationDiscovery(list(installed), applications))
        if not installed:
            dialog.tabs.setCurrentIndex(1)
        return dialog

    def test_application_chooser_shows_scrollable_grid_and_accepts_nonfirst_item(self):
        app = QApplication.instance() or QApplication([])
        applications = [str(Path("apps").resolve() / f"editor-{i:03}.exe") for i in range(200)]
        pixmap = QPixmap(48, 48)
        pixmap.fill(Qt.GlobalColor.blue)
        native_icon = QIcon(pixmap)
        with patch("src.dialogs.QFileIconProvider") as provider:
            provider.return_value.icon.return_value = native_icon
            dialog = self._application_chooser(applications)
            provider.return_value.icon.assert_any_call(QFileInfo(applications[1]))
        try:
            dialog.show()
            app.processEvents()
            view = dialog.path_list
            self.assertLessEqual(dialog.height(), dialog.screen().availableGeometry().height())
            visible = [
                i for i in range(view.count())
                if view.viewport().rect().intersects(view.visualItemRect(view.item(i)))
            ]
            self.assertGreater(len(visible), 1)
            self.assertLess(len(visible), len(applications))
            self.assertGreater(view.verticalScrollBar().maximum(), 0)
            self.assertEqual(view.horizontalScrollBar().maximum(), 0)
            self.assertEqual(view.item(1).icon().cacheKey(), native_icon.cacheKey())
            self.assertEqual(view.item(1).toolTip(), applications[1])
            self.assertEqual(view.item(1).text(), Path(applications[1]).name)
            view.setCurrentRow(199)
            view.scrollToItem(view.currentItem())
            app.processEvents()
            self.assertTrue(view.viewport().rect().intersects(view.visualItemRect(view.item(199))))
            self.assertEqual(dialog.selected_application(), applications[199])
            QTest.mouseClick(dialog.open_button, Qt.MouseButton.LeftButton)
            self.assertEqual(dialog.result(), QDialog.Accepted)
        finally:
            dialog.close()

    def test_application_chooser_activation_cancel_and_missing_icon(self):
        app = QApplication.instance() or QApplication([])
        application = str(Path("editor.exe").resolve())
        with patch("src.dialogs.QFileIconProvider") as provider:
            provider.return_value.icon.side_effect = [QIcon(), QApplication.style().standardIcon(
                QStyle.StandardPixmap.SP_FileIcon
            )]
            dialog = self._application_chooser([application])
            self.assertFalse(dialog.path_list.item(0).icon().isNull())
        try:
            dialog.show()
            app.processEvents()
            QTest.keyClick(dialog.path_list, Qt.Key.Key_Return)
            self.assertEqual(dialog.result(), QDialog.Accepted)
        finally:
            dialog.close()
        dialog = self._application_chooser([application, str(Path("other.exe").resolve())])
        try:
            dialog.show()
            app.processEvents()
            view = dialog.path_list
            position = view.visualItemRect(view.item(1)).center()
            QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=position)
            QTest.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=position)
            self.assertEqual(dialog.result(), QDialog.Accepted)
            self.assertEqual(dialog.selected_application(), str(Path("other.exe").resolve()))
        finally:
            dialog.close()
        dialog = self._application_chooser([application])
        dialog.reject()
        self.assertEqual(dialog.result(), QDialog.Rejected)
        dialog.close()
        empty_dialog = self._application_chooser([])
        self.assertFalse(empty_dialog.open_button.isEnabled())
        empty_dialog.accept()
        self.assertEqual(empty_dialog.result(), QDialog.Rejected)
        empty_dialog.close()

    def test_windows_edit_chooser_opens_even_without_path_applications(self):
        window = MagicMock()
        with patch("src.file_explorer.platform.system", return_value="Windows"), \
                patch.object(ExplorerWindow, "_windows_path_executables", return_value=[]), \
                patch("src.file_explorer.ApplicationChooserDialog") as chooser:
            chooser.return_value.exec.return_value = QDialog.Rejected
            ExplorerWindow._choose_edit_application(window, r"C:\files\image.png")
        chooser.assert_called_once()
        window._launch_edit_application.assert_not_called()

    def test_application_chooser_filters_both_tabs_and_never_opens_hidden_selection(self):
        QApplication.instance() or QApplication([])
        installed = [
            WindowsApplication("Photo editor.lnk", "Photo Editor", "photo.exe"),
            WindowsApplication("Text editor.lnk", "Text Editor", "text.exe"),
        ]
        dialog = self._application_chooser(["paint.exe", "text.exe"], installed)
        try:
            self.assertEqual(dialog.tabs.currentIndex(), 0)
            self.assertEqual(dialog.selected_application(), "Photo editor.lnk")
            dialog.search_edit.setText("TEXT")
            self.assertTrue(dialog.installed_list.item(0).isHidden())
            self.assertTrue(dialog.path_list.item(0).isHidden())
            self.assertEqual(dialog.selected_application(), "Text editor.lnk")
            dialog.tabs.setCurrentIndex(1)
            self.assertEqual(dialog.selected_application(), "text.exe")
            dialog.search_edit.setText("no match")
            self.assertEqual(dialog.selected_application(), "")
            self.assertFalse(dialog.open_button.isEnabled())
            dialog.accept()
            self.assertEqual(dialog.result(), QDialog.Rejected)
            dialog.search_edit.clear()
            self.assertFalse(dialog.path_list.item(0).isHidden())
            self.assertTrue(dialog.open_button.isEnabled())
        finally:
            dialog.close()

    def test_application_chooser_loads_in_worker_and_ignores_completion_after_close(self):
        app = QApplication.instance() or QApplication([])
        result = ApplicationDiscovery(
            [WindowsApplication("editor.exe", "Editor", "editor.exe")], [], ["Access denied"],
        )
        with patch("src.dialogs.QThreadPool.globalInstance") as pool, \
                patch("src.dialogs.discover_windows_applications", return_value=result):
            dialog = ApplicationChooserDialog(lambda: [])
            try:
                pool.return_value.start.assert_called_once_with(dialog.worker)
                self.assertEqual(dialog.installed_list.count(), 0)
                self.assertIn("Finding", dialog.discovery_status.text())
                dialog.worker.run()
                app.processEvents()
                self.assertEqual(dialog.installed_list.count(), 1)
                self.assertIn("could not be read", dialog.discovery_status.text())
                self.assertFalse(dialog.details_button.isHidden())
                with patch("src.dialogs.QMessageBox.warning") as warning:
                    dialog.details_button.click()
                self.assertIn("Access denied", warning.call_args.args[2])
            finally:
                dialog.close()
            dialog = ApplicationChooserDialog(lambda: [])
            dialog.reject()
            dialog.worker.run()
            app.processEvents()
            self.assertEqual(dialog.installed_list.count(), 0)
            dialog.close()

    def test_application_chooser_browse_works_with_empty_results_and_cancel_keeps_dialog(self):
        QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory, "My Editor.exe")
            executable.touch()
            dialog = self._application_chooser([])
            try:
                with patch("src.dialogs.QFileDialog.getOpenFileName", return_value=("", "")):
                    dialog.browse_button.click()
                self.assertEqual(dialog.result(), QDialog.Rejected)
                self.assertEqual(dialog.selected_application(), "")
                with patch("src.dialogs.QFileDialog.getOpenFileName",
                           return_value=(str(executable), "")):
                    dialog.browse_button.click()
                self.assertEqual(dialog.selected_application(), str(executable))
                self.assertEqual(dialog.result(), QDialog.Accepted)
            finally:
                dialog.close()

    def test_windows_edit_shortcut_launch_retains_shortcut_in_history_and_reports_failure(self):
        window = MagicMock()
        window._recent_edit_applications.return_value = []
        window._settings.status.return_value = QSettings.Status.NoError
        shortcut = r"C:\Start Menu\My Editor.lnk"
        with patch("src.file_explorer.platform.system", return_value="Windows"), \
                patch("src.file_explorer.launch_windows_shortcut") as launch:
            ExplorerWindow._launch_edit_application(window, "C:/files/notes.txt", shortcut)
        launch.assert_called_once_with(shortcut, r"C:\files\notes.txt")
        self.assertIn(shortcut, json.loads(window._settings.setValue.call_args.args[1]))
        window._settings.reset_mock()
        with patch("src.file_explorer.platform.system", return_value="Windows"), \
                patch("src.file_explorer.launch_windows_shortcut", side_effect=OSError("Missing target")), \
                patch("src.file_explorer.QMessageBox.critical") as critical:
            ExplorerWindow._launch_edit_application(window, "C:/files/notes.txt", shortcut)
        critical.assert_called_once()
        window._settings.setValue.assert_not_called()

    def test_windows_edit_launches_executable_name_without_full_path(self):
        window = MagicMock()
        window._recent_edit_applications.return_value = []
        window._settings.status.return_value = QSettings.Status.NoError
        with patch("src.file_explorer.platform.system", return_value="Windows"), \
                patch("src.file_explorer.subprocess.Popen") as popen:
            ExplorerWindow._launch_edit_application(
                window,
                r"C:\files\image.png",
                "mspaint.exe",
            )
        popen.assert_called_once_with(["mspaint.exe", r"C:\files\image.png"])

    def test_windows_edit_launch_converts_qt_paths_to_native_separators(self):
        window = MagicMock()
        window._recent_edit_applications.return_value = []
        window._settings.status.return_value = QSettings.Status.NoError
        paths = (
            ("E:/SRC/OpenSource/WinFileForMacOS/macOS.png",
             r"E:\SRC\OpenSource\WinFileForMacOS\macOS.png"),
            ("//server/share/My Pictures/image.png",
             r"\\server\share\My Pictures\image.png"),
        )
        with patch("src.file_explorer.platform.system", return_value="Windows"), \
                patch("src.file_explorer.subprocess.Popen") as popen:
            for path, native_path in paths:
                with self.subTest(path=path):
                    ExplorerWindow._launch_edit_application(window, path, "pbrush.exe")
                    popen.assert_called_with(["pbrush.exe", native_path])

    def test_windows_path_executables_are_deduplicated_and_sorted(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            gui_executables = ("Paint.EXE", "notepad.exe")
            for name in gui_executables:
                Path(first, name).write_bytes(b"MZ" + (b"\0" * 62))
            Path(first, "notes.txt").touch()
            Path(second, "paint.exe").write_bytes(b"MZ" + (b"\0" * 62))
            Path(second, "cmd.exe").write_bytes(b"MZ" + (b"\0" * 62))
            with patch.dict(
                "src.file_explorer.os.environ",
                {"PATH": os.pathsep.join((first, second))},
                clear=True,
            ), patch.object(
                ExplorerWindow,
                "_is_windows_gui_executable",
                side_effect=lambda path: Path(path).name.lower() != "cmd.exe",
            ), patch.object(
                ExplorerWindow,
                "_is_windows_app_alias",
                return_value=False,
            ):
                executables = ExplorerWindow._windows_path_executables()
        self.assertEqual(executables, [str(Path(first, "notepad.exe")), str(Path(first, "Paint.EXE"))])

    def test_windows_gui_filter_excludes_console_pe_subsystem(self):
        pe_data = bytearray(160)
        pe_data[:2] = b"MZ"
        pe_offset = 64
        import struct
        struct.pack_into("<I", pe_data, 60, pe_offset)
        pe_data[64:68] = b"PE\x00\x00"
        pe_data[68:70] = b"\x64\x86"
        pe_data[84:86] = struct.pack("<H", 96)
        subsystem_offset = pe_offset + 24 + 68
        struct.pack_into("<H", pe_data, subsystem_offset, 3)

        with tempfile.TemporaryDirectory() as directory:
            console_executable = Path(directory, "cmd.exe")
            console_executable.write_bytes(pe_data)
            self.assertFalse(
                ExplorerWindow._is_windows_gui_executable(str(console_executable))
            )

    def test_windows_gui_filter_accepts_gui_pe_subsystem(self):
        pe_data = bytearray(160)
        pe_data[:2] = b"MZ"
        pe_offset = 64
        import struct
        struct.pack_into("<I", pe_data, 60, pe_offset)
        pe_data[64:68] = b"PE\x00\x00"
        pe_data[68:70] = b"\x64\x86"
        pe_data[84:86] = struct.pack("<H", 96)
        subsystem_offset = pe_offset + 24 + 68
        struct.pack_into("<H", pe_data, subsystem_offset, 2)

        with tempfile.TemporaryDirectory() as directory:
            gui_executable = Path(directory, "paint.exe")
            gui_executable.write_bytes(pe_data)
            self.assertTrue(
                ExplorerWindow._is_windows_gui_executable(str(gui_executable))
            )

    def test_windows_app_alias_is_recognized_separately_from_pe(self):
        with tempfile.TemporaryDirectory() as local_app_data:
            windows_apps = Path(local_app_data, "Microsoft", "WindowsApps")
            windows_apps.mkdir(parents=True)
            alias = windows_apps / "mspaint.exe"
            alias.touch()
            with patch.dict(
                "src.file_explorer.os.environ",
                {"LOCALAPPDATA": local_app_data},
                clear=True,
            ):
                self.assertTrue(
                    ExplorerWindow._is_windows_app_alias(str(alias))
                )

    def test_edit_launch_handles_special_paths_and_does_not_remember_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            window = MagicMock()
            window._settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            window._recent_edit_applications.side_effect = (
                lambda path: ExplorerWindow._recent_edit_applications(window, path)
            )
            path = '/files/notes ";$ test.txt'
            application = "/Applications/My Editor.app"
            with patch("src.file_explorer.platform.system", return_value="Darwin"), \
                    patch("src.file_explorer.subprocess.run") as run:
                ExplorerWindow._launch_edit_application(window, path, application)
            run.assert_called_once_with(
                ["open", "-a", application, path], check=True, capture_output=True, text=True
            )
            failure = subprocess.CalledProcessError(1, ["open"], stderr="Application not found")
            with patch("src.file_explorer.platform.system", return_value="Darwin"), \
                    patch("src.file_explorer.subprocess.run", side_effect=failure), \
                    patch("src.file_explorer.QMessageBox.critical") as error:
                ExplorerWindow._launch_edit_application(window, path, "/missing/Editor.app")
            error.assert_called_once_with(window, "Edit failed", "Application not found")
            with patch("src.file_explorer.platform.system", return_value="Linux"), \
                    patch("src.file_explorer.subprocess.Popen", side_effect=OSError("cannot launch")), \
                    patch("src.file_explorer.QMessageBox.critical") as error:
                ExplorerWindow._launch_edit_application(window, path, "/missing/editor")
            error.assert_called_once_with(window, "Edit failed", "cannot launch")
            self.assertEqual(ExplorerWindow._recent_edit_applications(window, path), [application])

    def test_copy_file_path_copies_text_and_clears_file_clipboard(self):
        window = MagicMock()
        window._clipboard_paths = ["/old"]
        window._clipboard_mode = "cut"
        with patch("src.file_explorer.QApplication.clipboard") as clipboard:
            ExplorerWindow._copy_file_path(window, "/folder/file name.avi")
        clipboard.return_value.setText.assert_called_once_with("/folder/file name.avi")
        self.assertEqual(window._clipboard_paths, [])
        self.assertIsNone(window._clipboard_mode)

    def test_windows_user_folder_path_reads_registry_value(self):
        import sys

        registry = MagicMock()
        registry.HKEY_CURRENT_USER = object()
        registry.OpenKey.return_value.__enter__.return_value = object()
        registry.QueryValueEx.return_value = (r"%USERPROFILE%\Redirected", 2)

        with (
            patch("src.file_explorer.sys.platform", "win32"),
            patch.dict(sys.modules, {"winreg": registry}),
            patch("src.file_explorer.os.path.expandvars", return_value=r"C:\Users\Me\Redirected"),
        ):
            path = ExplorerWindow._user_folder_path("Desktop")

        self.assertEqual(path, r"C:\Users\Me\Redirected")
        registry.OpenKey.assert_called_once_with(
            registry.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        )
        registry.QueryValueEx.assert_called_once_with(
            registry.OpenKey.return_value.__enter__.return_value,
            "Desktop",
        )

    def test_windows_download_path_uses_downloads_known_folder_value(self):
        import sys

        registry = MagicMock()
        registry.HKEY_CURRENT_USER = object()
        registry.OpenKey.return_value.__enter__.return_value = object()
        registry.QueryValueEx.return_value = (r"C:\Users\Me\Cloud\Downloads", 2)

        with (
            patch("src.file_explorer.sys.platform", "win32"),
            patch.dict(sys.modules, {"winreg": registry}),
        ):
            path = ExplorerWindow._user_folder_path("Downloads")

        self.assertEqual(path, r"C:\Users\Me\Cloud\Downloads")
        registry.QueryValueEx.assert_called_once_with(
            registry.OpenKey.return_value.__enter__.return_value,
            "{374DE290-123F-4565-9164-39C4925E467B}",
        )


class CustomToolsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_dialog_add_edit_remove_and_validate(self):
        dialog = CustomToolsDialog([{"name": "Editor", "command": "code"}])
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.table.columnCount(), 2)
        dialog._add_row("Viewer", "open")
        dialog.table.item(0, 1).setText("code --reuse-window")
        dialog.table.selectRow(1)
        dialog._remove_rows()
        self.assertEqual(dialog.tools(), [{"name": "Editor", "command": "code --reuse-window"}])
        dialog._add_row("Incomplete", "")
        with patch("src.dialogs.QMessageBox.warning") as warning:
            dialog.accept()
        warning.assert_called_once()
        self.assertNotEqual(dialog.result(), QDialog.Accepted)
        dialog.table.item(1, 1).setText("viewer")
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.Accepted)

    def test_menu_lists_tools_above_configure_and_captures_target(self):
        window = MagicMock()
        window._showing_this_pc = False
        window.current_path.return_value = "/current"
        window._custom_tools.return_value = [
            {"name": "Editor", "command": "code"}, {"name": "Viewer", "command": "open"},
        ]
        menu = QMenu()
        ExplorerWindow._add_custom_tools_menu(window, menu, "/current/my file.txt")
        more = menu.actions()[0].menu()
        self.assertEqual(more.title(), "More...")
        self.assertEqual([action.text() for action in more.actions()],
                         ["Editor", "Viewer", "", "Configure..."])
        for action, command in zip(more.actions(), ("code", "open")):
            action.trigger()
            window._run_custom_tool.assert_called_with(command, "/current/my file.txt", "/current")
        more.actions()[-1].trigger()
        window._configure_custom_tools.assert_called_once()

    def test_context_target_uses_clicked_item_or_current_folder_in_both_views(self):
        for thumbnails in (False, True):
            with self.subTest(thumbnails=thumbnails):
                window = MagicMock()
                window.current_path.return_value = "/current"
                paths = ["/current/folder", "/current/file name.txt"]
                if thumbnails:
                    view = QListWidget()
                    for path in paths:
                        item = QListWidgetItem(path, view)
                        item.setData(Qt.ItemDataRole.UserRole, path)
                    view.setCurrentRow(0)
                else:
                    view = QTreeView()
                    model = QStandardItemModel()
                    for path in paths:
                        model.appendRow(QStandardItem(path))
                    view.setModel(model)
                    view.setCurrentIndex(model.index(0, 0))
                    window.fs_model.filePath.side_effect = lambda index: paths[index.row()]
                view.resize(500, 300)
                view.show()
                self.app.processEvents()
                window.sender.return_value = view
                for row, expected in ((0, paths[0]), (1, paths[1]), (None, "/current")):
                    if row is None:
                        pos = QPoint(10, view.viewport().height() - 10)
                    elif thumbnails:
                        pos = view.visualItemRect(view.item(row)).center()
                    else:
                        pos = view.visualRect(model.index(row, 0)).center()
                    with patch("src.file_explorer.QMenu"):
                        ExplorerWindow._show_context_menu(window, pos)
                    self.assertEqual(window._add_custom_tools_menu.call_args.args[1], expected)
                    if row is None:
                        window._add_application_trash_action.assert_not_called()
                        window._add_edit_action.assert_not_called()
                    else:
                        self.assertEqual(
                            window._add_application_trash_action.call_args.args[1], expected,
                        )
                        self.assertEqual(window._add_edit_action.call_args.args[1], expected)
                    window._add_application_trash_action.reset_mock()
                    window._add_edit_action.reset_mock()
                view.close()

    def test_configure_persists_tools_and_cancel_leaves_them_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = str(Path(directory) / "settings.ini")
            window = MagicMock()
            window._settings = QSettings(settings_path, QSettings.Format.IniFormat)
            tools = [{"name": "Editor", "command": "code"}]
            with patch("src.file_explorer.CustomToolsDialog") as dialog_class:
                dialog = dialog_class.return_value
                dialog.exec.return_value = QDialog.Accepted
                dialog.tools.return_value = tools
                ExplorerWindow._configure_custom_tools(window)
                window._settings.sync()
                restored = MagicMock()
                restored._settings = QSettings(settings_path, QSettings.Format.IniFormat)
                self.assertEqual(ExplorerWindow._custom_tools(restored), tools)
                dialog.exec.return_value = QDialog.Rejected
                dialog.tools.return_value = []
                ExplorerWindow._configure_custom_tools(window)
                self.assertEqual(ExplorerWindow._custom_tools(window), tools)


if __name__ == "__main__":
    unittest.main()