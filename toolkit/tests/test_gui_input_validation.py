import unittest
from unittest import mock

from exoanchor_toolkit import gui
from exoanchor_toolkit.errors import ToolkitError


class GuiInputValidationTests(unittest.TestCase):
    def test_fractional_and_nonfinite_baud_are_rejected(self):
        for value in (115200.5, float("inf"), float("-inf"), float("nan")):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ToolkitError, "baud must be an integer"):
                    gui._integer({"baud": value}, "baud", default=115200)

    def test_valid_integer_representations_remain_supported(self):
        for value in (115200, 115200.0, "115200"):
            with self.subTest(value=value):
                self.assertEqual(
                    gui._integer({"baud": value}, "baud", default=9600), 115200
                )

    def test_oversized_timeout_is_rejected_before_discovery(self):
        with mock.patch.object(gui, "discover_devices") as discover:
            with self.assertRaisesRegex(ToolkitError, "timeout must be a number"):
                gui.ToolkitController().discover({"timeout": 10 ** 400})
        discover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
