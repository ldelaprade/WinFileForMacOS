import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from src.windows_applications import (
    WindowsApplication, _app_paths, _powershell_json,
    discover_windows_applications, launch_windows_shortcut,
)


class WindowsApplicationTests(unittest.TestCase):
    def test_discovery_merges_sources_by_executable_and_prefers_shortcut_name(self):
        executable = str(Path("editor.exe").resolve())
        other = str(Path("another installation", "editor.exe").resolve())
        shortcut = str(Path("Start Menu", "Friendly Editor.lnk").resolve())
        rows = [
            {"path": shortcut, "target": executable, "arguments": "--reuse",
             "working_directory": ""},
            {"path": "Duplicate.lnk", "target": executable,
             "arguments": "", "working_directory": ""},
            {"path": "Console.lnk", "target": "console.exe",
             "arguments": "", "working_directory": ""},
            {"path": "Store app.lnk", "target": "",
             "arguments": "", "working_directory": ""},
        ]
        with patch("src.windows_applications._app_paths", return_value=[
            WindowsApplication(executable, "editor", executable),
            WindowsApplication(other, "Other editor", other),
        ]), patch("src.windows_applications._powershell_json",
                  return_value={"shortcuts": rows, "errors": ["Unreadable folder"]}), \
                patch("src.windows_applications.is_windows_gui_executable",
                      side_effect=lambda path: path == executable):
            result = discover_windows_applications(lambda: [executable])
        self.assertEqual([(app.name, app.path) for app in result.installed], [
            ("Friendly Editor", shortcut), ("Other editor", other),
        ])
        self.assertEqual(result.from_path, [executable])
        self.assertEqual(result.errors, ["Unreadable folder"])

    def test_start_menu_failure_preserves_registry_and_path_results(self):
        application = WindowsApplication("editor.exe", "Editor", "editor.exe")
        for error in (
            subprocess.TimeoutExpired("powershell", 30),
            subprocess.CalledProcessError(1, "powershell", stderr="COM unavailable"),
            ValueError("Invalid JSON"),
        ):
            with self.subTest(error=error), \
                    patch("src.windows_applications._app_paths", return_value=[application]), \
                    patch("src.windows_applications._powershell_json", side_effect=error):
                result = discover_windows_applications(lambda: ["paint.exe"])
            self.assertEqual(result.installed, [application])
            self.assertEqual(result.from_path, ["paint.exe"])
            self.assertTrue(result.errors[0].startswith("Start Menu:"))
            if isinstance(error, subprocess.CalledProcessError):
                self.assertIn("COM unavailable", result.errors[0])

    def test_invalid_discovery_data_is_reported_instead_of_becoming_an_empty_success(self):
        for data in ({}, {"shortcuts": [{}], "errors": []}):
            with self.subTest(data=data), \
                    patch("src.windows_applications._app_paths", return_value=[]), \
                    patch("src.windows_applications._powershell_json", return_value=data):
                result = discover_windows_applications(lambda: [])
            self.assertEqual(result.installed, [])
            self.assertIn("Invalid", result.errors[0])

    @unittest.skipUnless(sys.platform == "win32", "Windows registry")
    def test_registry_reads_user_machine_and_both_views_and_reports_access_errors(self):
        import winreg

        root = object()
        names = ["editor.exe", "console.exe", "blocked.exe", "invalid.exe", "missing.exe"]
        location = r"Software\Microsoft\Windows\CurrentVersion\App Paths"

        def open_key(_hive, name, *_args):
            if name == "missing.exe":
                raise FileNotFoundError(name)
            return nullcontext(root if name == location else name)

        def read_value(key, _name):
            if key == "blocked.exe":
                raise PermissionError("Access denied")
            if key == "invalid.exe":
                return 42, winreg.REG_DWORD
            return f'"%RETROFILE_TEST_HOME%\\{key}"', winreg.REG_EXPAND_SZ

        with patch.dict(os.environ, {"RETROFILE_TEST_HOME": r"C:\Test Apps"}), \
                patch.object(winreg, "OpenKey", side_effect=open_key) as opened, \
                patch.object(winreg, "QueryInfoKey", return_value=(len(names), 0, 0)), \
                patch.object(winreg, "EnumKey", side_effect=lambda _root, index: names[index]), \
                patch.object(winreg, "QueryValueEx", side_effect=read_value), \
                patch("src.windows_applications.is_windows_gui_executable",
                      side_effect=lambda path: path.endswith("editor.exe")):
            errors = []
            applications = _app_paths(errors)
        self.assertEqual({app.path for app in applications}, {r"C:\Test Apps\editor.exe"})
        self.assertTrue(all("Access denied" in error for error in errors))
        self.assertEqual(len(errors), 4)
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
                opened.assert_any_call(hive, location, 0, winreg.KEY_READ | view)

    def test_shortcut_launch_preserves_arguments_working_directory_and_document_quoting(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory, "My Editor.exe")
            executable.touch()
            shortcut = str(Path(directory, "My Editor.lnk"))
            document = r'C:\My files\notes & more "quoted".txt'
            arguments = '--profile "My profile" --reuse'
            data = {
                "path": shortcut, "target": str(executable), "arguments": arguments,
                "working_directory": directory,
            }
            with patch("src.windows_applications._powershell_json", return_value=data) as read, \
                    patch("src.windows_applications.subprocess.Popen") as popen:
                launch_windows_shortcut(shortcut, document)
            read.assert_called_once()
            self.assertEqual(read.call_args.kwargs["shortcut"], shortcut)
            command = (
                subprocess.list2cmdline([str(executable)]) + " " + arguments
                + " " + subprocess.list2cmdline([document])
            )
            popen.assert_called_once_with(command, cwd=directory)

    def test_shortcut_launch_rejects_missing_target_or_failed_resolution(self):
        for value in (
            {"path": "Editor.lnk", "target": "missing.exe", "arguments": "", "working_directory": ""},
            {},
        ):
            with self.subTest(value=value), \
                    patch("src.windows_applications._powershell_json", return_value=value), \
                    patch("src.windows_applications.os.path.isfile", return_value=False), \
                    patch("src.windows_applications.subprocess.Popen") as popen:
                with self.assertRaises(OSError):
                    launch_windows_shortcut("Editor.lnk", "notes.txt")
                popen.assert_not_called()
        with patch("src.windows_applications._powershell_json",
                   side_effect=subprocess.TimeoutExpired("powershell", 30)):
            with self.assertRaisesRegex(OSError, "Could not read application shortcut"):
                launch_windows_shortcut("Editor.lnk", "notes.txt")

    @unittest.skipUnless(sys.platform == "win32", "Windows shortcuts")
    def test_real_windows_shortcut_passes_document_arguments_and_working_directory(self):
        processes = []
        real_popen = subprocess.Popen

        def start_process(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            if isinstance(args[0], str):
                processes.append(process)
            return process

        def ps_string(value):
            return "'" + str(value).replace("'", "''") + "'"

        with tempfile.TemporaryDirectory() as directory:
            working_directory = Path(directory, "Working folder & \u00e9")
            working_directory.mkdir()
            probe = Path(directory, "launch probe.py")
            probe.write_text(
                "import json, os, sys\n"
                "from pathlib import Path\n"
                "Path('result.json').write_text(json.dumps("
                "{'args': sys.argv[1:], 'cwd': os.getcwd()}), encoding='utf-8')\n",
                encoding="utf-8",
            )
            shortcut = Path(directory, "Test Editor.lnk")
            document = str(Path(directory, "My notes & \u00e9.txt"))
            arguments = subprocess.list2cmdline([str(probe), "--profile", "Profile & A"])
            script = (
                "$shell = New-Object -ComObject WScript.Shell; "
                "$link = $shell.CreateShortcut($env:RETROFILE_SHORTCUT); "
                f"$link.TargetPath = {ps_string(sys.executable)}; "
                f"$link.Arguments = {ps_string(arguments)}; "
                f"$link.WorkingDirectory = {ps_string(working_directory)}; "
                "$link.Save(); @{ created = $true } | ConvertTo-Json -Compress"
            )
            _powershell_json(script, shortcut=str(shortcut))
            try:
                with patch("src.windows_applications.subprocess.Popen", side_effect=start_process):
                    launch_windows_shortcut(str(shortcut), document)
                self.assertEqual(processes[0].wait(timeout=10), 0)
                result = json.loads((working_directory / "result.json").read_text(encoding="utf-8"))
                self.assertEqual(result["args"], ["--profile", "Profile & A", document])
                self.assertEqual(os.path.normcase(result["cwd"]), os.path.normcase(str(working_directory)))
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.terminate()
                    process.wait(timeout=10)

    def test_powershell_transport_preserves_unicode_and_passes_paths_as_data(self):
        shortcut = "C:\\Apps\\L'\u00e9diteur & notes.lnk"
        with patch("src.windows_applications.subprocess.run") as run:
            run.return_value.stdout = json.dumps({"name": "\u00e9diteur"})
            result = _powershell_json("Write-Output '{}'", shortcut=shortcut)
        self.assertEqual(result, {"name": "\u00e9diteur"})
        self.assertNotIn(shortcut, run.call_args.args[0][-1])
        self.assertEqual(run.call_args.kwargs["env"]["RETROFILE_SHORTCUT"], shortcut)
        self.assertEqual(run.call_args.kwargs["encoding"], "utf-8")
        self.assertEqual(run.call_args.kwargs["timeout"], 30)


if __name__ == "__main__":
    unittest.main()
