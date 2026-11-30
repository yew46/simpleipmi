import contextlib
import hashlib
import io
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from exoanchor_toolkit import cli
from exoanchor_toolkit.errors import ToolkitError
from exoanchor_toolkit.firmware import (
    MANIFEST_NAME,
    THIRD_PARTY_NOTICES_NAME,
    build_esptool_command,
    create_firmware_archive,
    create_firmware_package,
    flash_firmware,
    load_firmware_package,
)
from exoanchor_toolkit.identity import ChipIdentity
from exoanchor_toolkit.ports import PortInfo
from exoanchor_toolkit.releases import open_firmware_package


OFFSETS = {
    "0x2000": "bootloader/bootloader.bin",
    "0x8000": "partition_table/partition-table.bin",
    "0xf000": "ota_data_initial.bin",
    "0x20000": "si_esphost_esp32p4.bin",
}


class FirmwarePackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.build = self.root / "build"
        self.build.mkdir()
        for index, relative in enumerate(OFFSETS.values(), start=1):
            path = self.build / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bytes([index]) * (1024 + index))
        (self.build / "flasher_args.json").write_text(
            json.dumps(
                {
                    "flash_files": OFFSETS,
                    "flash_settings": {
                        "flash_mode": "dio",
                        "flash_size": "16MB",
                        "flash_freq": "80m",
                    },
                    "extra_esptool_args": {
                        "after": "hard_reset",
                        "before": "default_reset",
                        "stub": True,
                        "chip": "esp32p4",
                    },
                }
            ),
            encoding="utf-8",
        )
        (self.build / "project_description.json").write_text(
            json.dumps(
                {
                    "project_name": "si_esphost_esp32p4",
                    "project_version": "0.87.3-dev",
                    "target": "esp32p4",
                }
            ),
            encoding="utf-8",
        )
        (self.build / "sdkconfig").write_text(
            'CONFIG_SI_BOARD_ID="exoanchor-prototype-v2.3"\n',
            encoding="utf-8",
        )
        (self.build / THIRD_PARTY_NOTICES_NAME).write_text(
            "Third-party test notices\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def _identity_registry(self) -> Path:
        registry = self.root / "BOARD_IDENTITY_REGISTRY.toml"
        registry.write_text(
            '''schema_version = 1

[[boards]]
record_id = "prototype-test"
physical_model = "ExoAnchor Prototype V2.3"
physical_model_status = "operator-confirmed"
usb_bridge = "CH343"
usb_bridge_serial = "board-a"
chip = "ESP32-P4"
silicon_revision = "3.2"
efuse_base_mac = "02:00:00:12:34:56"
allowed_profile = "exoanchor-prototype-v2.3"
flash_authorization = "allowed only after exact identity recheck"
''',
            encoding="utf-8",
        )
        return registry

    def test_create_and_verify_package(self):
        output = self.root / "package"
        manifest = create_firmware_package(self.build, output)
        self.assertEqual(manifest, (output / MANIFEST_NAME).resolve())
        package = load_firmware_package(output)
        self.assertEqual(package.version, "0.87.3-dev")
        self.assertEqual(package.board, "exoanchor-prototype-v2.3")
        self.assertEqual(len(package.segments), 4)
        self.assertEqual(
            {segment.address for segment in package.segments},
            {0x2000, 0x8000, 0xF000, 0x20000},
        )

    def test_schema_version_requires_an_integer(self):
        manifest = create_firmware_package(self.build, self.root / "package")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        for value in (True, 1.0, "1", None, 0, 2):
            with self.subTest(schema_version=value):
                data["schema_version"] = value
                manifest.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaisesRegex(ToolkitError, "unsupported.*schema"):
                    load_firmware_package(manifest)

    def test_firmware_identity_fields_require_text(self):
        manifest = create_firmware_package(self.build, self.root / "package")
        original = json.loads(manifest.read_text(encoding="utf-8"))
        for field in ("version", "board"):
            for value in (None, True, 123, [], {}, "", "  "):
                with self.subTest(field=field, value=value):
                    data = json.loads(json.dumps(original))
                    data["firmware"][field] = value
                    manifest.write_text(json.dumps(data), encoding="utf-8")
                    with self.assertRaisesRegex(ToolkitError, "must be non-empty"):
                        load_firmware_package(manifest)

    def test_invalid_build_version_does_not_create_package(self):
        project = self.build / "project_description.json"
        data = json.loads(project.read_text(encoding="utf-8"))
        data["project_version"] = None
        project.write_text(json.dumps(data), encoding="utf-8")
        output = self.root / "package"
        with self.assertRaisesRegex(ToolkitError, "version must be"):
            create_firmware_package(self.build, output)
        self.assertFalse(output.exists())

    def test_flash_stub_requires_a_boolean(self):
        manifest = create_firmware_package(self.build, self.root / "package")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        for value in ("false", "true", 0, 1, None):
            with self.subTest(stub=value):
                data["flash"]["stub"] = value
                manifest.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaisesRegex(ToolkitError, "stub must be a boolean"):
                    load_firmware_package(manifest)
        data["flash"]["stub"] = False
        manifest.write_text(json.dumps(data), encoding="utf-8")
        package = load_firmware_package(manifest)
        self.assertIn("--no-stub", build_esptool_command(
            package, "/dev/test", 460800, esptool_major=5
        ))

    def test_invalid_build_stub_does_not_create_package(self):
        flasher = self.build / "flasher_args.json"
        data = json.loads(flasher.read_text(encoding="utf-8"))
        data["extra_esptool_args"]["stub"] = "false"
        flasher.write_text(json.dumps(data), encoding="utf-8")
        output = self.root / "package"
        with self.assertRaisesRegex(ToolkitError, "stub must be a boolean"):
            create_firmware_package(self.build, output)
        self.assertFalse(output.exists())

    def test_segment_size_requires_a_positive_integer(self):
        manifest = create_firmware_package(self.build, self.root / "package")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        size = data["segments"][0]["size"]
        for value in (size + 0.9, float(size), str(size), True, None,
                      0, -1, float("inf"), float("nan")):
            with self.subTest(size=value):
                data["segments"][0]["size"] = value
                manifest.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaisesRegex(ToolkitError, "invalid size"):
                    load_firmware_package(manifest)

    def test_package_refuses_overwrite(self):
        output = self.root / "package"
        output.mkdir()
        sentinel = output / "keep.bin"
        sentinel.write_bytes(b"existing package")
        with self.assertRaisesRegex(ToolkitError, "refusing to overwrite"):
            create_firmware_package(self.build, output)
        self.assertEqual(sentinel.read_bytes(), b"existing package")

    def test_invalid_flash_settings_are_cleaned_up_before_retry(self):
        flasher = self.build / "flasher_args.json"
        original = flasher.read_text(encoding="utf-8")
        for field in ("flash_mode", "flash_freq", "flash_size"):
            with self.subTest(field=field):
                data = json.loads(original)
                data["flash_settings"][field] = "invalid"
                flasher.write_text(json.dumps(data), encoding="utf-8")
                output = self.root / field
                with self.assertRaisesRegex(ToolkitError, "unsupported flash"):
                    create_firmware_package(self.build, output)
                self.assertFalse(output.exists())
                flasher.write_text(original, encoding="utf-8")
                manifest = create_firmware_package(self.build, output)
                self.assertEqual(load_firmware_package(manifest).version, "0.87.3-dev")

    def test_empty_build_image_is_cleaned_up_before_retry(self):
        image = self.build / OFFSETS["0x2000"]
        original = image.read_bytes()
        image.write_bytes(b"")
        output = self.root / "package"
        with self.assertRaisesRegex(ToolkitError, "empty"):
            create_firmware_package(self.build, output)
        self.assertFalse(output.exists())
        self.assertEqual(image.read_bytes(), b"")
        image.write_bytes(original)
        manifest = create_firmware_package(self.build, output)
        self.assertEqual(load_firmware_package(manifest).segments[0].path.read_bytes(), original)

    def test_copy_failure_removes_only_the_new_package_and_allows_retry(self):
        output = self.root / "package"
        sibling = self.root / "keep.bin"
        sibling.write_bytes(b"existing data")
        original_copy = shutil.copyfile
        calls = []

        def fail_after_copying_files(source, destination, *args, **kwargs):
            calls.append(destination)
            if len(calls) == 3:
                Path(destination).write_bytes(b"partial image")
                raise OSError("disk full during copy")
            return original_copy(source, destination, *args, **kwargs)

        with mock.patch("exoanchor_toolkit.firmware.shutil.copyfile", side_effect=fail_after_copying_files):
            with self.assertRaisesRegex(ToolkitError, "disk full during copy"):
                create_firmware_package(self.build, output)
        self.assertEqual(len(calls), 3)
        self.assertFalse(output.exists())
        self.assertEqual(sibling.read_bytes(), b"existing data")
        manifest = create_firmware_package(self.build, output)
        self.assertEqual(len(load_firmware_package(manifest).segments), 4)

    def test_manifest_write_failure_is_cleaned_up_before_retry(self):
        output = self.root / "package"

        def fail_write(path, *args, **kwargs):
            path.write_bytes(b"partial manifest")
            raise OSError("manifest disk full")

        with mock.patch.object(Path, "write_text", autospec=True, side_effect=fail_write):
            with self.assertRaisesRegex(ToolkitError, "manifest disk full"):
                create_firmware_package(self.build, output)
        self.assertFalse(output.exists())
        manifest = create_firmware_package(self.build, output)
        self.assertEqual(load_firmware_package(manifest).version, "0.87.3-dev")

    def test_cancelled_copy_removes_output_and_preserves_cancellation(self):
        output = self.root / "package"
        with mock.patch("exoanchor_toolkit.firmware.shutil.copyfile", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                create_firmware_package(self.build, output)
        self.assertFalse(output.exists())
        manifest = create_firmware_package(self.build, output)
        self.assertEqual(load_firmware_package(manifest).version, "0.87.3-dev")

    def test_output_created_by_another_process_is_not_removed(self):
        output = (self.root / "package").resolve()
        original_mkdir = Path.mkdir

        def create_competing_output(path, *args, **kwargs):
            result = original_mkdir(path, *args, **kwargs)
            if path == output:
                (path / "keep.bin").write_bytes(b"another process")
                raise FileExistsError("output appeared before creation")
            return result

        with mock.patch.object(Path, "mkdir", autospec=True, side_effect=create_competing_output):
            with self.assertRaises(ToolkitError):
                create_firmware_package(self.build, output)
        self.assertEqual(list(output.iterdir()), [output / "keep.bin"])
        self.assertEqual((output / "keep.bin").read_bytes(), b"another process")

    def test_cleanup_failure_reports_original_error_and_remaining_path(self):
        output = self.root / "package"
        with mock.patch.object(Path, "write_text", side_effect=OSError("manifest disk full")), \
                mock.patch("exoanchor_toolkit.firmware.shutil.rmtree", side_effect=PermissionError("cleanup denied")):
            with self.assertRaises(ToolkitError) as raised:
                create_firmware_package(self.build, output)
        message = str(raised.exception)
        self.assertIn("manifest disk full", message)
        self.assertIn("cleanup denied", message)
        self.assertIn(str(output.resolve()), message)
        self.assertTrue(output.exists())

    def test_package_requires_third_party_notices(self):
        (self.build / THIRD_PARTY_NOTICES_NAME).unlink()
        with self.assertRaisesRegex(ToolkitError, "missing required third-party"):
            create_firmware_package(self.build, self.root / "package")

    def test_corruption_is_detected(self):
        output = self.root / "package"
        create_firmware_package(self.build, output)
        package = load_firmware_package(output)
        package.segments[-1].path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ToolkitError, "size mismatch|SHA-256 mismatch"):
            load_firmware_package(output)

    def _image_read_fixture(self):
        manifest = create_firmware_package(self.build, self.root / "package")
        image = load_firmware_package(manifest).segments[0].path
        return manifest, image, image.read_bytes()

    def _deny_image_read(self, image, error):
        original_open = Path.open

        def open_path(path, *args, **kwargs):
            if path == image and args and args[0] == "rb":
                raise error
            return original_open(path, *args, **kwargs)

        return mock.patch.object(Path, "open", autospec=True, side_effect=open_path)

    def _assert_firmware_cli_error(self, arguments, path):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            result = cli.main(["firmware", *arguments])
        self.assertEqual(result, 2)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("error:", errors.getvalue())
        self.assertIn(str(path), errors.getvalue())
        self.assertNotIn("Traceback", errors.getvalue())

    def test_unreadable_image_reports_context_and_can_be_retried(self):
        manifest, image, original = self._image_read_fixture()
        denied = PermissionError("image access denied")
        with self._deny_image_read(image, denied):
            with self.assertRaisesRegex(ToolkitError, "cannot read firmware segment") as raised:
                load_firmware_package(manifest)
        self.assertIn(str(image), str(raised.exception))
        self.assertIs(raised.exception.__cause__, denied)
        self.assertEqual(image.read_bytes(), original)
        self.assertEqual(load_firmware_package(manifest).segments[0].size, len(original))

    def test_unreadable_image_cli_commands_fail_before_hardware_access(self):
        manifest, image, original = self._image_read_fixture()
        commands = [
            ["verify", str(manifest)], ["inspect", str(manifest)],
            ["flash", str(manifest), "--transport", "uart", "--port", "/dev/test", "--dry-run"],
        ]
        with self._deny_image_read(image, PermissionError("image access denied")), \
                mock.patch.object(cli, "flash_firmware") as flash, \
                mock.patch.object(cli, "load_board_identity_credential") as identity, \
                mock.patch.object(cli, "DeviceHttpClient") as http:
            for arguments in commands:
                with self.subTest(command=arguments[0]):
                    self._assert_firmware_cli_error(arguments, image)
            flash.assert_not_called()
            identity.assert_not_called()
            http.assert_not_called()
        self.assertEqual(image.read_bytes(), original)

    def test_image_removed_after_stat_reports_read_error_and_allows_retry(self):
        manifest, image, original = self._image_read_fixture()
        original_open = Path.open

        def disappear_before_open(path, *args, **kwargs):
            if path == image and args and args[0] == "rb":
                path.unlink()
            return original_open(path, *args, **kwargs)

        with mock.patch.object(Path, "open", autospec=True, side_effect=disappear_before_open):
            with self.assertRaisesRegex(ToolkitError, "cannot read firmware segment") as raised:
                load_firmware_package(manifest)
        self.assertIsInstance(raised.exception.__cause__, FileNotFoundError)
        image.write_bytes(original)
        self.assertEqual(load_firmware_package(manifest).segments[0].path.read_bytes(), original)

    def test_mid_hash_read_failure_closes_image_and_preserves_contents(self):
        manifest, image, original = self._image_read_fixture()
        original_open = Path.open
        readers = []

        class FailingReader:
            def __init__(self, handle):
                self.handle = handle
                self.reads = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.handle.close()

            def read(self, size):
                self.reads += 1
                if self.reads > 1:
                    raise OSError("I/O failure while hashing")
                return self.handle.read(64)

        def open_with_read_failure(path, *args, **kwargs):
            handle = original_open(path, *args, **kwargs)
            if path == image and args and args[0] == "rb":
                reader = FailingReader(handle)
                readers.append(reader)
                return reader
            return handle

        with mock.patch.object(Path, "open", autospec=True, side_effect=open_with_read_failure):
            with self.assertRaisesRegex(ToolkitError, "I/O failure while hashing"):
                load_firmware_package(manifest)
        self.assertEqual(len(readers), 1)
        self.assertEqual(readers[0].reads, 2)
        self.assertTrue(readers[0].handle.closed)
        self.assertEqual(image.read_bytes(), original)
        self.assertEqual(load_firmware_package(manifest).segments[0].size, len(original))

    def test_image_symlink_loop_is_reported_without_losing_package_files(self):
        manifest, image, original = self._image_read_fixture()
        image.unlink()
        try:
            image.symlink_to(image.name)
        except OSError as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        with self.assertRaisesRegex(ToolkitError, "firmware segment"):
            load_firmware_package(manifest)
        self._assert_firmware_cli_error(["verify", str(manifest)], image)
        self.assertTrue(image.is_symlink())
        image.unlink()
        image.write_bytes(original)
        self.assertEqual(load_firmware_package(manifest).segments[0].size, len(original))

    def test_manifest_symlink_loop_is_reported_by_loader_and_cli(self):
        manifest, image, original = self._image_read_fixture()
        loop = (self.root / "manifest-loop.json").absolute()
        try:
            loop.symlink_to(loop.name)
        except OSError as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        with self.assertRaisesRegex(ToolkitError, "firmware manifest"):
            load_firmware_package(loop)
        self._assert_firmware_cli_error(["inspect", str(loop)], loop)
        self.assertEqual(image.read_bytes(), original)
        self.assertEqual(load_firmware_package(manifest).version, "0.87.3-dev")

    def test_changed_and_missing_images_keep_specific_validation_errors(self):
        manifest, image, original = self._image_read_fixture()
        for contents, message in ((None, "cannot read firmware segment"), (b"", "empty"),
                                  (original + b"x", "size mismatch"),
                                  (b"\xff" * len(original), "SHA-256 mismatch")):
            with self.subTest(message=message):
                if contents is None:
                    image.unlink()
                else:
                    image.write_bytes(contents)
                try:
                    with self.assertRaisesRegex(ToolkitError, message):
                        load_firmware_package(manifest)
                finally:
                    image.write_bytes(original)
        self.assertEqual(load_firmware_package(manifest).segments[0].path.read_bytes(), original)

    def test_path_escape_is_rejected(self):
        output = self.root / "package"
        manifest = create_firmware_package(self.build, output)
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["segments"][0]["file"] = "../outside.bin"
        outside = self.root / "outside.bin"
        outside.write_bytes(b"x")
        data["segments"][0]["size"] = 1
        data["segments"][0]["sha256"] = hashlib.sha256(b"x").hexdigest()
        manifest.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ToolkitError, "unsafe firmware file path"):
            load_firmware_package(output)

    def test_flash_command_has_safety_flags_and_no_full_erase(self):
        output = self.root / "package"
        package = load_firmware_package(
            create_firmware_package(self.build, output)
        )
        command = build_esptool_command(
            package, "/dev/test", 460800, esptool_major=5
        )
        self.assertIn("esp32p4", command)
        self.assertIn("write-flash", command)
        self.assertIn("--flash-size", command)
        self.assertNotIn("--verify", command)
        self.assertNotIn("--erase-all", command)
        self.assertNotIn("--force", command)
        self.assertEqual(command.count("0x2000"), 1)
        self.assertEqual(command.count("0x20000"), 1)

        legacy = build_esptool_command(
            package, "/dev/test", 460800, esptool_major=4
        )
        self.assertIn("write_flash", legacy)
        self.assertIn("--verify", legacy)
        self.assertIn("--flash_size", legacy)

        with self.assertRaisesRegex(ToolkitError, "forbids 'auto'"):
            build_esptool_command(package, "auto", 460800)

    def test_release_archive_is_deterministic_and_complete(self):
        package = self.root / "package"
        create_firmware_package(self.build, package)
        first = create_firmware_archive(package, self.root / "first.zip")
        second = create_firmware_archive(package, self.root / "second.zip")
        self.assertEqual(
            hashlib.sha256(first.read_bytes()).hexdigest(),
            hashlib.sha256(second.read_bytes()).hexdigest(),
        )
        import zipfile

        verified = load_firmware_package(package)
        with zipfile.ZipFile(first) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {
                    MANIFEST_NAME,
                    THIRD_PARTY_NOTICES_NAME,
                    *(segment.relative_path for segment in verified.segments),
                },
            )

    def _archive_fixture(self):
        package = self.root / "package"
        create_firmware_package(self.build, package)
        return package, (self.root / "release.zip").resolve()

    def _assert_archive_retry_valid(self, package, output):
        self.assertFalse(output.exists())
        self.assertEqual(create_firmware_archive(package, output), output)
        with open_firmware_package(output) as verified:
            self.assertEqual(verified.version, "0.87.3-dev")
            self.assertEqual(len(verified.segments), 4)

    def test_archive_late_read_failure_removes_partial_output_before_retry(self):
        package, output = self._archive_fixture()
        last_image = load_firmware_package(package).segments[-1].path
        original_read = Path.read_bytes

        def fail_last_image(path):
            if path == last_image:
                self.assertGreater(output.stat().st_size, 0)
                raise OSError("last image cannot be read")
            return original_read(path)

        with mock.patch.object(Path, "read_bytes", autospec=True, side_effect=fail_last_image):
            with self.assertRaisesRegex(ToolkitError, "last image cannot be read"):
                create_firmware_archive(package, output)
        self._assert_archive_retry_valid(package, output)

    def test_archive_partial_write_failure_removes_output_before_retry(self):
        package, output = self._archive_fixture()
        original_write = zipfile.ZipFile.writestr
        calls = []

        def fail_second_entry(archive, *args, **kwargs):
            calls.append(args[0])
            if len(calls) == 2:
                archive.fp.write(b"partial entry")
                raise OSError("archive disk full")
            return original_write(archive, *args, **kwargs)

        with mock.patch.object(zipfile.ZipFile, "writestr", autospec=True, side_effect=fail_second_entry):
            with self.assertRaisesRegex(ToolkitError, "archive disk full"):
                create_firmware_archive(package, output)
        self.assertEqual(len(calls), 2)
        self._assert_archive_retry_valid(package, output)

    def test_archive_finalize_failure_closes_handle_before_removing_output(self):
        package, output = self._archive_fixture()
        handles = []
        original_unlink = Path.unlink

        def fail_finalize(archive):
            handles.append(archive.fp)
            archive.fp.write(b"partial central directory")
            raise OSError("cannot finish archive")

        def unlink_closed_archive(path, *args, **kwargs):
            self.assertTrue(handles[0].closed)
            return original_unlink(path, *args, **kwargs)

        with mock.patch.object(zipfile.ZipFile, "_write_end_record", autospec=True, side_effect=fail_finalize), \
                mock.patch.object(Path, "unlink", autospec=True, side_effect=unlink_closed_archive):
            with self.assertRaisesRegex(ToolkitError, "cannot finish archive"):
                create_firmware_archive(package, output)
        self.assertEqual(len(handles), 1)
        self.assertTrue(handles[0].closed)
        self._assert_archive_retry_valid(package, output)

    def test_archive_cancellation_removes_output_and_propagates_interrupt(self):
        package, output = self._archive_fixture()
        original_read = Path.read_bytes

        def cancel_after_manifest(path):
            if path.name == THIRD_PARTY_NOTICES_NAME:
                raise KeyboardInterrupt
            return original_read(path)

        with mock.patch.object(Path, "read_bytes", autospec=True, side_effect=cancel_after_manifest):
            with self.assertRaises(KeyboardInterrupt):
                create_firmware_archive(package, output)
        self._assert_archive_retry_valid(package, output)

    def test_existing_archive_is_preserved(self):
        package, output = self._archive_fixture()
        output.write_bytes(b"existing release")
        with self.assertRaisesRegex(ToolkitError, "refusing to overwrite"):
            create_firmware_archive(package, output)
        self.assertEqual(output.read_bytes(), b"existing release")

    def test_competing_archive_creation_is_preserved(self):
        package, output = self._archive_fixture()
        original_exists = Path.exists

        def create_after_existence_check(path):
            exists = original_exists(path)
            if path == output and not exists:
                path.write_bytes(b"another process owns this file")
            return exists

        with mock.patch.object(Path, "exists", autospec=True, side_effect=create_after_existence_check):
            with self.assertRaises(ToolkitError):
                create_firmware_archive(package, output)
        self.assertEqual(output.read_bytes(), b"another process owns this file")

    def test_archive_constructor_failure_cleans_owned_file(self):
        package, output = self._archive_fixture()
        handles = []

        def fail_constructor(file, *args, **kwargs):
            if hasattr(file, "write"):
                handles.append(file)
                file.write(b"partial constructor output")
            raise OSError("cannot initialize archive writer")

        with mock.patch("exoanchor_toolkit.firmware.zipfile.ZipFile", side_effect=fail_constructor):
            with self.assertRaisesRegex(ToolkitError, "cannot initialize archive writer"):
                create_firmware_archive(package, output)
        self.assertTrue(all(handle.closed for handle in handles))
        self._assert_archive_retry_valid(package, output)

    def test_archive_cleanup_failure_reports_original_error_and_path(self):
        package, output = self._archive_fixture()
        with mock.patch.object(Path, "read_bytes", side_effect=OSError("source image unreadable")), \
                mock.patch.object(Path, "unlink", side_effect=PermissionError("cleanup denied")):
            with self.assertRaises(ToolkitError) as raised:
                create_firmware_archive(package, output)
        message = str(raised.exception)
        self.assertIn("source image unreadable", message)
        self.assertIn("cleanup denied", message)
        self.assertIn(str(output), message)
        self.assertTrue(output.exists())

    def test_uart_flash_reacquires_exact_device_and_verifies_runtime(self):
        package_path = self.root / "package"
        package = load_firmware_package(
            create_firmware_package(self.build, package_path)
        )
        identity = PortInfo(
            device="/dev/cu.old",
            description="ExoAnchor",
            hwid="test",
            vid=0x1A86,
            pid=0x55D3,
            serial_number="board-a",
            manufacturer="QinHeng",
            likely_exoanchor=True,
        )
        verification = {
            "verified": True,
            "port": "/dev/cu.new",
            "device_id": "ea-p4-test",
            "firmware": "0.87.3-dev",
            "board": "exoanchor-prototype-v2.3",
        }
        process = mock.Mock()
        process.stdout = iter(["Connecting...\n", "Writing...\n"])
        process.wait.return_value = 0
        lines: list[str] = []

        with (
            mock.patch(
                "exoanchor_toolkit.firmware.importlib.util.find_spec",
                return_value=object(),
            ),
            mock.patch(
                "exoanchor_toolkit.firmware.subprocess.Popen",
                return_value=process,
            ),
            mock.patch(
                "exoanchor_toolkit.ports.capture_port_identity",
                return_value=identity,
            ),
            mock.patch(
                "exoanchor_toolkit.firmware.probe_chip_identity",
                return_value=ChipIdentity(
                    efuse_base_mac="02:00:00:12:34:56",
                    silicon_revision="3.2",
                ),
            ) as probe,
            mock.patch(
                "exoanchor_toolkit.uart_recovery.wait_for_uart_runtime",
                return_value=verification,
            ) as wait_runtime,
        ):
            result = flash_firmware(
                package,
                identity.device,
                output=lines.append,
                identity_registry=self._identity_registry(),
                board_record="prototype-test",
            )

        self.assertEqual(result, verification)
        probe.assert_called_once_with(identity.device)
        wait_runtime.assert_called_once_with(
            identity,
            expected_version="0.87.3-dev",
            expected_board="exoanchor-prototype-v2.3",
            baud=115200,
            timeout=30.0,
        )
        self.assertIn(
            "Flash write completed; waiting for the same device runtime",
            lines,
        )
        self.assertIn(
            "UART0 runtime verified: exoanchor-prototype-v2.3 "
            "0.87.3-dev on /dev/cu.new",
            lines,
        )

    def test_uart_flash_without_credentials_never_starts_esptool(self):
        package = load_firmware_package(
            create_firmware_package(self.build, self.root / "package")
        )
        with (
            mock.patch(
                "exoanchor_toolkit.firmware.probe_chip_identity"
            ) as probe,
            mock.patch(
                "exoanchor_toolkit.firmware.subprocess.Popen"
            ) as start_write,
        ):
            with self.assertRaisesRegex(ToolkitError, "identity-registry"):
                flash_firmware(package, "/dev/cu.test")
        probe.assert_not_called()
        start_write.assert_not_called()

    def test_uart_flash_usb_mismatch_stops_before_any_esptool(self):
        package = load_firmware_package(
            create_firmware_package(self.build, self.root / "package")
        )
        wrong_port = PortInfo(
            device="/dev/cu.test",
            description="ExoAnchor",
            hwid="test",
            vid=0x1A86,
            pid=0x55D3,
            serial_number="another-board",
            manufacturer="QinHeng",
            likely_exoanchor=True,
        )
        with (
            mock.patch(
                "exoanchor_toolkit.ports.capture_port_identity",
                return_value=wrong_port,
            ),
            mock.patch(
                "exoanchor_toolkit.firmware.probe_chip_identity"
            ) as probe,
            mock.patch(
                "exoanchor_toolkit.firmware.subprocess.Popen"
            ) as start_write,
        ):
            with self.assertRaisesRegex(ToolkitError, "CH343 serial"):
                flash_firmware(
                    package,
                    wrong_port.device,
                    identity_registry=self._identity_registry(),
                    board_record="prototype-test",
                )
        probe.assert_not_called()
        start_write.assert_not_called()

    def test_uart_flash_chip_mismatch_never_starts_write_process(self):
        package = load_firmware_package(
            create_firmware_package(self.build, self.root / "package")
        )
        port = PortInfo(
            device="/dev/cu.test",
            description="ExoAnchor",
            hwid="test",
            vid=0x1A86,
            pid=0x55D3,
            serial_number="board-a",
            manufacturer="QinHeng",
            likely_exoanchor=True,
        )
        with (
            mock.patch(
                "exoanchor_toolkit.ports.capture_port_identity",
                return_value=port,
            ),
            mock.patch(
                "exoanchor_toolkit.firmware.importlib.util.find_spec",
                return_value=object(),
            ),
            mock.patch(
                "exoanchor_toolkit.firmware.probe_chip_identity",
                return_value=ChipIdentity(
                    efuse_base_mac="02:00:00:00:00:00",
                    silicon_revision="3.2",
                ),
            ),
            mock.patch(
                "exoanchor_toolkit.firmware.subprocess.Popen"
            ) as start_write,
        ):
            with self.assertRaisesRegex(ToolkitError, "eFuse base MAC"):
                flash_firmware(
                    package,
                    port.device,
                    identity_registry=self._identity_registry(),
                    board_record="prototype-test",
                )
        start_write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
