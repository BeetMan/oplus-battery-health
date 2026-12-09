#!/usr/bin/env python3
"""Core ADB and OPlus (OPPO / OnePlus / Realme) battery diagnostics reader."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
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
    # Stable per-device key (serialno or android_id) that survives new wireless ports.
    device_key: str = ""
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
    # Standard power_supply nodes readable without root (firmware dependent)
    sysfs: dict[str, str] = field(default_factory=dict)
    # Where the logcat values came from ("logcat -d 快照" / "常驻监听 + logcat -d 快照")
    log_source: str = ""

    # Timestamps & raw notes
    gauge_log_time: str = ""
    charger_log_time: str = ""
    charge_time_log_time: str = ""
    # charge_monitor kevent record (ColorOS 13+ writes it when the charger is unplugged)
    kevent_time: str = ""
    kevent_reason: str = ""
    # When the last "realLevel / uiLevel" line was logged
    real_soc_log_time: str = ""
    warnings: list[str] = field(default_factory=list)
    raw_snippets: dict[str, str] = field(default_factory=dict)
    cycle_log_time: str = ""
    cached_gauge_fields: list[str] = field(default_factory=list)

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


# Tags the firmware is known to use for gauge values:
# - ostats_tpd / charge_time: older builds print "flag_reason:GaugeInfo" lines.
# - BSP_KEVENT_RECORD: ColorOS 17 (Find N3, PHN110) prints a charge_monitor summary
#   with batt_fcc / batt_soh / batt_cc the moment the charger is unplugged.
# - ostats_pullerd: prints "realLevel = N, uiLevel = M" on every percent change.
# Use capture_logcat() to find out what an unknown device really prints.
LOGCAT_TAGS: tuple[str, ...] = (
    "ostats_tpd:I",
    "ChargerInfo:D",
    "charge_time:D",
    "BSP_KEVENT_RECORD:E",
    "ostats_pullerd:D",
)
# Lines worth keeping when hunting for gauge values in an unfiltered logcat stream.
# Keywords are anchored so "socket" or "success" do not slip in through soc/cc.
CAPTURE_PATTERN = re.compile(
    r"(?<![A-Za-z])(?:soc|fcc|soh|cc)(?![A-Za-z])|cycle|qmax|batt_|charge_full|gauge"
    r"|kevent|charge_monitor|realLevel",
    re.IGNORECASE,
)
# threadtime format: "MM-DD HH:MM:SS.mmm  PID  TID LEVEL TAG: message"
_TAG_RE = re.compile(r"^\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3}\s+\d+\s+\d+\s+[VDIWEF]\s+([^:]+):")


def data_dir() -> Path:
    """Per-user folder for live logcat logs, captures and the GaugeInfo cache."""
    override = os.environ.get("OPLUS_BATTERY_DATA_DIR")
    path = Path(override) if override else Path.home() / ".oplus_battery_health"
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_name(text: str) -> str:
    """Turn a serial or similar identifier into something usable in a file name."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text)[:80] or "device"


def summarize_tags(lines: list[str], limit: int = 15) -> list[tuple[str, int]]:
    """Count log lines per tag, most frequent first (helps spot new firmware tags)."""
    counts: dict[str, int] = {}
    for line in lines:
        m = _TAG_RE.match(line)
        if m:
            tag = m.group(1).strip()
            counts[tag] = counts.get(tag, 0) + 1
    return sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:limit]


class LogcatWatcher:
    """Streams ``adb logcat`` for one device and keeps every matching line.

    ``logcat -d`` only shows what the ring buffer still holds; 256 KiB is about
    seventeen seconds on a recent ColorOS build, so the charge_monitor record that
    carries the cycle count (written once, when the charger is unplugged) is almost
    always gone by the time the user clicks refresh.
    A watcher started once keeps appending to memory and to a daily log file.
    """

    MAX_LINES = 50000

    def __init__(
        self,
        adb_path: str,
        serial: str,
        log_dir: Path | None = None,
        tags: tuple[str, ...] = LOGCAT_TAGS,
    ) -> None:
        self.adb_path = adb_path
        self.serial = serial
        self.tags = tuple(tags)
        self.log_dir = log_dir or data_dir() / "logs"
        self.error = ""
        self._lock = threading.Lock()
        self._lines: list[str] = []
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._log_path: Path | None = None
        # Set by stop() so the reader thread does not report its own teardown as a device error.
        self._stop_requested = False

    @property
    def log_path(self) -> Path | None:
        return self._log_path

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def count(self) -> int:
        with self._lock:
            return len(self._lines)

    def lines_text(self) -> str:
        with self._lock:
            return "\n".join(self._lines)

    def wait(self, timeout: float | None = None) -> None:
        """Block until the reader thread has exited (used by tests and shutdown)."""
        if self._thread is not None:
            self._thread.join(timeout)

    def start(self) -> bool:
        if self.is_alive():
            return True
        self._stop_requested = False
        self.error = ""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        """Terminate adb and wait for the reader thread, so start() can restart immediately."""
        with self._lock:
            self._stop_requested = True
            proc = self._proc
            self._proc = None
        if proc is not None:
            self._terminate(proc)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)

    @staticmethod
    def _terminate(proc: subprocess.Popen) -> None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        except OSError:
            pass

    def _run(self) -> None:
        cmd = [self.adb_path, "-s", self.serial, "logcat", "-b", "all", "-v", "threadtime", "-s", *self.tags]
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        proc = None
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            self._log_path = self.log_dir / f"logcat-{safe_name(self.serial)}-{datetime.now():%Y%m%d}.log"
            with self._log_path.open("a", encoding="utf-8", errors="replace") as log_fh:
                if self._stop_requested:
                    return
                log_fh.write(f"# --- watcher started {datetime.now():%Y-%m-%d %H:%M:%S} ---\n")
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=creationflags,
                )
                with self._lock:
                    self._proc = proc
                    stopping = self._stop_requested
                assert proc.stdout is not None
                if not stopping:
                    for raw in proc.stdout:
                        line = raw.rstrip("\r\n")
                        if not line:
                            continue
                        with self._lock:
                            self._lines.append(line)
                            if len(self._lines) > self.MAX_LINES:
                                del self._lines[: len(self._lines) - self.MAX_LINES]
                        log_fh.write(line + "\n")
                log_fh.write(f"# --- watcher stopped {datetime.now():%Y-%m-%d %H:%M:%S} ---\n")
        except (OSError, ValueError) as exc:
            if not self._stop_requested:
                self.error = f"监听 adb logcat 失败: {exc}"
            return
        finally:
            if proc is not None:
                with self._lock:
                    # stop() takes ownership of any process it has already seen.
                    owns_process = self._proc is proc
                    if owns_process:
                        self._proc = None
                if owns_process and proc.poll() is None:
                    self._terminate(proc)
                if proc.stdout is not None:
                    proc.stdout.close()
        if self._stop_requested:
            return
        if proc.returncode not in (None, 0):
            self.error = f"adb logcat 已退出 (exit {proc.returncode})，设备可能已断开"
        else:
            self.error = "adb logcat 已断开，设备可能已断开连接"


def capture_logcat(
    adb_path: str,
    serial: str,
    seconds: float = 30.0,
    pattern: re.Pattern[str] | None = CAPTURE_PATTERN,
    max_lines: int = 5000,
) -> list[str]:
    """Stream *all* logcat buffers for ``seconds`` and return battery-related lines.

    Plug or unplug the charger while this runs: whatever tags the firmware uses
    for fcc / cc / soh / soc show up verbatim, which is the fastest way to find
    out where a new ColorOS version moved its gauge logging.
    """
    cmd = [adb_path, "-s", serial, "logcat", "-b", "all", "-v", "threadtime", "-T", "1"]
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )
    except OSError as exc:
        raise RuntimeError(f"无法启动 adb logcat: {exc}") from exc
    matched: list[str] = []

    def reader() -> None:
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                line = raw.rstrip("\r\n")
                if line and len(matched) < max_lines and (pattern is None or pattern.search(line)):
                    matched.append(line)
        except (OSError, ValueError):
            pass

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    time.sleep(seconds)
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
        except OSError:
            pass
    thread.join(timeout=2)
    return matched


def read_log_buffer_sizes(adb_path: str, serial: str) -> dict[str, str]:
    """Parse ``logcat -g`` into ``{"main": "256 KiB", ...}`` (empty when unsupported)."""
    out = _shell(adb_path, serial, "logcat -g 2>/dev/null", timeout=6.0)
    sizes: dict[str, str] = {}
    # "main: ring buffer is 256 KiB (31 KiB consumed), max entry is 4096 B, ..."
    for m in re.finditer(r"(?m)^(\w+):\s+ring buffer is\s+(.+?)(?:\s*\(|\s*$)", out):
        sizes[m.group(1)] = m.group(2)
    return sizes


def set_log_buffer_size(adb_path: str, serial: str, size: str = "4M") -> tuple[bool, str]:
    """Enlarge every logcat ring buffer on the device; the default returns after reboot."""
    rc, out, err = _run_adb(adb_path, ["logcat", "-G", size], serial=serial, timeout=8.0)
    msg = (out + "\n" + err).strip()
    if rc != 0:
        return False, msg or f"logcat -G {size} 失败 (exit {rc})"
    return True, f"日志缓冲区已调整为 {size}（重启手机后恢复默认）"


def list_battery_sysfs(adb_path: str, serial: str) -> str:
    """Return ``ls -l`` of the standard and OPlus battery sysfs directories."""
    return _shell(
        adb_path,
        serial,
        "ls -l /sys/class/power_supply/battery/ /sys/class/oplus_chg/battery/ 2>&1",
        timeout=8.0,
    )


def load_gauge_cache() -> dict[str, dict[str, Any]]:
    """Load previously captured GaugeInfo values keyed by device key."""
    try:
        data = json.loads((data_dir() / "gauge_cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_gauge_cache(cache: dict[str, dict[str, Any]]) -> None:
    """Persist the GaugeInfo cache so values survive app restarts."""
    try:
        (data_dir() / "gauge_cache.json").write_text(
            json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except (OSError, TypeError):
        pass


def _parse_kevent_payload(line: str) -> dict[str, str]:
    """Split an OPLUS kevent record "payload:charge_monitor$$key@@value$$key@@value".

    ``$$`` separates fields and ``@@`` separates a key from its value; the first
    token (``charge_monitor``) names the payload and has no value.
    """
    idx = line.find("payload:")
    if idx == -1:
        return {}
    fields: dict[str, str] = {}
    for part in line[idx + len("payload:") :].strip().split("$$"):
        key, sep, value = part.partition("@@")
        if sep:
            fields[key.strip()] = value.strip()
        elif key.strip():
            fields["payload_type"] = key.strip()
    return fields


def _parse_logcat_lines(
    text: str,
    report: BatteryReport,
    kinds: tuple[str, ...] = ("gauge", "charger", "charge_time", "kevent", "real_soc"),
) -> None:
    """Extract the latest GaugeInfo / ChargerInfo / charge_time / kevent lines into ``report``.

    ``kevent`` covers the ``BSP_KEVENT_RECORD`` charge_monitor summary (batt_fcc /
    batt_soh / batt_cc) that recent ColorOS builds write when the charger is
    unplugged; ``real_soc`` covers ``ostats_pullerd`` "realLevel / uiLevel" lines.
    """
    latest_gauge = ""
    latest_charger = ""
    latest_charge_time = ""
    latest_kevent = ""
    latest_kevent_full = ""
    latest_real_soc = ""

    for line in text.splitlines():
        if "OPLUS_KEVENT" in line and "charge_monitor" in line:
            latest_kevent = line
            if "batt_cc@@" in line:
                latest_kevent_full = line
        elif "flag_reason:GaugeInfo" in line:
            latest_gauge = line
        elif "handleBatteryLevel handler for realLevel" in line:
            latest_real_soc = line
        elif "ChargerInfo: getInfo:" in line and '"Update":' in line:
            latest_charger = line
        elif " D charge_time:" in line or "charge_time:" in line:
            if "fcc=" in line:
                latest_charge_time = line

    if latest_kevent and "kevent" in kinds:
        # Prefer a record that carries batt_cc (charge_slow / charge_fast summaries);
        # fall back to the latest record for the GAUGE[...] array it may contain.
        chosen = latest_kevent_full or latest_kevent
        report.raw_snippets["charge_monitor"] = chosen[:2000]
        m_ts = re.match(r"^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)", chosen)
        if m_ts:
            report.gauge_log_time = m_ts.group(1)
        fields = _parse_kevent_payload(chosen)
        fcc = _to_int(fields.get("batt_fcc"))
        if fcc is None:
            # GAUGE[...] ends with batt_fcc (verified on PHN110 / ColorOS 17); the
            # remaining slots are position-dependent and left alone on purpose.
            m_gauge = re.search(r"GAUGE\[([^\]]*)\]", chosen)
            if m_gauge:
                nums = [int(x) for x in re.findall(r"-?\d+", m_gauge.group(1))]
                if nums:
                    fcc = nums[-1]
        report.gauge_fcc_mah = fcc
        report.gauge_batt_soh = _to_int(fields.get("batt_soh"))
        report.cycle_count = _to_int(fields.get("batt_cc"))
        report.cycle_log_time = report.gauge_log_time if report.cycle_count is not None else ""
        report.kevent_time = fields.get("time", "").strip("[]")
        report.kevent_reason = " / ".join(
            x for x in (fields.get("type_reason"), fields.get("flag_reason")) if x
        )

    if latest_real_soc and "real_soc" in kinds:
        m = re.search(r"realLevel\s*=\s*(\d+)\s*,\s*uiLevel\s*=\s*(\d+)", latest_real_soc)
        if m:
            real, ui = int(m.group(1)), int(m.group(2))
            report.gauge_real_soc = real
            report.reserve_soc = ui - real if ui > real else 0
            if report.ui_level is None:
                report.ui_level = ui
            m_ts = re.match(r"^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)", latest_real_soc)
            if m_ts:
                report.real_soc_log_time = m_ts.group(1)
            report.raw_snippets["ostats_pullerd"] = latest_real_soc

    if latest_gauge and "gauge" in kinds:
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
        report.cycle_log_time = report.gauge_log_time if report.cycle_count is not None else ""
        if report.batt_temp_c is None:
            bt = _to_int(kv.get("batt_temp"))
            if bt is not None:
                report.batt_temp_c = round(bt / 10.0, 1)

    if latest_charger and "charger" in kinds:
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

    if latest_charge_time and "charge_time" in kinds:
        report.raw_snippets["charge_time"] = latest_charge_time
        m_ts = re.match(r"^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)", latest_charge_time)
        if m_ts:
            report.charge_time_log_time = m_ts.group(1)
        kv = _parse_kv_tokens(latest_charge_time)
        report.charge_time_fcc_mah = _to_int(kv.get("fcc"))
        report.charge_time_fcc_ratio = _to_int(kv.get("fcc_ratio"))
        # uiLevel - realLevel from ostats_pullerd is the direct measurement; the
        # charge_time figure only fills in when that line was not seen.
        if report.reserve_soc is None:
            report.reserve_soc = _to_int(kv.get("reserve_soc"))


_PSY_NODES = {
    "psy_charge_full": "charge_full",
    "psy_charge_full_design": "charge_full_design",
    "psy_cycle_count": "cycle_count",
    "psy_charge_counter": "charge_counter",
    "psy_capacity": "capacity",
    "psy_temp": "temp",
    "psy_voltage_now": "voltage_now",
    "psy_current_now": "current_now",
    "psy_status": "status",
}


def _read_psy_sysfs(adb_path: str, serial: str) -> dict[str, str]:
    """Read standard power_supply battery nodes without root (readability varies by firmware)."""
    script = "; ".join(
        f'if [ -r "/sys/class/power_supply/battery/{node}" ]; then '
        f'echo "{key}=$(cat /sys/class/power_supply/battery/{node} 2>/dev/null)"; fi'
        for key, node in _PSY_NODES.items()
    )
    out = _shell(adb_path, serial, script, timeout=6.0)
    parsed: dict[str, str] = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()
            if v:
                parsed[k.strip()] = v
    return parsed


def _normalize_capacity_uah(value: int | None) -> int | None:
    """power_supply capacities are often reported in µAh; fold anything implausible into mAh."""
    if value is None:
        return None
    return value // 1000 if value > 20000 else value


_STREAM_FIELDS = (
    "gauge_real_soc",
    "gauge_smooth_soc",
    "gauge_rm_mah",
    "gauge_fcc_mah",
    "gauge_batt_soh",
    "cycle_count",
    "gauge_log_time",
    "charge_time_fcc_mah",
    "charge_time_fcc_ratio",
    "reserve_soc",
    "charge_time_log_time",
    "kevent_time",
    "kevent_reason",
    "real_soc_log_time",
)
_STREAM_SNIPPETS = ("GaugeInfo", "charge_time", "charge_monitor", "ostats_pullerd")


def _merge_streamed_gauge(streamed: BatteryReport, report: BatteryReport) -> bool:
    """Fill gauge / charge_time / charge_monitor values from a live logcat stream where the snapshot has none."""
    changed = False
    if "ostats_pullerd" in streamed.raw_snippets and "ostats_pullerd" not in report.raw_snippets:
        report.gauge_real_soc = streamed.gauge_real_soc
        report.reserve_soc = streamed.reserve_soc
        report.real_soc_log_time = streamed.real_soc_log_time
        changed = True
    from_stream = set()
    for name in _STREAM_FIELDS:
        if getattr(report, name) in (None, "") and getattr(streamed, name) not in (None, ""):
            setattr(report, name, getattr(streamed, name))
            from_stream.add(name)
    if "cycle_count" in from_stream:
        report.cycle_log_time = streamed.cycle_log_time
    if report.batt_temp_c is None and streamed.batt_temp_c is not None:
        report.batt_temp_c = streamed.batt_temp_c
    for label in _STREAM_SNIPPETS:
        snippet = streamed.raw_snippets.get(label)
        if snippet and label not in report.raw_snippets:
            report.raw_snippets[label] = snippet
        elif (
            snippet
            and label in ("GaugeInfo", "charge_monitor")
            and from_stream.intersection(("cycle_count", "gauge_batt_soh"))
            and snippet != report.raw_snippets[label]
        ):
            report.raw_snippets[f"{label} (常驻监听)"] = snippet
    return changed or bool(from_stream)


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


def collect_battery_report(
    adb_path: str,
    serial: str,
    log_lines: str | None = None,
) -> BatteryReport:
    """Collect everything readable for one device.

    ``log_lines`` is the text accumulated by a :class:`LogcatWatcher`; it is used
    for GaugeInfo / charge_time values that the short ring-buffer snapshot no
    longer contains, while live charger telemetry still comes from the snapshot.
    """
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
        'K="$(getprop ro.serialno)"; [ -z "$K" ] && K="$(getprop ro.boot.serialno)"; '
        '[ -z "$K" ] && K="$(settings get secure android_id 2>/dev/null)"; echo "DEVKEY=$K"; '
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
    dev_key = kv_info.get("DEVKEY", "")
    report.device_key = dev_key if dev_key and dev_key != "null" else serial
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
    # and frequent ChargerInfo logs never push out the rare gauge records.
    log_out = _shell(
        adb_path,
        serial,
        "logcat -d -b all -s " + " ".join(LOGCAT_TAGS) + " 2>/dev/null",
        timeout=15.0,
    )
    _parse_logcat_lines(log_out, report)
    report.log_source = "logcat -d 快照"

    # Values the ring buffer no longer holds may still be in the live stream.
    if log_lines and log_lines.strip():
        streamed = BatteryReport()
        _parse_logcat_lines(log_lines, streamed, kinds=("gauge", "charge_time", "kevent", "real_soc"))
        if _merge_streamed_gauge(streamed, report):
            report.log_source = "常驻监听 + logcat -d 快照"

    # Standard power_supply nodes are readable without root on some firmwares.
    report.sysfs = _read_psy_sysfs(adb_path, serial)
    if report.cycle_count is None:
        report.cycle_count = _to_int(report.sysfs.get("psy_cycle_count"))
    if report.gauge_fcc_mah is None:
        report.gauge_fcc_mah = _normalize_capacity_uah(_to_int(report.sysfs.get("psy_charge_full")))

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
        buffers = read_log_buffer_sizes(adb_path, serial)
        buf_txt = ", ".join(f"{k} {v}" for k, v in buffers.items() if k in ("main", "system"))
        report.warnings.append(
            "未读到循环次数 / 驱动 batt_soh。系统只在拔掉充电器的那一刻写一条 charge_monitor 记录"
            "（标签 BSP_KEVENT_RECORD，含 batt_fcc / batt_soh / batt_cc），"
            + (f"当前日志缓冲区仅 {buf_txt}，快照里基本留不住它。" if buf_txt else "")
            + "请勾选「常驻监听 logcat」，然后拔掉再插回充电器，等几秒后刷新。"
        )
    if (
        report.charger_fcc_mah
        and report.gauge_fcc_mah
        and abs(report.charger_fcc_mah - report.gauge_fcc_mah) > 300
    ):
        report.warnings.append(
            f"检测到双口径 FCC：ChargerInfo 上报 {report.charger_fcc_mah} mAh，"
            f"驱动 batt_fcc 上报 {report.gauge_fcc_mah} mAh（常见于硅碳负极电芯的补偿口径与常规截止电压口径差异）。"
        )

    return report


def format_report_text(r: BatteryReport) -> str:
    title_name = r.market_name or f"{r.brand} {r.model}".strip() or r.serial
    soh_source = "（历史缓存）" if "gauge_batt_soh" in r.cached_gauge_fields else ""
    cycle_source = "（历史缓存）" if "cycle_count" in r.cached_gauge_fields else ""
    if r.cycle_log_time and cycle_source:
        cycle_source = f"（历史缓存 {r.cycle_log_time}）"
    soc_source = "（历史缓存）" if "gauge_real_soc" in r.cached_gauge_fields else ""
    gauge_record = "记录来源" if r.cycle_log_time == r.gauge_log_time else "FCC 记录来源"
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
        f"  驱动 SOH (batt_soh): {f'{r.gauge_batt_soh}%' if r.gauge_batt_soh is not None else '--'}{soh_source}",
        f"  charge_time fcc_ratio: {f'{r.charge_time_fcc_ratio}%' if r.charge_time_fcc_ratio is not None else '--'}",
        f"  充电循环次数 (batt_cc): {r.cycle_count if r.cycle_count is not None else '--'} 次{cycle_source}",
        *(
            [
                f"  {gauge_record}: charge_monitor 拔电统计 {r.kevent_time}"
                + (f"（{r.kevent_reason}）" if r.kevent_reason else "")
            ]
            if r.kevent_time or r.kevent_reason
            else []
        ),
        "",
        "[实时电芯与充电状态]",
        f"  UI 显示电量: {r.ui_level if r.ui_level is not None else '--'}% | "
        f"底层真实 SOC: {r.gauge_real_soc if r.gauge_real_soc is not None else '--'}%{soc_source}"
        + (f"（日志 {r.real_soc_log_time}）" if r.real_soc_log_time else "")
        + f" | 隐藏预留: {r.reserve_soc if r.reserve_soc is not None else '--'}%",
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
    if r.sysfs:
        lines.append("")
        lines.append("[免 Root power_supply 节点]")
        for k, v in r.sysfs.items():
            lines.append(f"  {k}: {v}")
    if r.log_source:
        lines.append("")
        lines.append(f"日志来源: {r.log_source}")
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
