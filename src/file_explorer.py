from __future__ import annotations

import errno
import os
import json
import fnmatch
import shlex
import shutil
import stat
import sys
import threading
from collections import deque
import subprocess
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING
from urllib.parse import quote, urlparse, urlunparse
import math
import platform


from PySide6.QtCore import (
    QDir,
    QEvent,
    QFileInfo,
    QFileSystemWatcher,
    QLockFile,
    QModelIndex,
    QMimeData,
    QObject,
    QPoint,
    QPointF,
    QProcess,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    QSettings,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDesktopServices,
    QFontDatabase,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygon,
    QPolygonF,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFileIconProvider,
    QFileSystemModel,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QToolBar,
    QToolButton,
    QTreeView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .dialogs import (
    ActionConfirmDialog,
    ApplicationChooserDialog,
    CustomToolsDialog,
    PackFolderDialog,
    DeleteConfirmDialog,
    SshLocationDialog,
    FtpLocationDialog,
    FtpShareDialog,
    GitCloneDialog,
    GitDiffDialog,
    GitRestoreDialog,
    GitStagingDialog,
    SvnCheckoutDialog,
    SvnSelectionDialog,
    VfsMountDialog,
    WindowsShareDialog,
    build_delete_confirmation_message,
    build_move_confirmation_message,
    build_trash_confirmation_message,
    selection_preview,
)
from .windows_applications import is_windows_gui_executable, launch_windows_shortcut
from .dragdrop_views import (
    ConfirmingDropTreeView,
    FavoritesListWidget,
    FileDragListWidget,
    MachineTreeWidget,
)
from .network_panel import (
    NETWORK_PROBE_TIMEOUT_MS,
    NetworkPanel,
    NetworkTrafficWidget,
    clear_unreachable,
    isolate_machine_network,
    is_marked_unreachable,
    is_network_path,
    mark_unreachable,
    mount_smb_share,
    normalize_network_share_input,
    resolve_smb_mount_paths,
    restore_machine_network,
    unmount_share,
)
from .ssh_mount import start_ssh_mount
from .ftp_mount import ftp_mount_error, is_ftp_mount_ready, start_ftp_mount
from .ftp_server import FtpShare, ftp_server_available, is_local_host
from .file_operations import (
    create_file,
    create_folder,
    delete_items,
    move_items_to_trash,
    paste_items,
    rename_item,
)
from .file_search import FileSearchDialog
from .airs_vfs import (
    DriveError,
    VfsError,
    available_drive_letters,
    folder_has_recordings,
    mount_as_vfs,
    unmount_drive,
)
from .navigation_state import NavigationHistory
from .release_updates import REPOSITORY
from .drive_report import DriveReportWidget
from .folder_archive import (
    PackError, find_mkisofs, pack_folder,
)
from .thumbnail_previews import ThumbnailPreviewProvider
from .ui_theme import XPIconProvider, xp_stylesheet
from .git_overlays import GitOverlayController, git_repository_icon
from .version import APP_VERSION

if TYPE_CHECKING:
    from .git_operations import GitChanges, GitRestoreChanges


class _ThumbnailWorkerSignals(QObject):
    previews_ready = Signal(int, object)
    finished = Signal(int)


class _ThumbnailPreviewWorker(QRunnable):
    def __init__(
        self,
        token: int,
        provider: ThumbnailPreviewProvider,
        icon_size: QSize,
        paths: list[str],
        allow_expensive_previews: bool,
    ) -> None:
        super().__init__()
        self.token = token
        self.provider = provider
        self.icon_size = icon_size
        self.paths = paths
        self.allow_expensive_previews = allow_expensive_previews
        self.signals = _ThumbnailWorkerSignals()

    def run(self) -> None:
        batch: list[tuple[str, QImage | None]] = []
        for path in self.paths:
            preview = self.provider.preview_image_for_path(
                path,
                self.icon_size,
                allow_expensive_previews=self.allow_expensive_previews,
            )
            if preview is not None and not preview.isNull():
                batch.append((path, preview))
            else:
                batch.append((path, None))

            if len(batch) >= 6:
                self.signals.previews_ready.emit(self.token, batch)
                batch = []
        if batch:
            self.signals.previews_ready.emit(self.token, batch)
        self.signals.finished.emit(self.token)


class _VersionControlWorkerSignals(QObject):
    completed = Signal(object, bool)


class _PackWorkerSignals(QObject):
    completed = Signal(object, bool)


class _PackWorker(QRunnable):
    def __init__(
        self, source: str, destination: str, archive_format: str, executable: str | None,
    ) -> None:
        super().__init__()
        self.source = source
        self.destination = destination
        self.archive_format = archive_format
        self.executable = executable
        self.signals = _PackWorkerSignals()

    def run(self) -> None:
        try:
            result = pack_folder(self.source, self.destination, self.archive_format, self.executable)
        except (PackError, OSError) as error:
            self.signals.completed.emit(str(error), False)
        else:
            self.signals.completed.emit(result, True)


_SVN_SESSION_CREDENTIALS: dict[str, tuple[str, str]] = {}


class _VfsMountWorkerSignals(QObject):
    progress = Signal(int, int)
    completed = Signal(object, bool)


class _VfsMountWorker(QRunnable):
    def __init__(self, source_folder: str, target_folder: str, drive_letter: str) -> None:
        super().__init__()
        self.source_folder = source_folder
        self.target_folder = target_folder
        self.drive_letter = drive_letter
        self.signals = _VfsMountWorkerSignals()

    def run(self) -> None:
        try:
            vfs_file = mount_as_vfs(
                self.source_folder,
                self.target_folder,
                self.drive_letter,
                progress=self.signals.progress.emit,
            )
        except (VfsError, DriveError, OSError) as error:
            self.signals.completed.emit(str(error), False)
        else:
            self.signals.completed.emit(str(vfs_file), True)


class _VfsUnmountWorker(QRunnable):
    def __init__(self, drive_letter: str, target: str | None, delete_contents: bool) -> None:
        super().__init__()
        self.drive_letter = drive_letter
        self.target = target
        self.delete_contents = delete_contents
        self.signals = _VfsMountWorkerSignals()

    def run(self) -> None:
        try:
            unmount_drive(
                self.drive_letter,
                delete_contents=self.delete_contents,
                expected_target=self.target,
            )
        except (DriveError, OSError) as error:
            self.signals.completed.emit(str(error), False)
        else:
            self.signals.completed.emit(self.drive_letter, True)


class _DiskUnmountWorker(QRunnable):
    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path
        self.signals = _VfsMountWorkerSignals()

    def run(self) -> None:
        try:
            if sys.platform == "win32":
                DriveReportWidget.eject_windows_volume(self.path)
            elif sys.platform.startswith("linux"):
                device_info = DriveReportWidget.linux_removable_device_info(self.path)
                if device_info is None:
                    raise OSError("Only a mounted removable Linux drive can be ejected.")
                device, mounted_devices = device_info
                for mounted_device in mounted_devices:
                    subprocess.run(
                        ["udisksctl", "unmount", "--block-device", mounted_device],
                        capture_output=True,
                        check=True,
                        text=True,
                        timeout=30,
                    )
                subprocess.run(
                    ["udisksctl", "power-off", "--block-device", device],
                    capture_output=True,
                    check=True,
                    text=True,
                    timeout=30,
                )
            else:
                subprocess.run(
                    ["diskutil", "unmount", self.path],
                    capture_output=True,
                    check=True,
                    text=True,
                    timeout=15,
                )
        except (OSError, subprocess.SubprocessError) as error:
            detail = getattr(error, "stderr", None) or str(error)
            self.signals.completed.emit(detail, False)
        else:
            self.signals.completed.emit(self.path, True)


class _GitWorker(QRunnable):
    def __init__(self, directory: str, action: str, paths: list[str], message: str) -> None:
        super().__init__()
        self.directory = directory
        self.action = action
        self.paths = paths
        self.message = message
        self.signals = _VersionControlWorkerSignals()

    def run(self) -> None:
        try:
            from .git_operations import GitOperations, GitRepositoryStatus

            operations = GitOperations(self.directory)
            output = operations.run(self.action, self.paths, self.message)
            if self.action == "status":
                output = GitRepositoryStatus(str(output), operations.branch_info())
        except Exception as error:
            self.signals.completed.emit(str(error), False)
        else:
            self.signals.completed.emit(output, True)


class _SvnWorker(QRunnable):
    def __init__(
        self, directory: str, action: str, paths: list[str], message: str,
        credentials: tuple[str, str] | None = None,
    ) -> None:
        super().__init__()
        self.directory = directory
        self.action = action
        self.paths = paths
        self.message = message
        self.credentials = credentials
        self.authentication_required = False
        self.working_copy_root: str | None = None
        self.signals = _VersionControlWorkerSignals()

    def run(self) -> None:
        try:
            from .svn_operations import SvnOperations

            operations = SvnOperations(self.directory, self.credentials)
            if self.action.startswith("select_"):
                output = operations.changes()
            else:
                output = operations.run(self.action, self.paths, self.message)
            self.working_copy_root = operations.working_copy_root
        except Exception as error:
            self.authentication_required = getattr(error, "authentication_required", False)
            self.signals.completed.emit(str(error), False)
        else:
            self.signals.completed.emit(output, True)


class ExplorerWindow(QMainWindow):
    _FAVORITES_SETTINGS_KEY = "favorites/paths"
    _SYSTEM_TRASH_FAVORITE = "retrofile://system-trash"
    _TRASH_MODE_SETTINGS_KEY = "behavior/use_system_trash"
    _NETWORK_ISOLATED_SETTINGS_KEY = "behavior/network_isolated"
    _NETWORK_ISOLATED_SERVICES_SETTINGS_KEY = "behavior/network_isolated_services"
    _THIS_PC_HISTORY_ENTRY = "retrofile://this-pc"
    _MACHINE_TREE_CHILDREN_LOADED_ROLE = Qt.ItemDataRole.UserRole + 1
    _network_probe_done = Signal(int, str, bool, bool)

    def __init__(
        self,
        open_new_window_callback: Callable[[str | None], None] | None = None,
        initial_path: str | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle(f"RetroFile Manager v{APP_VERSION}")
        self.resize(1200, 760)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self._open_new_window_callback = open_new_window_callback
        self._settings = QSettings("WinFileXP", "WinFileXP")
        self._trash_mode_enabled = self._settings.value(
            self._TRASH_MODE_SETTINGS_KEY, False, type=bool
        )
        self._computer_name = platform.node() or "Computer"
        self._favorite_paths = self._load_favorite_paths()
        if not self._settings.contains(self._FAVORITES_SETTINGS_KEY):
            self._save_favorite_paths()

        self.navigation_history = NavigationHistory()
        self._clipboard_paths: list[str] = []
        self._clipboard_mode: str | None = None
        self._git_worker: _GitWorker | None = None
        self._git_thread_pool = QThreadPool(self)
        self._git_thread_pool.setMaxThreadCount(1)
        self._svn_worker: _SvnWorker | None = None
        self._svn_thread_pool = QThreadPool(self)
        self._svn_thread_pool.setMaxThreadCount(1)
        self._view_mode: str = "list"  # "list" or "thumbnail"
        self._showing_this_pc = False
        self._show_hidden = False
        self._file_filter = "*"
        self.thumbnail_provider: ThumbnailPreviewProvider | None = None
        self._network_poll_attempts = 0
        self._ssh_mount_poll_attempts = 0
        self._ssh_mount_process: subprocess.Popen[bytes] | None = None
        self._ssh_mount_path: Path | None = None
        self._ftp_mount_poll_attempts = 0
        self._ftp_mount_process: subprocess.Popen[bytes] | None = None
        self._ftp_mount_path: Path | None = None
        self._ftp_shares: dict[str, FtpShare] = {}
        self._vfs_thread_pool = QThreadPool(self)
        self._vfs_thread_pool.setMaxThreadCount(1)
        self._vfs_worker: _VfsMountWorker | None = None
        self._vfs_progress: QProgressDialog | None = None
        self._pack_worker: _PackWorker | None = None
        self._pack_progress: QProgressDialog | None = None
        self._pack_thread_pool = QThreadPool(self)
        self._pack_thread_pool.setMaxThreadCount(1)
        self._unsubst_worker: _VfsUnmountWorker | None = None
        self._unsubst_progress: QProgressDialog | None = None
        self._disk_unmount_thread_pool = QThreadPool(self)
        self._disk_unmount_thread_pool.setMaxThreadCount(1)
        self._disk_unmount_worker: _DiskUnmountWorker | None = None
        self._vfs_drives: dict[str, str] = {}
        self._thumbnail_render_token = 0
        self._thumbnail_pending_items: list[tuple[QListWidgetItem, str]] = []
        self._thumbnail_pending_index = 0
        self._thumbnail_batch_size = 6
        self._thumbnail_fast_mode = False
        self._thumbnail_path_to_item: dict[str, QListWidgetItem] = {}
        self._thumbnail_thread_pool = QThreadPool(self)
        self._thumbnail_thread_pool.setMaxThreadCount(2)
        self._thumbnail_worker_chunk_size = 12
        self._thumbnail_workers: set[_ThumbnailPreviewWorker] = set()
        self._thumbnail_ghost_icon: QIcon | None = None
        self._thumbnail_ready_previews: deque[tuple[int, str, QImage]] = deque()
        self._thumbnail_apply_batch_size = 4
        self._thumbnail_apply_timer = QTimer(self)
        self._thumbnail_apply_timer.setSingleShot(True)
        self._thumbnail_apply_timer.timeout.connect(self._apply_ready_thumbnail_previews)
        self._thumbnail_ghost_paths: set[str] = set()
        self._thumbnail_preview_attempts: dict[str, int] = {}
        self._thumbnail_inflight_paths: set[str] = set()
        self._thumbnail_retry_batch_size = 3
        self._thumbnail_retry_max_attempts = 6
        self._thumbnail_retry_timer = QTimer(self)
        self._thumbnail_retry_timer.setSingleShot(True)
        self._thumbnail_retry_timer.timeout.connect(self._retry_ghost_thumbnails)
        self._pending_navigation_path: str | None = None
        self._pending_navigation_record_history = False
        self._pending_navigation_token = 0
        self._pending_navigation_timer = QTimer(self)
        self._pending_navigation_timer.setSingleShot(True)
        self._pending_navigation_timer.timeout.connect(self._apply_pending_navigation)
        self._network_probe_token = 0
        self._network_probe_done.connect(self._on_network_probe_done)

        self.new_window_action = QAction("New Window", self)
        self.new_window_action.setShortcut(QKeySequence.StandardKey.New)
        self.new_window_action.triggered.connect(self.open_new_window)

        self.close_window_action = QAction("Close Window", self)
        self.close_window_action.setShortcut(QKeySequence.StandardKey.Close)
        self.close_window_action.triggered.connect(self.close)

        self._setup_models()
        self._setup_views()
        self._setup_menus()
        self._setup_toolbar()
        self._setup_statusbar()
        self._setup_shortcuts()
        self.git_overlays = GitOverlayController(
            lambda: "" if self._showing_this_pc or is_network_path(self.current_path())
            else self.current_path(), self,
        )
        self.git_overlays.snapshot_changed.connect(self._update_git_repository_indicator)
        for view in (self.list_view, self.thumbnail_view, self.favorites_view, self.this_pc_view):
            self.git_overlays.attach(view)

        main_disk_root = os.environ.get("SystemDrive", "C:") + "\\" if os.name == "nt" else "/"
        if initial_path and is_network_path(initial_path):
            # Show a local folder while the network location is probed.
            self.navigate_to(main_disk_root, record_history=False)
            self.navigate_to(initial_path, record_history=True)
            return
        start_path = initial_path if initial_path and os.path.isdir(initial_path) else main_disk_root
        self.navigate_to(start_path, record_history=True)

    def _setup_models(self) -> None:
        icon_provider = XPIconProvider()
        self.thumbnail_provider = ThumbnailPreviewProvider(icon_provider)

        self.fs_model = QFileSystemModel(self)
        self.fs_model.setReadOnly(False)
        self.fs_model.setFilter(
            QDir.AllEntries
            | QDir.NoDotAndDotDot
            | QDir.AllDirs
            | QDir.Files
            | QDir.Hidden
        )
        self.fs_model.setIconProvider(icon_provider)
        self._dir_watcher: QFileSystemWatcher | None = None
        if os.name == "nt":
            # Qt's watcher re-reads every drive on drive arrival; an unreachable share then stalls all listings.
            self.fs_model.setOption(QFileSystemModel.Option.DontWatchForChanges, True)
            self._dir_watcher = QFileSystemWatcher(self)
            self._dir_change_timer = QTimer(self)
            self._dir_change_timer.setSingleShot(True)
            self._dir_change_timer.setInterval(300)
            self._dir_change_timer.timeout.connect(self._rescan_current_directory)
            self._dir_watcher.directoryChanged.connect(lambda _path: self._dir_change_timer.start())
        self.fs_model.setRootPath(str(Path.home()))
        self.fs_model.directoryLoaded.connect(self._on_directory_loaded)

    def _setup_views(self) -> None:
        self.splitter = QSplitter(self)
        self.setCentralWidget(self.splitter)

        left_panel = QSplitter(Qt.Vertical, self.splitter)

        favorites_section = QWidget(left_panel)
        favorites_layout = QVBoxLayout(favorites_section)
        favorites_layout.setContentsMargins(0, 0, 0, 0)
        favorites_layout.setSpacing(4)
        favorites_header = QLabel("Favorites", favorites_section)
        favorites_header.setStyleSheet("font-weight: bold; padding-left: 4px;")
        favorites_layout.addWidget(favorites_header)

        self.favorites_view = FavoritesListWidget(favorites_section)
        self.favorites_view.setSelectionMode(QAbstractItemView.SingleSelection)
        self.favorites_view.setDragEnabled(True)
        self.favorites_view.setAcceptDrops(True)
        self.favorites_view.setDropIndicatorShown(True)
        self.favorites_view.setDragDropMode(QListWidget.DragDrop)
        self.favorites_view.setDefaultDropAction(Qt.CopyAction)
        self.favorites_view.setAlternatingRowColors(True)
        self.favorites_view.setStyleSheet(
            "QListWidget {"
            " background: #fffdf3;"
            " border: 1px solid #b8ad8a;"
            " color: #000000;"
            " alternate-background-color: #fbf7e8;"
            " }"
            "QListWidget::item:selected:active {"
            " background: #316ac5;"
            " color: #ffffff;"
            " }"
            "QListWidget::item:selected:!active {"
            " background: #d7e2f2;"
            " color: #1f3358;"
            " }"
        )
        self.favorites_view.set_path_drop_callback(self._handle_favorites_drop)
        self.favorites_view.set_order_changed_callback(self._save_favorites_from_view_order)
        self.favorites_view.itemActivated.connect(self._on_favorite_activated)
        self.favorites_view.itemClicked.connect(self._on_favorite_activated)
        self.favorites_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.favorites_view.customContextMenuRequested.connect(self._show_favorites_context_menu)
        favorites_layout.addWidget(self.favorites_view)
        self._refresh_favorites_view()

        local_section = QWidget(left_panel)
        local_layout = QVBoxLayout(local_section)
        local_layout.setContentsMargins(0, 0, 0, 0)
        local_layout.setSpacing(4)
        local_header = QLabel("Local Machine", local_section)
        local_header.setStyleSheet("font-weight: bold; padding-left: 4px;")
        local_layout.addWidget(local_header)

        self.this_pc_view = MachineTreeWidget(local_section)
        self.this_pc_view.setHeaderHidden(True)
        self.this_pc_view.setRootIsDecorated(True)
        self.this_pc_view.setIndentation(16)
        self.this_pc_view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.this_pc_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.this_pc_view.setDragEnabled(True)
        self.this_pc_view.setAcceptDrops(True)
        self.this_pc_view.setDropIndicatorShown(True)
        self.this_pc_view.setDragDropMode(QTreeWidget.DragDropMode.DragDrop)
        self.this_pc_view.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.this_pc_view.set_drop_target_path_callback(
            lambda: "" if self._showing_this_pc else self.current_path()
        )
        self.this_pc_view.set_file_drop_callback(self._handle_thumbnail_drop)
        self.this_pc_item = QTreeWidgetItem([self._computer_name])
        self.this_pc_item.setIcon(
            0,
            self.fs_model.iconProvider().icon(QFileIconProvider.Computer),
        )
        self.this_pc_view.addTopLevelItem(self.this_pc_item)
        self.this_pc_item.setExpanded(True)
        self.this_pc_view.itemClicked.connect(self._on_this_pc_item_clicked)
        self.this_pc_view.itemActivated.connect(self._on_this_pc_item_clicked)
        self.this_pc_view.itemExpanded.connect(self._populate_machine_tree_children)
        self.this_pc_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.this_pc_view.customContextMenuRequested.connect(
            self._show_file_system_context_menu
        )
        self.this_pc_view.installEventFilter(self)
        local_layout.addWidget(self.this_pc_view, 1)

        network_section = QWidget(left_panel)
        network_layout = QVBoxLayout(network_section)
        network_layout.setContentsMargins(0, 0, 0, 0)
        network_layout.setSpacing(4)
        network_header_widget = QWidget(network_section)
        network_header_layout = QHBoxLayout(network_header_widget)
        network_header_layout.setContentsMargins(0, 0, 4, 0)
        network_header_layout.setSpacing(8)
        network_header = QLabel("Network", network_header_widget)
        network_header.setStyleSheet("font-weight: bold; padding-left: 4px;")
        network_header_layout.addWidget(network_header)
        network_header_layout.addWidget(NetworkTrafficWidget(network_header_widget), 1)
        self._network_isolated = self._settings.value(
            self._NETWORK_ISOLATED_SETTINGS_KEY, False, type=bool
        )
        stored_services = self._settings.value(
            self._NETWORK_ISOLATED_SERVICES_SETTINGS_KEY, "[]"
        )
        try:
            self._network_isolated_services = json.loads(str(stored_services))
            if not isinstance(self._network_isolated_services, list):
                self._network_isolated_services = []
        except (TypeError, json.JSONDecodeError):
            self._network_isolated_services = []
        self.network_isolation_action = QAction("Isolate from Network", network_header_widget)
        self.network_isolation_action.setCheckable(True)
        self.network_isolation_action.setChecked(self._network_isolated)
        self.network_isolation_action.toggled.connect(self._on_network_isolation_toggled)
        self._update_network_isolation_action()
        self.network_isolation_button = self._create_toolbar_button(
            action=self.network_isolation_action,
            tooltip=self.network_isolation_action.toolTip(),
            icon=self.network_isolation_action.icon(),
        )
        network_header_layout.addWidget(self.network_isolation_button)
        network_layout.addWidget(network_header_widget)

        self.network_panel = NetworkPanel(
            connect_callback=self.connect_network_share,
            ssh_callback=self.add_ssh_network_location,
            ftp_callback=self.add_ftp_network_location,
            parent=network_section,
        )
        self.network_panel.navigate_requested.connect(
            lambda path: self.request_navigate(path, record_history=True, defer_ms=120)
        )
        self.network_panel.edit_connection_requested.connect(
            self._edit_network_connection_parameters
        )
        self.network_panel.add_to_favorites_requested.connect(self._add_favorite_with_feedback)
        network_layout.addWidget(self.network_panel)

        self.content_stack = QStackedWidget(self.splitter)
        self.list_view = ConfirmingDropTreeView(self.content_stack)
        self.list_view.setModel(self.fs_model)
        self.list_view.setRootIsDecorated(False)
        self.list_view.setAlternatingRowColors(True)
        self.list_view.setSelectionBehavior(QTreeView.SelectRows)
        self.list_view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list_view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list_view.setDragEnabled(True)
        self.list_view.setAcceptDrops(True)
        self.list_view.setDropIndicatorShown(True)
        self.list_view.setDragDropMode(QTreeView.DragDrop)
        self.list_view.setDragDropOverwriteMode(False)
        self.list_view.setDefaultDropAction(Qt.MoveAction)
        self.list_view.set_move_confirm_callback(self._confirm_drag_move)
        self.list_view.set_file_drop_callback(self._handle_thumbnail_drop)
        self.list_view.setSortingEnabled(True)
        self.list_view.sortByColumn(0, Qt.AscendingOrder)
        self.list_view.doubleClicked.connect(self._on_list_double_clicked)
        self.list_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_view.customContextMenuRequested.connect(self._show_context_menu)
        self.list_view.selectionModel().selectionChanged.connect(
            lambda *_: self._update_status()
        )
        if sys.platform == "win32":
            self.fs_model.rowsInserted.connect(self._on_file_rows_inserted)
        self.content_stack.addWidget(self.list_view)

        self.drive_report = DriveReportWidget(self.content_stack)
        self.drive_report.drive_activated.connect(self._on_drive_activated)
        self.drive_report.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.drive_report.table.customContextMenuRequested.connect(self._show_drive_report_context_menu)
        self.content_stack.addWidget(self.drive_report)
        self._refresh_machine_tree()

        self.thumbnail_view = FileDragListWidget(self.content_stack)
        self.thumbnail_view.setViewMode(QListWidget.IconMode)
        self.thumbnail_view.setResizeMode(QListWidget.Adjust)
        self.thumbnail_view.setIconSize(QSize(96, 96))
        self.thumbnail_view.setGridSize(QSize(132, 152))
        self.thumbnail_view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.thumbnail_view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.thumbnail_view.setDragEnabled(True)
        self.thumbnail_view.setAcceptDrops(True)
        self.thumbnail_view.setDropIndicatorShown(True)
        self.thumbnail_view.setDragDropMode(QListWidget.DragDrop)
        self.thumbnail_view.setDefaultDropAction(Qt.MoveAction)
        self.thumbnail_view.set_drop_target_path_callback(self.current_path)
        self.thumbnail_view.set_file_drop_callback(self._handle_thumbnail_drop)
        self.thumbnail_view.doubleClicked.connect(self._on_thumbnail_double_clicked)
        self.thumbnail_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.thumbnail_view.customContextMenuRequested.connect(self._show_context_menu)
        self.thumbnail_view.selectionModel().selectionChanged.connect(
            lambda *_: self._update_status()
        )
        self.content_stack.addWidget(self.thumbnail_view)
        self.content_stack.setCurrentWidget(self.list_view)

        self.splitter.setSizes([300, 900])
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        left_panel.setSizes([170, 360, 170])
        left_panel.setStretchFactor(0, 0)
        left_panel.setStretchFactor(1, 0)
        left_panel.setStretchFactor(2, 0)

        self.favorites_view.installEventFilter(self)
        self.network_panel.installEventFilter(self)

    def _setup_toolbar(self) -> None:
        toolbar = QToolBar("Navigation", self)
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        toolbar.addWidget(
            self._create_toolbar_button(
                action=self.new_window_action,
                tooltip="New Window",
                icon=self._build_toolbar_action_icon("new_window"),
            )
        )
        toolbar.addSeparator()

        self.back_action = QAction("Back", self)
        self.back_action.setIcon(self._build_toolbar_action_icon("back"))
        self.back_action.triggered.connect(self.go_back)
        toolbar.addWidget(
            self._create_toolbar_button(
                action=self.back_action,
                tooltip="Back",
                icon=self.back_action.icon(),
            )
        )

        self.forward_action = QAction("Forward", self)
        self.forward_action.setIcon(self._build_toolbar_action_icon("forward"))
        self.forward_action.triggered.connect(self.go_forward)
        toolbar.addWidget(
            self._create_toolbar_button(
                action=self.forward_action,
                tooltip="Forward",
                icon=self.forward_action.icon(),
            )
        )

        self.up_action = QAction("Up", self)
        self.up_action.setIcon(self._build_toolbar_action_icon("up"))
        self.up_action.triggered.connect(self.go_up)
        toolbar.addWidget(
            self._create_toolbar_button(
                action=self.up_action,
                tooltip="Up",
                icon=self.up_action.icon(),
            )
        )

        toolbar.addSeparator()

        self.address_bar = QLineEdit(self)
        self.address_bar.setPlaceholderText("Path")
        self.address_bar.returnPressed.connect(self._on_address_enter)
        toolbar.addWidget(self.address_bar)

        self.filter_edit = QLineEdit(self)
        self.filter_edit.setText("*")
        self.filter_edit.setPlaceholderText("Filter (*)")
        self.filter_edit.setToolTip(
            "File filter. Supports * and ? wildcards and shell-style patterns such "
            "as *.txt or *.png; separate patterns with spaces."
        )
        self.filter_edit.setMaximumWidth(180)
        self.filter_edit.textChanged.connect(self._on_filter_changed)
        toolbar.addWidget(self.filter_edit)

        self.go_action = QAction("Go", self)
        self.go_action.setIcon(self._build_toolbar_action_icon("go"))
        self.go_action.triggered.connect(self._on_address_enter)
        toolbar.addWidget(
            self._create_toolbar_button(
                action=self.go_action,
                tooltip="Go",
                icon=self.go_action.icon(),
            )
        )

        self.refresh_action = QAction("Refresh", self)
        self.refresh_action.setIcon(self._build_toolbar_action_icon("refresh"))
        self.refresh_action.triggered.connect(self.refresh)
        toolbar.addWidget(
            self._create_toolbar_button(
                action=self.refresh_action,
                tooltip="Refresh",
                icon=self.refresh_action.icon(),
            )
        )

        toolbar.addSeparator()

        self.trash_mode_action = QAction("Use System Trash", self)
        self.trash_mode_action.setCheckable(True)
        self.trash_mode_action.setChecked(self._trash_mode_enabled)
        self.trash_mode_action.toggled.connect(self._on_trash_mode_toggled)
        self._update_trash_mode_action()
        self._trash_mode_button = self._create_toolbar_button(
            action=self.trash_mode_action,
            tooltip=self.trash_mode_action.toolTip(),
            icon=self.trash_mode_action.icon(),
        )
        toolbar.addWidget(self._trash_mode_button)

        toolbar.addSeparator()

        self.view_mode_widget = QWidget(self)
        self.view_mode_layout = QHBoxLayout(self.view_mode_widget)
        self.view_mode_layout.setContentsMargins(0, 0, 0, 0)
        self.view_mode_layout.setSpacing(0)

        self.view_mode_group = QButtonGroup(self)
        self.view_mode_group.setExclusive(True)

        self.list_view_button = self._create_view_mode_button(
            mode="list",
            tooltip="Show in list",
            icon=self._build_view_mode_icon("list"),
        )
        self.thumbnail_view_button = self._create_view_mode_button(
            mode="thumbnail",
            tooltip="Show as icons",
            icon=self._build_view_mode_icon("thumbnail"),
        )

        self.view_mode_layout.addWidget(self.list_view_button)
        self.view_mode_layout.addWidget(self.thumbnail_view_button)
        toolbar.addWidget(self.view_mode_widget)
        self._update_view_mode_buttons()

    def _setup_menus(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        file_menu.addAction(self.new_window_action)
        file_menu.addSeparator()
        file_menu.addAction(self.close_window_action)
        help_menu = self.menuBar().addMenu("&Help")
        help_menu.addAction("Github", self._open_github_project)

    def _open_github_project(self) -> None:
        url = QUrl(f"https://github.com/{REPOSITORY}")
        if not QDesktopServices.openUrl(url):
            QMessageBox.warning(
                self, "Open GitHub",
                f"Could not open the project page in your browser:\n{url.toString()}",
            )

    def _on_trash_mode_toggled(self, enabled: bool) -> None:
        self._settings.setValue(self._TRASH_MODE_SETTINGS_KEY, enabled)
        for window in QApplication.topLevelWidgets():
            if isinstance(window, ExplorerWindow):
                window._apply_trash_mode(enabled)

    def _apply_trash_mode(self, enabled: bool) -> None:
        self._trash_mode_enabled = enabled
        if not hasattr(self, "trash_mode_action"):
            return
        was_blocked = self.trash_mode_action.blockSignals(True)
        self.trash_mode_action.setChecked(enabled)
        self.trash_mode_action.blockSignals(was_blocked)
        self._update_trash_mode_action()

    def _on_network_isolation_toggled(self, enabled: bool) -> None:
        if enabled:
            dialog = ActionConfirmDialog(
                title="Isolate from Network",
                message=(
                    "Disconnect this machine from wired, Wi-Fi, and other network services?"
                    "\n\nAdministrator authorization may be requested. "
                    "\nUse the same control to restore network access."
                    "\n\nWARNING: if in remote control mode, it will disrupt connection."
                    "\n!!! There will be no way to restore network access from your remote location !!!\n"
                ),
                yes_label="Isolate",
                no_label="Cancel",
                parent=self,
            )
            if dialog.exec() != QDialog.Accepted:
                self._set_network_isolation_state(False)
                return

            success, enabled_services, error = isolate_machine_network()
            if not success:
                self._set_network_isolation_state(False)
                QMessageBox.warning(
                    self,
                    "Network Isolation",
                    f"Could not isolate the machine from the network:\n\n{error}",
                )
                return

            self._network_isolated_services = enabled_services
            self._settings.setValue(
                self._NETWORK_ISOLATED_SERVICES_SETTINGS_KEY,
                json.dumps(enabled_services),
            )
            self._set_network_isolation_state(True)
            self.status.showMessage("Machine isolated from the network", 5000)
            return

        success, error = restore_machine_network(
            getattr(self, "_network_isolated_services", [])
        )
        if not success:
            self._set_network_isolation_state(True)
            QMessageBox.warning(
                self,
                "Network Isolation",
                f"Could not restore network access:\n\n{error}",
            )
            return

        self._network_isolated_services = []
        self._settings.setValue(self._NETWORK_ISOLATED_SERVICES_SETTINGS_KEY, "[]")
        self._set_network_isolation_state(False)
        self.status.showMessage("Network access restored", 5000)

    def _set_network_isolation_state(self, isolated: bool) -> None:
        self._network_isolated = isolated
        self._settings.setValue(self._NETWORK_ISOLATED_SETTINGS_KEY, isolated)
        if not hasattr(self, "network_isolation_action"):
            return
        was_blocked = self.network_isolation_action.blockSignals(True)
        self.network_isolation_action.setChecked(isolated)
        self.network_isolation_action.blockSignals(was_blocked)
        self._update_network_isolation_action()

    def _update_network_isolation_action(self) -> None:
        if not hasattr(self, "network_isolation_action"):
            return
        self.network_isolation_action.setIcon(
            self._build_network_isolation_icon(self._network_isolated)
        )
        if self._network_isolated:
            tooltip = "Network isolated. Click to restore network access."
        else:
            tooltip = "Connected to network. Click to isolate this machine."
        self.network_isolation_action.setToolTip(tooltip)
        self.network_isolation_action.setStatusTip(tooltip)
        if hasattr(self, "network_isolation_button"):
            self.network_isolation_button.setToolTip(tooltip)

    def _update_trash_mode_action(self) -> None:
        if not hasattr(self, "trash_mode_action"):
            return
        self.trash_mode_action.setIcon(
            self._build_trash_mode_icon(self._trash_mode_enabled)
        )
        if self._trash_mode_enabled:
            tooltip = "Trash mode is on. Delete moves items to the system Trash."
        else:
            tooltip = "Trash mode is off. Delete permanently removes items."
        self.trash_mode_action.setToolTip(tooltip)
        self.trash_mode_action.setStatusTip(tooltip)
        if hasattr(self, "_trash_mode_button"):
            self._trash_mode_button.setToolTip(tooltip)

    def _setup_statusbar(self) -> None:
        self.status = QStatusBar(self)
        self.setStatusBar(self.status)
        self.git_status_label = QLabel(self.status)
        self.git_status_label.setTextFormat(Qt.PlainText)
        self.git_status_label.setStyleSheet("color: #207d3c; font-weight: bold; padding: 0 6px;")
        self.git_status_label.setMaximumWidth(280)
        self.status.addPermanentWidget(self.git_status_label)
        self.git_status_label.hide()
        self._update_status()

    def _update_git_repository_indicator(self, snapshot) -> None:
        if snapshot is None:
            self.git_status_label.clear()
            self.git_status_label.setToolTip("")
            self.git_status_label.hide()
            return
        text = f"Git: {snapshot.branch or 'detached HEAD'}"
        self.git_status_label.setText(
            self.git_status_label.fontMetrics().elidedText(text, Qt.ElideMiddle, 260)
        )
        self.git_status_label.setToolTip(f"{text}\n{snapshot.root}")
        self.git_status_label.show()

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence(Qt.Key_F2), self, activated=self.rename_selected)
        QShortcut(QKeySequence(Qt.Key_Delete), self, activated=self.delete_selected)
        QShortcut(QKeySequence(Qt.Key_F5), self, activated=self.refresh)
        QShortcut(
            QKeySequence.StandardKey.Refresh,
            self,
            activated=self.refresh,
        )
        QShortcut(QKeySequence("Alt+Left"), self, activated=self.go_back)
        QShortcut(QKeySequence("Alt+Right"), self, activated=self.go_forward)
        QShortcut(QKeySequence("Alt+Up"), self, activated=self.go_up)
        QShortcut(QKeySequence(Qt.Key_Backspace), self, activated=self.go_up)

        select_all_shortcut = QShortcut(QKeySequence.StandardKey.SelectAll, self.list_view)
        select_all_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        select_all_shortcut.activated.connect(self.list_view.selectAll)

        open_return_shortcut = QShortcut(QKeySequence(Qt.Key_Return), self.list_view)
        open_return_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        open_return_shortcut.activated.connect(self.open_selected)

        open_enter_shortcut = QShortcut(QKeySequence(Qt.Key_Enter), self.list_view)
        open_enter_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        open_enter_shortcut.activated.connect(self.open_selected)

        tree_return_shortcut = QShortcut(QKeySequence(Qt.Key_Return), self.this_pc_view)
        tree_return_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        tree_return_shortcut.activated.connect(self._on_tree_enter)

        tree_enter_shortcut = QShortcut(QKeySequence(Qt.Key_Enter), self.this_pc_view)
        tree_enter_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        tree_enter_shortcut.activated.connect(self._on_tree_enter)

        favorites_return_shortcut = QShortcut(QKeySequence(Qt.Key_Return), self.favorites_view)
        favorites_return_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        favorites_return_shortcut.activated.connect(self._on_favorites_enter)

        favorites_enter_shortcut = QShortcut(QKeySequence(Qt.Key_Enter), self.favorites_view)
        favorites_enter_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        favorites_enter_shortcut.activated.connect(self._on_favorites_enter)

        QShortcut(QKeySequence.StandardKey.Copy, self, activated=self.copy_selected)
        QShortcut(QKeySequence.StandardKey.Cut, self, activated=self.cut_selected)
        QShortcut(QKeySequence.StandardKey.Paste, self, activated=self.paste_into_current)

        QShortcut(QKeySequence("Ctrl+T"), self, activated=self.open_terminal)

        QShortcut(QKeySequence("Alt+D"), self, activated=self.focus_address_bar)
        QShortcut(QKeySequence("Ctrl+L"), self, activated=self.focus_address_bar)

    def _on_tree_enter(self) -> None:
        item = self.this_pc_view.currentItem()
        if item is not None:
            self._on_this_pc_item_clicked(item)

    def _on_favorites_enter(self) -> None:
        item = self.favorites_view.currentItem()
        if item is not None:
            self._on_favorite_activated(item)

    def _on_this_pc_item_clicked(
        self,
        item: QTreeWidgetItem,
        _column: int = 0,
    ) -> None:
        if item is self.this_pc_item:
            self.show_this_pc()
            return
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if path:
            self.navigate_to(str(path), record_history=True)

    def _refresh_machine_tree(self) -> None:
        self.this_pc_item.setText(0, self._computer_name)
        self.this_pc_item.takeChildren()
        drive_icon = self.fs_model.iconProvider().icon(QFileIconProvider.Drive)
        for label, path in self.drive_report.drive_entries:
            drive_item = QTreeWidgetItem([label])
            drive_item.setToolTip(0, label)
            drive_item.setIcon(0, drive_icon)
            drive_item.setData(0, Qt.ItemDataRole.UserRole, path)
            drive_item.setData(0, self._MACHINE_TREE_CHILDREN_LOADED_ROLE, False)
            drive_item.setChildIndicatorPolicy(
                QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
            )
            self.this_pc_item.addChild(drive_item)
        self.this_pc_item.setExpanded(True)

    def _populate_machine_tree_children(self, item: QTreeWidgetItem) -> None:
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if not path or item.data(0, self._MACHINE_TREE_CHILDREN_LOADED_ROLE):
            return

        item.setData(0, self._MACHINE_TREE_CHILDREN_LOADED_ROLE, True)
        ancestor_paths: set[str] = set()
        ancestor = item
        while ancestor is not None:
            ancestor_path = ancestor.data(0, Qt.ItemDataRole.UserRole)
            if ancestor_path:
                ancestor_paths.add(os.path.normcase(os.path.realpath(str(ancestor_path))))
            ancestor = ancestor.parent()

        try:
            with os.scandir(str(path)) as entries:
                directories = [
                    entry
                    for entry in entries
                    if not self._is_hidden_path(entry.path, entry.name)
                    and entry.is_dir(follow_symlinks=True)
                    and not self._is_app_bundle(entry.path)
                    and os.path.normcase(os.path.realpath(entry.path)) not in ancestor_paths
                ]
        except OSError:
            directories = []

        directories.sort(key=lambda entry: entry.name.casefold())
        folder_icon = self.fs_model.iconProvider().icon(QFileIconProvider.Folder)
        for entry in directories:
            child = QTreeWidgetItem([entry.name])
            child.setIcon(0, folder_icon)
            child.setData(0, Qt.ItemDataRole.UserRole, entry.path)
            child.setData(0, self._MACHINE_TREE_CHILDREN_LOADED_ROLE, False)
            child.setChildIndicatorPolicy(
                QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
            )
            item.addChild(child)

    def _select_machine_path(self, path: str) -> None:
        normalized_path = os.path.normcase(os.path.abspath(path))
        selected_item: QTreeWidgetItem | None = None
        selected_root = ""
        for index in range(self.this_pc_item.childCount()):
            item = self.this_pc_item.child(index)
            root_path = item.data(0, Qt.ItemDataRole.UserRole)
            if not root_path:
                continue
            normalized_root = os.path.normcase(os.path.abspath(str(root_path)))
            try:
                common_path = os.path.commonpath((normalized_path, normalized_root))
            except ValueError:
                continue
            if common_path == normalized_root and len(normalized_root) > len(selected_root):
                selected_item = item
                selected_root = normalized_root
        if selected_item is None:
            selected_item = self.this_pc_item
            selected_root = ""

        if selected_item is not self.this_pc_item:
            selected_item.setExpanded(True)
            self._populate_machine_tree_children(selected_item)
            try:
                relative_path = os.path.relpath(normalized_path, selected_root)
            except ValueError:
                relative_path = "."
            for component in relative_path.split(os.sep):
                if not component or component == ".":
                    continue
                next_item = next(
                    (
                        selected_item.child(child_index)
                        for child_index in range(selected_item.childCount())
                        if os.path.normcase(selected_item.child(child_index).text(0))
                        == os.path.normcase(component)
                    ),
                    None,
                )
                if next_item is None:
                    break
                selected_item = next_item
                selected_item.setExpanded(True)
                self._populate_machine_tree_children(selected_item)

        self.this_pc_view.setCurrentItem(selected_item)
        if selected_item is not self.this_pc_item and normalized_path == selected_root:
            self.this_pc_view.scrollToItem(
                self.this_pc_item,
                QAbstractItemView.ScrollHint.PositionAtTop,
            )
        else:
            self.this_pc_view.scrollToItem(selected_item)

    def _on_drive_activated(self, path: str) -> None:
        self.navigate_to(path, record_history=True)

    def show_this_pc(self, record_history: bool = True) -> None:
        self._showing_this_pc = True
        self.drive_report.refresh_drives()
        self._refresh_machine_tree()
        self.content_stack.setCurrentWidget(self.drive_report)
        self.this_pc_view.setMaximumHeight(16777215)
        self.this_pc_view.setCurrentItem(self.this_pc_item)
        self.view_mode_widget.setEnabled(False)
        self._sync_address_bar()
        if record_history:
            self.navigation_history.record(self._THIS_PC_HISTORY_ENTRY)
        self._update_nav_actions()
        self._update_status()
        self.git_overlays.refresh()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._pack_worker is not None:
            QMessageBox.information(self, "Pack Folder", "Wait for packing to finish before closing.")
            event.ignore()
            return
        if self._git_worker is not None or self._svn_worker is not None:
            QMessageBox.information(self, "Version Control", "Wait for the current version-control operation to finish before closing.")
            event.ignore()
            return
        if self._vfs_worker is not None:
            QMessageBox.information(self, "Mount as VFS", "Wait for the VFS operation to finish before closing.")
            event.ignore()
            return
        for share in list(self._ftp_shares.values()):
            share.stop()
        self._ftp_shares.clear()
        super().closeEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()

            if watched is self.favorites_view and key == Qt.Key_Down:
                if self.favorites_view.count() > 0 and self.favorites_view.currentRow() == self.favorites_view.count() - 1:
                    return self._focus_first_file_system_item()

            if watched is self.this_pc_view:
                current_item = self.this_pc_view.currentItem()
                if current_item is not None and key == Qt.Key_Down:
                    if self.this_pc_view.itemBelow(current_item) is None:
                        return self._focus_first_network_item()
                if current_item is not None and key == Qt.Key_Up:
                    if self.this_pc_view.itemAbove(current_item) is None:
                        return self._focus_last_favorite_item()

            if watched is self.network_panel:
                current_item = self.network_panel.currentItem()
                if current_item is not None and key == Qt.Key_Up:
                    if self.network_panel.itemAbove(current_item) is None:
                        return self._focus_last_file_system_item()

        return super().eventFilter(watched, event)

    def _focus_first_file_system_item(self) -> bool:
        first_item = self.this_pc_item.child(0) or self.this_pc_item
        if first_item is None:
            return True
        self.this_pc_view.setFocus()
        self.this_pc_view.setCurrentItem(first_item)
        self.this_pc_view.scrollToItem(first_item)
        return True

    def _focus_last_file_system_item(self) -> bool:
        last_item = self.this_pc_item
        while True:
            next_item = self.this_pc_view.itemBelow(last_item)
            if next_item is None:
                break
            last_item = next_item

        self.this_pc_view.setFocus()
        self.this_pc_view.setCurrentItem(last_item)
        self.this_pc_view.scrollToItem(last_item)
        return True

    def _focus_last_favorite_item(self) -> bool:
        count = self.favorites_view.count()
        if count <= 0:
            return self._focus_first_network_item()
        self.favorites_view.setFocus()
        self.favorites_view.setCurrentRow(count - 1)
        return True

    def _focus_first_network_item(self) -> bool:
        first_item = self.network_panel.topLevelItem(0)
        if first_item is None:
            return True
        self.network_panel.setFocus()
        self.network_panel.setCurrentItem(first_item)
        self.network_panel.scrollToItem(first_item)
        return True

    def _on_list_double_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        path = self.fs_model.filePath(index)
        if self._is_app_bundle(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
            return
        if os.path.isdir(path):
            self.navigate_to(path, record_history=True)
            return
        self._open_file(path)

    def _on_thumbnail_double_clicked(self, item: QListWidgetItem) -> None:
        self._defer_thumbnail_apply_after_interaction()
        path = item.data(Qt.UserRole)
        if not path:
            return
        if self._is_app_bundle(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
            return
        if os.path.isdir(path):
            self.navigate_to(path, record_history=True)
            return
        self._open_file(path)

    def _confirm_drag_move(self, destination_path: str, source_paths: list[str]) -> bool:
        message = build_move_confirmation_message(destination_path, source_paths)
        dialog = ActionConfirmDialog(
            title="Move",
            message=message,
            yes_label="Move",
            no_label="No",
            parent=self,
        )
        return dialog.exec() == QDialog.Accepted

    def _handle_thumbnail_drop(
        self,
        destination_path: str,
        source_paths: list[str],
        is_move_drop: bool,
    ) -> bool:
        if not source_paths:
            return False

        target_dir = destination_path.strip() if destination_path else self.current_path()
        if not target_dir or not os.path.isdir(target_dir):
            return False

        if is_move_drop and not self._confirm_drag_move(target_dir, source_paths):
            return False

        failures: list[str] = []
        moved_count = 0
        copied_count = 0
        skipped_count = 0
        destination = Path(target_dir)

        pending_items: list[tuple[Path, Path]] = []
        conflicts: list[Path] = []
        for source_path_str in source_paths:
            source_path = Path(source_path_str)
            if not source_path.exists():
                failures.append(f"{source_path}: not found")
                continue

            if source_path.parent == destination:
                continue

            target_path = destination / source_path.name
            if target_path.exists() or target_path.is_symlink():
                if not is_move_drop:
                    conflicts.append(target_path)
                else:
                    failures.append(f"{target_path}: destination already exists")
                    continue
            pending_items.append((source_path, target_path))

        replace_existing = False
        if conflicts:
            response = QMessageBox.question(
                self,
                "File(s) already exist",
                "File(s) already exist. Replace all existing items?\n\n"
                "Choose No to skip existing items and copy the others, or Cancel to stop.",
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.No,
            )
            if response == QMessageBox.StandardButton.Cancel:
                return False
            replace_existing = response == QMessageBox.StandardButton.Yes

        for source_path, target_path in pending_items:
            target_exists = target_path.exists() or target_path.is_symlink()
            if target_exists and not replace_existing:
                skipped_count += 1
                continue

            try:
                if target_exists and (
                    target_path.is_symlink()
                    or target_path.is_dir() != source_path.is_dir()
                ):
                    if target_path.is_dir() and not target_path.is_symlink():
                        shutil.rmtree(target_path)
                    else:
                        target_path.unlink()

                if is_move_drop:
                    shutil.move(str(source_path), str(target_path))
                    moved_count += 1
                elif source_path.is_dir():
                    shutil.copytree(source_path, target_path, dirs_exist_ok=True)
                    copied_count += 1
                else:
                    shutil.copy2(source_path, target_path)
                    copied_count += 1
            except OSError as error:
                failures.append(f"{source_path} -> {target_path}: {error}")

        self.refresh()

        if failures:
            QMessageBox.warning(
                self,
                "Drop",
                "Some items could not be transferred:\n" + "\n".join(failures),
            )

        if moved_count > 0:
            self.status.showMessage(f"Moved {moved_count} item(s)", 2500)
        elif copied_count > 0:
            message = f"Copied {copied_count} item(s)"
            if skipped_count:
                message += f"; skipped {skipped_count} existing item(s)"
            self.status.showMessage(message, 2500)
        elif skipped_count > 0:
            self.status.showMessage(f"Skipped {skipped_count} existing item(s)", 2500)

        return moved_count > 0 or copied_count > 0 or not failures

    def _show_context_menu(self, pos: QPoint) -> None:
        source = self.sender()
        target = self.current_path()
        clicked_target = None
        if isinstance(source, QTreeView):
            index = source.indexAt(pos)
            if index.isValid():
                target = self.fs_model.filePath(index)
                clicked_target = target
        elif isinstance(source, QListWidget):
            item = source.itemAt(pos)
            if item is not None:
                target = item.data(Qt.ItemDataRole.UserRole) or target
                clicked_target = target

        menu = QMenu(self)
        menu.addAction(self.new_window_action)
        menu.addSeparator()
        menu.addAction("Open", self.open_selected)
        if clicked_target is not None and not os.path.isdir(clicked_target):
            self._add_edit_action(menu, clicked_target)
        else:
            menu.addAction("Edit", self.edit_selected)
        menu.addAction("Rename...", self.rename_selected)
        delete_label = "Move to Trash..." if self._trash_mode_enabled else "Delete..."
        menu.addAction(delete_label, self.delete_selected)
        menu.addSeparator()
        menu.addAction("New Folder...", self.new_folder)
        menu.addAction("New File...", self.new_file)
        menu.addAction("Open Terminal", self.open_terminal)
        menu.addAction("Refresh", self.refresh)
        menu.addSeparator()
        self._add_git_menu(menu, clicked_target)
        self._add_svn_menu(menu)
        if clicked_target is not None:
            menu.addSeparator()
            menu.addAction("Copy", lambda path=clicked_target: self._copy_paths([path]))
            menu.addAction("Copy file path", lambda path=clicked_target: self._copy_file_path(path))
            menu.addAction("Cut", lambda path=clicked_target: self._cut_paths([path]))
        if os.path.isdir(target):
            menu.addAction("Paste", lambda destination=target: self.paste_into_current(destination))
            menu.addSeparator()
        if clicked_target is not None:
            self._add_application_trash_action(menu, clicked_target)
        self._add_custom_tools_menu(menu, target)
        if os.path.isdir(target):
            self._add_pack_folder_action(menu, target)
        self._add_vfs_actions(menu)
        menu.addSeparator()
        self._add_show_hidden_action(menu)
        if isinstance(source, (QTreeView, QListWidget)):
            global_pos = source.viewport().mapToGlobal(pos)
        else:
            global_pos = self.mapToGlobal(pos)
        menu.exec(global_pos)

    def _custom_tools(self) -> list[dict[str, str]]:
        try:
            tools = json.loads(self._settings.value("tools/commands", "[]"))
        except (ValueError, TypeError):
            return []
        if not isinstance(tools, list):
            return []
        return [
            {"name": tool["name"], "command": tool["command"]}
            for tool in tools
            if isinstance(tool, dict)
            and isinstance(tool.get("name"), str) and tool["name"].strip()
            and isinstance(tool.get("command"), str) and tool["command"].strip()
        ]

    def _add_custom_tools_menu(self, menu: QMenu, target: str) -> None:
        more_menu = QMenu("More...", menu)
        menu.addMenu(more_menu)
        directory = self.current_path()
        for tool in self._custom_tools():
            action = more_menu.addAction(
                tool["name"],
                lambda checked=False, command=tool["command"]: self._run_custom_tool(
                    command, target, directory
                ),
            )
            action.setEnabled(not self._showing_this_pc)
        if more_menu.actions():
            more_menu.addSeparator()
        more_menu.addAction("Configure...", self._configure_custom_tools)

    def _configure_custom_tools(self) -> None:
        dialog = CustomToolsDialog(self._custom_tools(), self)
        if dialog.exec() == QDialog.Accepted:
            self._settings.setValue("tools/commands", json.dumps(dialog.tools()))

    def _run_custom_tool(self, command: str, target: str, directory: str) -> None:
        try:
            arguments = QProcess.splitCommand(command) if sys.platform == "win32" else shlex.split(command)
            if not arguments:
                raise ValueError("The command is empty.")
            arguments[0] = os.path.expanduser(arguments[0])
            subprocess.Popen(
                [*arguments, target], cwd=directory,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Tool Launch Failed", f"Could not start the tool:\n{error}")

    def _vfs_candidate_folder(self) -> str | None:
        if self._showing_this_pc:
            return None
        paths = self.selected_paths()
        if len(paths) > 1:
            return None
        folder = paths[0] if paths else self.current_path()
        if os.path.isdir(folder) and folder_has_recordings(folder):
            return folder
        return None

    def _add_vfs_actions(self, menu: QMenu) -> None:
        # The VFS drive is mapped with the Windows 'subst' command.
        if sys.platform != "win32":
            return
        folder = self._vfs_candidate_folder()
        if folder is None and not self._vfs_drives:
            return
        menu.addSeparator()
        if folder is not None:
            menu.addAction("Mount as VFS...", lambda source=folder: self._mount_as_vfs(source))
        for letter in sorted(self._vfs_drives):
            menu.addAction(f"Unmount VFS Drive {letter}:", lambda drive=letter: self._unmount_vfs_drive(drive))

    def _mount_as_vfs(self, source_folder: str) -> None:
        if self._vfs_worker is not None or self._unsubst_worker is not None:
            QMessageBox.information(self, "Mount as VFS", "Wait for the current VFS operation to finish.")
            return
        letters = available_drive_letters()
        if not letters:
            QMessageBox.warning(self, "Mount as VFS", "No free drive letter is available.")
            return
        default_target = str(Path.home() / "AIRS_VFS" / (Path(source_folder).name or "card"))
        dialog = VfsMountDialog(source_folder, default_target, letters, self)
        if dialog.exec() != QDialog.Accepted:
            return

        values = dialog.values()
        target = values["target_folder"]
        if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(source_folder)):
            QMessageBox.warning(self, "Mount as VFS", "The VFS folder must differ from the recordings folder.")
            return
        worker = _VfsMountWorker(source_folder, target, values["drive_letter"])
        progress = QProgressDialog("Creating VFS image...", "", 0, 100, self)
        progress.setWindowTitle("Mount as VFS")
        progress.setCancelButton(None)
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)
        worker.signals.progress.connect(self._on_vfs_progress)
        worker.signals.completed.connect(self._on_vfs_completed)
        self._vfs_worker = worker
        self._vfs_progress = progress
        self._vfs_thread_pool.start(worker)

    def _on_vfs_progress(self, done: int, total: int) -> None:
        if self._vfs_progress is not None and total > 0:
            self._vfs_progress.setValue(min(99, int(done * 100 / total)))

    def _on_vfs_completed(self, result: object, success: bool) -> None:
        worker = self._vfs_worker
        self._vfs_worker = None
        if self._vfs_progress is not None:
            self._vfs_progress.close()
            self._vfs_progress = None
        if not success or worker is None:
            QMessageBox.warning(self, "Mount as VFS", f"Could not mount VFS:\n{result}")
            return
        self._vfs_drives[worker.drive_letter] = worker.target_folder
        self.refresh()
        self.status.showMessage(f"VFS mounted as {worker.drive_letter}:", 4000)
        QMessageBox.information(
            self,
            "Mount as VFS",
            f"Created:\n{result}\n\nMapped to drive {worker.drive_letter}:",
        )

    def _unmount_vfs_drive(self, letter: str) -> None:
        self._start_unsubst(letter, self._vfs_drives.get(letter), False)

    def _add_git_menu(self, menu: QMenu, item_path: str | None = None) -> None:
        git_menu = QMenu("Git", menu)
        menu.addMenu(git_menu)
        if self.git_overlays.snapshot is not None:
            git_menu.setIcon(git_repository_icon())
            git_menu.menuAction().setIconVisibleInMenu(True)
            font = git_menu.menuAction().font()
            font.setBold(True)
            git_menu.menuAction().setFont(font)
        git_menu.setEnabled(not self._showing_this_pc and self._git_worker is None and self._svn_worker is None)
        directory = self.current_path()
        for label, action in (
            ("Repository Status...", "status"),
            ("Staging...", "staging"),
            ("Unstaging...", "unstaging"),
            ("Restore...", "restoring"),
            ("View Staged Changes...", "diff"),
            ("Commit Staged Changes...", "commit"),
        ):
            git_menu.addAction(
                label,
                lambda checked=False, operation=action: self._start_git_operation(
                    operation, directory, []
                ),
            )
        snapshot = self.git_overlays.snapshot
        if (
            item_path is not None
            and os.path.isfile(item_path)
            and snapshot is not None
            and snapshot.status_for(item_path) == "modified"
        ):
            git_menu.addAction(
                "Diff...",
                lambda path=item_path: self._start_git_operation(
                    "file_diff", os.path.dirname(path), [path]
                ),
            )
        more_menu = QMenu("More", git_menu)
        git_menu.addMenu(more_menu)
        more_menu.addAction(
            "Clone Repository...",
            lambda checked=False: self._start_git_clone(directory),
        )
        more_menu.addAction(
            "Initialize Repository Here...",
            lambda checked=False: self._start_git_operation("init", directory, []),
        )

    def _start_git_clone(self, parent_directory: str) -> None:
        if self._git_worker is not None or self._svn_worker is not None:
            return
        dialog = GitCloneDialog(parent_directory, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        url, destination = dialog.values()
        self._start_git_operation("clone", str(Path(destination).parent), [url, destination])

    def _start_git_operation(self, action: str, directory: str, paths: list[str]) -> None:
        if self._git_worker is not None or self._svn_worker is not None:
            return
        message = ""
        if action == "init":
            answer = QMessageBox.question(
                self, "Initialize Git Repository", f"Create a Git repository in this folder?\n\n{directory}",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        elif action == "commit":
            message, accepted = QInputDialog.getMultiLineText(
                self, "Commit Staged Changes", "Commit message (only staged changes will be committed):"
            )
            if not accepted:
                return
            if not message.strip():
                QMessageBox.warning(self, "Git", "A commit message is required.")
                return
        worker = _GitWorker(directory, action, paths, message)
        worker.signals.completed.connect(self._git_operation_finished)
        self._git_worker = worker
        self.status.showMessage("Git operation in progress...")
        self._git_thread_pool.start(worker)

    def _git_operation_finished(self, output: str | GitChanges | GitRestoreChanges, succeeded: bool) -> None:
        action = self._git_worker.action if self._git_worker is not None else ""
        directory = self._git_worker.directory if self._git_worker is not None else None
        paths = self._git_worker.paths if self._git_worker is not None else []
        self._git_worker = None
        self.git_overlays.refresh()
        self._update_status()
        if not succeeded:
            QMessageBox.warning(self, "Git Operation Failed", str(output))
            return
        if action == "restoring":
            from .git_operations import GitRestoreChanges

            if not isinstance(output, GitRestoreChanges):
                QMessageBox.warning(self, "Git Operation Failed", "Invalid restore changes returned.")
                return
            dialog = GitRestoreDialog(output, self)
            if dialog.exec() == QDialog.Accepted:
                selected = dialog.selected_paths()
                operation = dialog.operation()
                detail = (
                    "Discard unstaged changes and restore the selected files from the index?"
                    if operation == "restore_worktree" else
                    "Discard staged and unstaged changes and restore the selected files from HEAD? "
                    "Selected staged additions will be deleted."
                )
                if selected and QMessageBox.question(
                    self, "Confirm Git Restore", detail + "\n\nThis cannot be undone by Git.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                ) == QMessageBox.Yes:
                    self._start_git_operation(operation, output.root, selected)
            dialog.deleteLater()
            return
        if action in {"staging", "unstaging"}:
            from .git_operations import GitChanges

            if not isinstance(output, GitChanges):
                return
            operation = "stage" if action == "staging" else "unstage"
            dialog = GitStagingDialog(output, operation, self)
            if dialog.exec() == QDialog.Accepted:
                paths = dialog.selected_paths()
                if paths:
                    self._start_git_operation(operation, output.root, paths)
            dialog.deleteLater()
            return
        if action == "status":
            from .git_operations import GitRepositoryStatus

            if isinstance(output, GitRepositoryStatus):
                self._show_git_output(output.text, directory, output.branches)
            else:
                self._show_git_output(str(output), directory)
        elif action in {"diff", "file_diff"}:
            GitDiffDialog(str(output), self).show()
        elif action in {"switch", "track", "create_branch", "fetch", "publish", "set_remote_url"}:
            self.status.showMessage(str(output), 4000)
            if directory is not None:
                self._start_git_operation("status", directory, [])
        else:
            if action == "clone" and len(paths) == 2:
                self.navigate_to(paths[1], record_history=True)
            self._show_git_output(str(output))

    def _show_git_output(
        self, output: str, directory: str | None = None, branches: object | None = None
    ) -> None:
        if directory is None:
            self._show_command_output(output, "Git", {})
            return
        from .dialogs import GitRepositoryStatusDialog
        from .git_operations import GitBranchInfo

        branch_info = branches if isinstance(branches, GitBranchInfo) else GitBranchInfo(None, [], [])
        dialog = GitRepositoryStatusDialog(
            output,
            branch_info,
            lambda action, paths: self._start_git_operation(action, directory, paths),
            self,
        )
        dialog.show()

    def _add_svn_menu(self, menu: QMenu) -> None:
        svn_menu = QMenu("SVN", menu)
        menu.addMenu(svn_menu)
        svn_menu.setEnabled(not self._showing_this_pc and self._git_worker is None and self._svn_worker is None)
        directory = self.current_path()
        for label, action in (
            ("Checkout...", "checkout"),
            ("Working Copy Status...", "status"),
            ("Diff...", "diff"),
            ("Add Unversioned Items...", "add"),
            ("Schedule Versioned Deletion...", "delete"),
            ("Commit Versioned Changes...", "commit"),
            ("Update", "update"),
        ):
            command = svn_menu.addAction(
                label,
                lambda checked=False, operation=action: (
                    self._start_svn_checkout(directory) if operation == "checkout" else
                    self._start_svn_selection_operation(operation, directory)
                    if operation in {"add", "delete", "commit"} else
                    self._start_svn_operation(operation, directory, [])
                ),
            )

    def _start_svn_selection_operation(
        self, action: str, directory: str, credentials: tuple[str, str] | None = None
    ) -> None:
        if self._git_worker is not None or self._svn_worker is not None:
            return
        if action not in {"add", "delete", "commit"}:
            return
        if credentials is None:
            credentials = self._svn_session_credentials(directory)
        worker = _SvnWorker(directory, f"select_{action}", [], "", credentials)
        worker.signals.completed.connect(self._svn_operation_finished)
        self._svn_worker = worker
        self.status.showMessage("Loading SVN working-copy changes...")
        self._svn_thread_pool.start(worker)

    def _start_svn_checkout(self, parent_directory: str) -> None:
        if self._git_worker is not None or self._svn_worker is not None:
            return
        dialog = SvnCheckoutDialog(parent_directory, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        url, destination = dialog.values()
        self._start_svn_operation("checkout", str(Path(destination).parent), [url, destination])

    def _start_svn_operation(
        self, action: str, directory: str, paths: list[str],
        credentials: tuple[str, str] | None = None,
    ) -> None:
        if self._git_worker is not None or self._svn_worker is not None:
            return
        if action in {"add", "delete", "commit"} and not paths:
            QMessageBox.warning(self, "SVN", "Select files or folders first.")
            return
        message = ""
        if action == "delete":
            message = (
                f"Delete {len(paths)} selected item(s) from this working copy?\n\n"
                f"{selection_preview(paths)}\n\n"
                "Versioned items will be scheduled for deletion and removed from the repository on commit. "
                "Any uncommitted changes inside the selected items will be removed."
            )
            if DeleteConfirmDialog(message, self).exec() != QDialog.DialogCode.Accepted:
                return
        elif action == "commit":
            message, accepted = QInputDialog.getMultiLineText(
                self, "SVN Commit Selected", f"Commit message for {len(paths)} selected item(s):"
            )
            if not accepted:
                return
            if not message.strip():
                QMessageBox.warning(self, "SVN", "A commit message is required.")
                return
        if credentials is None:
            credentials = self._svn_session_credentials(directory)
        worker = _SvnWorker(directory, action, paths, message, credentials)
        worker.signals.completed.connect(self._svn_operation_finished)
        self._svn_worker = worker
        self.status.showMessage("SVN operation in progress...")
        self._svn_thread_pool.start(worker)

    def _svn_operation_finished(self, output: str, succeeded: bool) -> None:
        worker = self._svn_worker
        self._svn_worker = None
        self._update_status()
        if succeeded and worker is not None and worker.credentials is not None and worker.working_copy_root:
            _SVN_SESSION_CREDENTIALS[worker.working_copy_root] = worker.credentials
        if not succeeded:
            if worker is not None and worker.authentication_required:
                username, accepted = QInputDialog.getText(self, "SVN Authentication", "Username:")
                if accepted and username.strip():
                    password, accepted = QInputDialog.getText(
                        self, "SVN Authentication", "Password:", QLineEdit.EchoMode.Password
                    )
                    if accepted:
                        credentials = (username.strip(), password)
                        if worker.action.startswith("select_"):
                            self._start_svn_selection_operation(
                                worker.action.removeprefix("select_"), worker.directory, credentials
                            )
                        else:
                            self._start_svn_operation(
                                worker.action, worker.directory, worker.paths, credentials
                            )
                        return
            QMessageBox.warning(self, "SVN Operation Failed", output)
            return
        if worker is not None and worker.action.startswith("select_"):
            from .svn_operations import SvnChanges

            if not isinstance(output, SvnChanges):
                QMessageBox.warning(self, "SVN Operation Failed", "Could not load SVN working-copy changes.")
                return
            action = worker.action.removeprefix("select_")
            dialog = SvnSelectionDialog(output, action, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                paths = dialog.selected_paths()
                if paths:
                    self._start_svn_operation(action, output.directory, paths)
            dialog.deleteLater()
            return
        commands: dict[str, Callable[[], None]] = {}
        if worker is not None:
            if worker.action == "status":
                commands["Update"] = lambda: self._start_svn_operation("update", worker.directory, [])
            if worker.action in {"add", "delete", "commit", "update"}:
                self.refresh()
            if worker.action == "checkout" and len(worker.paths) == 2:
                self.navigate_to(worker.paths[1], record_history=True)
        title = "SVN Working Copy Status" if worker is not None and worker.action == "status" else "SVN"
        self._show_command_output(output, title, commands)

    @staticmethod
    def _svn_session_credentials(directory: str) -> tuple[str, str] | None:
        path = Path(directory).resolve()
        matching_roots = (
            root for root in _SVN_SESSION_CREDENTIALS
            if path == Path(root) or path.is_relative_to(Path(root))
        )
        root = max(matching_roots, key=len, default=None)
        return _SVN_SESSION_CREDENTIALS.get(root) if root is not None else None

    def _show_command_output(
        self, output: str, title: str, commands: dict[str, Callable[[], None]]
    ) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setAttribute(Qt.WA_DeleteOnClose, True)
        dialog.resize(760, 480)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(dialog)
        text.setReadOnly(True)
        text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        text.setPlainText(output)
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=dialog)

        def run_command(command: Callable[[], None]) -> None:
            dialog.accept()
            command()

        for label, command in commands.items():
            button = buttons.addButton(label, QDialogButtonBox.ButtonRole.ActionRole)
            button.clicked.connect(lambda checked=False, callback=command: run_command(callback))
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.show()

    def _show_favorites_context_menu(self, pos: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction("Add Current Folder", lambda: self._add_favorite_with_feedback(self.current_path()))
        menu.addAction(
            "Add Desktop Folder",
            lambda: self._add_favorite_with_feedback(self._user_folder_path("Desktop")),
        )
        menu.addAction(
            "Add Download Folder",
            lambda: self._add_favorite_with_feedback(self._user_folder_path("Downloads")),
        )
        menu.addSeparator()
        menu.addAction("Add Recycle Bin Folder", self._add_system_trash_favorite)

        item = self.favorites_view.itemAt(pos)
        if item is not None:
            path = item.data(Qt.UserRole)
            if isinstance(path, str) and path:
                menu.addSeparator()
                menu.addAction("Open", lambda current_path=path: self._open_favorite(current_path))
                menu.addAction("Remove from favorites", lambda current_path=path: self._remove_favorite_path(current_path))
                if path != self._SYSTEM_TRASH_FAVORITE:
                    menu.addAction("Search Files...", lambda current_path=path: self._search_files(current_path))
                menu.addSeparator()
                if path in self._ftp_shares:
                    menu.addAction("Stop FTP Share", lambda current_path=path: self._stop_ftp_share(current_path))
                elif path != self._SYSTEM_TRASH_FAVORITE:
                    menu.addAction("FTP Share...", lambda current_path=path: self._start_ftp_share(current_path))

        menu.exec(self.favorites_view.viewport().mapToGlobal(pos))

    @staticmethod
    def _user_folder_path(folder_name: str) -> str:
        if sys.platform == "win32":
            registry_value_names = {
                "Desktop": "Desktop",
                "Downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
            }
            value_name = registry_value_names.get(folder_name)
            if value_name is not None:
                try:
                    import winreg

                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
                    ) as key:
                        value, _value_type = winreg.QueryValueEx(key, value_name)
                    if isinstance(value, str) and value.strip():
                        return os.path.expandvars(value.strip())
                except (ImportError, OSError):
                    pass

        return str(Path.home() / folder_name)

    def _start_ftp_share(self, path: str) -> None:
        if not os.path.isdir(path):
            QMessageBox.warning(self, "FTP Share", f"Folder not found:\n{path}")
            return

        if not ftp_server_available():
            QMessageBox.warning(
                self,
                "FTP Share",
                "pyftpdlib is not installed.\nInstall it with: pip install pyftpdlib",
            )
            return

        dialog = FtpShareDialog(Path(path).name or path, self)
        if dialog.exec() != QDialog.Accepted:
            return

        values = dialog.values()
        share = FtpShare(
            path=path,
            share_name=str(values["share_name"]),
            port=int(values["port"]),
            username=str(values["username"]),
            password=str(values["password"]),
            read_only=bool(values["read_only"]),
        )
        error = share.start()
        if error is not None:
            QMessageBox.warning(self, "FTP Share", f"Could not start FTP share:\n{error}")
            return

        self._ftp_shares[path] = share
        self._refresh_favorites_view()
        QMessageBox.information(
            self,
            "FTP Share",
            f"Sharing '{share.share_name}' at:\n{share.url}\n\nOther devices on this network can connect using an FTP client.",
        )
        self.status.showMessage(f"FTP sharing '{share.share_name}' on port {share.port}", 4000)

    def _stop_ftp_share(self, path: str) -> None:
        share = self._ftp_shares.pop(path, None)
        if share is None:
            return
        share.stop()
        self._refresh_favorites_view()
        self.status.showMessage(f"Stopped FTP share '{share.share_name}'", 3000)

    def _show_file_system_context_menu(self, pos: QPoint) -> None:
        item = self.this_pc_view.itemAt(pos)
        if item is None:
            return

        path = item.data(0, Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        if isinstance(path, str) and path:
            menu.addAction("Browse", lambda target_path=path: self.navigate_to(target_path, record_history=True))
            menu.addAction("Add to Favorites", lambda target_path=path: self._add_favorite_with_feedback(target_path))
            menu.addAction("Search Files...", lambda target_path=path: self._search_files(target_path))
            self._add_unsubst_action(menu, path)
            self._add_unmount_drive_action(menu, path)
            self._add_pack_folder_action(menu, path)
            menu.addSeparator()
        self._add_show_hidden_action(menu)
        menu.exec(self.this_pc_view.viewport().mapToGlobal(pos))

    def _search_files(self, path: str) -> None:
        if not os.path.isdir(path):
            QMessageBox.warning(self, "Search Files", f"Folder not found or unavailable:\n{path}")
            return
        FileSearchDialog(
            path, self, self._open_file,
            lambda folder: self.navigate_to(folder, record_history=True),
        ).exec()

    def _add_unmount_drive_action(self, menu: QMenu, path: str) -> None:
        if (DriveReportWidget.is_removable_windows_volume(path)
                or DriveReportWidget.is_removable_macos_volume(path)
                or DriveReportWidget.linux_removable_device(path)):
            label = "Unmount Drive" if sys.platform == "darwin" else "Eject Drive"
            action = menu.addAction(label, lambda target_path=path: self._unmount_drive(target_path))
            action.setEnabled(self._disk_unmount_worker is None)

    def _unmount_drive(self, path: str) -> None:
        if self._disk_unmount_worker is not None:
            return
        if sys.platform == "win32":
            current = self.current_path().replace("\\", "/").casefold()
            root = path.replace("\\", "/").casefold()
            if current.rstrip("/") == root.rstrip("/") or current.startswith(root):
                self.navigate_to(str(Path.home()), record_history=True)
        elif sys.platform.startswith("linux"):
            current = os.path.normpath(self.current_path())
            root = os.path.normpath(path)
            if current == root or current.startswith(root.rstrip("/") + "/"):
                self.navigate_to(str(Path.home()), record_history=True)
        worker = _DiskUnmountWorker(path)
        worker.signals.completed.connect(self._on_disk_unmount_completed)
        self._disk_unmount_worker = worker
        self._disk_unmount_thread_pool.start(worker)

    def _on_disk_unmount_completed(self, result: object, success: bool) -> None:
        worker = self._disk_unmount_worker
        self._disk_unmount_worker = None
        title = "Unmount Drive" if sys.platform == "darwin" else "Eject Drive"
        if not success or worker is None:
            QMessageBox.warning(
                self,
                title,
                f"Could not {'unmount' if sys.platform == 'darwin' else 'eject'} the drive:\n"
                f"{worker.path if worker else ''}\n\n{result}",
            )
            return
        self.refresh()
        verb = "Unmounted" if sys.platform == "darwin" else "Ejected"
        path_name = (
            PureWindowsPath(worker.path).name or worker.path
            if sys.platform == "win32"
            else Path(worker.path).name or worker.path
        )
        self.status.showMessage(f"{verb} {path_name}", 3000)

    def _show_drive_report_context_menu(self, pos: QPoint) -> None:
        item = self.drive_report.table.itemAt(pos)
        if item is None:
            return
        _label, path = self.drive_report.drive_entries[item.row()]
        menu = QMenu(self)
        menu.addAction("Browse", lambda: self.navigate_to(path, record_history=True))
        self._add_unsubst_action(menu, path)
        self._add_unmount_drive_action(menu, path)
        self._add_pack_folder_action(menu, path)
        menu.exec(self.drive_report.table.viewport().mapToGlobal(pos))

    def _add_pack_folder_action(self, menu: QMenu, path: str) -> None:
        action = menu.addAction("Pack Folder...", lambda: self._pack_folder(path))
        action.setEnabled(self._pack_worker is None)

    def _pack_folder(self, source: str) -> None:
        if self._pack_worker is not None:
            QMessageBox.information(self, "Pack Folder", "A folder is already being packed.")
            return
        dialog = PackFolderDialog(source, self)
        if dialog.exec() != QDialog.Accepted:
            return
        archive_format = dialog.archive_format()
        executable = None
        if archive_format == "iso":
            executable = find_mkisofs() or self._settings.value("iso/mkisofs", "", type=str)
            if executable and not (os.path.isfile(executable) and os.access(executable, os.X_OK)):
                executable = None
            if not executable:
                QMessageBox.information(
                    self, "mkisofs required",
                    "ISO creation requires cdrtools/mkisofs.\n\n"
                    "macOS: brew install cdrtools\n"
                    "Linux: install your distribution's cdrtools/mkisofs package.\n"
                    "Windows: install a trusted Windows build of cdrtools.\n\n"
                    "Select the installed mkisofs executable to continue.",
                )
                executable, _filter = QFileDialog.getOpenFileName(self, "Locate mkisofs")
                if not executable:
                    return
                self._settings.setValue("iso/mkisofs", executable)
        worker = _PackWorker(source, dialog.destination(), archive_format, executable)
        progress = QProgressDialog("Packing folder... Keep the source connected and unchanged.", "", 0, 0, self)
        progress.setWindowTitle("Pack Folder")
        progress.setCancelButton(None)
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        worker.signals.completed.connect(self._on_pack_completed)
        self._pack_worker = worker
        self._pack_progress = progress
        progress.show()
        self._pack_thread_pool.start(worker)

    def _on_pack_completed(self, result: object, success: bool) -> None:
        self._pack_worker = None
        if self._pack_progress is not None:
            self._pack_progress.close()
            self._pack_progress = None
        if not success:
            QMessageBox.warning(self, "Pack Folder", str(result))
            return
        self.refresh()
        QMessageBox.information(self, "Folder Packed", f"Created:\n{result}")

    def _add_unsubst_action(self, menu: QMenu, path: str) -> None:
        root = path.replace("\\", "/").rstrip("/").upper()
        if len(root) != 2 or root[1] != ":":
            return
        letter = root[0]
        target = self.drive_report.substituted_drives.get(letter)
        if target is not None:
            menu.addAction("Unsubst...", lambda: self._unsubst_drive(letter, target))

    def _unsubst_drive(self, letter: str, target: str) -> None:
        answer = QMessageBox.question(
            self,
            "Unsubst...",
            f"Remove the mapping {letter}: to:\n{target}\n\nDrop content as well?\n\n"
            "Yes permanently deletes all files and subfolders in the original target folder "
            "before removing the mapping. The target folder itself is kept.\n"
            "No removes only the mapping. Cancel leaves everything unchanged.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.No,
        )
        if answer not in (QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No):
            return
        self._start_unsubst(letter, target, answer == QMessageBox.StandardButton.Yes)

    def _start_unsubst(self, letter: str, target: str | None, delete_contents: bool) -> None:
        if self._vfs_worker is not None or self._unsubst_worker is not None:
            QMessageBox.information(self, "Unsubst", "Wait for the current VFS operation to finish.")
            return
        worker = _VfsUnmountWorker(letter, target, delete_contents)
        label = "Deleting contents and removing mapping..." if delete_contents else "Removing mapping..."
        progress = QProgressDialog(f"{letter}: {label}", "", 0, 0, self)
        progress.setWindowTitle("Unsubst")
        progress.setCancelButton(None)
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        worker.signals.completed.connect(self._on_unsubst_completed)
        self._unsubst_worker = worker
        self._unsubst_progress = progress
        progress.show()
        self._vfs_thread_pool.start(worker)

    def _on_unsubst_completed(self, result: object, success: bool) -> None:
        worker = self._unsubst_worker
        self._unsubst_worker = None
        if self._unsubst_progress is not None:
            self._unsubst_progress.close()
            self._unsubst_progress = None
        if not success or worker is None:
            QMessageBox.warning(self, "Unsubst failed", str(result))
            return
        self._vfs_drives.pop(worker.drive_letter, None)
        self.show_this_pc()
        self.status.showMessage(f"Removed subst drive {worker.drive_letter}:", 3000)

    def _add_show_hidden_action(self, menu: QMenu) -> None:
        action = menu.addAction("Show Hidden")
        action.setCheckable(True)
        action.setChecked(self._show_hidden)
        action.toggled.connect(self._set_show_hidden)

    def _set_show_hidden(self, show_hidden: bool) -> None:
        if self._show_hidden == show_hidden:
            return

        expanded_paths: list[str] = []

        def collect_expanded_paths(item: QTreeWidgetItem) -> None:
            for child_index in range(item.childCount()):
                child = item.child(child_index)
                path = child.data(0, Qt.ItemDataRole.UserRole)
                if child.isExpanded() and isinstance(path, str) and path:
                    expanded_paths.append(path)
                collect_expanded_paths(child)

        collect_expanded_paths(self.this_pc_item)
        current_path = None if self._showing_this_pc else self.current_path()
        self._show_hidden = show_hidden
        self._refresh_machine_tree()
        for path in sorted(expanded_paths, key=lambda value: value.count(os.sep)):
            self._select_machine_path(path)

        if current_path is None:
            self.this_pc_view.setCurrentItem(self.this_pc_item)
        else:
            self._select_machine_path(current_path)
            self._apply_file_visibility(current_path)
            if self._view_mode == "thumbnail":
                self._populate_thumbnail_view(current_path)

        self.list_view.clearSelection()
        self.thumbnail_view.clearSelection()
        self._update_status()

    def _on_favorite_activated(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.UserRole)
        if not isinstance(path, str) or not path:
            return
        self._open_favorite(path)

    def _open_favorite(self, path: str) -> None:
        if path == self._SYSTEM_TRASH_FAVORITE:
            self._open_system_trash()
            return
        if not os.path.isdir(path):
            QMessageBox.warning(
                self,
                "Favorites",
                f"Folder not found:\n{path}",
            )
            return
        self.navigate_to(path, record_history=True)

    def _open_system_trash(self) -> None:
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(Path.home() / ".Trash")])
            elif sys.platform == "win32":
                subprocess.Popen(["explorer.exe", "shell:RecycleBinFolder"])
            elif not QDesktopServices.openUrl(QUrl(r"trash:///")):
                raise OSError("No desktop handler is available for the system Trash.")
        except OSError as error:
            QMessageBox.warning(self, "Recycle Bin", f"Could not open the system Trash:\n{error}")

    def _add_system_trash_favorite(self) -> None:
        if self._SYSTEM_TRASH_FAVORITE in self._favorite_paths:
            self.status.showMessage("Recycle Bin is already in Favorites", 1800)
            return
        self._favorite_paths.append(self._SYSTEM_TRASH_FAVORITE)
        self._save_favorite_paths()
        self._refresh_favorites_view()
        self.status.showMessage("Added Recycle Bin to Favorites", 1800)

    def _handle_favorites_drop(self, dropped_paths: list[str]) -> bool:
        added = False
        for path in dropped_paths:
            if self._add_favorite_path(path, persist=False):
                added = True

        if added:
            self._save_favorite_paths()
            self._refresh_favorites_view()
            self.status.showMessage("Added to Favorites", 1800)
        return added

    def _save_favorites_from_view_order(self) -> None:
        ordered_paths: list[str] = []
        for row in range(self.favorites_view.count()):
            item = self.favorites_view.item(row)
            if item is None:
                continue
            path = item.data(Qt.UserRole)
            if not isinstance(path, str) or not path:
                continue
            ordered_paths.append(path)

        if ordered_paths:
            self._favorite_paths = ordered_paths
            self._save_favorite_paths()

    def _default_favorite_paths(self) -> list[str]:
        home = Path.home()
        candidates = [
            home,
            home / "Desktop",
            home / "Downloads",
        ]
        defaults: list[str] = []
        for candidate in candidates:
            path = str(candidate)
            if os.path.isdir(path):
                defaults.append(path)
        return defaults

    def _load_favorite_paths(self) -> list[str]:
        if not self._settings.contains(self._FAVORITES_SETTINGS_KEY):
            return self._default_favorite_paths()

        stored_paths = self._settings.value(self._FAVORITES_SETTINGS_KEY, [])
        if isinstance(stored_paths, str):
            stored_paths = [stored_paths]
        if not isinstance(stored_paths, list):
            return []

        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_path in stored_paths:
            if not isinstance(raw_path, str):
                continue
            if raw_path == self._SYSTEM_TRASH_FAVORITE:
                if raw_path not in seen:
                    seen.add(raw_path)
                    cleaned.append(raw_path)
                continue
            normalized = os.path.abspath(os.path.expanduser(raw_path.strip()))
            if not normalized or not os.path.isdir(normalized):
                continue
            key = os.path.normcase(normalized)
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(normalized)
        return cleaned

    def _save_favorite_paths(self) -> None:
        self._settings.setValue(self._FAVORITES_SETTINGS_KEY, self._favorite_paths)

    def _refresh_favorites_view(self) -> None:
        self.favorites_view.clear()
        icon = self.fs_model.iconProvider().icon(QFileIconProvider.Folder)
        shared_icon = self._build_shared_folder_icon(icon)
        for path in self._favorite_paths:
            is_system_trash = path == self._SYSTEM_TRASH_FAVORITE
            label = "Recycle Bin" if is_system_trash else path
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, path)
            item.setToolTip(
                "Open the system Trash to restore or permanently remove items"
                if is_system_trash
                else path
            )
            if is_system_trash:
                item.setIcon(self.fs_model.iconProvider().icon(QFileIconProvider.Trashcan))
            else:
                item.setIcon(shared_icon if path in self._ftp_shares else icon)
            self.favorites_view.addItem(item)

    @staticmethod
    def _build_shared_folder_icon(base_icon: QIcon) -> QIcon:
        size = QSize(18, 16)
        pixmap = base_icon.pixmap(size)
        canvas = QPixmap(size)
        canvas.fill(Qt.transparent)

        painter = QPainter(canvas)
        painter.drawPixmap(0, 0, pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)

        # Small globe badge (top-right) marks a folder as FTP-shared.
        badge = QRectF(canvas.width() - 10, -1, 10, 10)
        painter.setPen(QPen(QColor("#1c5faa"), 1))
        painter.setBrush(QColor("#4da3ff"))
        painter.drawEllipse(badge)

        painter.setPen(QPen(QColor("#eaf4ff"), 1))
        painter.drawLine(
            QPointF(badge.left() + 1, badge.center().y()),
            QPointF(badge.right() - 1, badge.center().y()),
        )
        painter.drawEllipse(badge.adjusted(2.6, 0, -2.6, 0))
        painter.end()

        return QIcon(canvas)

    def _add_favorite_path(self, path: str, persist: bool = True) -> bool:
        normalized = os.path.abspath(os.path.expanduser(path.strip()))
        if not normalized or not os.path.isdir(normalized):
            return False

        key = os.path.normcase(normalized)
        for existing_path in self._favorite_paths:
            if os.path.normcase(existing_path) == key:
                return False

        self._favorite_paths.append(normalized)
        if persist:
            self._save_favorite_paths()
            self._refresh_favorites_view()
        return True

    def _add_favorite_with_feedback(self, path: str) -> None:
        if self._add_favorite_path(path):
            self.status.showMessage("Added to Favorites", 1800)
            return

        normalized = os.path.abspath(os.path.expanduser(path.strip()))
        if not normalized or not os.path.isdir(normalized):
            self.status.showMessage("Folder not available for Favorites", 2000)
            return

        self.status.showMessage("Already in Favorites", 1600)

    def _remove_favorite_path(self, path: str) -> None:
        self._stop_ftp_share(path)
        key = os.path.normcase(path)
        self._favorite_paths = [
            existing_path
            for existing_path in self._favorite_paths
            if os.path.normcase(existing_path) != key
        ]
        self._save_favorite_paths()
        self._refresh_favorites_view()

    def current_path(self) -> str:
        root_index = self.list_view.rootIndex()
        if not root_index.isValid():
            return str(Path.home())
        return self.fs_model.filePath(root_index)

    def _sync_address_bar(self, path: str | None = None) -> None:
        if path is not None:
            self.address_bar.setText(path)
        elif self._showing_this_pc:
            self.address_bar.setText(self._computer_name)
        else:
            self.address_bar.setText(self.current_path())

    @staticmethod
    def _is_windows_unc_path(path: str) -> bool:
        return os.name == "nt" and path.startswith("\\\\")

    def request_navigate(self, path: str, record_history: bool = False, defer_ms: int = 0) -> None:
        self._pending_navigation_token += 1
        self._pending_navigation_path = path
        self._pending_navigation_record_history = record_history

        if defer_ms > 0:
            self._pending_navigation_timer.start(defer_ms)
            return

        if self._pending_navigation_timer.isActive():
            self._pending_navigation_timer.stop()
        self._apply_pending_navigation()

    def _apply_pending_navigation(self) -> None:
        path = self._pending_navigation_path
        if path is None:
            return

        record_history = self._pending_navigation_record_history
        self._pending_navigation_path = None
        self._pending_navigation_record_history = False
        self.navigate_to(path, record_history=record_history)

    def navigate_to(self, path: str, record_history: bool = False) -> None:
        if path == self._THIS_PC_HISTORY_ENTRY:
            self.show_this_pc(record_history=record_history)
            return

        normalized = os.path.abspath(os.path.expanduser(path))
        if is_network_path(normalized):
            self._probe_network_path(normalized, record_history)
            return
        self._navigate_now(normalized, record_history)

    def _probe_network_path(self, path: str, record_history: bool) -> None:
        """Check a network folder off the UI thread so a dead share cannot freeze the window."""
        self._network_probe_token += 1
        token = self._network_probe_token
        if is_marked_unreachable(path):
            self._report_unreachable(path)
            return
        self.status.showMessage(f"Connecting to {path}...")

        def probe() -> None:
            try:
                reachable = os.path.isdir(path)
            except OSError:
                reachable = False
            self._network_probe_done.emit(token, path, record_history, reachable)

        threading.Thread(target=probe, daemon=True).start()
        QTimer.singleShot(NETWORK_PROBE_TIMEOUT_MS, lambda: self._on_network_probe_timeout(token, path))

    def _on_network_probe_done(self, token: int, path: str, record_history: bool, reachable: bool) -> None:
        if token != self._network_probe_token:
            return
        self._network_probe_token += 1
        self.status.clearMessage()
        if not reachable:
            mark_unreachable(path)
            self._report_unreachable(path)
            return
        clear_unreachable(path)
        self._navigate_now(path, record_history)

    def _on_network_probe_timeout(self, token: int, path: str) -> None:
        if token != self._network_probe_token:
            return
        self._network_probe_token += 1
        mark_unreachable(path)
        self._report_unreachable(path)

    def _report_unreachable(self, path: str) -> None:
        self.status.showMessage(f"Network location not reachable: {path}", 6000)
        QMessageBox.warning(
            self,
            "Network location not reachable",
            f"Could not reach:\n{path}\n\nCheck the connection and try again.",
        )

    def _navigate_now(self, normalized: str, record_history: bool) -> None:
        if self._is_app_bundle(normalized):
            QDesktopServices.openUrl(QUrl.fromLocalFile(normalized))
            return

        if (sys.platform == "win32"
                and DriveReportWidget.is_removable_windows_volume(Path(normalized).anchor)):
            self._rescan_directory(normalized)
        else:
            self.fs_model.setRootPath(normalized)
        root_index = self.fs_model.index(normalized)
        if not root_index.isValid():
            QMessageBox.warning(self, "Invalid path", f"Folder not found:\n{normalized}")
            return

        self._showing_this_pc = False
        self.view_mode_widget.setEnabled(True)
        self._select_machine_path(normalized)
        self.list_view.setRootIndex(root_index)
        self._watch_directory(normalized)
        self._apply_file_visibility(normalized)
        self._auto_resize_name_column()
        self._sync_address_bar(normalized)

        if self._view_mode == "thumbnail":
            self._populate_thumbnail_view(normalized)
            self.content_stack.setCurrentWidget(self.thumbnail_view)
        else:
            self.content_stack.setCurrentWidget(self.list_view)

        if record_history:
            self.navigation_history.record(normalized)
        self._update_nav_actions()
        self._update_status()
        self.git_overlays.refresh()

    def _watch_directory(self, path: str) -> None:
        if self._dir_watcher is None:
            return
        watched = self._dir_watcher.directories()
        if watched:
            self._dir_watcher.removePaths(watched)
        if not is_network_path(path):
            self._dir_watcher.addPath(path)

    def _rescan_current_directory(self) -> None:
        """Force the model to re-list the current folder (needed when Qt's own watcher is off)."""
        if self._dir_watcher is None or self._showing_this_pc:
            return
        self._rescan_directory(self.current_path())

    def _rescan_directory(self, current: str) -> None:
        # An always-empty folder keeps the round trip cheap (listing the parent can be slow).
        away = os.path.join(QDir.tempPath(), "RetroFile-rescan")
        os.makedirs(away, exist_ok=True)
        if os.path.normcase(os.path.abspath(away)) == os.path.normcase(os.path.abspath(current)):
            return
        # Switching the model root away marks the old root unpopulated, so switching back re-lists it.
        self.fs_model.setRootPath(away)
        self.fs_model.setRootPath(current)

    def _auto_resize_name_column(self) -> None:
        self.list_view.resizeColumnToContents(0)

    def _on_directory_loaded(self, path: str) -> None:
        """Called by QFileSystemModel once it finishes scanning a directory.

        Refreshes the list view root index so the view fills immediately after
        the model completes async directory scanning instead of appearing blank.
        """
        current = self.current_path()
        if os.path.normpath(path) == os.path.normpath(current):
            root_index = self.fs_model.index(current)
            self.list_view.setRootIndex(root_index)
            self._apply_file_visibility(current)
            self._auto_resize_name_column()
            self._update_status()

    def _on_file_rows_inserted(self, parent: QModelIndex, _first: int, _last: int) -> None:
        if not self._showing_this_pc and parent == self.list_view.rootIndex():
            self._apply_file_visibility(self.current_path())

    def _apply_file_visibility(self, path: str) -> None:
        root_index = self.list_view.rootIndex()
        if not root_index.isValid():
            return

        enumerated_names: set[str] | None = None
        if sys.platform == "win32" and not is_network_path(path):
            try:
                with os.scandir(path) as entries:
                    enumerated_names = {entry.name.casefold() for entry in entries}
            except OSError:
                pass

        for row in range(self.fs_model.rowCount(root_index)):
            index = self.fs_model.index(row, 0, root_index)
            name = self.fs_model.fileName(index)
            is_hidden = (
                enumerated_names is not None and name.casefold() not in enumerated_names
            ) or self._is_hidden_path(self.fs_model.filePath(index), name)
            is_hidden = is_hidden or not self._matches_file_filter(name)
            self.list_view.setRowHidden(row, root_index, is_hidden)

    def _is_hidden_path(self, path: str, name: str | None = None) -> bool:
        if self._show_hidden:
            return False
        entry_name = name if name is not None else os.path.basename(path)
        if sys.platform == "darwin" and os.path.normpath(os.path.dirname(path)) == "/":
            return entry_name.startswith(".")
        return QFileInfo(path).isHidden()

    def _matches_file_filter(self, name: str) -> bool:
        raw_filter = getattr(self, "_file_filter", "*")
        if not isinstance(raw_filter, str):
            raw_filter = "*"
        text = raw_filter.strip()
        if not text:
            return True

        try:
            patterns = shlex.split(text.replace(",", " ").replace(";", " "))
        except ValueError:
            patterns = text.replace(",", " ").replace(";", " ").split()
        if not patterns:
            return True

        for pattern in patterns:
            if pattern == "*.*":
                return True
            if os.name == "nt":
                if fnmatch.fnmatchcase(name.casefold(), pattern.casefold()):
                    return True
            elif fnmatch.fnmatchcase(name, pattern):
                return True
        return False

    def _on_filter_changed(self, text: str) -> None:
        self._file_filter = text.strip() or "*"
        if self._showing_this_pc:
            self._update_status()
            return
        current = self.current_path()
        self._apply_file_visibility(current)
        if self._view_mode == "thumbnail":
            self._populate_thumbnail_view(current)
        self._update_status()

    def _on_address_enter(self) -> None:
        entered = self.address_bar.text().strip()
        mount_root, _target_path = resolve_smb_mount_paths(entered)
        if mount_root is not None:
            self.connect_network_share(entered)
            return
        self.navigate_to(entered, record_history=True)

    def add_ssh_network_location(self) -> None:
        dialog = SshLocationDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return

        values = dialog.values()
        server = str(values["server"])
        port = int(values["port"])
        folder = str(values["folder"])
        username = str(values["username"])
        password = str(values["password"])

        process, mount_path, error = start_ssh_mount(
            server=server,
            port=port,
            folder=folder,
            username=username,
            password=password,
        )
        if error is not None or process is None:
            QMessageBox.warning(
                self,
                "Add SSH Network Location",
                error or "Could not start SSHFS.",
            )
            return

        self._ssh_mount_process = process
        self._ssh_mount_path = mount_path
        self._ssh_mount_poll_attempts = 0
        self.status.showMessage(
            "Connecting to SSH network location...",
            6000,
        )
        self._poll_for_ssh_mount(mount_path)

    def _poll_for_ssh_mount(self, mount_path: Path) -> None:
        if os.path.ismount(mount_path):
            self.network_panel.refresh_shares()
            self.navigate_to(str(mount_path), record_history=True)
            self.status.showMessage("SSH network location connected", 3000)
            return

        process = self._ssh_mount_process
        if process is not None and process.poll() is not None:
            QMessageBox.warning(
                self,
                "Add SSH Network Location",
                "SSHFS exited before the location was mounted. Check the server, credentials, and SSHFS installation.",
            )
            return

        self._ssh_mount_poll_attempts += 1
        if self._ssh_mount_poll_attempts >= 30:
            QMessageBox.warning(
                self,
                "Add SSH Network Location",
                "The SSH location was not mounted within 30 seconds.",
            )
            return

        QTimer.singleShot(1000, lambda: self._poll_for_ssh_mount(mount_path))

    def add_ftp_network_location(self) -> None:
        dialog = FtpLocationDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return

        values = dialog.values()
        server = str(values["server"])
        port = int(values["port"])
        folder = str(values["folder"])
        username = str(values["username"])
        password = str(values["password"])

        if is_local_host(server) and any(share.port == port for share in self._ftp_shares.values()):
            QMessageBox.warning(
                self,
                "Add FTP Network Location",
                "That address points to an FTP share this app is already serving.\n"
                "Open the shared folder directly from Favorites instead of mounting it over FTP.",
            )
            return

        process, mount_path, error = start_ftp_mount(
            server=server,
            port=port,
            folder=folder,
            username=username,
            password=password,
        )
        if error is not None or process is None:
            QMessageBox.warning(
                self,
                "Add FTP Network Location",
                error or "Could not start curlftpfs.",
            )
            return

        self._ftp_mount_process = process
        self._ftp_mount_path = mount_path
        self._ftp_mount_poll_attempts = 0
        self.status.showMessage(
            "Connecting to FTP network location...",
            6000,
        )
        self._poll_for_ftp_mount(mount_path)

    def _poll_for_ftp_mount(self, mount_path: Path) -> None:
        # os.path.ismount() can block indefinitely on a stuck FUSE mount (e.g. a
        # self-referential loopback share); check it on a daemon thread so a stall
        # there can never freeze the UI's Qt event loop.
        result_box: dict[str, bool] = {}

        def check_mounted() -> None:
            try:
                result_box["mounted"] = is_ftp_mount_ready(mount_path)
            except OSError:
                result_box["mounted"] = False
            result_box["done"] = True

        threading.Thread(target=check_mounted, daemon=True).start()
        self._await_ftp_mount_check(mount_path, result_box)

    def _await_ftp_mount_check(self, mount_path: Path, result_box: dict[str, bool]) -> None:
        if not result_box.get("done"):
            QTimer.singleShot(200, lambda: self._await_ftp_mount_check(mount_path, result_box))
            return

        if result_box.get("mounted"):
            self.network_panel.refresh_shares()
            self.navigate_to(str(mount_path), record_history=True)
            self.status.showMessage("FTP network location connected", 3000)
            return

        process = self._ftp_mount_process
        if process is not None and process.poll() is not None:
            detail = ftp_mount_error(process)
            tool_name = "rclone" if sys.platform == "win32" else "curlftpfs"
            message = f"{tool_name} exited before the location was mounted."
            if detail:
                message = f"{message}\n\n{detail}"
            QMessageBox.warning(
                self,
                "Add FTP Network Location",
                message,
            )
            return

        self._ftp_mount_poll_attempts += 1
        if self._ftp_mount_poll_attempts >= 30:
            QMessageBox.warning(
                self,
                "Add FTP Network Location",
                "The FTP location was not mounted within 30 seconds.",
            )
            return

        QTimer.singleShot(1000, lambda: self._poll_for_ftp_mount(mount_path))

    def connect_network_share(self, share_url: str | None = None) -> None:
        connection_credentials: tuple[str, str, bool] | None = None
        target_url = normalize_network_share_input((share_url or "").strip())
        if not target_url:
            dialog = WindowsShareDialog(self)
            if dialog.exec() != QDialog.Accepted:
                return
            values = dialog.values()
            server = values["server"].strip().strip("/\\")
            share = values["share"].strip().strip("/\\")
            folder = values["folder"].strip().strip("/\\")
            target_url = f"smb://{server}/{share}"
            if folder:
                folder = folder.replace("\\", "/")
                target_url = f"{target_url}/{folder}"
            username = values["username"]
            password = values["password"]
            domain = values["domain"]
            if username or password:
                if domain:
                    username = f"{domain}\\{username}" if username else domain
                connection_credentials = (username, password, False)
                if os.name != "nt":
                    userinfo = quote(username, safe="")
                    if password:
                        userinfo = f"{userinfo}:{quote(password, safe='')}"
                    parsed_target = urlparse(target_url)
                    target_url = urlunparse(
                        (
                            parsed_target.scheme,
                            f"{userinfo}@{parsed_target.netloc}",
                            parsed_target.path,
                            "",
                            "",
                            "",
                        )
                    )

        if not target_url:
            return

        mount_root, target_path = resolve_smb_mount_paths(target_url)
        if mount_root is None:
            QMessageBox.warning(
                self,
                "Add Network Location",
                "Invalid network location. Use smb://server/share or \\\\server\\share.",
            )
            return

        if os.path.isdir(target_path):
            self.network_panel.register_known_windows_share(mount_root)
            self._refresh_network_panel_with_retries()
            self.navigate_to(target_path, record_history=True)
            return

        if os.path.isdir(mount_root):
            self.network_panel.register_known_windows_share(mount_root)
            self._refresh_network_panel_with_retries()
            self.navigate_to(mount_root, record_history=True)
            return

        if os.name == "nt":
            self._connect_windows_unc_share(mount_root, target_path, connection_credentials)
            return

        if not mount_smb_share(target_url):
            QMessageBox.warning(
                self,
                    "Add Network Location",
                    "Could not initiate network connection. Check address and try again.",
            )
            return

        self.status.showMessage(
            "Connecting to network location. Complete login if prompted...",
            6000,
        )
        self._network_poll_attempts = 0
        self._poll_for_mounted_share(mount_root, target_path)

    def _edit_network_connection_parameters(self, mount_path: str, source_url: str) -> None:
        if os.name == "nt" and source_url.startswith("\\\\"):
            edited_path, ok = QInputDialog.getText(
                self,
                "Edit Connection Parameters",
                "Network share path (example: \\\\server\\share):",
                text=source_url,
            )
            if not ok:
                return
            edited_path = edited_path.strip()
            mount_root, target_path = resolve_smb_mount_paths(edited_path)
            if mount_root is None or target_path is None:
                QMessageBox.warning(
                    self,
                    "Edit Connection Parameters",
                    "Invalid UNC path. Use \\\\server\\share or \\\\server\\share\\folder.",
                )
                return

            if os.path.isdir(mount_path):
                unmount_share(mount_path)
            self.connect_network_share(edited_path)
            return

        parsed = urlparse(source_url)
        if parsed.scheme.lower() != "smb":
            QMessageBox.information(
                self,
                "Edit Connection Parameters",
                "Connection parameter editing is currently supported for SMB URLs and Windows UNC paths.",
            )
            return

        current_username = parsed.username or ""
        username, ok = QInputDialog.getText(
            self,
            "Edit Connection Parameters",
            "User name (leave empty to prompt at connect):",
            text=current_username,
        )
        if not ok:
            return
        username = username.strip()

        password, ok = QInputDialog.getText(
            self,
            "Edit Connection Parameters",
            "Password (optional):",
            QLineEdit.Password,
            "",
        )
        if not ok:
            return

        host = parsed.hostname or ""
        if not host or not parsed.path:
            QMessageBox.warning(
                self,
                "Edit Connection Parameters",
                "Cannot parse current SMB connection URL.",
            )
            return

        if username:
            userinfo = quote(username, safe="")
            if password:
                userinfo = f"{userinfo}:{quote(password, safe='')}"
            netloc = f"{userinfo}@{host}"
            if parsed.port:
                netloc = f"{netloc}:{parsed.port}"
        else:
            netloc = host
            if parsed.port:
                netloc = f"{netloc}:{parsed.port}"

        rebuilt_url = urlunparse(("smb", netloc, parsed.path, "", "", ""))

        if os.path.isdir(mount_path):
            unmount_share(mount_path)
        self.connect_network_share(rebuilt_url)

    def _poll_for_mounted_share(self, mount_root: str, target_path: str) -> None:
        if os.path.isdir(target_path):
            self.network_panel.register_known_windows_share(mount_root)
            self._refresh_network_panel_with_retries()
            self.navigate_to(target_path, record_history=True)
            return

        if os.path.isdir(mount_root):
            self.network_panel.register_known_windows_share(mount_root)
            self._refresh_network_panel_with_retries()
            self.navigate_to(mount_root, record_history=True)
            return

        self._network_poll_attempts += 1
        if self._network_poll_attempts > 20:
            QMessageBox.information(
                self,
                "Add Network Location",
                "Location was not mounted yet. If a login prompt is open, finish it and retry.\n\n"
                f"Expected mount path:\n{mount_root}",
            )
            return

        QTimer.singleShot(1000, lambda: self._poll_for_mounted_share(mount_root, target_path))

    @staticmethod
    def _split_unc_mount_root(path: str) -> tuple[str | None, str | None]:
        if not path.startswith("\\\\"):
            return None, None
        parts = [segment for segment in path.split("\\") if segment]
        if len(parts) < 2:
            return None, None
        return parts[0], parts[1]

    def _prompt_windows_credentials(self) -> tuple[str, str, bool] | None:
        username, ok = QInputDialog.getText(
            self,
            "Add Network Location",
            "User name (DOMAIN\\user, server\\user, or user):",
            text="",
        )
        if not ok:
            return None
        username = username.strip()

        password, ok = QInputDialog.getText(
            self,
            "Add Network Location",
            "Password (optional):",
            QLineEdit.Password,
            "",
        )
        if not ok:
            return None

        save_credentials = (
            QMessageBox.question(
                self,
                "Save Credentials",
                "Save credentials in Windows Credential Manager?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        )
        return username, password, save_credentials

    def _connect_windows_unc_share(
        self,
        mount_root: str,
        target_path: str,
        connection_credentials: tuple[str, str, bool] | None = None,
    ) -> None:
        creds = connection_credentials
        if creds is None:
            prompted = self._prompt_windows_credentials()
            if prompted is None:
                return
            creds = prompted
        username, password, save_credentials = creds

        host, _share = self._split_unc_mount_root(mount_root)
        if save_credentials and username and host:
            cmdkey_args = [
                "cmdkey",
                f"/add:{host}",
                f"/user:{username}",
                f"/pass:{password}",
            ]
            try:
                cmdkey_result = subprocess.run(
                    cmdkey_args,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
            except OSError as error:
                QMessageBox.warning(
                    self,
                        "Add Network Location",
                        f"Could not save credentials: {error}",
                )
                return
            if cmdkey_result.returncode != 0:
                detail = (cmdkey_result.stderr or cmdkey_result.stdout).strip() or "Unknown error"
                QMessageBox.warning(
                    self,
                        "Add Network Location",
                        f"Could not save credentials in Credential Manager:\n{detail}",
                )
                return

        net_use_args = ["net", "use", mount_root]
        if username:
            net_use_args.append(password)
            net_use_args.append(f"/user:{username}")
        elif password:
            net_use_args.append(password)
        net_use_args.append("/persistent:no")

        try:
            net_use_result = subprocess.run(
                net_use_args,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except OSError as error:
            QMessageBox.warning(
                self,
                    "Add Network Location",
                    f"Could not run net use: {error}",
            )
            return

        if net_use_result.returncode != 0:
            detail = (net_use_result.stderr or net_use_result.stdout).strip() or "Unknown error"
            QMessageBox.warning(
                self,
                    "Add Network Location",
                    f"Windows could not connect to the share:\n{detail}",
            )
            return

        if os.path.isdir(target_path):
            self._refresh_network_panel_with_retries()
            self.navigate_to(target_path, record_history=True)
            return

        if os.path.isdir(mount_root):
            self._refresh_network_panel_with_retries()
            self.navigate_to(mount_root, record_history=True)
            return

        QMessageBox.warning(
            self,
                "Add Network Location",
                "Share connected but path is still not accessible. Verify share path and permissions.",
        )

    def _refresh_network_panel_with_retries(self, retries: int = 4, delay_ms: int = 500) -> None:
        """Refresh network panel multiple times to absorb post-mount timing lag."""
        self.network_panel.refresh_shares()
        if retries <= 0:
            return
        QTimer.singleShot(
            delay_ms,
            lambda: self._refresh_network_panel_with_retries(retries - 1, delay_ms),
        )

    def focus_address_bar(self) -> None:
        self.address_bar.setFocus()
        self.address_bar.selectAll()

    def open_new_window(self) -> None:
        if self._open_new_window_callback is None:
            return
        self._open_new_window_callback(self.current_path())

    def go_back(self) -> None:
        target = self.navigation_history.go_back()
        if target is None:
            return
        self.navigate_to(target, record_history=False)

    def go_forward(self) -> None:
        target = self.navigation_history.go_forward()
        if target is None:
            return
        self.navigate_to(target, record_history=False)

    def go_up(self) -> None:
        if self._showing_this_pc:
            return
        current = Path(self.current_path())
        parent = current.parent
        if parent == current:
            return
        self.navigate_to(str(parent), record_history=True)

    def _update_nav_actions(self) -> None:
        self.back_action.setEnabled(self.navigation_history.can_go_back())
        self.forward_action.setEnabled(self.navigation_history.can_go_forward())

    def selected_indexes(self) -> list[QModelIndex]:
        if self._view_mode == "thumbnail":
            return []
        selection = self.list_view.selectionModel().selectedRows()
        return [
            index for index in selection
            if index.isValid() and not self.list_view.isRowHidden(index.row(), index.parent())
        ]

    def selected_paths(self) -> list[str]:
        if self._showing_this_pc:
            return []
        if self._view_mode == "thumbnail":
            selected_items = self.thumbnail_view.selectedItems()
            return [item.data(Qt.UserRole) for item in selected_items if item.data(Qt.UserRole)]
        return [self.fs_model.filePath(index) for index in self.selected_indexes()]

    def open_selected(self) -> None:
        paths = self.selected_paths()
        if not paths:
            return
        if self._view_mode == "thumbnail":
            self._defer_thumbnail_apply_after_interaction()
        path = paths[0]
        if self._is_app_bundle(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
            return
        if os.path.isdir(path):
            self.navigate_to(path, record_history=True)
        else:
            self._open_file(path)

    def _open_file(self, path: str) -> None:
        is_executable = os.path.isfile(path) and (
            os.access(path, os.X_OK)
            if os.name != "nt"
            else Path(path).suffix.lower() in {".com", ".exe"}
        )
        if is_executable:
            try:
                launch_environment = os.environ.copy()
                library_path = launch_environment.get("LD_LIBRARY_PATH")
                if library_path:
                    library_directories = [
                        directory
                        for directory in library_path.split(os.pathsep)
                        if not os.path.normpath(directory).startswith("/snap/core20/")
                        and os.path.normpath(directory) != "/snap/core20"
                    ]
                    if library_directories:
                        launch_environment["LD_LIBRARY_PATH"] = os.pathsep.join(
                            library_directories
                        )
                    else:
                        launch_environment.pop("LD_LIBRARY_PATH")
                subprocess.Popen(
                    [path], cwd=os.path.dirname(path) or None, env=launch_environment
                )
            except OSError as error:
                if sys.platform == "win32" and getattr(error, "winerror", None) == 740:
                    dialog = QMessageBox(self)
                    dialog.setWindowTitle("Administrator privileges required")
                    dialog.setText(
                        f"Running this program requires administrator privileges:\n{path}\n\n"
                        "Windows will ask for confirmation or an administrator password."
                    )
                    dialog.setIcon(QMessageBox.Icon.Warning)
                    dialog.setStandardButtons(QMessageBox.StandardButton.Cancel)
                    run_button = dialog.addButton(
                        "Run as admin", QMessageBox.ButtonRole.AcceptRole,
                    )
                    dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
                    dialog.exec()
                    if dialog.clickedButton() is run_button:
                        executable = os.path.abspath(path)
                        try:
                            os.startfile(executable, "runas", cwd=os.path.dirname(executable))
                        except OSError as launch_error:
                            if getattr(launch_error, "winerror", None) != 1223:
                                QMessageBox.critical(self, "Open failed", str(launch_error))
                elif error.errno == errno.ENOEXEC:
                    if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
                        QMessageBox.critical(self, "Open failed", f"Could not open:\n{path}")
                else:
                    QMessageBox.critical(self, "Open failed", str(error))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    @staticmethod
    def _is_app_bundle(path: str) -> bool:
        if sys.platform != "darwin":
            return False
        return os.path.isdir(path) and path.lower().endswith(".app")

    @staticmethod
    def _application_is_protected(path: str) -> bool:
        resolved = Path(path).resolve()
        if resolved == Path("/System") or Path("/System") in resolved.parents:
            return True
        flags = getattr(resolved.stat(), "st_flags", 0)
        protected_flags = (
            getattr(stat, "UF_IMMUTABLE", 0)
            | getattr(stat, "SF_IMMUTABLE", 0)
            | getattr(stat, "SF_RESTRICTED", 0)
        )
        return bool(flags & protected_flags)

    def _add_application_trash_action(self, menu: QMenu, path: str) -> None:
        if not self._is_app_bundle(path):
            return
        action = menu.addAction(
            "Move Application to Trash...", lambda: self._trash_application(path),
        )
        try:
            protected = self._application_is_protected(path)
        except OSError as error:
            action.setEnabled(False)
            action.setToolTip(f"Cannot inspect application: {error}")
            return
        action.setEnabled(not protected)
        if protected:
            action.setToolTip("Protected system applications cannot be removed.")

    def _trash_application(self, path: str) -> None:
        try:
            if not self._is_app_bundle(path):
                raise OSError("The selected application is no longer available.")
            if self._application_is_protected(path):
                raise OSError("Protected system applications cannot be removed.")
        except OSError as error:
            QMessageBox.warning(self, "Move Application to Trash", str(error))
            return
        dialog = DeleteConfirmDialog(
            f"Move application '{Path(path).name}' to the system Trash?\n\n{path}\n\n"
            "Quit the application before continuing.\n"
            "Preferences, caches, support files and user data will be retained.\n"
            "Apps with services, drivers or privileged helpers may require the "
            "vendor's uninstaller instead.",
            self, title="Move Application to Trash", accept_label="Move to Trash",
        )
        if dialog.exec() != QDialog.Accepted:
            return
        failures = move_items_to_trash([path])
        self.refresh()
        if failures:
            QMessageBox.warning(
                self, "Move Application to Trash",
                "Could not move the application to Trash. Quit it and check permissions.\n\n"
                + "\n".join(failures),
            )
        else:
            self.status.showMessage(f"Moved {Path(path).name} to Trash", 3000)

    def edit_selected(self) -> None:
        paths = self.selected_paths()
        if paths and not os.path.isdir(paths[0]):
            self._choose_edit_application(paths[0])

    def _recent_edit_applications(self, path: str) -> list[str]:
        extension = Path(path).suffix.casefold()
        if not extension:
            return []
        stored = self._settings.value(f"edit/applications/{extension}", "[]", type=str)
        try:
            applications = json.loads(stored)
            if (not isinstance(applications, list) or len(applications) > 3
                    or not all(isinstance(app, str) and app for app in applications)):
                raise ValueError("Invalid application list")
            return applications
        except (ValueError, TypeError) as error:
            QMessageBox.warning(self, "Edit", f"Could not read saved applications: {error}")
            return []

    def _add_edit_action(self, menu: QMenu, path: str) -> None:
        applications = self._recent_edit_applications(path)
        if not applications:
            menu.addAction("Edit", lambda: self._choose_edit_application(path))
            return

        edit_menu = QMenu("Edit", menu)
        menu.addMenu(edit_menu)
        for application in applications:
            name = Path(application).name
            if name.lower().endswith((".app", ".exe", ".lnk")):
                name = Path(name).stem
            action = edit_menu.addAction(
                name,
                lambda checked=False, app=application: self._launch_edit_application(path, app),
            )
            action.setToolTip(application)
        edit_menu.addSeparator()
        edit_menu.addAction("Other...", lambda: self._choose_edit_application(path))

    def _choose_edit_application(self, path: str) -> None:
        application = ""
        system = platform.system()
        if system == "Darwin":
            directory, file_filter = "/Applications", "Applications (*.app)"
        elif system == "Windows":
            dialog = ApplicationChooserDialog(ExplorerWindow._windows_path_executables, self)
            if dialog.exec() == QDialog.Accepted:
                self._launch_edit_application(path, dialog.selected_application())
            return
        else:
            directory, file_filter = "/usr/bin", "All files (*)"
        application, _ = QFileDialog.getOpenFileName(
            self, "Choose an application", directory, file_filter
        )
        if application:
            self._launch_edit_application(path, application)

    @staticmethod
    def _windows_path_executables() -> list[str]:
        executables: dict[str, str] = {}
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            directory = directory.strip().strip('"')
            if not directory:
                continue
            try:
                entries = os.listdir(directory)
            except (OSError, TypeError):
                continue
            for entry in entries:
                if not entry.lower().endswith(".exe"):
                    continue
                full_path = os.path.join(directory, entry)
                if not os.path.isfile(full_path):
                    continue
                if (not ExplorerWindow._is_windows_gui_executable(full_path)
                        and not ExplorerWindow._is_windows_app_alias(full_path)):
                    continue
                executables.setdefault(entry.casefold(), os.path.abspath(full_path))
        return sorted(executables.values(), key=lambda path: Path(path).name.casefold())

    _is_windows_gui_executable = staticmethod(is_windows_gui_executable)

    @staticmethod
    def _is_windows_app_alias(path: str) -> bool:
        windows_apps = os.environ.get("LOCALAPPDATA")
        if not windows_apps:
            return False
        alias_directory = os.path.normcase(
            os.path.abspath(os.path.join(windows_apps, "Microsoft", "WindowsApps"))
        )
        resolved_path = os.path.normcase(os.path.abspath(path))
        try:
            return os.path.commonpath((alias_directory, resolved_path)) == alias_directory
        except ValueError:
            return False

    def _launch_edit_application(self, path: str, application: str) -> None:
        try:
            system = platform.system()
            if system == "Darwin":
                subprocess.run(
                    ["open", "-a", application, path],
                    check=True, capture_output=True, text=True,
                )
            elif system == "Windows" and application.lower().endswith(".lnk"):
                launch_windows_shortcut(application, path.replace("/", "\\"))
            else:
                launch_path = path.replace("/", "\\") if system == "Windows" else path
                subprocess.Popen([application, launch_path])
        except subprocess.CalledProcessError as error:
            QMessageBox.critical(self, "Edit failed", error.stderr.strip() or str(error))
            return
        except OSError as error:
            QMessageBox.critical(self, "Edit failed", str(error))
            return

        extension = Path(path).suffix.casefold()
        if extension:
            recent = self._recent_edit_applications(path)
            recent = [item for item in recent if os.path.normcase(item) != os.path.normcase(application)]
            self._settings.setValue(
                f"edit/applications/{extension}", json.dumps([application, *recent][:3])
            )
            self._settings.sync()
            if self._settings.status() != QSettings.Status.NoError:
                QMessageBox.warning(self, "Edit", "Could not save recent applications.")

    def copy_selected(self) -> None:
        self._copy_paths(self.selected_paths())

    def _copy_file_path(self, path: str) -> None:
        self._clipboard_paths = []
        self._clipboard_mode = None
        QApplication.clipboard().setText(path)
        self.status.showMessage("Copied file path", 2500)

    def _copy_paths(self, paths: list[str]) -> None:
        if not paths:
            return
        self._clipboard_paths = paths
        self._clipboard_mode = "copy"
        mime_data = QMimeData()
        urls = [QUrl.fromLocalFile(path) for path in paths]
        mime_data.setUrls(urls)
        mime_data.setText("\n".join(paths))
        QApplication.clipboard().setMimeData(mime_data)
        self.status.showMessage(f"Copied {len(paths)} item(s)", 2500)

    def cut_selected(self) -> None:
        self._cut_paths(self.selected_paths())

    def _cut_paths(self, paths: list[str]) -> None:
        if not paths:
            return
        self._clipboard_paths = paths
        self._clipboard_mode = "cut"
        self.status.showMessage(f"Cut {len(paths)} item(s)", 2500)

    def paste_into_current(self, destination_path: str | None = None) -> None:
        if self._showing_this_pc:
            return
        if not self._clipboard_paths or self._clipboard_mode is None:
            return

        destination_dir = Path(destination_path or self.current_path())
        if not destination_dir.is_dir():
            return

        result = paste_items(self._clipboard_paths, self._clipboard_mode, destination_dir)
        self._clipboard_paths = result.clipboard_paths
        self._clipboard_mode = result.clipboard_mode

        self.refresh()

        if result.failures:
            QMessageBox.warning(
                self,
                "Paste",
                "Some items could not be pasted:\n" + "\n".join(result.failures),
            )

        if result.copied_count > 0:
            self.status.showMessage(f"Pasted {result.copied_count} copied item(s)", 2500)
        elif result.moved_count > 0:
            self.status.showMessage(f"Moved {result.moved_count} item(s)", 2500)

    def rename_selected(self) -> None:
        paths = self.selected_paths()
        if len(paths) != 1:
            return

        source = Path(paths[0])
        new_name, ok = QInputDialog.getText(self, "Rename", "New name:", text=source.name)
        if not ok or not new_name.strip():
            return
        try:
            rename_item(source, new_name.strip())
            self.refresh()
        except FileExistsError:
            QMessageBox.warning(self, "Rename", "An item with this name already exists.")
        except OSError as error:
            QMessageBox.critical(self, "Rename failed", str(error))

    def delete_selected(self) -> None:
        paths = self.selected_paths()
        if not paths:
            return

        move_to_trash = self._trash_mode_enabled
        if move_to_trash:
            dialog = DeleteConfirmDialog(
                build_trash_confirmation_message(paths),
                self,
                title="Move to Trash",
                accept_label="Move to Trash",
            )
        else:
            dialog = DeleteConfirmDialog(build_delete_confirmation_message(paths), self)
        if dialog.exec() != QDialog.Accepted:
            return

        failures = (
            move_items_to_trash(paths)
            if move_to_trash
            else delete_items(paths)
        )

        self.refresh()
        if failures:
            if move_to_trash:
                message = "Some items could not be moved to the system Trash:\n"
                title = "Move to Trash"
            else:
                message = "Some items could not be deleted:\n"
                title = "Delete"
            QMessageBox.warning(self, title, message + "\n".join(failures))
        elif move_to_trash:
            self.status.showMessage(f"Moved {len(paths)} item(s) to Trash", 3000)

    def new_folder(self) -> None:
        if self._showing_this_pc:
            return
        parent = Path(self.current_path())
        name, ok = QInputDialog.getText(self, "New Folder", "Folder name:", text="New Folder")
        if not ok or not name.strip():
            return
        try:
            create_folder(parent, name.strip())
            self.refresh()
        except OSError as error:
            QMessageBox.critical(self, "New Folder failed", str(error))

    def new_file(self) -> None:
        if self._showing_this_pc:
            return
        parent = Path(self.current_path())
        name, ok = QInputDialog.getText(self, "New File", "File name:")
        if not ok or not name.strip():
            return
        try:
            create_file(parent, name.strip())
            self.refresh()
        except OSError as error:
            QMessageBox.critical(self, "New File failed", str(error))

    def open_terminal(self) -> None:
        if self._showing_this_pc:
            return
        current_path = self.current_path()
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-a", "Terminal.app", current_path])
            elif sys.platform == "win32":
                windows_terminal = shutil.which("wt.exe")
                if windows_terminal:
                    subprocess.Popen(
                        [windows_terminal, "-d", current_path],
                        cwd=current_path,
                    )
                else:
                    subprocess.Popen(["cmd.exe"], cwd=current_path)
            elif sys.platform.startswith("linux"):
                terminal = next(
                    (
                        shutil.which(name)
                        for name in (
                            "x-terminal-emulator",
                            "gnome-terminal",
                            "konsole",
                            "xfce4-terminal",
                            "xterm",
                        )
                        if shutil.which(name)
                    ),
                    None,
                )
                if terminal is None:
                    raise FileNotFoundError("No supported terminal emulator was found.")
                subprocess.Popen([terminal], cwd=current_path)
            else:
                raise OSError(f"Opening a terminal is not supported on {sys.platform}.")
        except OSError as error:
            QMessageBox.critical(self, "Open Terminal failed", str(error))

    def refresh(self) -> None:
        self.drive_report.refresh_drives()
        self._refresh_machine_tree()
        if self._showing_this_pc:
            self._sync_address_bar()
            self._update_status()
            return

        self._rescan_current_directory()
        current = self.current_path()
        index = self.fs_model.index(current)
        self.list_view.setRootIndex(index)
        self._apply_file_visibility(current)
        self._auto_resize_name_column()
        self._select_machine_path(current)
        self._sync_address_bar(current)
        if self._view_mode == "thumbnail":
            self._populate_thumbnail_view(current)
        self._update_status()
        self.git_overlays.refresh()

    def _update_status(self) -> None:
        if self._showing_this_pc:
            self.status.showMessage(
                f"Drives: {self.drive_report.drive_count} | Double-click a drive to open it"
            )
            return

        if self._view_mode == "thumbnail":
            item_count = self.thumbnail_view.count()
        else:
            root_index = self.list_view.rootIndex()
            if not root_index.isValid():
                self.status.showMessage("Ready")
                return
            item_count = sum(
                not self.list_view.isRowHidden(row, root_index)
                for row in range(self.fs_model.rowCount(root_index))
            )

        selected_paths = self.selected_paths()

        selected_size = 0
        for path in selected_paths:
            if os.path.isfile(path):
                try:
                    selected_size += os.path.getsize(path)
                except OSError:
                    continue

        selected_info = f"Selected: {len(selected_paths)}"
        if selected_size:
            selected_info += f" ({self._format_size(selected_size)})"

        self.status.showMessage(f"Items: {item_count} | {selected_info}")

    @staticmethod
    def _format_size(size_bytes: int) -> str:
        units = ["B", "KB", "MB", "GB", "TB"]
        size = float(size_bytes)
        for unit in units:
            if size < 1024.0 or unit == units[-1]:
                if unit == "B":
                    return f"{int(size)} {unit}"
                return f"{size:.1f} {unit}"
            size /= 1024.0
        return f"{size_bytes} B"

    def _populate_thumbnail_view(self, path: str) -> None:
        self._thumbnail_render_token += 1
        token = self._thumbnail_render_token
        self._thumbnail_pending_items = []
        self._thumbnail_pending_index = 0
        self._thumbnail_path_to_item = {}
        self._thumbnail_workers = set()
        self._thumbnail_ready_previews = deque()
        self._thumbnail_apply_timer.stop()
        self._thumbnail_retry_timer.stop()
        self._thumbnail_ghost_paths = set()
        self._thumbnail_preview_attempts = {}
        self._thumbnail_inflight_paths = set()

        self.thumbnail_view.clear()
        self.thumbnail_view.setUpdatesEnabled(False)
        try:
            icon_provider = self.fs_model.iconProvider()
            ghost_icon = self._build_ghost_thumbnail_icon(self.thumbnail_view.iconSize())

            entries = [
                entry
                for entry in os.scandir(path)
                if not self._is_hidden_path(entry.path, entry.name)
                and self._matches_file_filter(entry.name)
            ]
            self._thumbnail_fast_mode = len(entries) > 120
            preview_paths: list[str] = []

            for entry in entries:
                entry_path = entry.path

                item = QListWidgetItem()
                item.setText(entry.name)
                item.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
                item.setIcon(ghost_icon)

                item.setData(Qt.UserRole, entry_path)
                self.thumbnail_view.addItem(item)
                self._thumbnail_path_to_item[entry_path] = item
                self._thumbnail_ghost_paths.add(entry_path)
                self._thumbnail_preview_attempts[entry_path] = 0

                if (
                    self.thumbnail_provider is not None
                    and self.thumbnail_provider.supports_background_preview(
                        entry_path,
                        allow_expensive_previews=not self._thumbnail_fast_mode,
                    )
                ):
                    preview_paths.append(entry_path)
                else:
                    self._thumbnail_pending_items.append((item, entry_path))

            preview_paths = self._order_thumbnail_paths_by_visibility(preview_paths)
            if self._thumbnail_pending_items:
                ordered_pending_paths = self._order_thumbnail_paths_by_visibility(
                    [entry_path for _, entry_path in self._thumbnail_pending_items]
                )
                pending_by_path = {
                    entry_path: (item, entry_path)
                    for item, entry_path in self._thumbnail_pending_items
                }
                self._thumbnail_pending_items = [
                    pending_by_path[entry_path]
                    for entry_path in ordered_pending_paths
                    if entry_path in pending_by_path
                ]

            # In very large folders, skip expensive video previews initially.
            if self._thumbnail_pending_items:
                QTimer.singleShot(0, lambda: self._process_thumbnail_batch(token))

            if self.thumbnail_provider is not None and preview_paths:
                self._start_thumbnail_preview_workers(token, preview_paths)

            if self._thumbnail_ghost_paths and not self._thumbnail_retry_timer.isActive():
                self._thumbnail_retry_timer.start(900)
        except OSError:
            pass
        finally:
            self.thumbnail_view.setUpdatesEnabled(True)

    def _start_thumbnail_preview_workers(self, token: int, paths: list[str]) -> None:
        if self.thumbnail_provider is None:
            return

        icon_size = self.thumbnail_view.iconSize()
        allow_expensive = not self._thumbnail_fast_mode
        for offset in range(0, len(paths), self._thumbnail_worker_chunk_size):
            chunk = paths[offset : offset + self._thumbnail_worker_chunk_size]
            for path in chunk:
                self._thumbnail_inflight_paths.add(path)
                self._thumbnail_preview_attempts[path] = self._thumbnail_preview_attempts.get(path, 0) + 1
            worker = _ThumbnailPreviewWorker(
                token=token,
                provider=self.thumbnail_provider,
                icon_size=icon_size,
                paths=chunk,
                allow_expensive_previews=allow_expensive,
            )
            worker.signals.previews_ready.connect(self._on_thumbnail_previews_ready)
            worker.signals.finished.connect(
                lambda finished_token, current_worker=worker: self._on_thumbnail_worker_finished(
                    finished_token,
                    current_worker,
                )
            )
            self._thumbnail_workers.add(worker)
            self._thumbnail_thread_pool.start(worker, -1)

    def _on_thumbnail_previews_ready(self, token: int, previews_obj: object) -> None:
        if token != self._thumbnail_render_token:
            return
        if self._view_mode != "thumbnail":
            return
        if not isinstance(previews_obj, list):
            return

        for preview_pair in previews_obj:
            if not isinstance(preview_pair, tuple) or len(preview_pair) != 2:
                continue
            path, preview_obj = preview_pair
            if not isinstance(path, str):
                continue
            self._thumbnail_inflight_paths.discard(path)

            if preview_obj is None:
                continue
            if not isinstance(preview_obj, QImage) or preview_obj.isNull():
                continue
            self._thumbnail_ready_previews.append((token, path, preview_obj))

        if not self._thumbnail_apply_timer.isActive():
            self._thumbnail_apply_timer.start(8)

    def _apply_ready_thumbnail_previews(self) -> None:
        if self._view_mode != "thumbnail":
            self._thumbnail_ready_previews = deque()
            return
        if self.thumbnail_provider is None:
            self._thumbnail_ready_previews = deque()
            return

        applied = 0
        self.thumbnail_view.setUpdatesEnabled(False)
        try:
            while self._thumbnail_ready_previews and applied < self._thumbnail_apply_batch_size:
                token, path, preview = self._thumbnail_ready_previews.popleft()
                if token != self._thumbnail_render_token:
                    continue

                item = self._thumbnail_path_to_item.get(path)
                if item is None or item.listWidget() is not self.thumbnail_view:
                    continue

                item.setIcon(
                    self.thumbnail_provider.icon_from_preview_image(
                        preview,
                        self.thumbnail_view.iconSize(),
                    )
                )
                self._thumbnail_ghost_paths.discard(path)
                self._thumbnail_preview_attempts.pop(path, None)
                applied += 1
        finally:
            self.thumbnail_view.setUpdatesEnabled(True)

        if self._thumbnail_ready_previews:
            # Keep yielding to user input (double-click/open/scroll) while
            # thumbnails continue rendering at lower priority.
            self._thumbnail_apply_timer.start(12)
            return

        if self._thumbnail_ghost_paths and not self._thumbnail_retry_timer.isActive():
            self._thumbnail_retry_timer.start(900)

    def _on_thumbnail_worker_finished(
        self,
        token: int,
        worker: _ThumbnailPreviewWorker,
    ) -> None:
        self._thumbnail_workers.discard(worker)
        if token != self._thumbnail_render_token:
            return
        if self._thumbnail_ghost_paths and not self._thumbnail_retry_timer.isActive():
            self._thumbnail_retry_timer.start(1200)

    def _process_thumbnail_batch(self, token: int) -> None:
        if token != self._thumbnail_render_token:
            return
        if self._view_mode != "thumbnail":
            return
        if self.thumbnail_provider is None:
            return

        start = self._thumbnail_pending_index
        end = min(start + self._thumbnail_batch_size, len(self._thumbnail_pending_items))
        icon_size = self.thumbnail_view.iconSize()

        self.thumbnail_view.setUpdatesEnabled(False)
        try:
            for index in range(start, end):
                item, entry_path = self._thumbnail_pending_items[index]
                if item.listWidget() is not self.thumbnail_view:
                    continue
                if self.thumbnail_provider is not None:
                    item.setIcon(
                        self.thumbnail_provider.icon_for_path(
                            entry_path,
                            icon_size,
                            allow_expensive_previews=not self._thumbnail_fast_mode,
                        )
                    )
                elif os.path.isdir(entry_path):
                    item.setIcon(self.fs_model.iconProvider().icon(QFileIconProvider.Folder))
                else:
                    item.setIcon(self.fs_model.iconProvider().icon(QFileIconProvider.File))
                self._thumbnail_ghost_paths.discard(entry_path)
                self._thumbnail_preview_attempts.pop(entry_path, None)
                self._thumbnail_inflight_paths.discard(entry_path)
        finally:
            self.thumbnail_view.setUpdatesEnabled(True)

        self._thumbnail_pending_index = end
        if self._thumbnail_pending_index < len(self._thumbnail_pending_items):
            QTimer.singleShot(10, lambda: self._process_thumbnail_batch(token))
            return

        self._thumbnail_pending_items = []
        self._thumbnail_pending_index = 0

    def _order_thumbnail_paths_by_visibility(self, paths: list[str]) -> list[str]:
        if not paths:
            return paths

        viewport = self.thumbnail_view.viewport()
        viewport_rect = viewport.rect()
        top_left_item = self.thumbnail_view.itemAt(4, 4)
        top_left_row = self.thumbnail_view.row(top_left_item) if top_left_item is not None else 0

        prioritized: list[tuple[int, int, str]] = []
        for path in paths:
            item = self._thumbnail_path_to_item.get(path)
            if item is None:
                continue

            rect = self.thumbnail_view.visualItemRect(item)
            if rect.isValid() and rect.intersects(viewport_rect):
                zone_rank = 0
            elif rect.isValid() and rect.top() < viewport_rect.top():
                zone_rank = 1
            else:
                zone_rank = 2

            row = self.thumbnail_view.row(item)
            distance = abs(row - top_left_row)
            prioritized.append((zone_rank, distance, path))

        if not prioritized:
            return paths

        prioritized.sort(key=lambda item: (item[0], item[1]))
        ordered = [path for _, _, path in prioritized]

        # Keep any unmapped paths at the end (defensive ordering fallback).
        mapped = set(ordered)
        for path in paths:
            if path not in mapped:
                ordered.append(path)
        return ordered

    def _retry_ghost_thumbnails(self) -> None:
        if self._view_mode != "thumbnail":
            return
        if self.thumbnail_provider is None:
            return
        if not self._thumbnail_ghost_paths:
            return

        allow_expensive = not self._thumbnail_fast_mode
        candidates: list[str] = []
        for path in list(self._thumbnail_ghost_paths):
            if path in self._thumbnail_inflight_paths:
                continue
            if path not in self._thumbnail_path_to_item:
                continue
            attempts = self._thumbnail_preview_attempts.get(path, 0)
            if attempts >= self._thumbnail_retry_max_attempts:
                item = self._thumbnail_path_to_item.get(path)
                if item is not None:
                    item.setIcon(self.thumbnail_provider._thumbnail_fallback_icon(
                        path, self.thumbnail_view.iconSize(),
                    ))
                self._thumbnail_ghost_paths.discard(path)
                self._thumbnail_preview_attempts.pop(path, None)
                continue
            if not self.thumbnail_provider.supports_background_preview(
                path,
                allow_expensive_previews=allow_expensive,
            ):
                continue
            candidates.append(path)
            if len(candidates) >= self._thumbnail_retry_batch_size:
                break

        if candidates:
            self._start_thumbnail_preview_workers(self._thumbnail_render_token, candidates)

        if self._thumbnail_ghost_paths:
            self._thumbnail_retry_timer.start(1400)

    def _build_ghost_thumbnail_icon(self, icon_size: QSize) -> QIcon:
        if self._thumbnail_ghost_icon is not None:
            cached_size = self._thumbnail_ghost_icon.actualSize(icon_size)
            if cached_size == icon_size:
                return self._thumbnail_ghost_icon

        canvas = QPixmap(icon_size)
        canvas.fill(Qt.transparent)

        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(180, 186, 197, 110))
        margin = max(6, int(min(icon_size.width(), icon_size.height()) * 0.08))
        painter.drawRoundedRect(
            margin,
            margin,
            icon_size.width() - (margin * 2),
            icon_size.height() - (margin * 2),
            10,
            10,
        )
        painter.end()

        self._thumbnail_ghost_icon = QIcon(canvas)
        return self._thumbnail_ghost_icon

    def _defer_thumbnail_apply_after_interaction(self, delay_ms: int = 260) -> None:
        if self._view_mode != "thumbnail":
            return
        self._thumbnail_apply_timer.stop()
        token = self._thumbnail_render_token

        def resume_apply() -> None:
            if token != self._thumbnail_render_token:
                return
            if self._view_mode != "thumbnail":
                return
            if self._thumbnail_ready_previews and not self._thumbnail_apply_timer.isActive():
                self._thumbnail_apply_timer.start(0)

        QTimer.singleShot(delay_ms, resume_apply)

    def _create_toolbar_button(self, action: QAction, tooltip: str, icon: QIcon) -> QToolButton:
        button = QToolButton(self)
        button.setDefaultAction(action)
        button.setToolTip(tooltip)
        button.setIcon(icon)
        button.setIconSize(QSize(16, 16))
        button.setToolButtonStyle(Qt.ToolButtonIconOnly)
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.NoFocus)
        button.setStyleSheet(
            """
            QToolButton {
                border: none;
                background: transparent;
                padding: 4px 6px;
                margin: 0;
                border-radius: 4px;
            }
            QToolButton:hover {
                background: rgba(116, 99, 58, 0.08);
            }
            QToolButton:pressed {
                background: rgba(112, 137, 185, 0.18);
            }
            """
        )
        return button

    def _create_view_mode_button(self, mode: str, tooltip: str, icon: QIcon) -> QToolButton:
        button = QToolButton(self)
        button.setToolTip(tooltip)
        button.setCheckable(True)
        button.setAutoExclusive(True)
        button.setIcon(icon)
        button.setIconSize(QSize(16, 16))
        button.setFocusPolicy(Qt.NoFocus)
        button.setStyleSheet(
            """
            QToolButton {
                border: none;
                background: transparent;
                padding: 4px 6px;
                margin: 0;
                border-radius: 4px;
            }
            QToolButton:checked {
                background: rgba(112, 137, 185, 0.18);
            }
            QToolButton:hover {
                background: rgba(116, 99, 58, 0.08);
            }
            """
        )
        button.clicked.connect(lambda checked, current_mode=mode: self.set_view_mode(current_mode))
        self.view_mode_group.addButton(button)
        return button

    @staticmethod
    def draw_refresh_icon(
        painter: QPainter,
        x: float = 0.0,
        y: float = 0.0,
        size: float = 18.0,
        color: QColor = QColor("#7A7A6E"),
    ) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pad = size * 0.18
        rect = QRectF(x + pad, y + pad, size - 2 * pad, size - 2 * pad)

        pen_width = max(1.6, size * 0.10)
        pen = QPen(color, pen_width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)

        # Arc
        start_deg = 135.0
        span_deg = 300.0
        path = QPainterPath()
        path.arcMoveTo(rect, start_deg)
        path.arcTo(rect, start_deg, span_deg)
        painter.drawPath(path)

        # Exact endpoint of the drawn arc
        tip = path.currentPosition()

        # Tangent from actual path geometry (near-end sample)
        p_prev = path.pointAtPercent(0.985)
        tx = tip.x() - p_prev.x()
        ty = tip.y() - p_prev.y()
        ln = math.hypot(tx, ty) or 1.0
        tx, ty = tx / ln, ty / ln

        # Build open arrowhead from tip
        back_x, back_y = -tx, -ty

        # Tuneables
        arm_len = size * 0.22 + 1.5
        arm_open_deg = 40.0
        arrow_rotation_deg = 25.0  # +clockwise / -counter-clockwise visual tweak

        def rot(vx: float, vy: float, ang: float) -> tuple[float, float]:
            c, s = math.cos(ang), math.sin(ang)
            return vx * c - vy * s, vx * s + vy * c

        # Apply global arrow rotation first
        r = math.radians(arrow_rotation_deg) 
        base_x, base_y = rot(back_x, back_y, r)

        # Then split into the two arms
        a = math.radians(arm_open_deg)
        d1x, d1y = rot(base_x, base_y, +a)
        d2x, d2y = rot(base_x, base_y, -a)

        p1 = QPointF(tip.x() + d1x * arm_len, tip.y() + d1y * arm_len)
        p2 = QPointF(tip.x() + d2x * arm_len, tip.y() + d2y * arm_len)

        # Arms join exactly at arc endpoint
        painter.drawLine(tip, p1)
        painter.drawLine(tip, p2)

        painter.restore()

    @staticmethod
    def _build_toolbar_action_icon(kind: str) -> QIcon:
        size = 20
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        icon_color = QColor("#898989")
        pen = QPen(icon_color, 1.8)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)

        if kind == "new_window":
            painter.setPen(QPen(QColor("#898989"), 1.8))
            painter.drawRoundedRect(2, 7, 10, 10, 2.5, 2.5)
            painter.setPen(QPen(QColor("#a88a1f"), 1))
            painter.setBrush(QColor("#f4ff5a"))
            star_points = QPolygon([
                QPoint(13, -2),
                QPoint(15, 4),
                QPoint(21, 4),
                QPoint(16, 7),
                QPoint(18, 14),
                QPoint(13, 10),
                QPoint(8, 14),
                QPoint(10, 7),
                QPoint(5, 4),
                QPoint(11, 4),
            ])
            painter.drawPolygon(star_points)
        elif kind == "back":
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#898989"))
            painter.drawPolygon(QPolygon([
                QPoint(11, 2),
                QPoint(5, 8),
                QPoint(11, 14),
                QPoint(11, 10),
                QPoint(15, 10),
                QPoint(15, 6),
                QPoint(11, 6),
            ]))
        elif kind == "forward":
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#898989"))
            painter.drawPolygon(QPolygon([
                QPoint(9, 2),
                QPoint(15, 8),
                QPoint(9, 14),
                QPoint(9, 10),
                QPoint(5, 10),
                QPoint(5, 6),
                QPoint(9, 6),
            ]))
        elif kind == "up":
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#898989"))
            painter.drawPolygon(QPolygon([
                QPoint(2, 11),
                QPoint(8, 5),
                QPoint(14, 11),
                QPoint(10, 11),
                QPoint(10, 15),
                QPoint(6, 15),
                QPoint(6, 11),
            ]))
        elif kind == "go":
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#898989"))
            painter.drawPolygon(QPolygon([
                QPoint(2, 8),
                QPoint(11, 8),
                QPoint(11, 5),
                QPoint(17, 10),
                QPoint(11, 15),
                QPoint(11, 12),
                QPoint(2, 12),
            ]))
        elif kind == "refresh":
            ExplorerWindow.draw_refresh_icon(painter)

        painter.end()
        return QIcon(pixmap)

    @staticmethod
    def _build_network_isolation_icon(isolated: bool) -> QIcon:
        pixmap = QPixmap(20, 20)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(
            QPen(
                QColor("#777777"),
                1.6,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(2, 7, 16, 8, 2, 2)
        painter.drawLine(6, 7, 6, 5)
        painter.drawLine(14, 7, 14, 5)
        painter.drawEllipse(5, 9, 3, 3)
        painter.drawEllipse(12, 9, 3, 3)
        painter.drawLine(8, 10, 12, 10)
        if isolated:
            painter.setPen(
                QPen(
                    QColor("#d32f2f"),
                    2.4,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(3, 17, 17, 3)
        painter.end()
        return QIcon(pixmap)

    @staticmethod
    def _build_trash_mode_icon(enabled: bool) -> QIcon:
        pixmap = QPixmap(20, 20)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(
            QPen(
                QColor("#777777"),
                1.6,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.setBrush(Qt.NoBrush)
        painter.drawLine(4, 5, 16, 5)
        painter.drawLine(8, 3, 12, 3)
        painter.drawLine(6, 6, 7, 17)
        painter.drawLine(14, 6, 13, 17)
        painter.drawLine(7, 17, 13, 17)
        painter.drawLine(9, 8, 9, 14)
        painter.drawLine(11, 8, 11, 14)
        if not enabled:
            painter.setPen(
                QPen(
                    QColor("#d32f2f"),
                    2.4,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(3, 17, 17, 3)
        painter.end()
        return QIcon(pixmap)

    @staticmethod
    def _build_view_mode_icon(mode: str) -> QIcon:
        pixmap = QPixmap(16, 16)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)

        if mode == "list":
            painter.setPen(QColor("#898989"))
            painter.setBrush(QColor("#898989"))
            for row_index in range(3):
                y = 3 + row_index * 4
                painter.drawEllipse(1, y, 2, 2)
                painter.drawRoundedRect(5, y, 9, 2, 1, 1)
        else:
            painter.setPen(QColor("#898989"))
            painter.setBrush(QColor("#898989"))
            cell_size = 5
            positions = [(1, 1), (9, 1), (1, 9), (9, 9)]
            for x, y in positions:
                painter.drawRect(x, y, cell_size, cell_size)

        painter.end()
        return QIcon(pixmap)

    def set_view_mode(self, mode: str) -> None:
        if mode not in {"list", "thumbnail"}:
            return

        if self._showing_this_pc:
            self._view_mode = mode
            self._update_view_mode_buttons()
            self._update_status()
            return

        if mode == self._view_mode:
            self._update_view_mode_buttons()
            return

        if mode == "thumbnail":
            self._view_mode = "thumbnail"
            self._populate_thumbnail_view(self.current_path())
            self.content_stack.setCurrentWidget(self.thumbnail_view)
        else:
            self._view_mode = "list"
            self.content_stack.setCurrentWidget(self.list_view)

        self._update_view_mode_buttons()
        self._update_status()

    def _update_view_mode_buttons(self) -> None:
        if hasattr(self, "list_view_button") and hasattr(self, "thumbnail_view_button"):
            self.list_view_button.setChecked(self._view_mode == "list")
            self.thumbnail_view_button.setChecked(self._view_mode == "thumbnail")

    def toggle_view_mode(self) -> None:
        target_mode = "thumbnail" if self._view_mode == "list" else "list"
        self.set_view_mode(target_mode)

def _set_application_icon(app: QApplication) -> None:
    if sys.platform == "win32":
        import ctypes

        set_app_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = [ctypes.c_wchar_p]
        set_app_id.restype = ctypes.c_long
        set_app_id("RetroFile.RetroFile")

    icon_root = Path(__file__).resolve().parents[1] / "resources" / "icons" / "application"
    if sys.platform == "linux":
        icon_path = icon_root / "png" / "application-256.png"
    else:
        icon_path = icon_root / "windows" / "application.ico"
    app.setWindowIcon(QIcon(str(icon_path)))


def run() -> None:
    app = QApplication([])
    _set_application_icon(app)
    instance_lock = QLockFile(
        str(Path(QDir.tempPath()) / "RetroFile.instance.lock")
    )
    if not instance_lock.tryLock(0):
        return

    app.setApplicationName("RetroFile")
    app.setStyle("Fusion")
    app.setStyleSheet(xp_stylesheet())

    class _WindowManager(QObject):
        def __init__(self) -> None:
            super().__init__()
            self._windows: list[ExplorerWindow] = []

        def create_window(self, start_path: str | None = None) -> ExplorerWindow:
            window = ExplorerWindow(
                open_new_window_callback=self.create_window,
                initial_path=start_path,
            )
            self._windows.append(window)
            window.destroyed.connect(lambda *_: self._on_window_destroyed(window))

            window.show()
            window.raise_()
            window.activateWindow()
            return window

        def _on_window_destroyed(self, window: ExplorerWindow) -> None:
            if window in self._windows:
                self._windows.remove(window)

        def stop_all_ftp_shares(self) -> None:
            for window in list(self._windows):
                for share in list(window._ftp_shares.values()):
                    share.stop()
                window._ftp_shares.clear()

    window_manager = _WindowManager()
    first_window = window_manager.create_window()
    if getattr(sys, "frozen", False):
        from .release_updates import ReleaseNotifier

        release_notifier = ReleaseNotifier(first_window)
        QTimer.singleShot(2000, release_notifier.start)
    app.aboutToQuit.connect(window_manager.stop_all_ftp_shares)
    app.exec()
