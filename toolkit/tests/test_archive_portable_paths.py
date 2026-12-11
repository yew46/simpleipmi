import tempfile
import unittest
import zipfile
from pathlib import Path

from exoanchor_toolkit.errors import ToolkitError
from exoanchor_toolkit.firmware import MANIFEST_NAME
from exoanchor_toolkit.releases import _extract_archive


class ArchivePortablePathTests(unittest.TestCase):
    def test_windows_drive_and_alternate_stream_names_are_rejected(self):
        names = (
            "C:/outside.bin",
            "C:outside.bin",
            "images/D:outside.bin",
            "images/app.bin:extra",
        )
        for name in names:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                archive = root / "package.zip"
                target = root / "extracted"
                target.mkdir()
                with zipfile.ZipFile(archive, "w") as output:
                    output.writestr(name, b"firmware")
                    output.writestr(MANIFEST_NAME, b"{}")
                with self.assertRaisesRegex(ToolkitError, "unsafe path in firmware archive"):
                    _extract_archive(archive, target)
                self.assertEqual(list(target.iterdir()), [])

    def test_normal_nested_package_paths_still_extract(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "package.zip"
            target = root / "extracted"
            target.mkdir()
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("release/images/app.bin", b"firmware")
                output.writestr("release/" + MANIFEST_NAME, b"{}")
            manifest = _extract_archive(archive, target)
            self.assertEqual(manifest, target / "release" / MANIFEST_NAME)
            self.assertEqual((target / "release/images/app.bin").read_bytes(), b"firmware")


if __name__ == "__main__":
    unittest.main()
