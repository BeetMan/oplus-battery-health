from __future__ import annotations

import subprocess
import tempfile
import threading
import time
from pathlib import Path
import unittest
from unittest import mock

import battery_core as core


class WindowsSupportTests(unittest.TestCase):
    def test_finds_bundled_windows_adb(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp:
            adb = Path(temp) / "platform-tools" / "adb.exe"
            adb.parent.mkdir()
            adb.touch()
            with (
                mock.patch.object(core.sys, "_MEIPASS", temp, create=True),
                mock.patch.object(core.os, "name", "nt"),
                mock.patch.object(core.shutil, "which", return_value=None),
                mock.patch.object(core, "COMMON_ADB_PATHS", []),
            ):
                self.assertEqual(core.find_adb(), str(adb))

    def test_adb_environment_override(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp:
            adb = Path(temp) / "adb.exe"
            adb.touch()
            with (
                mock.patch.dict(core.os.environ, {"OPLUS_ADB": str(adb)}),
                mock.patch.object(core.os, "name", "nt"),
            ):
                self.assertEqual(core.find_adb(), str(adb))

    def test_windows_adb_process_has_no_console_window(self) -> None:
        completed = subprocess.CompletedProcess(["adb", "devices"], 0, "ok", "")
        with (
            mock.patch.object(core.os, "name", "nt"),
            mock.patch.object(core.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
            mock.patch.object(core.subprocess, "run", return_value=completed) as run,
        ):
            self.assertEqual(core._run_adb("adb.exe", ["devices"]), (0, "ok", ""))
            self.assertEqual(run.call_args.kwargs["creationflags"], 0x08000000)


class ParserTests(unittest.TestCase):
    def test_gauge_info_and_health_calculation(self) -> None:
        report = core.BatteryReport(design_capacity_mah=5000)
        core._parse_logcat_lines(
            "11-18 10:00:00.000 I ostats_tpd: flag_reason:GaugeInfo "
            "soc=82 smooth_soc=83 batt_rm=4100 batt_fcc=4500 batt_soh=90 batt_cc=123",
            report,
        )
        self.assertEqual(report.gauge_fcc_mah, 4500)
        self.assertEqual(report.cycle_count, 123)
        self.assertEqual(report.gauge_batt_soh, 90)
        self.assertEqual(report.best_fcc_mah, 4500)
        self.assertEqual(report.calculated_health_pct, 90.0)

    # Verbatim (trimmed) records from a Find N3 on PHN110_17.0.0.100(CN01), logged
    # when the charger was unplugged. ColorOS 17 never prints "flag_reason:GaugeInfo".
    KEVENT_SLOW = (
        "11-26 23:09:18.750  2830  2830 E BSP_KEVENT_RECORD: OPLUS_KEVENT payload:charge_monitor"
        "$$track_ver@@3.7$$type_reason@@charge_slow$$flag_reason@@NonStandardAdatpter"
        "$$time@@[2026-11-26 23:09:18]$$power_mode@@wired$$adapter_t@@pd$$power@@18000"
        "$$start_soc@@82$$end_soc@@85$$batt_max_vol@@4379$$batt_max_curr@@-1169"
        "$$ledon_time@@19$$ledoff_time@@257$$batt_fcc@@3905$$batt_soh@@93$$batt_cc@@1074$$rechg_counts@@0"
        "$$plugin_utc_t@@1795705480$$plugout_utc_t@@1795705757$$chg_cycle_status@@0"
        "$$other@@CHGR[0 0 0 2 0], BAT[1 0 0 0 1    0 ], GAUGE[323 307 4379 4379 -918"
    )
    KEVENT_GENERAL = (
        "11-26 23:09:17.062  2830  2830 E BSP_KEVENT_RECORD: OPLUS_KEVENT payload:charge_monitor"
        "$$track_ver@@3.7$$type_reason@@general_record$$flag_reason@@ParallelChgFoldModeInfo"
        "$$time@@[2026-11-26 23:09:17]$$parachgfold_mode@@fold$$parafoldchg_elapsedsec@@276"
        "$$other@@CHGR[ 0 0 9173 1 0], BAT[ 1 0 0 0 1    0 ], "
        "GAUGE[ 314 307 4379 4379 -925     669  85  88  88  74 3286 3905], STATUS[ 0    0 0 0 0 0x0    0 0 0]"
    )
    REAL_LEVEL = (
        "11-26 23:09:17.238  6826  6903 D ostats_pullerd: PullAtomCallback handleBatteryLevel "
        "handler for realLevel = 85, uiLevel = 88"
    )

    def test_charge_monitor_record_fills_cycle_soh_and_fcc(self) -> None:
        report = core.BatteryReport(design_capacity_mah=4805)
        core._parse_logcat_lines(self.KEVENT_SLOW + "\n" + self.REAL_LEVEL, report)
        self.assertEqual(report.cycle_count, 1074)
        self.assertEqual(report.gauge_batt_soh, 93)
        self.assertEqual(report.gauge_fcc_mah, 3905)
        self.assertEqual(report.kevent_time, "2026-11-26 23:09:18")
        self.assertEqual(report.kevent_reason, "charge_slow / NonStandardAdatpter")
        self.assertEqual(report.gauge_log_time, "11-26 23:09:18.750")
        self.assertIn("batt_cc@@1074", report.raw_snippets["charge_monitor"])
        self.assertEqual(report.gauge_health_pct, 81.3)
        self.assertEqual(report.gauge_real_soc, 85)
        self.assertEqual(report.reserve_soc, 3)
        self.assertEqual(report.real_soc_log_time, "11-26 23:09:17.238")
        text = core.format_report_text(report)
        self.assertIn("充电循环次数 (batt_cc): 1074 次", text)
        self.assertIn("驱动 SOH (batt_soh): 93%", text)
        self.assertIn("记录来源: charge_monitor 拔电统计 2026-11-26 23:09:18", text)
        self.assertIn("底层真实 SOC: 85%（日志 11-26 23:09:17.238）", text)

    def test_kevent_payload_parsing_and_general_record_fallback(self) -> None:
        fields = core._parse_kevent_payload(self.KEVENT_SLOW)
        self.assertEqual(fields["payload_type"], "charge_monitor")
        self.assertEqual(fields["batt_cc"], "1074")
        self.assertEqual(fields["time"], "[2026-11-26 23:09:18]")
        self.assertEqual(fields["other"], "CHGR[0 0 0 2 0], BAT[1 0 0 0 1    0 ], GAUGE[323 307 4379 4379 -918")
        self.assertEqual(core._parse_kevent_payload("random line"), {})

        # A general_record has no batt_* fields; the last GAUGE[] slot is still batt_fcc.
        report = core.BatteryReport()
        core._parse_logcat_lines(self.KEVENT_GENERAL, report)
        self.assertEqual(report.gauge_fcc_mah, 3905)
        self.assertIsNone(report.cycle_count)
        self.assertIsNone(report.gauge_batt_soh)
        self.assertEqual(report.kevent_reason, "general_record / ParallelChgFoldModeInfo")

        # The record that carries batt_cc wins even when a general_record came later.
        both = core.BatteryReport()
        core._parse_logcat_lines(self.KEVENT_SLOW + "\n" + self.KEVENT_GENERAL, both)
        self.assertEqual(both.cycle_count, 1074)
        self.assertEqual(both.kevent_time, "2026-11-26 23:09:18")

    def test_real_level_line_does_not_invent_reserve(self) -> None:
        report = core.BatteryReport(ui_level=91)
        core._parse_logcat_lines(
            "11-26 23:10:00.000  6826  6903 D ostats_pullerd: PullAtomCallback handleBatteryLevel "
            "handler for realLevel = 90, uiLevel = 90\n",
            report,
        )
        self.assertEqual(report.gauge_real_soc, 90)
        self.assertEqual(report.reserve_soc, 0)
        # dumpsys already gave a level; the log line must not override it.
        self.assertEqual(report.ui_level, 91)
        self.assertNotIn("GaugeInfo", report.raw_snippets)
        self.assertIn("realLevel = 90", report.raw_snippets["ostats_pullerd"])

    def test_dumpsys_battery_values(self) -> None:
        report = core.BatteryReport()
        core._parse_dumpsys_battery(
            """USB powered: true
status: 2
level: 80
voltage: 4000
temperature: 285
Charge counter: 4000000
""",
            report,
        )
        self.assertEqual(report.ui_level, 80)
        self.assertEqual(report.voltage_mv, 4000)
        self.assertEqual(report.batt_temp_c, 28.5)
        self.assertEqual(report.charge_counter_mah, 4000)
        self.assertEqual(report.plug_source, "USB")


class _FakeProc:
    """Minimal stand-in for the `adb logcat` subprocess: yields lines, then waits or ends."""

    def __init__(self, lines: list[str], hold_open: bool = True) -> None:
        self._lines = lines
        self._hold_open = hold_open
        self._eof = threading.Event()
        self.returncode = None
        self.terminated = False
        self.stdout = self._iter()

    def _iter(self):
        for line in self._lines:
            yield line
        if self._hold_open:
            self._eof.wait(5)
        self.returncode = 0

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self._eof.set()

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        self.terminated = True
        self._eof.set()


class LogcatCaptureTests(unittest.TestCase):
    GAUGE = (
        "11-18 09:59:00.000  1234  1300 I ostats_tpd: flag_reason:GaugeInfo "
        "soc=44 batt_rm=1739 batt_fcc=4100 batt_soh=86 batt_cc=212"
    )
    CHARGER = (
        '11-18 09:59:05.000  1234  1301 D ChargerInfo: getInfo: '
        '{"Update":{"batteryFcc":4126,"batteryRm":1739}}'
    )

    def test_watcher_streams_lines_and_writes_daily_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = _FakeProc([self.GAUGE + "\n", self.CHARGER + "\n"], hold_open=False)
            with mock.patch.object(core.subprocess, "Popen", return_value=fake) as popen:
                watcher = core.LogcatWatcher("adb", "192.168.31.213:37591", log_dir=Path(tmp))
                watcher.start()
                watcher.wait(timeout=5)
            self.assertFalse(watcher.is_alive())
            self.assertEqual(watcher.count(), 2)
            self.assertIn("batt_cc=212", watcher.lines_text())
            assert watcher.log_path is not None
            self.assertTrue(watcher.log_path.is_file())
            self.assertIn(self.GAUGE, watcher.log_path.read_text(encoding="utf-8"))
            cmd = popen.call_args.args[0]
            self.assertEqual(cmd[:5], ["adb", "-s", "192.168.31.213:37591", "logcat", "-b"])
            self.assertEqual(cmd[-len(core.LOGCAT_TAGS) :], list(core.LOGCAT_TAGS))
            report = core.BatteryReport()
            core._parse_logcat_lines(watcher.lines_text(), report)
            self.assertEqual(report.cycle_count, 212)
            self.assertEqual(report.charger_fcc_mah, 4126)

    def test_watcher_stop_terminates_adb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = _FakeProc([self.CHARGER + "\n"])
            with mock.patch.object(core.subprocess, "Popen", return_value=fake):
                watcher = core.LogcatWatcher("adb", "s1", log_dir=Path(tmp))
                watcher.start()
                deadline = time.monotonic() + 2
                while watcher.count() == 0 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(watcher.is_alive())
                watcher.stop()
                watcher.wait(timeout=5)
            self.assertTrue(fake.terminated)
            self.assertFalse(watcher.is_alive())
            # A stop requested by the user is not a device error.
            self.assertEqual(watcher.error, "")

    def test_watcher_restarts_right_after_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            first = _FakeProc([self.CHARGER + "\n"])
            second = _FakeProc([self.GAUGE + "\n"])
            with mock.patch.object(core.subprocess, "Popen", return_value=first):
                watcher = core.LogcatWatcher("adb", "s1", log_dir=Path(tmp))
                watcher.start()
                deadline = time.monotonic() + 2
                while watcher.count() == 0 and time.monotonic() < deadline:
                    time.sleep(0.01)
                watcher.stop()
                self.assertFalse(watcher.is_alive())
            with mock.patch.object(core.subprocess, "Popen", return_value=second):
                watcher.start()
                deadline = time.monotonic() + 2
                while watcher.count() < 2 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(watcher.is_alive())
                self.assertEqual(watcher.error, "")
                watcher.stop()
            self.assertIn("batt_cc=212", watcher.lines_text())

    def test_watcher_stops_adb_started_during_stop(self) -> None:
        startup = threading.Event()
        release = threading.Event()
        fake = _FakeProc([])

        def start_adb(*args, **kwargs):
            startup.set()
            release.wait(5)
            return fake

        with tempfile.TemporaryDirectory() as tmp:
            watcher = core.LogcatWatcher("adb", "s1", log_dir=Path(tmp))
            with mock.patch.object(core.subprocess, "Popen", side_effect=start_adb):
                watcher.start()
                self.addCleanup(release.set)
                self.assertTrue(startup.wait(2))
                reader = watcher._thread
                assert reader is not None
                join = reader.join

                def allow_startup_then_join(timeout=None):
                    release.set()
                    join(timeout)

                with mock.patch.object(reader, "join", side_effect=allow_startup_then_join):
                    watcher.stop()
            self.assertTrue(fake.terminated)
            self.assertFalse(watcher.is_alive())
            self.assertEqual(watcher.error, "")

    def test_watcher_reports_log_open_failure_without_starting_adb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            watcher = core.LogcatWatcher("adb", "s1", log_dir=Path(tmp))
            with mock.patch.object(Path, "open", side_effect=PermissionError("read-only log")):
                with mock.patch.object(core.subprocess, "Popen") as popen:
                    watcher.start()
                    watcher.wait(timeout=2)
                    popen.assert_not_called()
            self.assertFalse(watcher.is_alive())
            self.assertIn("read-only log", watcher.error)

    def test_watcher_stops_adb_after_log_write_failure(self) -> None:
        fake = _FakeProc([self.CHARGER + "\n"])
        file = mock.MagicMock()
        file.__enter__.return_value.write.side_effect = [None, OSError("disk full")]
        with tempfile.TemporaryDirectory() as tmp:
            watcher = core.LogcatWatcher("adb", "s1", log_dir=Path(tmp))
            with mock.patch.object(Path, "open", return_value=file):
                with mock.patch.object(core.subprocess, "Popen", return_value=fake):
                    watcher.start()
                    watcher.wait(timeout=2)
            self.assertTrue(fake.terminated)
            self.assertFalse(watcher.is_alive())
            self.assertIn("disk full", watcher.error)

    def test_watcher_unexpected_exit_is_still_reported(self) -> None:
        fake = _FakeProc([self.CHARGER + "\n"], hold_open=False)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(core.subprocess, "Popen", return_value=fake):
                watcher = core.LogcatWatcher("adb", "s1", log_dir=Path(tmp))
                watcher.start()
                watcher.wait(timeout=5)
        self.assertFalse(watcher.is_alive())
        self.assertTrue(watcher.error)

    def test_reserve_soc_prefers_real_level_over_charge_time(self) -> None:
        real_soc = (
            "11-18 09:59:00.000  1234  1300 D ostats_pullerd: "
            "handleBatteryLevel handler for realLevel = 49, uiLevel = 50"
        )
        charge_time = "11-18 09:59:05.000  1234  1301 D charge_time: fcc=4100 reserve_soc=3"
        both = core.BatteryReport()
        core._parse_logcat_lines(real_soc + "\n" + charge_time, both)
        self.assertEqual(both.reserve_soc, 1)

        only_charge_time = core.BatteryReport()
        core._parse_logcat_lines(charge_time, only_charge_time)
        self.assertEqual(only_charge_time.reserve_soc, 3)

    def test_capture_logcat_keeps_battery_lines_from_all_buffers(self) -> None:
        lines = [
            "11-18 10:00:00.000  1  2 I SomeTag: hello world",
            "11-18 10:00:00.001  1  2 D ChargerInfo: fcc=4100",
            "11-18 10:00:00.002  1  2 I ostats_tpd: flag_reason:GaugeInfo soc=44 batt_cc=212",
            "11-18 10:00:00.003  1  2 D noise: nothing interesting",
        ]
        fake = _FakeProc(lines)
        with (
            mock.patch.object(core.subprocess, "Popen", return_value=fake) as popen,
            mock.patch.object(core.time, "sleep") as sleep,
        ):
            got = core.capture_logcat("adb", "s1", seconds=0.5)
        self.assertEqual(got, [lines[1], lines[2]])
        sleep.assert_called_once_with(0.5)
        self.assertTrue(fake.terminated)
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd, ["adb", "-s", "s1", "logcat", "-b", "all", "-v", "threadtime", "-T", "1"])
        self.assertEqual(core.summarize_tags(got), [("ChargerInfo", 1), ("ostats_tpd", 1)])

    def test_buffer_size_sysfs_and_cache_helpers(self) -> None:
        out = (
            "main: ring buffer is 256 KiB (31 KiB consumed), max entry is 4096 B, max payload is 4064 B\n"
            "system: ring buffer is 256 KiB (20 KiB consumed), max entry is 4096 B\n"
        )
        with mock.patch.object(core, "_run_adb", return_value=(0, out, "")):
            self.assertEqual(core.read_log_buffer_sizes("adb", "s"), {"main": "256 KiB", "system": "256 KiB"})
        with mock.patch.object(core, "_run_adb", return_value=(0, "", "")) as run:
            self.assertTrue(core.set_log_buffer_size("adb", "s", "4M")[0])
        self.assertEqual(run.call_args.args[1], ["logcat", "-G", "4M"])
        self.assertEqual(run.call_args.kwargs["serial"], "s")

        psy_out = "psy_charge_full=4091000\npsy_cycle_count=212\npsy_capacity=62\npsy_temp=297\npsy_status=\n"
        with mock.patch.object(core, "_run_adb", return_value=(0, psy_out, "")):
            parsed = core._read_psy_sysfs("adb", "s")
        self.assertEqual(
            parsed,
            {"psy_charge_full": "4091000", "psy_cycle_count": "212", "psy_capacity": "62", "psy_temp": "297"},
        )
        self.assertEqual(core._normalize_capacity_uah(4091000), 4091)
        self.assertEqual(core._normalize_capacity_uah(4091), 4091)
        self.assertIsNone(core._normalize_capacity_uah(None))
        self.assertEqual(core.safe_name("192.168.31.213:37591"), "192.168.31.213_37591")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(core.os.environ, {"OPLUS_BATTERY_DATA_DIR": tmp}):
            core.save_gauge_cache({"d4b5df52": {"cycle_count": 212}})
            self.assertEqual(core.load_gauge_cache(), {"d4b5df52": {"cycle_count": 212}})

    def test_collect_report_merges_stream_and_uses_stable_device_key(self) -> None:
        def fake_run(adb_path: str, args: list[str], serial: str | None = None, timeout: float = 10.0):
            cmd = " ".join(args)
            if "DEVKEY" in cmd:
                return 0, "BRAND=OPPO\nMODEL=PHN110\nDEVKEY=d4b5df52\nBASELINE_SOH=94\nHAS_SU=\n", ""
            if cmd == "shell dumpsys battery":
                return 0, "AC powered: true\nstatus: 2\nlevel: 44\nvoltage: 4000\ntemperature: 335\n", ""
            if "batterystats" in cmd:
                return 0, "  Estimated battery capacity: 4805 mAh\n", ""
            if "logcat -d" in cmd:
                return 0, self.CHARGER + "\n", ""
            if "logcat -g" in cmd:
                return 0, "main: ring buffer is 256 KiB\nsystem: ring buffer is 256 KiB\n", ""
            if "power_supply" in cmd:
                return 0, "psy_cycle_count=212\n", ""
            return 0, "", ""

        serial = "192.168.31.213:37591"
        with mock.patch.object(core, "_run_adb", side_effect=fake_run):
            streamed = core.collect_battery_report("adb", serial, log_lines=self.GAUGE + "\n")
            snapshot_only = core.collect_battery_report("adb", serial)

        # GaugeInfo comes from the live stream, charger telemetry from the fresh snapshot.
        self.assertEqual(streamed.cycle_count, 212)
        self.assertEqual(streamed.gauge_fcc_mah, 4100)
        self.assertEqual(streamed.gauge_batt_soh, 86)
        self.assertEqual(streamed.charger_fcc_mah, 4126)
        self.assertEqual(streamed.design_capacity_mah, 4805)
        self.assertEqual(streamed.device_key, "d4b5df52")
        self.assertEqual(streamed.log_source, "常驻监听 + logcat -d 快照")
        self.assertFalse(any(w.startswith("未读到循环次数") for w in streamed.warnings))

        # Without the stream the ring-buffer snapshot has no gauge record, but the
        # power_supply cycle_count fills in, so no "not captured" warning is raised.
        self.assertIsNone(snapshot_only.gauge_fcc_mah)
        self.assertEqual(snapshot_only.cycle_count, 212)
        self.assertFalse(any(w.startswith("未读到循环次数") for w in snapshot_only.warnings))
        self.assertIn("psy_cycle_count", snapshot_only.sysfs)
        self.assertIn("免 Root power_supply 节点", core.format_report_text(snapshot_only))

        # Nothing readable anywhere: the warning says how small the buffer is and what to do.
        def fake_run_bare(adb_path: str, args: list[str], serial: str | None = None, timeout: float = 10.0):
            code, out, err = fake_run(adb_path, args, serial=serial, timeout=timeout)
            return (code, "", err) if "power_supply" in " ".join(args) else (code, out, err)

        with mock.patch.object(core, "_run_adb", side_effect=fake_run_bare):
            bare = core.collect_battery_report("adb", serial)
        self.assertIsNone(bare.cycle_count)
        self.assertTrue(any("256 KiB" in w and "常驻监听" in w for w in bare.warnings))
        self.assertTrue(any("charge_monitor" in w and "拔掉" in w for w in bare.warnings))

    def test_collect_report_takes_charge_monitor_from_the_stream(self) -> None:
        def fake_run(adb_path: str, args: list[str], serial: str | None = None, timeout: float = 10.0):
            cmd = " ".join(args)
            if "DEVKEY" in cmd:
                return 0, "BRAND=OPPO\nMODEL=PHN110\nDEVKEY=d4b5df52\nBASELINE_SOH=94\nHAS_SU=\n", ""
            if cmd == "shell dumpsys battery":
                return 0, "AC powered: true\nstatus: 2\nlevel: 88\nvoltage: 4364\ntemperature: 310\n", ""
            if "batterystats" in cmd:
                return 0, "  Estimated battery capacity: 4805 mAh\n", ""
            if "logcat -d" in cmd:
                # The snapshot must listen to the tags that carry the record on this firmware.
                self.assertIn("BSP_KEVENT_RECORD:E", cmd)
                self.assertIn("ostats_pullerd:D", cmd)
                # The small ring buffer still has charge_time, but not the earlier realLevel pair.
                charge_time = "11-26 23:09:25.000  1234  1301 D charge_time: fcc=4100 reserve_soc=9"
                return 0, self.CHARGER + "\n" + charge_time + "\n", ""
            return 0, "", ""

        stream = ParserTests.KEVENT_SLOW + "\n" + ParserTests.REAL_LEVEL + "\n"
        with mock.patch.object(core, "_run_adb", side_effect=fake_run):
            report = core.collect_battery_report("adb", "192.168.31.213:37243", log_lines=stream)

        # Cycle count / SOH / FCC come from the unplugged record, live charger telemetry from the snapshot.
        self.assertEqual(report.cycle_count, 1074)
        self.assertEqual(report.cycle_log_time, "11-26 23:09:18.750")
        self.assertEqual(report.gauge_batt_soh, 93)
        self.assertEqual(report.gauge_fcc_mah, 3905)
        self.assertEqual(report.charger_fcc_mah, 4126)
        self.assertEqual(report.gauge_real_soc, 85)
        self.assertEqual(report.reserve_soc, 3)
        self.assertEqual(report.log_source, "常驻监听 + logcat -d 快照")
        self.assertEqual(report.raw_snippets["charge_monitor"], ParserTests.KEVENT_SLOW)
        self.assertFalse(any(w.startswith("未读到循环次数") for w in report.warnings))
        self.assertIn(
            "记录来源: charge_monitor 拔电统计 2026-11-26 23:09:18（charge_slow / NonStandardAdatpter）",
            core.format_report_text(report),
        )


if __name__ == "__main__":
    unittest.main()
