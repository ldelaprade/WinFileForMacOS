import ctypes
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from PySide6.QtGui import QImage

from src import release_updates
from tools import build_msix


class StoreBuildTests(unittest.TestCase):
    def test_store_versions_validate_constraints(self):
        self.assertEqual(build_msix.store_version("4.0.0"), "4.0.0.0")
        for invalid in ("0.1.0", "1.2", "1.2.3.4", "1.2.3rc1", "1.65536.0", "65536.0.0"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                build_msix.store_version(invalid)

    def test_packaging_stages_manifest_assets_and_all_application_files(self):
        if os.name != "nt":
            self.skipTest("MSIX build runs on Windows")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = root / "app"
            app.mkdir()
            binary = bytearray(80)
            binary[:2] = b"MZ"
            struct.pack_into("<I", binary, 60, 64)
            binary[64:68] = b"PE\0\0"
            struct.pack_into("<H", binary, 68, 0x8664)
            (app / "RetroFile.exe").write_bytes(binary)
            (app / "_internal").mkdir()
            (app / "_internal" / "library.dll").write_bytes(b"library")
            output = root / "release" / "output.msix"

            def pack(command, check):
                self.assertTrue(check)
                stage = Path(command[command.index("/d") + 1])
                self.assertEqual((stage / "_internal" / "library.dll").read_bytes(), b"library")
                manifest = ET.parse(stage / "AppxManifest.xml")
                identity = manifest.getroot().find(f"{{{build_msix.NAMESPACE}}}Identity")
                self.assertEqual(identity.get("Name"), "LDLSolutions.RetroFile")
                self.assertEqual(identity.get("Version"), "4.0.0.0")
                for name, size in (("StoreLogo.png", 50), ("Square150x150Logo.png", 150),
                                   ("Square44x44Logo.png", 44)):
                    image = QImage(str(stage / "Assets" / name))
                    self.assertEqual((image.width(), image.height()), (size, size))
                Path(command[command.index("/p") + 1]).write_bytes(b"test package")

            with patch("tools.build_msix.subprocess.run", side_effect=pack):
                build_msix.build_msix(app, output, Path("makeappx.exe"), "4.0.0")
            self.assertEqual(output.read_bytes(), b"test package")
            with self.assertRaises(FileExistsError):
                build_msix.build_msix(app, output, Path("makeappx.exe"), "4.0.0")
            struct.pack_into("<H", binary, 68, 0xAA64)
            (app / "RetroFile.exe").write_bytes(binary)
            with self.assertRaisesRegex(ValueError, "x64"):
                build_msix.build_msix(app, root / "arm.msix", Path("makeappx.exe"), "4.0.0")

    @unittest.skipUnless(os.name == "nt", "Windows package identity API")
    def test_package_detection_handles_unpacked_store_and_other_packages(self):
        class FakeGetFamily:
            argtypes = None
            restype = None

            def __init__(self, family=None, error=0):
                self.family = family
                self.error = error

            def __call__(self, length, buffer):
                if self.error:
                    return self.error
                if self.family is None:
                    return 15700
                if buffer is None:
                    length._obj.value = len(self.family) + 1
                    return 122
                buffer.value = self.family
                return 0

        for family, expected in ((None, False), (release_updates.STORE_PACKAGE_FAMILY, True),
                                 ("Other.Package_abcdef", False)):
            with self.subTest(family=family), \
                    patch("ctypes.WinDLL") as dll:
                dll.return_value.GetCurrentPackageFamilyName = FakeGetFamily(family)
                self.assertEqual(release_updates.is_store_package(), expected)
        with patch("ctypes.WinDLL") as dll:
            dll.return_value.GetCurrentPackageFamilyName = FakeGetFamily(error=5)
            with self.assertRaises(OSError):
                release_updates.is_store_package()


if __name__ == "__main__":
    unittest.main()
