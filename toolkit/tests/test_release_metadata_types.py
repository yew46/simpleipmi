import unittest

from exoanchor_toolkit.releases import _asset_from_json, _release_from_json


class ReleaseMetadataTypeTests(unittest.TestCase):
    def setUp(self):
        self.asset = {
            "id": 42,
            "name": "exoanchor-firmware-1.0.zip",
            "browser_download_url": "https://github.com/example/project/package.zip",
            "state": "uploaded",
            "size": 128,
        }
        self.release = {
            "id": 21,
            "assets": [self.asset],
            "tag_name": "v1.0",
            "name": "Firmware 1.0",
            "published_at": "2026-01-01T00:00:00Z",
            "html_url": "https://github.com/example/project/releases/tag/v1.0",
        }

    def test_asset_numbers_must_be_json_integers(self):
        for field in ("id", "size"):
            for value in (True, False, 1.5, 2.0, "42", None):
                with self.subTest(field=field, value=value):
                    self.assertIsNone(_asset_from_json({**self.asset, field: value}))

    def test_release_id_must_be_a_json_integer(self):
        for value in (True, False, 1.5, 2.0, "21", None):
            with self.subTest(value=value):
                self.assertIsNone(_release_from_json(
                    {**self.release, "id": value}, include_prerelease=True
                ))

    def test_invalid_digest_is_not_silently_treated_as_absent(self):
        for value in (True, 123, [], {}, "", "sha256:invalid"):
            with self.subTest(value=value):
                self.assertIsNone(_asset_from_json({**self.asset, "digest": value}))

    def test_legacy_absent_digest_and_valid_digest_remain_supported(self):
        self.assertIsNotNone(_asset_from_json(self.asset))
        self.assertIsNotNone(_asset_from_json({**self.asset, "digest": None}))
        digest = "sha256:" + "ABCDEF01" * 8
        self.assertEqual(
            _asset_from_json({**self.asset, "digest": digest}).digest,
            digest.lower(),
        )
        self.assertIsNotNone(_release_from_json(self.release, include_prerelease=True))


if __name__ == "__main__":
    unittest.main()
