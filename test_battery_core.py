from __future__ import annotations

import subprocess
import tempfile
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


if __name__ == "__main__":
    unittest.main()
