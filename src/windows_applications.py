from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import struct
import subprocess


@dataclass(frozen=True)
class WindowsApplication:
    path: str
    name: str
    executable: str


@dataclass
class ApplicationDiscovery:
    installed: list[WindowsApplication] = field(default_factory=list)
    from_path: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Shortcut:
    path: str
    target: str
    arguments: str
    working_directory: str


_SHORTCUT_READER = r"""
$shell = New-Object -ComObject WScript.Shell
function Read-Shortcut([string] $path) {
    $link = $shell.CreateShortcut($path)
    [pscustomobject]@{
        path = $path
        target = $link.TargetPath
        arguments = $link.Arguments
        working_directory = $link.WorkingDirectory
    }
}
"""

_START_MENU_SCRIPT = _SHORTCUT_READER + r"""
$shortcuts = [System.Collections.Generic.List[object]]::new()
$errors = [System.Collections.Generic.List[string]]::new()
$roots = @(
    [Environment]::GetFolderPath('Programs'),
    [Environment]::GetFolderPath('CommonPrograms')
) | Select-Object -Unique
foreach ($root in $roots) {
    if (-not $root -or -not [IO.Directory]::Exists($root)) { continue }
    $scanErrors = @()
    $files = @(Get-ChildItem -LiteralPath $root -Filter '*.lnk' -Recurse -File `
        -ErrorAction SilentlyContinue -ErrorVariable scanErrors)
    foreach ($errorRecord in $scanErrors) { $errors.Add($errorRecord.ToString()) }
    foreach ($file in $files) {
        try { $shortcuts.Add((Read-Shortcut $file.FullName)) }
        catch { $errors.Add("$($file.FullName): $($_.Exception.Message)") }
    }
}
@{ shortcuts = @($shortcuts.ToArray()); errors = @($errors.ToArray()) } |
    ConvertTo-Json -Depth 4 -Compress
"""


def _powershell_json(script: str, *, shortcut: str = "") -> object:
    environment = os.environ.copy()
    environment["RETROFILE_SHORTCUT"] = shortcut
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    powershell = os.path.join(
        system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    result = subprocess.run(
        [
            powershell, "-NoProfile", "-NonInteractive", "-Command",
            "$ErrorActionPreference = 'Stop'; "
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); " + script,
        ],
        capture_output=True, check=True, text=True, encoding="utf-8", timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=environment,
    )
    return json.loads(result.stdout)


def _parse_shortcut(value: object) -> _Shortcut:
    if not isinstance(value, dict):
        raise ValueError("Invalid Windows shortcut information.")
    path = value.get("path")
    target = value.get("target")
    arguments = value.get("arguments")
    directory = value.get("working_directory")
    if (not isinstance(path, str) or not isinstance(target, str)
            or not isinstance(arguments, str) or not isinstance(directory, str)):
        raise ValueError("Invalid Windows shortcut fields.")
    return _Shortcut(
        path=path, target=os.path.expandvars(target), arguments=arguments,
        working_directory=os.path.expandvars(directory),
    )


def is_windows_gui_executable(path: str) -> bool:
    try:
        with open(path, "rb") as executable:
            dos_header = executable.read(64)
            if len(dos_header) != 64 or dos_header[:2] != b"MZ":
                return False
            pe_offset = struct.unpack_from("<I", dos_header, 60)[0]
            executable.seek(pe_offset)
            if executable.read(4) != b"PE\x00\x00":
                return False
            coff_header = executable.read(20)
            if len(coff_header) != 20:
                return False
            optional_header_size = struct.unpack_from("<H", coff_header, 16)[0]
            optional_header = executable.read(optional_header_size)
            if len(optional_header) < 70:
                return False
            return struct.unpack_from("<H", optional_header, 68)[0] == 2
    except (OSError, struct.error):
        return False


def _app_paths(errors: list[str]) -> list[WindowsApplication]:
    import winreg

    applications: list[WindowsApplication] = []
    location = r"Software\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, location, 0, winreg.KEY_READ | view) as root:
                    names = [winreg.EnumKey(root, i) for i in range(winreg.QueryInfoKey(root)[0])]
                    for name in names:
                        try:
                            with winreg.OpenKey(root, name) as key:
                                value, kind = winreg.QueryValueEx(key, "")
                            if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                                continue
                            if not isinstance(value, str):
                                continue
                            path = os.path.expandvars(value.strip().strip('"'))
                            if path.lower().endswith(".exe") and is_windows_gui_executable(path):
                                applications.append(WindowsApplication(path, Path(path).stem, path))
                        except FileNotFoundError:
                            continue
                        except OSError as error:
                            errors.append(f"App Paths ({name}): {error}")
            except FileNotFoundError:
                continue
            except OSError as error:
                errors.append(f"App Paths ({hive}, {view}): {error}")
    return applications


def _error_message(error: Exception) -> str:
    if isinstance(error, subprocess.CalledProcessError):
        return (error.stderr or "").strip() or str(error)
    return str(error)


def discover_windows_applications(path_loader: Callable[[], list[str]]) -> ApplicationDiscovery:
    result = ApplicationDiscovery()
    try:
        result.from_path = path_loader()
    except OSError as error:
        result.errors.append(f"PATH: {error}")
    installed = _app_paths(result.errors)
    try:
        data = _powershell_json(_START_MENU_SCRIPT)
        if (not isinstance(data, dict) or not isinstance(data.get("shortcuts"), list)
                or not isinstance(data.get("errors"), list)
                or not all(isinstance(error, str) for error in data["errors"])):
            raise ValueError("Invalid Start Menu discovery result.")
        result.errors.extend(data["errors"])
        shortcuts = [_parse_shortcut(value) for value in data["shortcuts"]]
        # Prefer friendly Start Menu names and retain the shortcut for later launches.
        for shortcut in shortcuts:
            if shortcut.target.lower().endswith(".exe") and is_windows_gui_executable(shortcut.target):
                result.installed.append(WindowsApplication(
                    shortcut.path, Path(shortcut.path).stem, shortcut.target,
                ))
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        result.errors.append(f"Start Menu: {_error_message(error)}")
    unique: dict[str, WindowsApplication] = {}
    for application in [*result.installed, *installed]:
        identity = os.path.normcase(os.path.realpath(application.executable))
        unique.setdefault(identity, application)
    result.installed = sorted(unique.values(), key=lambda app: app.name.casefold())
    return result


def launch_windows_shortcut(application: str, document: str) -> None:
    try:
        shortcut = _parse_shortcut(_powershell_json(
            _SHORTCUT_READER + "Read-Shortcut $env:RETROFILE_SHORTCUT | ConvertTo-Json -Compress",
            shortcut=application,
        ))
    except (subprocess.SubprocessError, ValueError) as error:
        raise OSError(f"Could not read application shortcut: {_error_message(error)}") from error
    if not shortcut.target.lower().endswith(".exe") or not os.path.isfile(shortcut.target):
        raise OSError("The shortcut no longer points to an available executable.")
    # Keep the shortcut's Windows command-line arguments verbatim; never use a shell.
    command = subprocess.list2cmdline([shortcut.target])
    if shortcut.arguments:
        command += " " + shortcut.arguments
    command += " " + subprocess.list2cmdline([document])
    subprocess.Popen(command, cwd=shortcut.working_directory or None)
