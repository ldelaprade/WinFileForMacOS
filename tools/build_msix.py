from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import runpy
import shutil
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage


ROOT = Path(__file__).resolve().parents[1]
NAMESPACE = "http://schemas.microsoft.com/appx/manifest/foundation/windows10"


def store_version(version: str) -> str:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("APP_VERSION must have exactly three numeric components for the Store.")
    major, minor, build = (int(part) for part in version.split("."))
    if not 1 <= major <= 65535 or not all(0 <= part <= 65535 for part in (minor, build)):
        raise ValueError("MSIX version components must be in range 0..65535; major must be nonzero.")
    return f"{major}.{minor}.{build}.0"


def validate_x64_executable(path: Path) -> None:
    with path.open("rb") as executable:
        header = executable.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise ValueError(f"Not a Windows executable: {path}")
        executable.seek(struct.unpack_from("<I", header, 60)[0])
        pe_header = executable.read(6)
        if len(pe_header) != 6 or pe_header[:4] != b"PE\0\0":
            raise ValueError(f"Invalid PE header: {path}")
        if struct.unpack_from("<H", pe_header, 4)[0] != 0x8664:
            raise ValueError("The Store build requires an x64 PyInstaller executable.")


def find_makeappx() -> Path:
    found = shutil.which("makeappx.exe")
    if found:
        return Path(found)
    kits = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10" / "bin"
    candidates = sorted(
        kits.glob("10.*\\x64\\makeappx.exe"),
        key=lambda path: tuple(int(part) for part in path.parent.parent.name.split(".")),
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError("MakeAppx.exe not found. Install the Windows SDK or add it to PATH.")
    return candidates[0]


def build_msix(app_directory: Path, output: Path, makeappx: Path, version: str) -> None:
    version = store_version(version)
    if os.name != "nt":
        raise RuntimeError("MSIX packaging must run on Windows.")
    app_directory = app_directory.resolve()
    if not app_directory.is_dir():
        raise FileNotFoundError(f"Missing application directory: {app_directory}. Run make build-windows first.")
    validate_x64_executable(app_directory / "RetroFile.exe")
    if not (app_directory / "_internal").is_dir():
        raise ValueError("Expected a complete PyInstaller onedir build with an _internal directory.")
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite an existing package: {output}")
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    source_icon = QImage(str(ROOT / "resources" / "icons" / "application" / "png" / "application-256.png"))
    if source_icon.isNull():
        raise ValueError("Could not load the application icon used for MSIX assets.")
    ET.register_namespace("", NAMESPACE)
    ET.register_namespace("uap", "http://schemas.microsoft.com/appx/manifest/uap/windows10")
    ET.register_namespace("uap10", "http://schemas.microsoft.com/appx/manifest/uap/windows10/10")
    ET.register_namespace("rescap", "http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities")
    manifest = ET.parse(ROOT / "resources" / "msix" / "AppxManifest.xml")
    identity = manifest.getroot().find(f"{{{NAMESPACE}}}Identity")
    if identity is None:
        raise ValueError("MSIX manifest is missing its identity.")
    identity.set("Version", version)
    with tempfile.TemporaryDirectory(prefix="retrofile-msix-") as temporary:
        stage = Path(temporary) / "stage"
        shutil.copytree(app_directory, stage)
        assets = stage / "Assets"
        assets.mkdir()
        for name, size in (("StoreLogo.png", 50), ("Square150x150Logo.png", 150),
                           ("Square44x44Logo.png", 44)):
            image = source_icon.scaled(
                size, size, Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            if not image.save(str(assets / name), "PNG"):
                raise OSError(f"Could not write MSIX asset: {name}")
        manifest.write(stage / "AppxManifest.xml", encoding="utf-8", xml_declaration=True)
        temporary_package = Path(temporary) / "RetroFile.msix"
        subprocess.run(
            [str(makeappx), "pack", "/d", str(stage), "/p", str(temporary_package)],
            check=True,
        )
        with temporary_package.open("rb") as source, output.open("xb") as destination:
            shutil.copyfileobj(source, destination)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build an unsigned x64 Microsoft Store MSIX.")
    parser.add_argument("--app-dir", type=Path, default=ROOT / "dist" / "RetroFile")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--makeappx", type=Path)
    args = parser.parse_args()
    try:
        version = runpy.run_path(str(ROOT / "src" / "version.py"))["APP_VERSION"]
        output = args.output or ROOT / "dist" / "releases" / "win-x64" / f"RetroFile-{version}-Store.msix"
        build_msix(args.app_dir, output, args.makeappx or find_makeappx(), version)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"MSIX build failed: {error}\n")
    print(f"Built unsigned Store package: {output}")


if __name__ == "__main__":
    main()
