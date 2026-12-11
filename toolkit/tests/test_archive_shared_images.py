import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from exoanchor_toolkit.firmware import (
    MANIFEST_NAME,
    THIRD_PARTY_NOTICES_NAME,
    create_firmware_archive,
    load_firmware_package,
)
from exoanchor_toolkit.releases import open_firmware_package
from tests.test_archive_errors import package_archive


class ArchiveSharedImageTests(unittest.TestCase):
    def test_shared_segment_file_is_written_once_and_round_trips(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            package = root / "package"
            package.mkdir()
            # This fixture contains only known, locally generated paths.
            with zipfile.ZipFile(io.BytesIO(package_archive())) as fixture:
                fixture.extractall(package)
            (package / THIRD_PARTY_NOTICES_NAME).write_text("Test notices\n")
            manifest = package / MANIFEST_NAME
            contents = json.loads(manifest.read_text())
            first, second = contents["segments"][:2]
            for field in ("file", "size", "sha256"):
                second[field] = first[field]
            manifest.write_text(json.dumps(contents))

            original = load_firmware_package(package)
            self.assertEqual(original.segments[0].path, original.segments[1].path)
            archive = create_firmware_archive(package, root / "release.zip")
            with open_firmware_package(archive) as restored:
                self.assertEqual(
                    [segment.to_dict() for segment in restored.segments],
                    [segment.to_dict() for segment in original.segments],
                )
            with zipfile.ZipFile(archive) as output:
                names = output.namelist()
                self.assertEqual(len(names), len(set(names)))
                self.assertEqual(names.count(first["file"]), 1)
                self.assertIn(THIRD_PARTY_NOTICES_NAME, names)
            self.assertTrue(original.segments[0].path.is_file())


if __name__ == "__main__":
    unittest.main()
