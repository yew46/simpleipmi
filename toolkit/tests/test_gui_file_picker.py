from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from exoanchor_toolkit import gui
from exoanchor_toolkit.errors import ToolkitError


class FirmwareFilePickerTests(unittest.TestCase):
    @contextmanager
    def picker(self, platform="linux", *, stdout="", returncode=0):
        result = subprocess.CompletedProcess([], returncode, stdout, "")
        with (
            mock.patch.object(gui, "sys", SimpleNamespace(platform=platform)),
            mock.patch.object(
                gui, "os", SimpleNamespace(name="nt" if platform == "win32" else "posix")
            ),
            mock.patch.object(gui.shutil, "which", return_value="zenity"),
            mock.patch.object(gui.subprocess, "run", return_value=result) as run,
        ):
            yield run

    def test_windows_default_filter_includes_zip_and_json(self):
        with self.picker("win32", stdout="firmware.zip") as run:
            gui._choose_manifest()
        command = run.call_args.args[0]
        self.assertEqual(
            command[:4], ["powershell", "-NoProfile", "-STA", "-Command"]
        )
        match = re.search(r"\$d\.Filter='([^']+)'", command[4])
        self.assertIsNotNone(match)
        patterns = match.group(1).split("|")[1].split(";")
        for name in ("firmware.zip", "exoanchor-firmware.json", "custom.json"):
            with self.subTest(name=name):
                self.assertTrue(any(fnmatch.fnmatchcase(name, p) for p in patterns))

    def test_linux_default_filter_includes_zip_and_json_in_both_cases(self):
        with self.picker(stdout="firmware.zip") as run:
            gui._choose_manifest()
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["zenity", "--file-selection"])
        default_filter = next(
            arg for arg in command if arg.startswith("--file-filter=")
        )
        patterns = default_filter.split("|", 1)[-1].split()
        for name in ("firmware.zip", "FIRMWARE.ZIP", "custom.json", "CUSTOM.JSON"):
            with self.subTest(name=name):
                self.assertTrue(any(fnmatch.fnmatchcase(name, p) for p in patterns))

    def test_macos_prompt_explains_both_supported_formats(self):
        with self.picker("darwin", stdout="firmware.zip") as run:
            gui._choose_manifest()
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["/usr/bin/osascript", "-e"])
        self.assertIn("ZIP", command[2])
        self.assertIn("JSON", command[2])

    def test_each_platform_returns_selected_zip_or_manifest_without_shell_parsing(self):
        for platform in ("darwin", "win32", "linux"):
            for name in ("firmware release.zip", "firmware release.json"):
                with self.subTest(platform=platform, name=name):
                    path = Path(tempfile.gettempdir()) / "firmware & packages" / name
                    with self.picker(platform, stdout=f"{path}\n") as run:
                        self.assertEqual(gui._choose_manifest(), str(path.resolve()))
                    self.assertNotIn("shell", run.call_args.kwargs)
                    self.assertEqual(run.call_args.kwargs["timeout"], 300)

    def test_cancelled_picker_does_not_return_an_output_path(self):
        for platform in ("darwin", "win32", "linux"):
            with self.subTest(platform=platform):
                with self.picker(platform, stdout="firmware.zip", returncode=1):
                    with self.assertRaisesRegex(ToolkitError, "selection cancelled"):
                        gui._choose_manifest()

    def test_empty_selection_is_cancelled(self):
        with self.picker(stdout="\n  "):
            with self.assertRaisesRegex(ToolkitError, "selection cancelled"):
                gui._choose_manifest()

    def test_native_dialog_failures_preserve_diagnostics(self):
        cases = (
            ("darwin", 1, "execution error: application is unavailable (-600)"),
            ("linux", 1, "cannot open display"),
            ("win32", 1, "Unable to find type System.Windows.Forms.OpenFileDialog"),
            ("linux", 2, ""),
        )
        for platform, code, diagnostic in cases:
            with self.subTest(platform=platform, code=code):
                with self.picker(platform) as run:
                    run.return_value = subprocess.CompletedProcess(
                        [], code, "", diagnostic
                    )
                    with self.assertRaisesRegex(ToolkitError, "file chooser failed") as raised:
                        gui._choose_manifest()
                self.assertIn(str(code), str(raised.exception))
                if diagnostic:
                    self.assertIn(diagnostic, str(raised.exception))

    def test_macos_user_cancel_error_remains_a_cancellation(self):
        with self.picker("darwin") as run:
            run.return_value = subprocess.CompletedProcess(
                [], 1, "", "execution error: User canceled. (-128)"
            )
            with self.assertRaisesRegex(ToolkitError, "selection cancelled"):
                gui._choose_manifest()

    def test_picker_launch_error_and_timeout_are_reported(self):
        errors = (
            OSError("launcher unavailable"),
            subprocess.TimeoutExpired("zenity", 300),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__):
                with self.picker() as run:
                    run.side_effect = error
                    with self.assertRaisesRegex(ToolkitError, "cannot open the file chooser"):
                        gui._choose_manifest()

    def test_missing_picker_explains_manual_package_path(self):
        with self.picker() as run:
            with mock.patch.object(gui.shutil, "which", return_value=None):
                with self.assertRaises(ToolkitError) as raised:
                    gui._choose_manifest()
            run.assert_not_called()
        message = str(raised.exception)
        self.assertIn("ZIP", message)
        self.assertIn("manifest", message)

    def write_package(self, root, *, corrupt_segment=False):
        segments = []
        for index, address in enumerate((0x2000, 0x8000, 0xF000, 0x20000)):
            content = bytes([index + 1]) * 16
            name = f"image-{index}.bin"
            (root / name).write_bytes(content)
            segments.append(
                {
                    "address": hex(address),
                    "file": name,
                    "size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            )
        manifest = root / "exoanchor-firmware.json"
        manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "product": "exoanchor-esp32p4",
                    "firmware": {
                        "version": "0.87.3-dev",
                        "board": "exoanchor-prototype-v2.3",
                        "chip": "esp32p4",
                        "flash_size": "16MB",
                    },
                    "flash": {"mode": "dio", "frequency": "80m"},
                    "segments": segments,
                }
            ),
            encoding="utf-8",
        )
        if corrupt_segment:
            (root / "image-0.bin").write_bytes(b"x" * 16)
        archive = root / "firmware release.ZIP"
        with zipfile.ZipFile(archive, "w") as handle:
            handle.write(manifest, manifest.name)
            for segment in segments:
                handle.write(root / segment["file"], segment["file"])
        return manifest, archive

    def test_selected_zip_and_json_reach_existing_package_verification(self):
        with tempfile.TemporaryDirectory() as temp:
            manifest, archive = self.write_package(Path(temp))
            controller = gui.ToolkitController()
            for path in (manifest, archive):
                with self.subTest(suffix=path.suffix):
                    with self.picker(stdout=f"{path}\n"):
                        selected = controller.choose_manifest()["path"]
                    package = controller.verify_firmware({"package": selected})["package"]
                    self.assertEqual(package["version"], "0.87.3-dev")
                    self.assertEqual(len(package["segments"]), 4)
                    if path == archive:
                        self.assertFalse(Path(package["manifest"]).parent.exists())
                    self.assertTrue(path.is_file())

    def test_selected_zip_with_corrupted_image_still_fails_integrity_check(self):
        with tempfile.TemporaryDirectory() as temp:
            _, archive = self.write_package(Path(temp), corrupt_segment=True)
            controller = gui.ToolkitController()
            with self.picker(stdout=f"{archive}\n"):
                selected = controller.choose_manifest()["path"]
            with self.assertRaisesRegex(ToolkitError, "SHA-256 mismatch"):
                controller.verify_firmware({"package": selected})
            self.assertTrue(archive.is_file())

    def test_selected_invalid_zip_is_reported_as_a_package_error(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "broken.zip"
            archive.write_bytes(b"not a ZIP file")
            controller = gui.ToolkitController()
            with self.picker(stdout=f"{archive}\n"):
                selected = controller.choose_manifest()["path"]
            with self.assertRaisesRegex(ToolkitError, "cannot extract firmware archive"):
                controller.verify_firmware({"package": selected})
            self.assertEqual(archive.read_bytes(), b"not a ZIP file")


if __name__ == "__main__":
    unittest.main()
