from __future__ import annotations

import unittest

from battery_gui import _dpi_to_tk_scaling, _dpi_to_window_scale


class DpiScalingTests(unittest.TestCase):
    def test_100_percent_scaling(self) -> None:
        self.assertAlmostEqual(_dpi_to_tk_scaling(96), 96 / 72)
        self.assertEqual(_dpi_to_window_scale(96), 1.0)

    def test_150_percent_scaling(self) -> None:
        self.assertEqual(_dpi_to_tk_scaling(144), 2.0)
        self.assertEqual(_dpi_to_window_scale(144), 1.5)

    def test_200_percent_scaling(self) -> None:
        self.assertAlmostEqual(_dpi_to_tk_scaling(192), 192 / 72)
        self.assertEqual(_dpi_to_window_scale(192), 2.0)


if __name__ == "__main__":
    unittest.main()
