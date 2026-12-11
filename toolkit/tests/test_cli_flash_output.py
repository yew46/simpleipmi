import contextlib
import io
import json
import unittest
from pathlib import Path
from unittest import mock

from exoanchor_toolkit import cli
from exoanchor_toolkit.errors import ToolkitError


class FlashOutputTests(unittest.TestCase):
    def setUp(self):
        self.package = mock.Mock(board="exoanchor-prototype-v2.3", version="test")
        self.package.manifest_path = Path("firmware/exoanchor-firmware.json")
        self.package.to_dict.return_value = {"board": self.package.board, "version": "test"}
        package_context = contextlib.nullcontext(self.package)
        patches = (
            mock.patch.object(cli, "open_firmware_package", return_value=package_context),
            mock.patch.object(cli, "ensure_network_ota_allowed"),
            mock.patch.object(cli, "load_board_identity_credential"),
            mock.patch.object(cli, "verify_package_profile"),
            mock.patch.object(cli, "build_esptool_command", return_value=["esptool"]),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        client_patch = mock.patch.object(cli, "DeviceHttpClient")
        self.client = client_patch.start().return_value
        self.client.target.base_url = "https://192.0.2.10"
        self.addCleanup(client_patch.stop)
        updater_patch = mock.patch.object(cli, "NetworkOtaUpdater")
        self.updater = updater_patch.start().return_value
        self.updater.update.return_value = ["Uploaded application", "Reboot skipped"]
        self.addCleanup(updater_patch.stop)

    def run_flash(self, transport="network", *options):
        arguments = [
            "firmware", "flash", "firmware", "--transport", transport,
            "--port", "/dev/test", "--device", "192.0.2.10", *options,
        ]
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = cli.main(arguments)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_network_flash_json_contains_one_result_and_collected_output(self):
        code, stdout, _ = self.run_flash("network", "--yes", "--json", "--no-reboot")
        self.assertEqual(code, 0)
        result = json.loads(stdout)
        self.assertEqual(result["transport"], "network")
        self.assertEqual(result["target"], "https://192.0.2.10")
        self.assertEqual(result["package"], self.package.to_dict())
        self.assertEqual(result["output"], self.updater.update.return_value)
        self.updater.update.assert_called_once_with(self.package, reboot=False)

    def test_uart_flash_json_retains_output_and_identity_verification(self):
        def flash(*args, output=print, **kwargs):
            output("Writing verified images")
            return {"identity_verified": True}

        with mock.patch.object(cli, "flash_firmware", side_effect=flash):
            code, stdout, _ = self.run_flash("uart", "--yes", "--json")
        self.assertEqual(code, 0)
        result = json.loads(stdout)
        self.assertEqual(result["output"], ["Writing verified images"])
        self.assertEqual(result["verification"], {"identity_verified": True})

    def test_text_output_and_dry_run_remain_compatible(self):
        code, stdout, _ = self.run_flash("network", "--yes")
        self.assertEqual(code, 0)
        self.assertEqual(stdout, "Uploaded application\nReboot skipped\n")
        self.updater.update.reset_mock()
        code, stdout, _ = self.run_flash("network", "--dry-run", "--json")
        self.assertEqual(code, 0)
        self.assertIn("command", json.loads(stdout))
        self.updater.update.assert_not_called()

    def test_json_confirmation_prompt_uses_stderr(self):
        with (
            mock.patch.object(cli.sys.stdin, "isatty", return_value=True),
            mock.patch("builtins.input", return_value=f"FLASH {self.package.board}"),
        ):
            code, stdout, stderr = self.run_flash("network", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["transport"], "network")
        self.assertIn("Type `FLASH", stderr)

    def test_failed_flash_does_not_emit_a_success_document(self):
        self.updater.update.side_effect = ToolkitError("upload failed")
        code, stdout, stderr = self.run_flash("network", "--yes", "--json")
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertIn("upload failed", stderr)


if __name__ == "__main__":
    unittest.main()
