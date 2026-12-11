import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from exoanchor_toolkit.errors import ToolkitError
from exoanchor_toolkit.releases import (
    FirmwareRelease,
    ReleaseAsset,
    download_firmware_release,
)


class ReleaseCacheErrorTests(unittest.TestCase):
    def setUp(self):
        release = FirmwareRelease(
            1, "v1.0", "Firmware 1.0", "2026-01-01T00:00:00Z", False,
            "https://github.com/example/project/releases/tag/v1.0",
            ReleaseAsset(2, "exoanchor-firmware-1.0.zip",
                         "https://github.com/example/project/package.zip", 128, None),
        )
        metadata = patch("exoanchor_toolkit.releases.latest_firmware_release",
                         return_value=release)
        metadata.start()
        self.addCleanup(metadata.stop)
        download = patch("exoanchor_toolkit.releases._download_archive")
        self.download = download.start()
        self.addCleanup(download.stop)

    def test_cache_path_that_is_a_file_is_reported_without_overwriting_it(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp) / "cache"
            cache.write_bytes(b"keep this file")
            with self.assertRaisesRegex(ToolkitError, "cannot prepare firmware cache"):
                download_firmware_release(output_dir=cache)
            self.assertEqual(cache.read_bytes(), b"keep this file")
            self.download.assert_not_called()

    def test_unwritable_cache_is_reported_before_download(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp) / "cache"
            with patch.object(Path, "mkdir", side_effect=PermissionError("read-only")):
                with self.assertRaisesRegex(ToolkitError, "cannot prepare firmware cache"):
                    download_firmware_release(output_dir=cache)
            self.download.assert_not_called()

    def test_cache_path_resolution_failure_is_a_toolkit_error(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp) / "cache"
            with patch.object(Path, "resolve", side_effect=RuntimeError("symlink loop")):
                with self.assertRaisesRegex(ToolkitError, "cannot prepare firmware cache"):
                    download_firmware_release(output_dir=cache)
            self.download.assert_not_called()

    def test_staging_creation_failure_preserves_existing_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            sentinel = cache / "existing-package.txt"
            sentinel.write_bytes(b"keep this package")
            with patch("exoanchor_toolkit.releases.tempfile.TemporaryDirectory",
                       side_effect=PermissionError("no staging space")):
                with self.assertRaisesRegex(ToolkitError, "cannot store firmware cache"):
                    download_firmware_release(output_dir=cache)
            self.assertEqual(sentinel.read_bytes(), b"keep this package")
            self.assertEqual(list(cache.iterdir()), [sentinel])
            self.download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
