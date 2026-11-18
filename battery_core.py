#!/usr/bin/env python3
"""Core ADB and OPlus (OPPO / OnePlus / Realme) battery diagnostics reader."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


if os.name == "nt":
    COMMON_ADB_PATHS = [
        os.path.expanduser(r"~/AppData/Local/Android/Sdk/platform-tools/adb.exe"),
        os.path.expanduser(r"~/platform-tools/adb.exe"),
    ]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        COMMON_ADB_PATHS.insert(0, os.path.join(local_app_data, "Android", "Sdk", "platform-tools", "adb.exe"))
else:
    COMMON_ADB_PATHS = [
        "/opt/homebrew/bin/adb",
        "/usr/local/bin/adb",
        os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
        os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
    ]


def _is_executable_file(path: str) -> bool:
    return os.path.isfile(path) and (os.name == "nt" or os.access(path, os.X_OK))


def find_adb() -> str | None:
    """Locate adb in an app bundle, beside the app, or on the host."""
    override = os.environ.get("OPLUS_ADB")
    if override and _is_executable_file(override):
        return os.path.abspath(override)

    exe_name = "adb.exe" if os.name == "nt" else "adb"
    search_dirs = [os.path.dirname(os.path.abspath(__file__))]
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        search_dirs.insert(0, bundle_dir)
    if getattr(sys, "frozen", False):
        search_dirs.append(os.path.dirname(os.path.abspath(sys.executable)))

    for directory in dict.fromkeys(search_dirs):
        for candidate in (
            os.path.join(directory, "platform-tools", exe_name),
            os.path.join(directory, exe_name),
        ):
            if _is_executable_file(candidate):
                return candidate

    from_path = shutil.which("adb")
    if from_path:
        return from_path
    for candidate in COMMON_ADB_PATHS:
        if _is_executable_file(candidate):
            return candidate
    return None


def _run_adb(
    adb_path: str,
    args: list[str],
    serial: str | None = None,
    timeout: float = 10.0,
) -> tuple[int, str, str]:
    cmd = [adb_path]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return -1, "", f"Command timed out after {timeout}s"
    except OSError as exc:
        return -1, "", str(exc)


@dataclass
class AdbDevice:
    serial: str
    state: str
    model: str = ""
    product: str = ""
    device: str = ""
    transport_type: str = "有线 USB"

    @property
    def display_name(self) -> str:
        label = self.model or self.product or self.serial
        return f"{label} ({self.transport_type} · {self.state}) [{self.serial}]"


@dataclass
class MdnsService:
    name: str
    service_type: str
    address: str


@dataclass
class BatteryReport:
    timestamp: str = ""
    serial: str = ""
    transport_type: str = ""
    brand: str = ""
    market_name: str = ""
    model: str = ""
    android_version: str = ""
    build_id: str = ""
    is_rooted: bool = False

    # Capacities & Health
    design_capacity_mah: int | None = None
    ui_baseline_soh: int | None = None
    gauge_batt_soh: int | None = None
    cycle_count: int | None = None
    charger_fcc_mah: int | None = None
    gauge_fcc_mah: int | None = None
    charge_time_fcc_mah: int | None = None
    charge_time_fcc_ratio: int | None = None

    # Live state
    ui_level: int | None = None
    gauge_real_soc: int | None = None
    gauge_smooth_soc: int | None = None
    reserve_soc: int | None = None
    charge_counter_mah: int | None = None
    gauge_rm_mah: int | None = None
    charger_rm_mah: int | None = None
    voltage_mv: int | None = None
    current_ma: int | None = None
    batt_temp_c: float | None = None
    phone_temp_c: float | None = None
    charging_status: str = ""
    plug_source: str = ""
    fast_charge: bool | None = None
    charger_voltage_mv: int | None = None
    cpa_power_w: int | None = None

    # Root-only sysfs extras
    root_sysfs: dict[str, str] = field(default_factory=dict)

    # Timestamps & raw notes
    gauge_log_time: str = ""
    charger_log_time: str = ""
    charge_time_log_time: str = ""
    warnings: list[str] = field(default_factory=list)
    raw_snippets: dict[str, str] = field(default_factory=dict)

    @property
    def best_fcc_mah(self) -> int | None:
        root_fcc = _to_int(self.root_sysfs.get("oplus_battery_fcc"))
        return root_fcc or self.charger_fcc_mah or self.gauge_fcc_mah or self.charge_time_fcc_mah

    @property
    def calculated_health_pct(self) -> float | None:
        fcc = self.best_fcc_mah
        if fcc and self.design_capacity_mah:
            return round(fcc / self.design_capacity_mah * 100.0, 1)
        return None

    @property
    def gauge_health_pct(self) -> float | None:
        if self.gauge_fcc_mah and self.design_capacity_mah:
            return round(self.gauge_fcc_mah / self.design_capacity_mah * 100.0, 1)
        return None

    @property
    def power_watts(self) -> float | None:
        if self.voltage_mv is not None and self.current_ma is not None:
            return round(abs(self.voltage_mv * self.current_ma) / 1_000_000.0, 2)
        return None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["best_fcc_mah"] = self.best_fcc_mah
        data["calculated_health_pct"] = self.calculated_health_pct
        data["gauge_health_pct"] = self.gauge_health_pct
        data["power_watts"] = self.power_watts
        return data


def _to_int(val: Any) -> int | None:
    if val is None:
        return None
    try:
        return int(str(val).strip())
    except (ValueError, TypeError):
        return None


def _detect_transport(serial: str) -> str:
    if "_adb-tls-connect._tcp" in serial or re.match(r"^\d+\.\d+\.\d+\.\d+:\d+$", serial):
        return "无线 ADB"
    return "有线 USB"


def list_devices(adb_path: str) -> list[AdbDevice]:
    rc, out, _ = _run_adb(adb_path, ["devices", "-l"], timeout=6.0)
    if rc != 0:
        return []
    devices: list[AdbDevice] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        kv: dict[str, str] = {}
        for token in parts[2:]:
            if ":" in token:
                k, v = token.split(":", 1)
                kv[k] = v
        devices.append(
            AdbDevice(
                serial=serial,
                state=state,
                model=kv.get("model", ""),
                product=kv.get("product", ""),
                device=kv.get("device", ""),
                transport_type=_detect_transport(serial),
            )
        )
    return devices


def discover_mdns(adb_path: str) -> list[MdnsService]:
    rc, out, _ = _run_adb(adb_path, ["mdns", "services"], timeout=5.0)
    if rc != 0:
        return []
    services: list[MdnsService] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("List of discovered"):
            continue
        parts = line.split()
        if len(parts) >= 3:
            services.append(MdnsService(name=parts[0], service_type=parts[1], address=parts[2]))
    return services


def pair_wireless(adb_path: str, host_port: str, code: str) -> tuple[bool, str]:
    rc, out, err = _run_adb(adb_path, ["pair", host_port.strip(), code.strip()], timeout=12.0)
    msg = (out + "\n" + err).strip()
    return rc == 0 and "Successfully paired" in msg, msg


def connect_wireless(adb_path: str, host_port: str) -> tuple[bool, str]:
    rc, out, err = _run_adb(adb_path, ["connect", host_port.strip()], timeout=10.0)
    msg = (out + "\n" + err).strip()
    ok = rc == 0 and ("connected to" in msg or "already connected" in msg)
    return ok, msg


def _shell(adb_path: str, serial: str, cmd: str, timeout: float = 10.0) -> str:
    _, out, err = _run_adb(adb_path, ["shell", cmd], serial=serial, timeout=timeout)
    return (out or err).strip()


def _parse_dumpsys_battery(text: str, report: BatteryReport) -> None:
    status_map = {
        "1": "未知",
        "2": "充电中",
        "3": "放电中",
        "4": "未充电",
        "5": "已充满",
    }
    ac = usb = wireless = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if ":" not in line:
            continue
        key, val = [x.strip() for x in line.split(":", 1)]
        if key == "Charger voltage":
            report.charger_voltage_mv = _to_int(val)
        elif key == "Battery current":
            cur = _to_int(val)
            if cur is not None:
                report.current_ma = cur
        elif key == "ChargeFastCharger":
            report.fast_charge = val.lower() == "true"
        elif key == "PhoneTemp":
            pt = _to_int(val)
            if pt is not None:
                report.phone_temp_c = round(pt / 10.0, 1)
        elif key == "AC powered":
            ac = val.lower() == "true"
        elif key == "USB powered":
            usb = val.lower() == "true"
        elif key == "Wireless powered":
            wireless = val.lower() == "true"
        elif key == "Charge counter":
            cc = _to_int(val)
            if cc is not None:
                report.charge_counter_mah = round(cc / 1000)
        elif key == "status":
            report.charging_status = status_map.get(val, val)
        elif key == "level":
            report.ui_level = _to_int(val)
        elif key == "voltage":
            report.voltage_mv = _to_int(val)
        elif key == "temperature":
            t = _to_int(val)
            if t is not None:
                report.batt_temp_c = round(t / 10.0, 1)

    sources = [name for flag, name in [(ac, "AC 充电器"), (usb, "USB"), (wireless, "无线充电")] if flag]
    report.plug_source = " + ".join(sources) if sources else "未插电"


def _parse_kv_tokens(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for m in re.finditer(r"([A-Za-z0-9_]+)\s*[:=]\s*([^\s,]+)", text):
        result[m.group(1)] = m.group(2)
    return result


def _parse_logcat_lines(text: str, report: BatteryReport) -> None:
    latest_gauge = ""
    latest_charger = ""
    latest_charge_time = ""

    for line in text.splitlines():
        if "flag_reason:GaugeInfo" in line:
            latest_gauge = line
        elif "ChargerInfo: getInfo:" in line and '"Update":' in line:
            latest_charger = line
        elif " D charge_time:" in line or "charge_time:" in line:
            if "fcc=" in line:
                latest_charge_time = line

    if latest_gauge:
        report.raw_snippets["GaugeInfo"] = latest_gauge
        m_ts = re.match(r"^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)", latest_gauge)
        if m_ts:
            report.gauge_log_time = m_ts.group(1)
        kv = _parse_kv_tokens(latest_gauge)
        report.gauge_real_soc = _to_int(kv.get("soc"))
        report.gauge_smooth_soc = _to_int(kv.get("smooth_soc"))
        if report.ui_level is None:
            report.ui_level = _to_int(kv.get("uisoc"))
        report.gauge_rm_mah = _to_int(kv.get("batt_rm"))
        report.gauge_fcc_mah = _to_int(kv.get("batt_fcc"))
        report.gauge_batt_soh = _to_int(kv.get("batt_soh"))
        report.cycle_count = _to_int(kv.get("batt_cc"))
        if report.batt_temp_c is None:
            bt = _to_int(kv.get("batt_temp"))
            if bt is not None:
                report.batt_temp_c = round(bt / 10.0, 1)

    if latest_charger:
        report.raw_snippets["ChargerInfo"] = latest_charger
        m_ts = re.match(r"^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)", latest_charger)
        if m_ts:
            report.charger_log_time = m_ts.group(1)
        idx = latest_charger.find("{")
        if idx != -1:
            try:
                payload = json.loads(latest_charger[idx:])
                upd = payload.get("Update", {})
                report.charger_fcc_mah = _to_int(upd.get("batteryFcc"))
                report.charger_rm_mah = _to_int(upd.get("batteryRm"))
                report.cpa_power_w = _to_int(upd.get("cpaPower"))
                if report.fast_charge is None and "fastCharge" in upd:
                    report.fast_charge = bool(_to_int(upd.get("fastCharge")))
            except json.JSONDecodeError:
                pass

    if latest_charge_time:
        report.raw_snippets["charge_time"] = latest_charge_time
        m_ts = re.match(r"^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)", latest_charge_time)
        if m_ts:
            report.charge_time_log_time = m_ts.group(1)
        kv = _parse_kv_tokens(latest_charge_time)
        report.charge_time_fcc_mah = _to_int(kv.get("fcc"))
        report.charge_time_fcc_ratio = _to_int(kv.get("fcc_ratio"))
        report.reserve_soc = _to_int(kv.get("reserve_soc"))


def _read_root_sysfs(adb_path: str, serial: str) -> dict[str, str]:
    nodes = {
        "oplus_battery_fcc": "/sys/class/oplus_chg/battery/battery_fcc",
        "oplus_battery_soh": "/sys/class/oplus_chg/battery/battery_soh",
        "oplus_battery_rm": "/sys/class/oplus_chg/battery/battery_rm",
        "oplus_batt_qmax": "/sys/class/oplus_chg/battery/batt_qmax",
        "oplus_vbat_uv": "/sys/class/oplus_chg/battery/vbat_uv",
        "oplus_battery_cc": "/sys/class/oplus_chg/battery/battery_cc",
        "oplus_battery_sn": "/sys/class/oplus_chg/battery/battery_sn",
        "oplus_battery_manu_date": "/sys/class/oplus_chg/battery/battery_manu_date",
        "psy_charge_full": "/sys/class/power_supply/battery/charge_full",
        "psy_charge_full_design": "/sys/class/power_supply/battery/charge_full_design",
        "psy_cycle_count": "/sys/class/power_supply/battery/cycle_count",
    }
    script = "; ".join(
        f'if [ -r "{path}" ]; then echo "{key}=$(cat "{path}" 2>/dev/null | tr "\\n" " ")"; fi'
        for key, path in nodes.items()
    )
    out = _shell(adb_path, serial, f"su -c '{script}'", timeout=6.0)
    parsed: dict[str, str] = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()
            if v:
                parsed[k.strip()] = v
    return parsed


def collect_battery_report(adb_path: str, serial: str) -> BatteryReport:
    report = BatteryReport(
        timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        serial=serial,
        transport_type=_detect_transport(serial),
    )

    # Combine lightweight device info & settings into one shell round-trip
    info_cmd = (
        'echo "BRAND=$(getprop ro.product.brand)"; '
        'echo "MODEL=$(getprop ro.product.model)"; '
        'echo "MKT1=$(getprop ro.vendor.oplus.market.name)"; '
        'echo "MKT2=$(getprop ro.product.marketname)"; '
        'echo "MKT3=$(getprop ro.oplus.market.name)"; '
        'echo "ANDR=$(getprop ro.build.version.release)"; '
        'echo "BUILD=$(getprop ro.build.display.id)"; '
        'echo "BASELINE_SOH=$(settings get global battery_tip_health_baseline_soh 2>/dev/null)"; '
        'echo "HAS_SU=$(which su 2>/dev/null)"'
    )
    info_out = _shell(adb_path, serial, info_cmd, timeout=8.0)
    kv_info: dict[str, str] = {}
    for line in info_out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv_info[k.strip()] = v.strip()

    report.brand = kv_info.get("BRAND", "")
    report.model = kv_info.get("MODEL", "")
    report.market_name = kv_info.get("MKT1") or kv_info.get("MKT2") or kv_info.get("MKT3") or ""
    report.android_version = kv_info.get("ANDR", "")
    report.build_id = kv_info.get("BUILD", "")
    baseline = kv_info.get("BASELINE_SOH", "")
    if baseline and baseline != "null":
        report.ui_baseline_soh = _to_int(baseline)
    report.is_rooted = bool(kv_info.get("HAS_SU"))

    # dumpsys battery
    batt_out = _shell(adb_path, serial, "dumpsys battery", timeout=8.0)
    _parse_dumpsys_battery(batt_out, report)

    # Design capacity from batterystats
    cap_out = _shell(
        adb_path,
        serial,
        'dumpsys batterystats 2>/dev/null | grep -m1 "Estimated battery capacity:"',
        timeout=10.0,
    )
    m_cap = re.search(r"Estimated battery capacity:\s*(\d+)\s*mAh", cap_out)
    if m_cap:
        report.design_capacity_mah = int(m_cap.group(1))
    else:
        checkin_out = _shell(
            adb_path,
            serial,
            'dumpsys batterystats --checkin 2>/dev/null | grep -m1 "^9,0,l,bt,"',
            timeout=10.0,
        )
        cols = checkin_out.split(",")
        if len(cols) > 12:
            report.design_capacity_mah = _to_int(cols[12])

    # Filter directly by logcat tags so adbd command echoes never pollute results
    # and frequent ChargerInfo logs never push out GaugeInfo or charge_time.
    log_out = _shell(
        adb_path,
        serial,
        "logcat -d -b all -s ostats_tpd:I ChargerInfo:D charge_time:D 2>/dev/null",
        timeout=15.0,
    )
    _parse_logcat_lines(log_out, report)

    if report.is_rooted:
        report.root_sysfs = _read_root_sysfs(adb_path, serial)
        if not report.cycle_count:
            report.cycle_count = _to_int(
                report.root_sysfs.get("oplus_battery_cc") or report.root_sysfs.get("psy_cycle_count")
            )
        if not report.gauge_batt_soh:
            report.gauge_batt_soh = _to_int(report.root_sysfs.get("oplus_battery_soh"))

    # Add friendly diagnostics notes
    if report.gauge_fcc_mah is None and report.cycle_count is None:
        report.warnings.append(
            "当前 logcat 缓冲区暂无 GaugeInfo 埋点（未捕获循环次数和驱动 batt_soh），"
            "可插拔一次充电器并稍等数秒后点击刷新。"
        )
    if (
        report.charger_fcc_mah
        and report.gauge_fcc_mah
        and abs(report.charger_fcc_mah - report.gauge_fcc_mah) > 300
    ):
        report.warnings.append(
            f"检测到双口径 FCC：ChargerInfo 上报 {report.charger_fcc_mah} mAh，"
            f"GaugeInfo 上报 {report.gauge_fcc_mah} mAh（常见于硅碳负极电芯的补偿口径与常规截止电压口径差异）。"
        )

    return report


def format_report_text(r: BatteryReport) -> str:
    title_name = r.market_name or f"{r.brand} {r.model}".strip() or r.serial
    lines = [
        f"=== OPlus 电池健康诊断报告 ({r.timestamp}) ===",
        f"设备名称: {title_name} ({r.model}) | Android {r.android_version}",
        f"系统版本: {r.build_id}",
        f"连接方式: {r.transport_type} [{r.serial}] | Root: {'是' if r.is_rooted else '否'}",
        "",
        "[电池容量与健康度]",
        f"  出厂设计容量: {r.design_capacity_mah or '--'} mAh",
        f"  ChargerInfo FCC: {r.charger_fcc_mah or '--'} mAh"
        + (f" (折算健康度 {r.calculated_health_pct}%)" if r.calculated_health_pct else ""),
        f"  GaugeInfo FCC:   {r.gauge_fcc_mah or '--'} mAh"
        + (f" (折算 {r.gauge_health_pct}%)" if r.gauge_health_pct else ""),
        f"  系统设置健康度基线: {f'{r.ui_baseline_soh}%' if r.ui_baseline_soh is not None else '--'}",
        f"  驱动 SOH (batt_soh): {f'{r.gauge_batt_soh}%' if r.gauge_batt_soh is not None else '--'}",
        f"  charge_time fcc_ratio: {f'{r.charge_time_fcc_ratio}%' if r.charge_time_fcc_ratio is not None else '--'}",
        f"  充电循环次数 (batt_cc): {r.cycle_count if r.cycle_count is not None else '--'} 次",
        "",
        "[实时电芯与充电状态]",
        f"  UI 显示电量: {r.ui_level if r.ui_level is not None else '--'}% | "
        f"底层真实 SOC: {r.gauge_real_soc if r.gauge_real_soc is not None else '--'}% | "
        f"隐藏预留: {r.reserve_soc if r.reserve_soc is not None else '--'}%",
        f"  剩余容量: {r.gauge_rm_mah or r.charger_rm_mah or r.charge_counter_mah or '--'} mAh "
        f"(Charge counter: {r.charge_counter_mah or '--'} mAh)",
        f"  电压 / 电流 / 功率: {r.voltage_mv or '--'} mV / {r.current_ma if r.current_ma is not None else '--'} mA / "
        f"{r.power_watts if r.power_watts is not None else '--'} W",
        f"  温度: 电池 {r.batt_temp_c if r.batt_temp_c is not None else '--'} °C | "
        f"机身 {r.phone_temp_c if r.phone_temp_c is not None else '--'} °C",
        f"  充电状态: {r.charging_status or '--'} ({r.plug_source or '--'})"
        + (" [快充]" if r.fast_charge else ""),
    ]
    if r.root_sysfs:
        lines.append("")
        lines.append("[Root Sysfs 底层节点]")
        for k, v in r.root_sysfs.items():
            lines.append(f"  {k}: {v}")
    if r.warnings:
        lines.append("")
        lines.append("[提示]")
        for w in r.warnings:
            lines.append(f"  - {w}")
    return "\n".join(lines)


if __name__ == "__main__":
    adb = find_adb()
    if not adb:
        raise SystemExit("未找到 adb，请先安装 Android platform-tools。")
    devs = [d for d in list_devices(adb) if d.state == "device"]
    if not devs:
        raise SystemExit("未检测到已授权的 ADB 设备。")
    for d in devs:
        rep = collect_battery_report(adb, d.serial)
        print(format_report_text(rep))
        print()
