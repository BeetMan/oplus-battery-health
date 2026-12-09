from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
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

    def test_cycle_count_from_sysfs_survives_missing_fcc(self) -> None:
        cache = {"d1": {"gauge_fcc_mah": 4800, "cycle_count": 312}}
        report = BatteryReport(device_key="d1", cycle_count=320, sysfs={"psy_cycle_count": "320"})
        self._merge(cache, report)
        self.assertEqual(report.gauge_fcc_mah, 4800)
        self.assertEqual(report.cycle_count, 320)
        self.assertEqual(cache["d1"]["cycle_count"], 320)
        self.assertNotIn("cycle_count", report.cached_gauge_fields)

    def test_general_record_preserves_original_cycle_evidence(self) -> None:
        cache = {}
        complete = (
            "11-26 23:09:18.750  2830  2830 E BSP_KEVENT_RECORD: OPLUS_KEVENT payload:charge_monitor"
            "$$type_reason@@charge_slow$$time@@[2026-11-26 23:09:18]$$batt_fcc@@3905$$batt_soh@@93$$batt_cc@@1074"
        )
        general = (
            "11-26 23:10:00.062  2830  2830 E BSP_KEVENT_RECORD: OPLUS_KEVENT payload:charge_monitor"
            "$$type_reason@@general_record$$time@@[2026-11-26 23:10:00]$$other@@GAUGE[323 307 3890]"
        )
        for line in (complete, general):
            report = BatteryReport(device_key="d1")
            core._parse_logcat_lines(line, report)
            self._merge(cache, report)

        self.assertEqual(report.gauge_fcc_mah, 3890)
        self.assertEqual(report.cycle_log_time, "11-26 23:09:18.750")
        self.assertEqual(report.raw_snippets["charge_monitor"], general)
        self.assertEqual(report.raw_snippets["charge_monitor (历史缓存)"], complete)
        self.assertEqual(cache["d1"]["charge_monitor_raw"], complete)
        text = core.format_report_text(report)
        self.assertIn("1074 次（历史缓存 11-26 23:09:18.750）", text)
        self.assertIn("93%（历史缓存）", text)


class GaugeCaptureTests(unittest.TestCase):
    CAPTURE = (
        "11-26 23:11:00.000  2830  2830 E BSP_KEVENT_RECORD: OPLUS_KEVENT payload:charge_monitor"
        "$$type_reason@@charge_slow$$time@@[2026-11-26 23:11:00]$$batt_fcc@@3905$$batt_soh@@92$$batt_cc@@1075"
    )

    def _capture(self, start: BatteryReport, finish: BatteryReport) -> SimpleNamespace:
        callbacks = []
        app = object.__new__(BatteryMonitorApp)
        app.adb_path = "adb"
        app._capture_busy = False
        app._capture_countdown = mock.Mock()
        app._selected_device = lambda: SimpleNamespace(serial=start.serial)
        app._safe_after = callbacks.append
        app._set_log_text = mock.Mock()
        app._render_report = mock.Mock()
        app.current_report = start
        app.gauge_cache = {}
        app.status_label = mock.Mock()
        with TemporaryDirectory() as tmp:
            with mock.patch.multiple(
                battery_gui,
                capture_logcat=mock.Mock(return_value=[self.CAPTURE]),
                data_dir=mock.Mock(return_value=Path(tmp)),
                save_gauge_cache=mock.Mock(),
            ), mock.patch.object(battery_gui.messagebox, "askyesno", return_value=True), mock.patch.object(
                battery_gui.threading, "Thread", side_effect=lambda target, daemon: SimpleNamespace(start=target)
            ):
                app._run_capture()
                app.current_report = finish
                callbacks.pop()()
        return app

    def test_capture_replaces_cached_count_and_soh(self) -> None:
        report = BatteryReport(
            serial="s1", device_key="d1", gauge_fcc_mah=3905, cycle_count=1074, gauge_batt_soh=93,
            cycle_log_time="11-26 23:09:18.750", cached_gauge_fields=["cycle_count", "gauge_batt_soh"],
        )
        app = self._capture(report, report)
        self.assertEqual(report.cycle_count, 1075)
        self.assertEqual(report.gauge_batt_soh, 92)
        self.assertEqual(report.cached_gauge_fields, [])
        self.assertEqual(app.gauge_cache["d1"]["cycle_count"], 1075)
        app._render_report.assert_called_once_with(report)

    def test_capture_remains_with_original_device_after_switch(self) -> None:
        original = BatteryReport(serial="s1", device_key="d1")
        selected = BatteryReport(serial="s2", device_key="d2")
        app = self._capture(original, selected)
        self.assertIsNone(selected.cycle_count)
        self.assertEqual(app.gauge_cache["d1"]["cycle_count"], 1075)
        self.assertNotIn("d2", app.gauge_cache)
        app._render_report.assert_not_called()

    def test_capture_preserves_a_newer_report_when_refresh_overlaps(self) -> None:
        original = BatteryReport(serial="s1", device_key="d1")
        newer = BatteryReport(
            serial="s1", device_key="d1", gauge_fcc_mah=3880, cycle_count=1076, gauge_batt_soh=91,
            gauge_log_time="11-26 23:11:01.000", cycle_log_time="11-26 23:11:01.000",
        )
        app = self._capture(original, newer)
        self.assertEqual(newer.cycle_count, 1076)
        self.assertEqual(newer.gauge_batt_soh, 91)
        app._render_report.assert_not_called()


class MdnsScanTests(unittest.TestCase):
    PAIR = core.MdnsService("a", "_adb-tls-pairing._tcp", "10.0.0.2:39001")
    CONNECT = core.MdnsService("b", "_adb-tls-connect._tcp", "10.0.0.2:39099")
    OTHER = core.MdnsService("c", "_adb-tls-connect._tcp", "10.0.0.3:39042")

    def setUp(self) -> None:
        self.callbacks = []
        self.dialog = object.__new__(battery_gui.WirelessDialog)
        self.dialog.adb_path = "adb"
        self.dialog.parent_app = SimpleNamespace(
            _safe_after=self.callbacks.append,
            after=mock.Mock(),
            refresh_devices=mock.Mock(),
        )
        self.dialog._mdns_scan_id = 0
        self.dialog._mdns_pair_address = ""
        self.dialog._mdns_connect_address = ""
        self.dialog.mdns_label = mock.Mock()
        self.dialog.winfo_exists = mock.Mock(return_value=True)
        self.tcl = battery_gui.tk.Tcl()
        self.dialog.pair_addr_var = battery_gui.tk.StringVar(master=self.tcl)
        self.dialog.conn_addr_var = battery_gui.tk.StringVar(master=self.tcl)
        self.dialog.pair_code_var = battery_gui.tk.StringVar(master=self.tcl, value="123456")
        self.dialog.status_var = battery_gui.tk.StringVar(master=self.tcl)
        thread = mock.patch.object(
            battery_gui.threading, "Thread", side_effect=lambda target, daemon: SimpleNamespace(start=target)
        )
        thread.start()
        self.addCleanup(thread.stop)

    def _scan(self, services: list[core.MdnsService], refresh: bool = False, apply: bool = True) -> None:
        with mock.patch.object(battery_gui, "discover_mdns", return_value=services):
            self.dialog._scan_mdns(refresh=refresh)
        if apply:
            self.callbacks.pop()()

    def _addresses(self) -> tuple[str, str]:
        return self.dialog.pair_addr_var.get(), self.dialog.conn_addr_var.get()

    def test_initial_scan_only_fills_empty_fields(self) -> None:
        self._scan([self.PAIR, self.CONNECT])
        self.assertEqual(self._addresses(), (self.PAIR.address, self.CONNECT.address))
        self._scan([self.PAIR, self.CONNECT], apply=False)
        self.dialog.pair_addr_var.set("typed:1")
        self.dialog.conn_addr_var.set("typed:2")
        self.callbacks.pop()()
        self.assertEqual(self._addresses(), ("typed:1", "typed:2"))

    def test_manual_rescan_replaces_both_addresses(self) -> None:
        self.dialog.pair_addr_var.set("typed:1")
        self.dialog.conn_addr_var.set("typed:2")
        self._scan([self.PAIR, self.CONNECT], refresh=True)
        self.assertEqual(self._addresses(), (self.PAIR.address, self.CONNECT.address))

    def test_scan_matches_connect_address_to_pairing_host(self) -> None:
        self._scan([self.OTHER, self.PAIR, self.CONNECT])
        self.assertEqual(self._addresses(), (self.PAIR.address, self.CONNECT.address))

    def test_manual_rescan_clears_only_expired_auto_address(self) -> None:
        self._scan([self.PAIR, self.CONNECT])
        self._scan([self.CONNECT], refresh=True)
        self.assertEqual(self._addresses(), ("", self.CONNECT.address))
        self.dialog.pair_addr_var.set("typed:1")
        self._scan([], refresh=True)
        self.assertEqual(self._addresses(), ("typed:1", ""))

    def test_scan_result_is_ignored_after_window_closes(self) -> None:
        self._scan([self.PAIR, self.CONNECT], apply=False)
        self.dialog.winfo_exists.return_value = False
        self.dialog.mdns_label.reset_mock()
        self.callbacks.pop()()
        self.dialog.mdns_label.config.assert_not_called()
        self.assertEqual(self._addresses(), ("", ""))

    def test_older_scan_cannot_replace_newer_result(self) -> None:
        self._scan([], apply=False)
        self._scan([self.PAIR, self.CONNECT], refresh=True)
        self.callbacks.pop()()
        self.assertEqual(self._addresses(), (self.PAIR.address, self.CONNECT.address))
        self.assertIn(self.CONNECT.address, self.dialog.mdns_label.config.call_args.kwargs["text"])

    def test_pairing_reports_connection_failure_and_keeps_dialog_open(self) -> None:
        self.dialog.pair_addr_var.set(self.PAIR.address)
        self.dialog.conn_addr_var.set(self.OTHER.address)
        with mock.patch.object(battery_gui, "pair_wireless", return_value=(True, "配对成功")):
            with mock.patch.object(battery_gui, "connect_wireless", return_value=(False, "设备未响应")) as connect:
                self.dialog._do_pair()
                self.callbacks.pop()()
        connect.assert_called_once_with("adb", self.OTHER.address)
        self.assertEqual(self.dialog.status_var.get(), "配对成功\n连接失败\n设备未响应")
        self.dialog.parent_app.after.assert_not_called()

    def test_pairing_skips_auto_connection_to_different_phone(self) -> None:
        self._scan([self.OTHER])
        self.dialog.pair_addr_var.set(self.PAIR.address)
        with mock.patch.object(battery_gui, "pair_wireless", return_value=(True, "配对成功")):
            with mock.patch.object(battery_gui, "connect_wireless") as connect:
                self.dialog._do_pair()
                self.callbacks.pop()()
        connect.assert_not_called()
        self.assertIn("请填写同一台手机的连接地址", self.dialog.status_var.get())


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
