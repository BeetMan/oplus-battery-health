from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

import battery_core as core
import battery_gui
from battery_core import BatteryReport
from battery_gui import BatteryMonitorApp, _dpi_to_tk_scaling, _dpi_to_window_scale


class GaugeCacheTests(unittest.TestCase):
    """_merge_gauge_cache must keep low-frequency gauge values across refreshes."""

    def _merge(self, cache: dict, report: BatteryReport) -> dict:
        fake_app = SimpleNamespace(gauge_cache=cache)
        with mock.patch("battery_gui.save_gauge_cache"):
            BatteryMonitorApp._merge_gauge_cache(fake_app, report)
        return cache

    def test_record_without_cycle_count_keeps_cached_value(self) -> None:
        cache = {"d1": {"gauge_fcc_mah": 4800, "gauge_batt_soh": 96, "cycle_count": 312}}
        report = BatteryReport(device_key="d1", gauge_fcc_mah=4790, gauge_batt_soh=None, cycle_count=None)
        self._merge(cache, report)
        self.assertEqual(cache["d1"]["cycle_count"], 312)
        self.assertEqual(cache["d1"]["gauge_batt_soh"], 96)
        self.assertEqual(cache["d1"]["gauge_fcc_mah"], 4790)
        # The report gets the earlier values back so the UI keeps showing them.
        self.assertEqual(report.cycle_count, 312)
        self.assertEqual(report.gauge_batt_soh, 96)

    def test_new_cycle_count_replaces_cached_value(self) -> None:
        cache = {"d1": {"gauge_fcc_mah": 4800, "cycle_count": 312}}
        report = BatteryReport(device_key="d1", gauge_fcc_mah=4780, cycle_count=320)
        self._merge(cache, report)
        self.assertEqual(cache["d1"]["cycle_count"], 320)

    def test_no_gauge_data_fills_from_cache(self) -> None:
        cache = {"d1": {"gauge_fcc_mah": 4800, "cycle_count": 312}}
        report = BatteryReport(device_key="d1")
        self._merge(cache, report)
        self.assertEqual(report.cycle_count, 312)
        self.assertEqual(cache["d1"]["cycle_count"], 312)


class MdnsScanTests(unittest.TestCase):
    """The background mDNS scan must not overwrite an address the user is typing."""

    def _scan(self, refresh: bool, pair: str, conn: str) -> tuple[str, str]:
        done = threading.Event()
        app = SimpleNamespace(
            adb_path="adb",
            mdns_label=mock.MagicMock(),
            pair_addr_var=mock.MagicMock(**{"get.return_value": pair}),
            conn_addr_var=mock.MagicMock(**{"get.return_value": conn}),
            parent_app=SimpleNamespace(_safe_after=lambda cb: (cb(), done.set())),
        )
        services = [
            core.MdnsService("a", "_adb-tls-pairing._tcp", "10.0.0.2:39001"),
            core.MdnsService("b", "_adb-tls-connect._tcp", "10.0.0.2:39099"),
        ]
        with mock.patch.object(battery_gui, "discover_mdns", return_value=services):
            battery_gui.WirelessDialog._scan_mdns(app, refresh=refresh)
            self.assertTrue(done.wait(2))
        pair_new = app.pair_addr_var.set.call_args.args[0] if app.pair_addr_var.set.called else pair
        conn_new = app.conn_addr_var.set.call_args.args[0] if app.conn_addr_var.set.called else conn
        return pair_new, conn_new

    def test_initial_scan_only_fills_empty_fields(self) -> None:
        self.assertEqual(self._scan(False, "", ""), ("10.0.0.2:39001", "10.0.0.2:39099"))
        self.assertEqual(self._scan(False, "typed:1", "typed:2"), ("typed:1", "typed:2"))

    def test_manual_rescan_replaces_both_addresses(self) -> None:
        self.assertEqual(self._scan(True, "typed:1", "typed:2"), ("10.0.0.2:39001", "10.0.0.2:39099"))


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
