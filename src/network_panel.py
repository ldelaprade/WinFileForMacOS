from __future__ import annotations

import json
import os
import re
import shutil
import sys
import subprocess
import threading
import time
import shlex
from collections import deque
from collections.abc import Callable
from urllib.parse import unquote, urlparse

try:
    import psutil
except ImportError:
    psutil = None

from PySide6.QtCore import QMimeData, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPen
from PySide6.QtWidgets import QApplication, QMenu, QStyle, QTreeWidget, QTreeWidgetItem, QWidget, QFileIconProvider, QMessageBox

from .ui_theme import XPIconProvider
from .ssh_mount import unmount_ssh_path
from .ftp_mount import active_windows_ftp_mounts, is_windows_ftp_mount, unmount_ftp_path


_WINDOWS_KNOWN_SHARES_KEY = "network/known_windows_shares"
_REMOTE_CONTROL_TARGETS_KEY = "network/remote_control_targets"
_REMOTE_CONTROL_PROTOCOLS = {
    "screen_sharing": "Mac Screen Sharing",
    "vnc": "VNC",
    "rdp": "Microsoft Remote Desktop",
    "rustdesk": "RustDesk",
}
NETWORK_PROBE_TIMEOUT_MS = 3000
_UNREACHABLE_SECONDS = 30.0
_unreachable_until: dict[str, float] = {}
_posix_network_mounts: list[str] = []


def _parse_macos_network_services(output: str) -> list[str]:
    services: list[str] = []
    for line in output.splitlines():
        service = line.strip()
        if (
            service
            and not service.startswith("*")
            and not service.lower().startswith("an ")
            and not service.lower().startswith("you ")
        ):
            services.append(service)
    return services


def isolate_machine_network() -> tuple[bool, list[str], str]:
    """Disable active network services and return the services that were enabled."""
    if sys.platform == "darwin":
        try:
            listed = subprocess.run(
                ["networksetup", "-listallnetworkservices"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if listed.returncode != 0:
                return False, [], listed.stderr.strip() or "Could not list network services."

            enabled_services: list[str] = []
            for service in _parse_macos_network_services(listed.stdout):
                state = subprocess.run(
                    ["networksetup", "-getnetworkserviceenabled", service],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                if state.returncode == 0 and state.stdout.strip().lower() == "enabled":
                    enabled_services.append(service)

            if not enabled_services:
                return True, [], ""

            commands = [
                f"/usr/sbin/networksetup -setnetworkserviceenabled {shlex.quote(service)} off"
                for service in enabled_services
            ]
            script = (
                "do shell script "
                + json.dumps(" && ".join(commands))
                + " with administrator privileges"
            )
            result = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if result.returncode != 0:
                error = result.stderr.strip() or "Administrator authorization was cancelled."
                return False, [], error
            return True, enabled_services, ""
        except (OSError, subprocess.SubprocessError) as error:
            return False, [], str(error)

    if sys.platform == "win32":
        try:
            listed = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-Command",
                    "Get-NetAdapter | "
                    "Where-Object { $_.Status -eq 'Up' -and $_.HardwareInterface } "
                    "| Select-Object -ExpandProperty Name",
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            enabled_services = [
                line.strip()
                for line in listed.stdout.splitlines()
                if line.strip()
            ]
            if listed.returncode != 0:
                return False, [], listed.stderr.strip() or "Could not list network adapters."

            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-Command",
                    "Get-NetAdapter | "
                    "Where-Object { $_.Status -eq 'Up' -and $_.HardwareInterface } "
                    "| ForEach-Object { "
                    "Start-Process netsh.exe "
                    "-ArgumentList \"interface set interface `\"$($_.Name)`\" admin=disable\" "
                    "-Verb RunAs -WindowStyle Hidden -Wait "
                    "}",
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if result.returncode != 0:
                return False, [], result.stderr.strip() or "Could not disable network adapters."
            return True, enabled_services, ""
        except (OSError, subprocess.SubprocessError) as error:
            return False, [], str(error)

    if shutil.which("nmcli"):
        try:
            result = subprocess.run(
                ["pkexec", "nmcli", "networking", "off"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if result.returncode == 0:
                return True, [], ""
            return False, [], result.stderr.strip() or "Could not disable networking."
        except (OSError, subprocess.SubprocessError) as error:
            return False, [], str(error)

    return False, [], "Network isolation is not supported on this Linux configuration."


def restore_machine_network(enabled_services: list[str]) -> tuple[bool, str]:
    """Restore network connectivity after machine isolation."""
    if sys.platform == "darwin":
        if not enabled_services:
            return True, ""
        try:
            commands = [
                f"/usr/sbin/networksetup -setnetworkserviceenabled {shlex.quote(service)} on"
                for service in enabled_services
            ]
            script = (
                "do shell script "
                + json.dumps(" && ".join(commands))
                + " with administrator privileges"
            )
            result = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if result.returncode != 0:
                error = result.stderr.strip() or "Administrator authorization was cancelled."
                return False, error
            return True, ""
        except (OSError, subprocess.SubprocessError) as error:
            return False, str(error)

    if sys.platform == "win32":
        try:
            if enabled_services:
                commands = "; ".join(
                    "Start-Process netsh.exe "
                    f"-ArgumentList 'interface set interface \"{service}\" admin=enable' "
                    "-Verb RunAs -WindowStyle Hidden -Wait"
                    for service in enabled_services
                )
                result = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-Command", commands],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
            else:
                result = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-Command",
                        "Get-NetAdapter | Where-Object { $_.HardwareInterface } "
                        "| ForEach-Object { netsh interface set interface "
                        "\"$($_.Name)\" admin=enable }",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
            if result.returncode != 0:
                return False, result.stderr.strip() or "Could not restore network adapters."
            return True, ""
        except (OSError, subprocess.SubprocessError) as error:
            return False, str(error)

    if shutil.which("nmcli"):
        try:
            result = subprocess.run(
                ["pkexec", "nmcli", "networking", "on"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if result.returncode == 0:
                return True, ""
            return False, result.stderr.strip() or "Could not restore networking."
        except (OSError, subprocess.SubprocessError) as error:
            return False, str(error)

    return False, "Network restoration is not supported on this Linux configuration."


class NetworkTrafficWidget(QWidget):
    """Compact rolling graph of received and transmitted network bytes."""

    _DOWNLOAD_COLOR = "#2f80ed"
    _UPLOAD_COLOR = "#2e8b57"

    @staticmethod
    def _is_loopback_interface(name: str) -> bool:
        normalized = name.strip().lower()
        return (
            normalized == "lo"
            or normalized.startswith("lo")
            or "loopback" in normalized
        )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(18)
        self.setFixedWidth(140)
        self._samples: deque[tuple[int, int]] = deque(maxlen=40)
        self._previous: tuple[int, int] | None = None
        self._download_bps = 0
        self._upload_bps = 0
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._sample)
        self._timer.start()
        self._sample()

    @staticmethod
    def _network_totals() -> tuple[int, int] | None:
        if psutil is None:
            return None
        counters = psutil.net_io_counters(pernic=True)
        received = 0
        sent = 0
        for name, counter in counters.items():
            if NetworkTrafficWidget._is_loopback_interface(name):
                continue
            received += int(counter.bytes_recv)
            sent += int(counter.bytes_sent)
        return received, sent

    def _sample(self) -> None:
        totals = self._network_totals()
        if totals is None:
            self._previous = None
            self._download_bps = 0
            self._upload_bps = 0
            self._samples.append((0, 0))
        elif self._previous is None:
            self._previous = totals
            self._download_bps = 0
            self._upload_bps = 0
            self._samples.append((0, 0))
        else:
            downloaded = max(0, totals[0] - self._previous[0])
            uploaded = max(0, totals[1] - self._previous[1])
            self._previous = totals
            self._download_bps = downloaded
            self._upload_bps = uploaded
            self._samples.append((downloaded, uploaded))
        self.setToolTip(
            "<html>Network traffic<br>"
            f'<span style="color: {self._DOWNLOAD_COLOR}">Download:</span> '
            f"{self._format_bytes(self._download_bps)} /s<br>"
            f'<span style="color: {self._UPLOAD_COLOR}">Upload:</span> '
            f"{self._format_bytes(self._upload_bps)} /s</html>"
        )
        self.update()

    @staticmethod
    def _format_bytes(value: int) -> str:
        units = ("B", "KB", "MB", "GB", "TB")
        amount = float(max(0, value))
        unit_index = 0
        while amount >= 1024.0 and unit_index < len(units) - 1:
            amount /= 1024.0
            unit_index += 1
        if unit_index == 0:
            return f"{int(amount)} {units[unit_index]}"
        return f"{amount:.1f} {units[unit_index]}"

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, False)
        width = self.width()
        height = self.height()

        painter.fillRect(self.rect(), QColor("#fffdf3"))
        painter.setPen(QPen(QColor("#b8ad8a"), 1))
        painter.drawRect(0, 0, width - 1, height - 1)

        if len(self._samples) < 2:
            painter.end()
            return

        peak = max(
            1024,
            *(value for sample in self._samples for value in sample),
        )
        graph_width = width - 2
        graph_height = height - 4
        step = graph_width / max(1, len(self._samples) - 1)

        painter.setPen(QPen(QColor("#d8d0b2"), 1))
        painter.drawLine(1, height // 2, width - 2, height // 2)

        download_points: list[tuple[float, float]] = []
        upload_points: list[tuple[float, float]] = []
        for index, (downloaded, uploaded) in enumerate(self._samples):
            x = 1 + index * step
            download_y = height - 2 - (downloaded / peak) * graph_height
            upload_y = height - 2 - (uploaded / peak) * graph_height
            download_points.append((x, download_y))
            upload_points.append((x, upload_y))

        painter.setPen(QPen(QColor(self._DOWNLOAD_COLOR), 1))
        for index in range(1, len(download_points)):
            x1, y1 = download_points[index - 1]
            x2, y2 = download_points[index]
            painter.drawLine(round(x1), round(y1), round(x2), round(y2))

        painter.setPen(QPen(QColor(self._UPLOAD_COLOR), 1))
        for index in range(1, len(upload_points)):
            x1, y1 = upload_points[index - 1]
            x2, y2 = upload_points[index]
            painter.drawLine(round(x1), round(y1), round(x2), round(y2))
        painter.end()


def is_network_path(path: str) -> bool:
    """True for UNC paths, mapped network drives and known network mounts (no I/O on the share)."""
    if not path:
        return False
    if os.name == "nt":
        if path.startswith(("\\\\", "//")):
            return True
        drive = os.path.splitdrive(path)[0]
        if len(drive) != 2 or drive[1] != ":":
            return False
        import ctypes

        return ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\") == 4  # DRIVE_REMOTE
    return network_root(path) is not None


def network_root(path: str) -> str | None:
    """Share identity used to remember unreachable locations."""
    if os.name == "nt":
        normalized = path.replace("/", "\\")
        if normalized.startswith("\\\\"):
            parts = [segment for segment in normalized.split("\\") if segment]
            return ("\\\\" + "\\".join(parts[:2])).lower() if parts else None
        drive = os.path.splitdrive(normalized)[0]
        return drive.upper() or None
    absolute = os.path.abspath(path)
    for mount in _posix_network_mounts:
        if absolute == mount or absolute.startswith(mount.rstrip("/") + "/"):
            return mount
    return None


def mark_unreachable(path: str) -> None:
    root = network_root(path)
    if root:
        _unreachable_until[root] = time.monotonic() + _UNREACHABLE_SECONDS


def clear_unreachable(path: str) -> None:
    root = network_root(path)
    if root:
        _unreachable_until.pop(root, None)


def is_marked_unreachable(path: str) -> bool:
    root = network_root(path)
    return bool(root) and _unreachable_until.get(root, 0.0) > time.monotonic()


def get_mounted_network_shares() -> list[tuple[str, str, str]]:
    """Return (display_name, mount_path, source_url) for each mounted network share."""
    if os.name == "nt":
        return _get_windows_network_shares()

    try:
        result = subprocess.run(
            ["mount"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except OSError:
        return []

    shares: list[tuple[str, str, str]] = []
    for line in result.stdout.splitlines():
        if " on " not in line:
            continue
        lower = line.lower()
        if not any(
            t in lower
            for t in ("smbfs", "nfs", "afpfs", "cifs", "webdav", "fuse", "sshfs", "curlftpfs", "ftp")
        ):
            continue
        source, rest = line.split(" on ", 1)
        mount_path = rest.strip().split(" ")[0]
        source_url = _mounted_source_to_url(source.strip(), lower)
        display = _network_share_display_name(mount_path, source_url)
        shares.append((display, mount_path, source_url))
    _posix_network_mounts[:] = [os.path.abspath(mount) for _d, mount, _s in shares]
    return shares


def normalize_network_share_input(raw_input: str) -> str:
    """Normalize SMB/UNC text input, especially permissive Windows SMB variants."""
    raw = raw_input.strip()
    if not raw:
        return raw

    if os.name != "nt":
        return raw

    # Accept user input like smb:\\host\share or smb://host/share by converting to UNC.
    if raw.lower().startswith("smb:"):
        rest = raw[4:].lstrip("/\\")
        if not rest:
            return raw
        parts = [segment for segment in re.split(r"[\\/]+", rest) if segment]
        if len(parts) >= 2:
            host = parts[0]
            share_name = parts[1]
            unc = f"\\\\{host}\\{share_name}"
            if len(parts) > 2:
                suffix = "\\".join(parts[2:])
                unc = f"{unc}\\{suffix}"
            return unc
        return raw

    if raw.startswith("\\\\"):
        parts = [segment for segment in re.split(r"[\\/]+", raw) if segment]
        if len(parts) >= 2:
            unc = f"\\\\{parts[0]}\\{parts[1]}"
            if len(parts) > 2:
                suffix = "\\".join(parts[2:])
                unc = f"{unc}\\{suffix}"
            return unc
    return raw


def _get_windows_network_shares() -> list[tuple[str, str, str]]:
    """Return Windows mapped volumes, additional `net use` shares, and rclone FTP mounts."""
    shares: list[tuple[str, str, str]] = []
    seen_paths: set[str] = set()

    for mount_path, source_url in active_windows_ftp_mounts():
        display = _network_share_display_name(mount_path, source_url)
        shares.append((display, mount_path, source_url))
        seen_paths.add(mount_path.lower())

    for root_path, remote_path in _windows_mapped_network_drives():
        normalized = remote_path.lower()
        if normalized in seen_paths:
            continue
        seen_paths.add(normalized)
        parts = [segment for segment in remote_path.split("\\") if segment]
        display = parts[1] if len(parts) >= 2 else remote_path
        shares.append((display, root_path, remote_path))

    try:
        result = subprocess.run(
            ["net", "use"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except OSError:
        return shares

    if result.returncode != 0:
        return shares

    # Example lines include mapped and unmapped entries, e.g.:
    # OK           Z:        \\server\share          Microsoft Windows Network
    # OK                     \\server\share          Microsoft Windows Network
    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("-"):
            continue
        if "\\\\" not in line:
            continue
        if "command completed" in line.lower():
            continue

        match = re.search(r"(\\\\[^\s]+)", line)
        if match is None:
            continue
        remote_path = match.group(1).rstrip("\\")
        if not remote_path:
            continue

        normalized = remote_path.lower()
        if normalized in seen_paths:
            continue
        seen_paths.add(normalized)

        parts = [segment for segment in remote_path.split("\\") if segment]
        display = parts[1] if len(parts) >= 2 else remote_path
        local_match = re.search(r"\b[A-Za-z]:\s*$", line[:match.start()])
        mount_path = local_match.group(0).strip() + "/" if local_match else remote_path
        shares.append((display, mount_path, remote_path))

    return shares


def _windows_mapped_network_drives() -> list[tuple[str, str]]:
    """Return (root_path, unc) for mapped drive letters without contacting the servers."""
    import ctypes

    drive_remote = 4
    error_connection_unavail = 1201
    kernel32 = ctypes.windll.kernel32
    try:
        mpr = ctypes.windll.mpr
    except OSError:
        return []
    mask = kernel32.GetLogicalDrives()
    drives: list[tuple[str, str]] = []
    for index in range(26):
        if not mask & (1 << index):
            continue
        letter = chr(ord("A") + index)
        if kernel32.GetDriveTypeW(f"{letter}:\\") != drive_remote:
            continue
        buffer = ctypes.create_unicode_buffer(1024)
        length = ctypes.c_ulong(len(buffer))
        result = mpr.WNetGetConnectionW(f"{letter}:", buffer, ctypes.byref(length))
        if result not in (0, error_connection_unavail):
            continue
        remote_path = buffer.value.rstrip("\\")
        if remote_path.startswith("\\\\") and not remote_path.startswith("\\\\?\\"):
            drives.append((f"{letter}:/", remote_path))
    return drives


def _mounted_source_to_url(source: str, lower_mount_line: str) -> str:
    if "curlftpfs" in lower_mount_line or source.lower().startswith("curlftpfs#"):
        ftp_source = source.split("#", 1)[-1]
        return ftp_source if "://" in ftp_source else f"ftp://{ftp_source}"

    if "fuse" in lower_mount_line or "sshfs" in lower_mount_line:
        return f"ssh://{source}"

    if "smbfs" in lower_mount_line or "cifs" in lower_mount_line:
        # macOS often reports SMB source as //user@host/share.
        smb_source = source[2:] if source.startswith("//") else source
        if "@" in smb_source:
            smb_source = smb_source.split("@", 1)[1]
        return f"smb://{smb_source}"

    if "nfs" in lower_mount_line:
        # Typical source format: host:/export/path
        if ":" in source:
            host, export_path = source.split(":", 1)
            if export_path.startswith("/"):
                return f"nfs://{host}{export_path}"
        return f"nfs://{source}"

    if "afpfs" in lower_mount_line:
        afp_source = source[2:] if source.startswith("//") else source
        if "@" in afp_source:
            afp_source = afp_source.split("@", 1)[1]
        return f"afp://{afp_source}"

    if "webdav" in lower_mount_line:
        return source

    return source


def _network_share_display_name(mount_path: str, source_url: str) -> str:
    parsed = urlparse(source_url)
    if parsed.scheme in {"ftp", "ftps"} and parsed.hostname:
        location = parsed.hostname
        if parsed.port and parsed.port != 21:
            location = f"{location}:{parsed.port}"
        folder = unquote(parsed.path).strip("/")
        return f"FTP: {location}/{folder}" if folder else f"FTP: {location}"
    return mount_path.rsplit("/", 1)[-1] or mount_path


def mount_smb_share(smb_url: str) -> bool:
    """Trigger macOS to mount an SMB share via AppleScript — no Finder window."""
    applescript_url = smb_url.replace("\\", "\\\\").replace('"', '\\"')
    try:
        subprocess.Popen(
            ["osascript", "-e", f'mount volume "{applescript_url}"'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except OSError:
        return False


def unmount_share(mount_path: str) -> bool:
    """Unmount a network share by its local mount path."""
    if "ssh_mounts" in mount_path:
        return unmount_ssh_path(mount_path)
    if "ftp_mounts" in mount_path or is_windows_ftp_mount(mount_path):
        return unmount_ftp_path(mount_path)

    if os.name == "nt":
        try:
            result = subprocess.run(
                ["net", "use", mount_path, "/delete", "/y"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            return result.returncode == 0
        except OSError:
            return False

    try:
        subprocess.run(
            ["diskutil", "unmount", mount_path],
            capture_output=True,
            timeout=10,
            check=True,
        )
        return True
    except Exception:
        return False


def resolve_smb_mount_paths(smb_url: str) -> tuple[str | None, str | None]:
    """Parse network share input into (mount_root, target_path).

    macOS/Linux: supports smb://host/share[/sub/path].
    Windows: supports UNC paths (\\\\host\\share[\\sub\\path]) and smb:// URLs.

    Returns (None, None) for invalid input.
    """
    raw = normalize_network_share_input(smb_url)
    if not raw:
        return None, None

    # On Windows, access SMB shares via UNC paths.
    if os.name == "nt":
        if raw.startswith("\\\\"):
            parts = [segment for segment in raw.split("\\") if segment]
            if len(parts) < 2:
                return None, None
            host = parts[0]
            share_name = parts[1]
            mount_root = f"\\\\{host}\\{share_name}"
            if len(parts) == 2:
                return mount_root, mount_root
            sub_path = "\\".join(parts[2:])
            return mount_root, f"{mount_root}\\{sub_path}"

        parsed = urlparse(raw)
        if parsed.scheme.lower() != "smb" or not parsed.netloc:
            return None, None
        path_parts = [unquote(p) for p in parsed.path.split("/") if p]
        if not path_parts:
            return None, None
        host = parsed.hostname or parsed.netloc
        share_name = path_parts[0]
        mount_root = f"\\\\{host}\\{share_name}"
        if len(path_parts) == 1:
            return mount_root, mount_root
        sub_path = "\\".join(path_parts[1:])
        return mount_root, f"{mount_root}\\{sub_path}"

    parsed = urlparse(raw)
    if parsed.scheme.lower() != "smb" or not parsed.netloc:
        return None, None
    path_parts = [p for p in parsed.path.split("/") if p]
    if not path_parts:
        return None, None
    share_name = unquote(path_parts[0])
    mount_root = f"/Volumes/{share_name}"
    if len(path_parts) == 1:
        return mount_root, mount_root
    sub_parts = [unquote(p) for p in path_parts[1:]]
    target_path = "/".join([mount_root] + sub_parts)
    return mount_root, target_path


class NetworkPanel(QTreeWidget):
    """Sidebar widget listing mounted network shares.

    Mounted shares appear as direct list entries. Right-click empty space to
    connect a new share; right-click a share to browse or disconnect.
    """

    navigate_requested: Signal = Signal(str)
    edit_connection_requested: Signal = Signal(str, str)
    add_to_favorites_requested: Signal = Signal(str)
    _children_listed: Signal = Signal(str, object)
    _shares_listed: Signal = Signal(int, object)
    _PATH_ROLE = Qt.UserRole
    _IS_SHARE_ROLE = Qt.UserRole + 1
    _LOADED_ROLE = Qt.UserRole + 2
    _SOURCE_URL_ROLE = Qt.UserRole + 3
    _REMOTE_CONTROL_ROLE = Qt.UserRole + 4
    _REMOTE_CONTROL_TARGET_ROLE = Qt.UserRole + 5

    def __init__(
        self,
        connect_callback: Callable[[], None],
        ssh_callback: Callable[[], None],
        ftp_callback: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._connect_callback = connect_callback
        self._ssh_callback = ssh_callback
        self._ftp_callback = ftp_callback
        self._settings = QSettings("WinFileXP", "WinFileXP")
        self._known_windows_shares = self._load_known_windows_shares()
        self._remote_control_targets = self._load_remote_control_targets()
        style = QApplication.style()
        self._network_root_icon = style.standardIcon(QStyle.SP_DriveNetIcon)
        icon_provider = XPIconProvider()
        self._folder_icon = icon_provider.icon(QFileIconProvider.Folder)
        self._pending_expansions: dict[str, QTreeWidgetItem] = {}
        self._children_listed.connect(self._on_children_listed)

        self.setHeaderHidden(True)
        self.setRootIsDecorated(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QTreeWidget.DragOnly)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)
        self.itemClicked.connect(self._on_item_clicked)
        self.itemExpanded.connect(self._on_item_expanded)
        self._refresh_token = 0
        self._shares_listed.connect(self._on_shares_listed)

        self.refresh_shares()

    def refresh_shares(self) -> None:
        """Re-scan mounted network shares in the background and repopulate the tree."""
        self._refresh_token += 1
        token = self._refresh_token

        def enumerate_shares() -> None:
            try:
                shares = list(get_mounted_network_shares())
            except Exception:
                shares = []
            self._shares_listed.emit(token, shares)

        # Querying mapped drives can block when the redirector is unhappy.
        threading.Thread(target=enumerate_shares, daemon=True).start()

    def _on_shares_listed(self, token: int, shares: list[tuple[str, str, str]]) -> None:
        if token != self._refresh_token:
            return
        self._pending_expansions.clear()
        self.clear()
        if os.name == "nt":
            shares.extend(self._known_windows_share_entries())

        locations_item = QTreeWidgetItem(self, ["Network Locations"])
        locations_item.setIcon(0, self._network_root_icon)
        locations_item.setFlags(Qt.ItemIsEnabled)

        seen_paths: set[str] = set()
        for display_name, mount_path, source_url in shares:
            normalized = (
                source_url.rstrip("\\/").lower()
                if os.name == "nt" and source_url.startswith("\\\\")
                else mount_path.lower()
            )
            if normalized in seen_paths:
                continue
            seen_paths.add(normalized)
            item = QTreeWidgetItem(locations_item, [f"{display_name} ({source_url})"])
            item.setData(0, self._PATH_ROLE, mount_path)
            item.setData(0, self._IS_SHARE_ROLE, True)
            item.setData(0, self._LOADED_ROLE, False)
            item.setData(0, self._SOURCE_URL_ROLE, source_url)
            item.setIcon(0, self._network_root_icon)
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            # Shares are only accessed on demand (expand/click), never while listing.
            self._add_placeholder_child(item)
        if locations_item.childCount():
            locations_item.setExpanded(True)

        remote_item = QTreeWidgetItem(self, ["Remote Control Targets"])
        remote_item.setIcon(
            0,
            QApplication.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon),
        )
        remote_item.setFlags(Qt.ItemIsEnabled)
        for target in self._remote_control_targets:
            protocol_label = _REMOTE_CONTROL_PROTOCOLS.get(target["protocol"], target["protocol"])
            item = QTreeWidgetItem(remote_item, [f"{target['name']} ({protocol_label})"])
            item.setData(0, self._REMOTE_CONTROL_ROLE, True)
            item.setData(0, self._REMOTE_CONTROL_TARGET_ROLE, target)
            item.setData(0, self._IS_SHARE_ROLE, False)
            item.setIcon(
                0,
                QApplication.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon),
            )
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        remote_item.setExpanded(True)

    def _on_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        target = item.data(0, self._REMOTE_CONTROL_TARGET_ROLE)
        if isinstance(target, dict):
            self._launch_remote_control_target(target)
            return
        path = item.data(0, self._PATH_ROLE)
        if path:
            self.navigate_requested.emit(path)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            item = self.currentItem()
            if item is not None:
                self._on_item_clicked(item, 0)
                return
        super().keyPressEvent(event)

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        path = item.data(0, self._PATH_ROLE)
        if not path or item.data(0, self._LOADED_ROLE) or path in self._pending_expansions:
            return
        item.takeChildren()
        if is_marked_unreachable(path):
            self._set_status_child(item, "Not reachable")
            return
        self._set_status_child(item, "Loading...")
        self._pending_expansions[path] = item
        threading.Thread(target=self._list_children, args=(path,), daemon=True).start()
        QTimer.singleShot(NETWORK_PROBE_TIMEOUT_MS, lambda p=path: self._on_expansion_timeout(p))

    def _list_children(self, path: str) -> None:
        try:
            with os.scandir(path) as entries:
                names = sorted(
                    (
                        entry.name
                        for entry in entries
                        if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".")
                    ),
                    key=str.lower,
                )
        except OSError:
            names = None
        self._children_listed.emit(path, names)

    def _on_expansion_timeout(self, path: str) -> None:
        item = self._pending_expansions.pop(path, None)
        if item is None:
            return
        mark_unreachable(path)
        item.takeChildren()
        self._set_status_child(item, "Not reachable")

    def _on_children_listed(self, path: str, names: list[str] | None) -> None:
        item = self._pending_expansions.pop(path, None)
        if item is None:
            return
        item.takeChildren()
        if names is None:
            mark_unreachable(path)
            self._set_status_child(item, "Not reachable")
            return
        clear_unreachable(path)
        for name in names:
            child = QTreeWidgetItem(item, [name])
            child.setData(0, self._PATH_ROLE, os.path.join(path, name))
            child.setData(0, self._IS_SHARE_ROLE, False)
            child.setData(0, self._LOADED_ROLE, False)
            child.setIcon(0, self._folder_icon)
            child.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self._add_placeholder_child(child)
        item.setData(0, self._LOADED_ROLE, True)

    @staticmethod
    def _set_status_child(parent: QTreeWidgetItem, text: str) -> None:
        status = QTreeWidgetItem(parent, [text])
        status.setData(0, Qt.UserRole, "__placeholder__")
        status.setFlags(Qt.NoItemFlags)

    def _on_context_menu(self, pos) -> None:
        item = self.itemAt(pos)
        menu = QMenu(self)
        add_location_menu = QMenu("Add Network Location", menu)
        add_location_menu.addAction("Windows Share (SMB)...", self._connect_callback)
        add_location_menu.addAction("SSH / SFTP...", self._ssh_callback)
        add_location_menu.addAction("FTP...", self._ftp_callback)

        if item is None:
            menu.addMenu(add_location_menu)
            menu.addAction("Add Remote Control Target...", self._add_remote_control_target)
            menu.addAction("Refresh", self.refresh_shares)
        else:
            target = item.data(0, self._REMOTE_CONTROL_TARGET_ROLE)
            if isinstance(target, dict):
                menu.addAction("Remote Control", lambda t=target: self._launch_remote_control_target(t))
                menu.addAction("Edit Target...", lambda t=target: self._edit_remote_control_target(t))
                menu.addAction("Remove Target", lambda t=target: self._remove_remote_control_target(t))
                menu.addSeparator()
                menu.addMenu(add_location_menu)
                menu.addAction("Add Remote Control Target...", self._add_remote_control_target)
                menu.addAction("Refresh", self.refresh_shares)
                menu.exec(self.viewport().mapToGlobal(pos))
                return

            path = item.data(0, self._PATH_ROLE)
            is_share_root = bool(item.data(0, self._IS_SHARE_ROLE))
            if path:
                menu.addAction("Browse", lambda p=path: self.navigate_requested.emit(p))
                menu.addAction("Add to Favorites", lambda p=path: self.add_to_favorites_requested.emit(p))
            if is_share_root:
                source_url = item.data(0, self._SOURCE_URL_ROLE) or ""
                menu.addSeparator()
                menu.addAction(
                    "Edit Connection Parameters...",
                    lambda p=path, s=source_url: self.edit_connection_requested.emit(p, s),
                )
                menu.addAction("Disconnect", lambda i=item: self._on_disconnect(i))
            menu.addSeparator()
            menu.addMenu(add_location_menu)
            menu.addAction("Add Remote Control Target...", self._add_remote_control_target)
            menu.addAction("Refresh", self.refresh_shares)

        menu.exec(self.viewport().mapToGlobal(pos))

    def _load_remote_control_targets(self) -> list[dict[str, str]]:
        saved = self._settings.value(_REMOTE_CONTROL_TARGETS_KEY, [])
        if isinstance(saved, str):
            try:
                saved = json.loads(saved)
            except json.JSONDecodeError:
                saved = []
        if not isinstance(saved, list):
            return []
        targets: list[dict[str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for value in saved:
            if not isinstance(value, dict):
                continue
            target = {
                "name": str(value.get("name", "")).strip(),
                "protocol": str(value.get("protocol", "vnc")).strip(),
                "host": str(value.get("host", "")).strip(),
                "port": str(value.get("port", "")).strip(),
                "username": str(value.get("username", "")).strip(),
            }
            if not target["name"] or not target["host"]:
                continue
            identity = (target["name"].lower(), target["protocol"], target["host"].lower())
            if identity in seen:
                continue
            seen.add(identity)
            targets.append(target)
        return targets

    def _save_remote_control_targets(self) -> None:
        self._settings.setValue(_REMOTE_CONTROL_TARGETS_KEY, json.dumps(self._remote_control_targets))

    def _add_remote_control_target(self) -> None:
        from .dialogs import RemoteControlTargetDialog

        dialog = RemoteControlTargetDialog(parent=self)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        target = dialog.values()
        self._remote_control_targets.append(target)
        self._remote_control_targets.sort(key=lambda item: item["name"].lower())
        self._save_remote_control_targets()
        self.refresh_shares()

    def _edit_remote_control_target(self, target: dict[str, str]) -> None:
        from .dialogs import RemoteControlTargetDialog

        dialog = RemoteControlTargetDialog(target, parent=self)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        updated = dialog.values()
        for index, existing in enumerate(self._remote_control_targets):
            if existing == target:
                self._remote_control_targets[index] = updated
                break
        self._remote_control_targets.sort(key=lambda item: item["name"].lower())
        self._save_remote_control_targets()
        self.refresh_shares()

    def _remove_remote_control_target(self, target: dict[str, str]) -> None:
        answer = QMessageBox.question(
            self,
            "Remove Remote Control Target",
            f"Remove '{target['name']}' from saved remote control targets?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self._remote_control_targets = [
            existing for existing in self._remote_control_targets if existing != target
        ]
        self._save_remote_control_targets()
        self.refresh_shares()

    def _launch_remote_control_target(self, target: dict[str, str]) -> None:
        protocol = target["protocol"]
        host = target["host"]
        port = target["port"]
        username = target["username"]
        address = f"{host}:{port}" if port else host

        try:
            if protocol == "screen_sharing" and os.name == "posix" and shutil.which("open"):
                uri = f"vnc://{address}"
                subprocess.Popen(["open", "-a", "Screen Sharing", uri])
                return
            if protocol == "vnc":
                for executable in ("vncviewer", "vinagre", "remmina"):
                    path = shutil.which(executable)
                    if path:
                        subprocess.Popen([path, address])
                        return
                if os.name == "posix" and shutil.which("open"):
                    subprocess.Popen(["open", f"vnc://{address}"])
                    return
            if protocol == "rdp":
                if os.name == "nt" and shutil.which("mstsc"):
                    subprocess.Popen(["mstsc", f"/v:{address}"])
                    return
                for executable in ("xfreerdp", "xfreerdp3"):
                    path = shutil.which(executable)
                    if path:
                        args = [path, f"/v:{address}"]
                        if username:
                            args.append(f"/u:{username}")
                        subprocess.Popen(args)
                        return
                if os.name == "posix" and shutil.which("open"):
                    subprocess.Popen(["open", f"rdp://{address}"])
                    return
            if protocol == "rustdesk":
                rustdesk_id = "".join(host.split())
                rustdesk = shutil.which("rustdesk")
                if rustdesk:
                    subprocess.Popen([rustdesk, "--connect", rustdesk_id])
                    return
                if os.name == "posix" and shutil.which("open"):
                    subprocess.Popen(["open", f"rustdesk://connection/new/{rustdesk_id}"])
                    return
        except OSError as error:
            QMessageBox.warning(self, "Remote Control", f"Could not launch {target['name']}: {error}")
            return

        QMessageBox.information(
            self,
            "Remote Control Client Not Found",
            f"No supported client for '{target['name']}' was found on this system.",
        )

    def _on_disconnect(self, item: QTreeWidgetItem) -> None:
        path = item.data(0, self._PATH_ROLE)
        if path:
            source_url = item.data(0, self._SOURCE_URL_ROLE) or path
            self.unregister_known_windows_share(source_url)
            unmount_share(path)
        self.refresh_shares()

    def mimeData(self, items: list[QTreeWidgetItem]) -> QMimeData:
        mime_data = QMimeData()
        urls: list[QUrl] = []

        for item in items:
            path = item.data(0, self._PATH_ROLE)
            if not isinstance(path, str) or not path:
                continue
            if not is_network_path(path) and not os.path.exists(path):
                continue
            urls.append(QUrl.fromLocalFile(path))

        if not urls:
            return mime_data

        mime_data.setUrls(urls)
        uri_list = "\r\n".join(url.toString(QUrl.FullyEncoded) for url in urls) + "\r\n"
        mime_data.setData("text/uri-list", uri_list.encode("utf-8"))
        return mime_data

    def register_known_windows_share(self, mount_path: str) -> None:
        if os.name != "nt":
            return
        normalized = normalize_network_share_input(mount_path)
        if not normalized.startswith("\\\\"):
            return
        key = normalized.lower()
        if key in {entry.lower() for entry in self._known_windows_shares}:
            return
        self._known_windows_shares.append(normalized)
        self._save_known_windows_shares()

    def unregister_known_windows_share(self, mount_path: str) -> None:
        if os.name != "nt":
            return
        normalized = normalize_network_share_input(mount_path).lower()
        before = len(self._known_windows_shares)
        self._known_windows_shares = [
            entry for entry in self._known_windows_shares if entry.lower() != normalized
        ]
        if len(self._known_windows_shares) != before:
            self._save_known_windows_shares()

    def _known_windows_share_entries(self) -> list[tuple[str, str, str]]:
        entries: list[tuple[str, str, str]] = []
        for known_share in self._known_windows_shares:
            normalized = normalize_network_share_input(known_share)
            if not normalized.startswith("\\\\"):
                continue
            parts = [segment for segment in normalized.split("\\") if segment]
            display = parts[1] if len(parts) >= 2 else normalized
            entries.append((display, normalized, normalized))
        return entries

    def _load_known_windows_shares(self) -> list[str]:
        if os.name != "nt":
            return []
        saved = self._settings.value(_WINDOWS_KNOWN_SHARES_KEY, [])
        if isinstance(saved, str):
            saved = [saved]
        if not isinstance(saved, list):
            return []
        cleaned: list[str] = []
        seen: set[str] = set()
        for value in saved:
            if not isinstance(value, str):
                continue
            normalized = normalize_network_share_input(value)
            if not normalized.startswith("\\\\"):
                continue
            lowered = normalized.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            cleaned.append(normalized)
        return cleaned

    def _save_known_windows_shares(self) -> None:
        if os.name != "nt":
            return
        self._settings.setValue(_WINDOWS_KNOWN_SHARES_KEY, self._known_windows_shares)

    @staticmethod
    def _add_placeholder_child(parent: QTreeWidgetItem) -> None:
        placeholder = QTreeWidgetItem(parent, [""])
        placeholder.setData(0, Qt.UserRole, "__placeholder__")
        placeholder.setFlags(Qt.NoItemFlags)
