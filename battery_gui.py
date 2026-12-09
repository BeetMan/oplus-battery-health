#!/usr/bin/env python3
"""Desktop GUI for OPlus (OPPO / OnePlus / Realme) wired & wireless ADB battery diagnostics."""

from __future__ import annotations

import os
import sys
import threading
from datetime import datetime

try:
    import tkinter as tk
    from tkinter import messagebox, scrolledtext, ttk
except ModuleNotFoundError:
    # Homebrew Python often omits _tkinter; transparently re-exec with a tk-enabled Python if present.
    if os.name != "nt" and os.environ.get("OPLUS_TK_REEXEC") != "1":
        for py in (
            "/usr/local/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3",
            "/usr/bin/python3",
        ):
            if py != sys.executable and os.path.isfile(py) and os.access(py, os.X_OK):
                os.environ["OPLUS_TK_REEXEC"] = "1"
                os.execv(py, [py, *sys.argv])
    raise

from battery_core import (
    AdbDevice,
    BatteryReport,
    LogcatWatcher,
    capture_logcat,
    collect_battery_report,
    connect_wireless,
    data_dir,
    discover_mdns,
    find_adb,
    format_report_text,
    _merge_streamed_gauge,
    _parse_logcat_lines,
    list_battery_sysfs,
    list_devices,
    load_gauge_cache,
    pair_wireless,
    read_log_buffer_sizes,
    safe_name,
    save_gauge_cache,
    set_log_buffer_size,
    summarize_tags,
)

UI_FONT = "Microsoft YaHei UI" if os.name == "nt" else "PingFang SC"
MONO_FONT = "Consolas" if os.name == "nt" else "Menlo"


def _enable_windows_dpi_awareness() -> None:
    """Use Per-Monitor V2 where available, with older Windows fallbacks."""
    if os.name != "nt":
        return
    import ctypes

    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (HANDLE)-4
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (OSError, AttributeError):
        pass
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return
    except (OSError, AttributeError):
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except (OSError, AttributeError):
        pass


def _get_window_dpi(window: tk.Tk) -> int:
    if os.name == "nt":
        import ctypes

        try:
            dpi = ctypes.windll.user32.GetDpiForWindow(window.winfo_id())
            if dpi:
                return int(dpi)
        except (OSError, AttributeError):
            pass
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
            if dpi:
                return int(dpi)
        except (OSError, AttributeError):
            pass
    return 96


def _dpi_to_tk_scaling(dpi: int) -> float:
    """Tk scaling is pixels per point (72 points per inch)."""
    return dpi / 72.0


def _dpi_to_window_scale(dpi: int) -> float:
    """Pixel dimensions use the traditional Windows 96-DPI baseline."""
    return dpi / 96.0


class WirelessDialog(tk.Toplevel):
    """Modal dialog for pairing and connecting Wireless Debugging (Android 11+)."""

    def __init__(self, parent: "BatteryMonitorApp", adb_path: str) -> None:
        super().__init__(parent)
        self.parent_app = parent
        self.adb_path = adb_path
        self._mdns_scan_id = 0
        self._mdns_pair_address = ""
        self._mdns_connect_address = ""
        self.title("无线 ADB 配对与连接")
        window_scale = parent._window_scale
        self.geometry(f"{round(480 * window_scale)}x{round(360 * window_scale)}")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self._build_ui()
        self._scan_mdns()

    def _build_ui(self) -> None:
        pad = {"padx": 14, "pady": 6}
        container = ttk.Frame(self, padding=12)
        container.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            container,
            text="在手机「开发者选项 → 无线调试」中开启开关，若首次配对请点「使用配对码配对设备」。",
            wraplength=round(430 * self.parent_app._window_scale),
        ).pack(anchor="w", pady=(0, 8))

        scan_row = ttk.Frame(container)
        scan_row.pack(fill=tk.X, pady=4)
        ttk.Label(scan_row, text="局域网自动发现：").pack(side=tk.LEFT)
        ttk.Button(scan_row, text="重新扫描 mDNS", command=lambda: self._scan_mdns(refresh=True)).pack(side=tk.RIGHT)

        self.mdns_label = ttk.Label(
            container, text="正在扫描...", foreground="#555555",
            wraplength=round(430 * self.parent_app._window_scale),
        )
        self.mdns_label.pack(anchor="w", pady=(0, 8))

        pair_box = ttk.LabelFrame(container, text="1. 首次配对（已配对过可直接跳过看第 2 步）", padding=10)
        pair_box.pack(fill=tk.X, pady=6)

        row1 = ttk.Frame(pair_box)
        row1.pack(fill=tk.X, pady=3)
        ttk.Label(row1, text="配对 IP:端口", width=13).pack(side=tk.LEFT)
        self.pair_addr_var = tk.StringVar()
        ttk.Entry(row1, textvariable=self.pair_addr_var).pack(side=tk.LEFT, fill=tk.X, expand=True)

        row2 = ttk.Frame(pair_box)
        row2.pack(fill=tk.X, pady=3)
        ttk.Label(row2, text="6 位配对码", width=13).pack(side=tk.LEFT)
        self.pair_code_var = tk.StringVar()
        ttk.Entry(row2, textvariable=self.pair_code_var).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(row2, text="配对并连接", command=self._do_pair).pack(side=tk.LEFT, padx=(8, 0))

        conn_box = ttk.LabelFrame(container, text="2. 直接连接（已配对设备）", padding=10)
        conn_box.pack(fill=tk.X, pady=6)

        row3 = ttk.Frame(conn_box)
        row3.pack(fill=tk.X, pady=3)
        ttk.Label(row3, text="连接 IP:端口", width=13).pack(side=tk.LEFT)
        self.conn_addr_var = tk.StringVar()
        ttk.Entry(row3, textvariable=self.conn_addr_var).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(row3, text="连接", command=self._do_connect).pack(side=tk.LEFT, padx=(8, 0))

        self.status_var = tk.StringVar(value="")
        ttk.Label(
            container, textvariable=self.status_var, foreground="#0a66c2",
            wraplength=round(430 * self.parent_app._window_scale),
        ).pack(
            anchor="w", **pad
        )

    def _scan_mdns(self, refresh: bool = False) -> None:
        self.mdns_label.config(text="正在扫描 mDNS 服务...")
        self._mdns_scan_id += 1
        scan_id = self._mdns_scan_id

        def worker() -> None:
            services = discover_mdns(self.adb_path)

            def apply() -> None:
                if scan_id != self._mdns_scan_id or not self.winfo_exists():
                    return
                pair_addresses = [svc.address for svc in services if "pairing" in svc.service_type]
                self._mdns_pair_address = self._fill_mdns_address(
                    self.pair_addr_var, pair_addresses, self._mdns_pair_address, refresh
                )
                connect_addresses = [svc.address for svc in services if "connect" in svc.service_type]
                pair_host = self.pair_addr_var.get().strip().rpartition(":")[0]
                if pair_host:
                    connect_addresses = [addr for addr in connect_addresses if addr.rpartition(":")[0] == pair_host]
                self._mdns_connect_address = self._fill_mdns_address(
                    self.conn_addr_var, connect_addresses, self._mdns_connect_address, refresh
                )
                lines = [f"• {svc.service_type}: {svc.address}" for svc in services]
                self.mdns_label.config(
                    text="\n".join(lines) or "未发现无线调试广播，请确认手机与电脑在同一局域网且开启无线调试。"
                )

            self.parent_app._safe_after(apply)

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _fill_mdns_address(var: tk.StringVar, addresses: list[str], previous: str, refresh: bool) -> str:
        current = var.get()
        candidates = list(dict.fromkeys(addresses))
        if len(candidates) == 1 and (refresh or not current.strip()):
            address = candidates[0]
            if address != current:
                var.set(address)
                return address
        if refresh and previous and current == previous and current not in candidates:
            var.set("")
            return ""
        return previous if current == previous else ""

    def _close_after(self, delay: int) -> None:
        def close() -> None:
            if self.winfo_exists():
                self.destroy()

        self.parent_app.after(delay, close)

    def _do_pair(self) -> None:
        addr = self.pair_addr_var.get().strip()
        code = self.pair_code_var.get().strip()
        conn_addr = self.conn_addr_var.get().strip()
        mismatched_auto_connect = (
            conn_addr == self._mdns_connect_address and addr.rpartition(":")[0] != conn_addr.rpartition(":")[0]
        )
        if not addr or not code:
            self.status_var.set("请填写配对 IP:端口 和 6 位配对码。")
            return
        self.status_var.set(f"正在配对 {addr} ...")

        def worker() -> None:
            paired, msg = pair_wireless(self.adb_path, addr, code)
            msg = msg or ("配对成功" if paired else "配对失败")
            complete = paired
            if paired and conn_addr:
                if mismatched_auto_connect:
                    complete = False
                    msg += "\n请填写同一台手机的连接地址。"
                else:
                    complete, connect_msg = connect_wireless(self.adb_path, conn_addr)
                    if not complete:
                        msg += "\n连接失败"
                    if connect_msg:
                        msg += f"\n{connect_msg}"

            def done() -> None:
                if not self.winfo_exists():
                    return
                self.status_var.set(msg)
                if paired:
                    self.parent_app.refresh_devices(select_newest=True)
                if complete:
                    self._close_after(900)

            self.parent_app._safe_after(done)

        threading.Thread(target=worker, daemon=True).start()

    def _do_connect(self) -> None:
        addr = self.conn_addr_var.get().strip()
        if not addr:
            self.status_var.set("请填写连接 IP:端口。")
            return
        self.status_var.set(f"正在连接 {addr} ...")

        def worker() -> None:
            ok, msg = connect_wireless(self.adb_path, addr)

            def done() -> None:
                if not self.winfo_exists():
                    return
                self.status_var.set(msg)
                if ok:
                    self.parent_app.refresh_devices(select_newest=True)
                    self._close_after(700)

            self.parent_app._safe_after(done)

        threading.Thread(target=worker, daemon=True).start()


class BatteryMonitorApp(tk.Tk):
    """Main desktop GUI window."""

    def __init__(self) -> None:
        _enable_windows_dpi_awareness()
        super().__init__()
        self._window_dpi = 0
        self._window_scale = 1.0
        self._apply_dpi_scaling()
        self.title("OPlus 电池健康检测工具 (OPPO / OnePlus / Realme)")
        self.geometry(f"{round(860 * self._window_scale)}x{round(700 * self._window_scale)}")
        self.minsize(round(780 * self._window_scale), round(620 * self._window_scale))
        icon_png = os.path.join(os.path.dirname(os.path.abspath(__file__)), "AppIcon.png")
        if os.path.isfile(icon_png):
            try:
                self._icon_img = tk.PhotoImage(file=icon_png)
                self.iconphoto(True, self._icon_img)
            except tk.TclError:
                pass

        self.adb_path = find_adb()
        self.devices: list[AdbDevice] = []
        self.current_report: BatteryReport | None = None
        # Last observed gauge record (GaugeInfo / charge_monitor) per device, persisted so it survives restarts and
        # wireless port changes (keyed by device_key, falling back to serial).
        self.gauge_cache: dict[str, dict[str, int | str | None]] = load_gauge_cache()
        self.watchers: dict[str, LogcatWatcher] = {}
        self._busy = False
        self._capture_busy = False
        self._auto_job: str | None = None

        self._setup_styles()
        self._build_ui()
        self.bind("<Configure>", self._on_configure, add="+")
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        if not self.adb_path:
            messagebox.showerror(
                "未找到 ADB",
                "未找到 ADB。请安装 Android Platform Tools 并加入 PATH，"
                "或将 adb.exe 及配套 DLL 放入程序目录下的 platform-tools 文件夹。",
            )
        else:
            self.refresh_devices()

    def _apply_dpi_scaling(self) -> None:
        dpi = _get_window_dpi(self)
        if dpi == self._window_dpi:
            return
        self._window_dpi = dpi
        self._window_scale = _dpi_to_window_scale(dpi)
        self.tk.call("tk", "scaling", _dpi_to_tk_scaling(dpi))

    def _on_configure(self, event: tk.Event) -> None:
        # A Configure event is generated when moving between monitors.
        if event.widget is self:
            self._apply_dpi_scaling()

    def _setup_styles(self) -> None:
        style = ttk.Style(self)
        preferred_themes = ("vista", "xpnative") if os.name == "nt" else ("aqua",)
        for theme in preferred_themes:
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("CardTitle.TLabel", font=(UI_FONT, 11), foreground="#666666")
        style.configure("CardValue.TLabel", font=(UI_FONT, 20, "bold"))
        style.configure("CardSub.TLabel", font=(UI_FONT, 11), foreground="#444444")
        style.configure("Section.TLabelframe.Label", font=(UI_FONT, 12, "bold"))

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=14)
        root.pack(fill=tk.BOTH, expand=True)

        # Top control bar
        top = ttk.Frame(root)
        top.pack(fill=tk.X, pady=(0, 10))

        ttk.Label(top, text="设备:").pack(side=tk.LEFT)
        self.device_var = tk.StringVar()
        self.device_combo = ttk.Combobox(top, textvariable=self.device_var, state="readonly", width=44)
        self.device_combo.pack(side=tk.LEFT, padx=(6, 8), fill=tk.X, expand=True)
        self.device_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh_report())

        ttk.Button(top, text="扫描设备", command=self.refresh_devices).pack(side=tk.LEFT, padx=3)
        ttk.Button(top, text="无线配对/连接", command=self._open_wireless_dialog).pack(side=tk.LEFT, padx=3)
        self.refresh_btn = ttk.Button(top, text="刷新数据", command=self.refresh_report)
        self.refresh_btn.pack(side=tk.LEFT, padx=3)

        self.auto_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="自动刷新(5s)", variable=self.auto_var, command=self._toggle_auto).pack(
            side=tk.LEFT, padx=(6, 0)
        )

        # Logcat toolbox: GaugeInfo is logged rarely and the ring buffer holds ~15 s,
        # so capture it live, enlarge the buffer, or hunt for the firmware's tags.
        tools = ttk.Frame(root)
        tools.pack(fill=tk.X, pady=(0, 10))
        self.watch_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(tools, text="常驻监听 logcat", variable=self.watch_var, command=self._toggle_watch).pack(
            side=tk.LEFT
        )
        ttk.Button(tools, text="调大日志缓冲区 (4M)", command=self._enlarge_log_buffer).pack(
            side=tk.LEFT, padx=(10, 3)
        )
        ttk.Button(tools, text="抓包 30 秒", command=self._run_capture).pack(side=tk.LEFT, padx=3)
        ttk.Button(tools, text="查看节点权限", command=self._show_sysfs_perms).pack(side=tk.LEFT, padx=3)
        self.watch_label = ttk.Label(tools, text="未开启", foreground="#666666")
        self.watch_label.pack(side=tk.LEFT, padx=(12, 0))

        # Device header banner
        header = ttk.LabelFrame(root, text="设备概览", style="Section.TLabelframe", padding=10)
        header.pack(fill=tk.X, pady=(0, 10))
        self.header_label = ttk.Label(header, text="等待连接设备...", font=(UI_FONT, 12))
        self.header_label.pack(anchor="w")

        # 4 Hero Metric Cards
        cards_frame = ttk.Frame(root)
        cards_frame.pack(fill=tk.X, pady=(0, 10))
        for col in range(4):
            cards_frame.columnconfigure(col, weight=1, uniform="cards")

        self.card_fcc = self._make_card(cards_frame, 0, "驱动满充容量 (FCC)")
        self.card_health = self._make_card(cards_frame, 1, "系统健康度 vs 实测")
        self.card_cycle = self._make_card(cards_frame, 2, "充电循环次数")
        self.card_soc = self._make_card(cards_frame, 3, "实时电量 / 剩余容量")

        # Two detail columns
        details = ttk.Frame(root)
        details.pack(fill=tk.X, pady=(0, 10))
        details.columnconfigure(0, weight=1, uniform="det")
        details.columnconfigure(1, weight=1, uniform="det")

        left_box = ttk.LabelFrame(details, text="容量与健康口径明细", style="Section.TLabelframe", padding=10)
        left_box.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.left_rows = self._make_kv_table(
            left_box,
            [
                ("design", "出厂设计容量"),
                ("charger_fcc", "ChargerInfo FCC"),
                ("gauge_fcc", "GaugeInfo FCC"),
                ("charge_time_fcc", "charge_time FCC / Ratio"),
                ("baseline_soh", "系统设置基线 (baseline_soh)"),
                ("batt_soh", "BMS 驱动 SOH (batt_soh)"),
                ("cycle", "循环次数 (batt_cc)"),
                ("root_extra", "Root Sysfs 节点"),
            ],
        )

        right_box = ttk.LabelFrame(details, text="实时电芯与充电遥测", style="Section.TLabelframe", padding=10)
        right_box.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.right_rows = self._make_kv_table(
            right_box,
            [
                ("status", "充电状态 / 供电方式"),
                ("fast", "快充协议 / 功率档位"),
                ("ui_vs_real_soc", "UI 电量 / 底层真实 SOC"),
                ("rm", "实时剩余容量 (batt_rm)"),
                ("cc_counter", "Charge counter"),
                ("voltage", "电芯电压 / 充电器电压"),
                ("current_power", "电流 / 估算功率"),
                ("temp", "电池温度 / 机身温度"),
            ],
        )

        # Notes & Raw logs
        log_box = ttk.LabelFrame(root, text="诊断提示与原始日志片段", style="Section.TLabelframe", padding=8)
        log_box.pack(fill=tk.BOTH, expand=True)

        self.log_text = scrolledtext.ScrolledText(log_box, height=8, font=(MONO_FONT, 11), wrap=tk.WORD)
        self.log_text.pack(fill=tk.BOTH, expand=True)
        self.log_text.configure(state=tk.DISABLED)

        # Bottom status bar
        bottom = ttk.Frame(root)
        bottom.pack(fill=tk.X, pady=(8, 0))
        self.status_label = ttk.Label(bottom, text="就绪", foreground="#666666")
        self.status_label.pack(side=tk.LEFT)
        ttk.Button(bottom, text="复制完整报告", command=self._copy_report).pack(side=tk.RIGHT)

    def _make_card(self, parent: ttk.Frame, col: int, title: str) -> dict[str, ttk.Label]:
        frame = ttk.LabelFrame(parent, text=title, padding=10)
        frame.grid(row=0, column=col, sticky="nsew", padx=4)
        val_lbl = ttk.Label(frame, text="--", style="CardValue.TLabel")
        val_lbl.pack(anchor="w", pady=(2, 4))
        sub_lbl = ttk.Label(
            frame, text="--", style="CardSub.TLabel", wraplength=round(175 * self._window_scale)
        )
        sub_lbl.pack(anchor="w")
        return {"val": val_lbl, "sub": sub_lbl}

    def _make_kv_table(self, parent: ttk.LabelFrame, rows: list[tuple[str, str]]) -> dict[str, ttk.Label]:
        labels: dict[str, ttk.Label] = {}
        parent.columnconfigure(1, weight=1)
        for idx, (key, title) in enumerate(rows):
            ttk.Label(parent, text=title, foreground="#555555").grid(row=idx, column=0, sticky="w", pady=2)
            val = ttk.Label(parent, text="--", font=(UI_FONT, 11, "bold"))
            val.grid(row=idx, column=1, sticky="e", pady=2)
            labels[key] = val
        return labels

    def _open_wireless_dialog(self) -> None:
        if self.adb_path:
            WirelessDialog(self, self.adb_path)

    # ----- logcat toolbox -------------------------------------------------

    def _toggle_watch(self) -> None:
        if self.watch_var.get():
            if self._ensure_watcher() is not None:
                self.status_label.config(
                    text="常驻监听已开启：现在拔掉再插回充电器，几秒后点「刷新」即可读到循环次数 / 驱动 SOH"
                )
        else:
            for watcher in self.watchers.values():
                watcher.stop()
            self.watchers.clear()
        self._update_watch_label()

    def _ensure_watcher(self) -> LogcatWatcher | None:
        """Return a running watcher for the selected device, (re)starting it if needed."""
        dev = self._selected_device()
        if not self.adb_path or not dev or dev.state != "device":
            return None
        watcher = self.watchers.get(dev.serial)
        if watcher is None:
            watcher = LogcatWatcher(self.adb_path, dev.serial)
            self.watchers[dev.serial] = watcher
        if not watcher.is_alive():
            watcher.error = ""
            watcher.start()
        return watcher

    def _update_watch_label(self) -> None:
        if not self.watch_var.get():
            self.watch_label.config(text="未开启", foreground="#666666")
            return
        dev = self._selected_device()
        watcher = self.watchers.get(dev.serial) if dev else None
        if watcher is None:
            self.watch_label.config(text="等待选择设备", foreground="#666666")
        elif not watcher.is_alive():
            self.watch_label.config(text=f"已停止：{watcher.error or '未知原因'}", foreground="#b00020")
        else:
            name = watcher.log_path.name if watcher.log_path else ""
            self.watch_label.config(text=f"已捕获 {watcher.count()} 行 · {name}", foreground="#1b7f3b")

    def _enlarge_log_buffer(self) -> None:
        dev = self._selected_device()
        if not self.adb_path or not dev:
            return

        def worker() -> None:
            before = read_log_buffer_sizes(self.adb_path, dev.serial)
            ok, msg = set_log_buffer_size(self.adb_path, dev.serial, "4M")
            after = read_log_buffer_sizes(self.adb_path, dev.serial)

            def done() -> None:
                fmt = lambda sizes: ", ".join(f"{k}={v}" for k, v in sizes.items()) or "未知"  # noqa: E731
                if ok:
                    messagebox.showinfo("日志缓冲区", f"{msg}\n\n调整前：{fmt(before)}\n调整后：{fmt(after)}")
                else:
                    messagebox.showerror("日志缓冲区", f"{msg}\n当前：{fmt(before)}")
                self.status_label.config(text=msg)

            self._safe_after(done)

        threading.Thread(target=worker, daemon=True).start()

    def _run_capture(self, seconds: int = 30) -> None:
        dev = self._selected_device()
        if not self.adb_path or not dev or self._capture_busy:
            return
        if not messagebox.askyesno(
            "抓包 30 秒",
            "接下来 30 秒会记录全部 logcat，并保留含 fcc / cc / soh / soc 的行，\n"
            "用来确认当前固件到底用哪个标签打印电量计数据。\n\n"
            "点击「确定」后请拔掉再插回一次充电器（循环次数在拔电瞬间记录）。",
        ):
            return
        self._capture_busy = True
        self._capture_countdown(seconds)
        initial_report = self.current_report
        device_key = initial_report.device_key if initial_report and initial_report.serial == dev.serial else ""

        def worker() -> None:
            error = ""
            try:
                lines = capture_logcat(self.adb_path, dev.serial, seconds=float(seconds))
            except Exception as exc:  # noqa: BLE001 - surfaced in the status bar
                lines, error = [], str(exc)
            out_path = data_dir() / "logs" / f"capture-{safe_name(dev.serial)}-{datetime.now():%Y%m%d-%H%M%S}.txt"
            try:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
            except OSError as exc:
                error = error or f"保存失败: {exc}"

            def done() -> None:
                self._capture_busy = False
                if error and not lines:
                    self.status_label.config(text=f"抓包失败: {error}")
                    return
                tags = summarize_tags(lines)
                probe = BatteryReport(serial=dev.serial, device_key=device_key)
                _parse_logcat_lines(
                    "\n".join(lines), probe, kinds=("gauge", "charge_time", "kevent", "real_soc")
                )
                shown = lines[-300:]
                parts = [
                    f"[抓包] 共 {len(lines)} 行匹配（显示最后 {len(shown)} 行），已保存到 {out_path}",
                    "[抓包] 标签统计: " + (", ".join(f"{tag}×{n}" for tag, n in tags) or "无"),
                ]
                if probe.cycle_count is not None or probe.gauge_fcc_mah is not None:
                    parts.append(
                        "[抓包] 直接解析到电量计数据: "
                        f"循环 {probe.cycle_count} 次, FCC {probe.gauge_fcc_mah} mAh, SOH {probe.gauge_batt_soh}%"
                        + (f"，记录时间 {probe.kevent_time}" if probe.kevent_time else "")
                    )
                    current = self.current_report
                    if current is not None and current.serial == dev.serial:
                        if self._merge_capture(probe, current):
                            self._merge_gauge_cache(current)
                            self._render_report(current)
                    elif device_key:
                        self._merge_gauge_cache(probe)
                self._set_log_text("\n\n".join(parts) + "\n\n" + "\n".join(shown))
                self.status_label.config(text=f"抓包完成：{len(lines)} 行匹配，已保存到 {out_path.name}")

            self._safe_after(done)

        threading.Thread(target=worker, daemon=True).start()

    def _merge_capture(self, captured: BatteryReport, report: BatteryReport) -> bool:
        today = datetime.now().strftime("%m-%d")
        captured_time = captured.gauge_log_time
        captured_order = (bool(captured_time) and captured_time[:5] <= today, captured_time)
        updated = set()
        for name in ("gauge_fcc_mah", "gauge_batt_soh", "cycle_count"):
            value = getattr(captured, name)
            if value is None:
                continue
            current_time = report.cycle_log_time if name == "cycle_count" else report.gauge_log_time
            current_order = (bool(current_time) and current_time[:5] <= today, current_time)
            if name in report.cached_gauge_fields:
                report.cached_gauge_fields.remove(name)
            elif getattr(report, name) is not None and captured_order <= current_order:
                continue
            setattr(report, name, value)
            updated.add(name)
        if not updated:
            return False
        if "gauge_fcc_mah" in updated:
            report.gauge_log_time = captured.gauge_log_time
            report.kevent_time = captured.kevent_time
            report.kevent_reason = captured.kevent_reason
        if "cycle_count" in updated:
            report.cycle_log_time = captured.cycle_log_time
        for label in ("GaugeInfo", "charge_monitor"):
            snippet = captured.raw_snippets.get(label)
            if snippet:
                report.raw_snippets[f"{label} (抓包)"] = snippet
        _merge_streamed_gauge(captured, report)
        return True

    def _capture_countdown(self, remaining: int) -> None:
        if remaining <= 0 or not self._capture_busy:
            return
        self.status_label.config(text=f"抓包中… 剩余 {remaining} 秒，请拔掉再插回充电器")
        self.after(1000, lambda: self._capture_countdown(remaining - 1))

    def _show_sysfs_perms(self) -> None:
        dev = self._selected_device()
        if not self.adb_path or not dev:
            return
        self.status_label.config(text="正在读取 sysfs 节点权限...")

        def worker() -> None:
            try:
                text = list_battery_sysfs(self.adb_path, dev.serial)
                error = ""
            except Exception as exc:  # noqa: BLE001
                text, error = "", str(exc)

            def done() -> None:
                self._set_log_text((text or "（无输出）") + (f"\n\n错误: {error}" if error else ""))
                self.status_label.config(text="节点权限已显示（r 代表当前 adb 用户可读）")

            self._safe_after(done)

        threading.Thread(target=worker, daemon=True).start()

    def _set_log_text(self, text: str) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.insert("1.0", text)
        self.log_text.configure(state=tk.DISABLED)

    def _on_close(self) -> None:
        for watcher in self.watchers.values():
            watcher.stop()
        save_gauge_cache(self.gauge_cache)
        self.destroy()

    def _toggle_auto(self) -> None:
        if self._auto_job is not None:
            self.after_cancel(self._auto_job)
            self._auto_job = None
        if self.auto_var.get():
            self._schedule_auto()

    def _schedule_auto(self) -> None:
        if not self.auto_var.get():
            return
        self.refresh_report(silent=True)
        self._auto_job = self.after(5000, self._schedule_auto)

    def _safe_after(self, callback: object) -> None:
        try:
            if self.winfo_exists():
                self.after(0, callback)  # type: ignore[arg-type]
        except (tk.TclError, RuntimeError):
            pass

    def _selected_device(self) -> AdbDevice | None:
        idx = self.device_combo.current()
        if 0 <= idx < len(self.devices):
            return self.devices[idx]
        return None

    def refresh_devices(self, select_newest: bool = False) -> None:
        if not self.adb_path:
            return
        self.status_label.config(text="正在扫描 ADB 设备...")

        def worker() -> None:
            devs = list_devices(self.adb_path)

            def apply() -> None:
                prev_serial = self._selected_device().serial if self._selected_device() else None
                self.devices = devs
                self.device_combo["values"] = [d.display_name for d in devs]
                if not devs:
                    self.device_var.set("")
                    self.header_label.config(text="未检测到 ADB 设备，请通过 USB 连接并开启调试，或点击「无线配对/连接」。")
                    self.status_label.config(text="未检测到设备")
                    return
                target_idx = 0
                if select_newest:
                    target_idx = len(devs) - 1
                elif prev_serial:
                    for i, d in enumerate(devs):
                        if d.serial == prev_serial:
                            target_idx = i
                            break
                self.device_combo.current(target_idx)
                self.refresh_report()

            self._safe_after(apply)

        threading.Thread(target=worker, daemon=True).start()

    def refresh_report(self, silent: bool = False) -> None:
        if not self.adb_path or self._busy:
            return
        dev = self._selected_device()
        if not dev:
            return
        if dev.state != "device":
            self.header_label.config(
                text=f"设备 {dev.serial} 当前状态为「{dev.state}」——请在手机屏幕上点击「允许 USB 调试」后点击扫描设备。"
            )
            self.status_label.config(text=f"设备状态: {dev.state}")
            return

        self._busy = True
        if not silent:
            self.status_label.config(text=f"正在读取 {dev.serial} 电池数据...")
            self.refresh_btn.config(state=tk.DISABLED)

        # tkinter is not thread-safe: touch widgets here, not inside the worker.
        stream_lines = ""
        if self.watch_var.get():
            watcher = self._ensure_watcher()
            if watcher is not None:
                stream_lines = watcher.lines_text()

        def worker() -> None:
            try:
                report = collect_battery_report(self.adb_path, dev.serial, log_lines=stream_lines or None)
                error = ""
            except Exception as exc:  # noqa: BLE001 - never leave the UI stuck busy
                report, error = None, str(exc)

            def apply() -> None:
                self._busy = False
                self.refresh_btn.config(state=tk.NORMAL)
                self._update_watch_label()
                if report is None:
                    self.status_label.config(text=f"读取失败: {error}")
                    return
                self._merge_gauge_cache(report)
                self.current_report = report
                self._render_report(report)
                self.status_label.config(text=f"上次更新: {report.timestamp}")

            self._safe_after(apply)

        threading.Thread(target=worker, daemon=True).start()

    def _merge_gauge_cache(self, report: BatteryReport) -> None:
        cache = self.gauge_cache.setdefault(report.device_key or report.serial, {})
        for name in ("gauge_fcc_mah", "gauge_batt_soh", "cycle_count"):
            if name in report.cached_gauge_fields:
                continue
            value = getattr(report, name)
            if value is not None:
                cache[name] = value
            elif cache.get(name) is not None:
                setattr(report, name, cache[name])
                report.cached_gauge_fields.append(name)

        if "gauge_fcc_mah" in report.cached_gauge_fields:
            if not report.gauge_log_time:
                report.gauge_log_time = str(cache.get("gauge_log_time") or "")
            if not report.kevent_time and cache.get("kevent_time"):
                report.kevent_time = f"{cache['kevent_time']} (历史缓存)"
                report.kevent_reason = str(cache.get("kevent_reason") or "")
        elif report.gauge_fcc_mah is not None:
            if "gauge_real_soc" not in report.cached_gauge_fields:
                cache["gauge_real_soc"] = report.gauge_real_soc
            cache["gauge_log_time"] = report.gauge_log_time
            cache["kevent_time"] = report.kevent_time
            cache["kevent_reason"] = report.kevent_reason
        if (
            "gauge_fcc_mah" in report.cached_gauge_fields
            and report.gauge_real_soc is None
            and cache.get("gauge_real_soc") is not None
        ):
            report.gauge_real_soc = cache["gauge_real_soc"]  # type: ignore[assignment]
            report.cached_gauge_fields.append("gauge_real_soc")

        if "cycle_count" in report.cached_gauge_fields:
            report.cycle_log_time = str(cache.get("cycle_log_time") or "")
        elif report.cycle_count is not None:
            cache["cycle_log_time"] = report.cycle_log_time

        for label in ("GaugeInfo", "charge_monitor"):
            key = f"{label}_raw"
            previous = str(cache.get(key) or "")
            snippet = (
                report.raw_snippets.get(f"{label} (抓包)")
                or report.raw_snippets.get(f"{label} (常驻监听)")
                or report.raw_snippets.get(label)
            )
            if previous and previous != snippet and (
                "cycle_count" in report.cached_gauge_fields or "gauge_batt_soh" in report.cached_gauge_fields
            ):
                report.raw_snippets[f"{label} (历史缓存)"] = previous
            if snippet and (
                not previous or any(token in snippet for token in ("batt_cc@@", "batt_soh@@", "batt_cc=", "batt_soh="))
            ):
                cache[key] = snippet
        if report.cycle_count is not None and report.gauge_batt_soh is not None:
            report.warnings = [w for w in report.warnings if not w.startswith("未读到循环次数")]
        save_gauge_cache(self.gauge_cache)

    def _render_report(self, r: BatteryReport) -> None:
        name = r.market_name or f"{r.brand} {r.model}".strip() or r.serial
        self.header_label.config(
            text=(
                f"{name} ({r.model})   |   Android {r.android_version}   |   {r.build_id}\n"
                f"连接方式: {r.transport_type} [{r.serial}]   |   权限: {'已 Root' if r.is_rooted else '免 Root'}"
            )
        )

        # Card 1: Best FCC
        fcc = r.best_fcc_mah
        self.card_fcc["val"].config(text=f"{fcc} mAh" if fcc else "--")
        sub_fcc = []
        if r.design_capacity_mah:
            sub_fcc.append(f"标称 {r.design_capacity_mah} mAh")
        if r.gauge_fcc_mah and r.charger_fcc_mah and r.gauge_fcc_mah != r.charger_fcc_mah:
            sub_fcc.append(f"Gauge {r.gauge_fcc_mah} mAh")
        self.card_fcc["sub"].config(text=" · ".join(sub_fcc) if sub_fcc else "等待采集")

        # Card 2: Health comparison
        calc_pct = r.calculated_health_pct
        self.card_health["val"].config(text=f"{calc_pct}%" if calc_pct else "--")
        parts = []
        if r.ui_baseline_soh is not None:
            parts.append(f"设置基线 {r.ui_baseline_soh}%")
        if r.gauge_batt_soh is not None:
            soh_source = "（历史缓存）" if "gauge_batt_soh" in r.cached_gauge_fields else ""
            parts.append(f"驱动 SOH {r.gauge_batt_soh}%{soh_source}")
        self.card_health["sub"].config(text=" | ".join(parts) if parts else "按 FCC/标称折算")

        # Card 3: Cycle count
        self.card_cycle["val"].config(text=f"{r.cycle_count} 次" if r.cycle_count is not None else "--")
        if "cycle_count" in r.cached_gauge_fields:
            cycle_source = f"历史缓存 {r.cycle_log_time}".rstrip()
        elif r.cycle_log_time:
            cycle_source = f"上报时间 {r.cycle_log_time}"
        elif r.cycle_count is not None:
            cycle_source = "从设备节点读取"
        else:
            cycle_source = "监听开启后拔插充电器可读取"
        self.card_cycle["sub"].config(text=cycle_source)

        # Card 4: Live level & Rm
        rm = r.gauge_rm_mah or r.charger_rm_mah or r.charge_counter_mah
        self.card_soc["val"].config(text=f"{r.ui_level}%" if r.ui_level is not None else "--")
        soc_parts = []
        if r.gauge_real_soc is not None:
            soc_source = "（历史缓存）" if "gauge_real_soc" in r.cached_gauge_fields else ""
            soc_parts.append(f"底层 {r.gauge_real_soc}%{soc_source}")
        if rm is not None:
            soc_parts.append(f"剩余 {rm} mAh")
        self.card_soc["sub"].config(text=" · ".join(soc_parts) if soc_parts else "--")

        # Left details
        self.left_rows["design"].config(text=f"{r.design_capacity_mah} mAh" if r.design_capacity_mah else "--")
        self.left_rows["charger_fcc"].config(
            text=(
                f"{r.charger_fcc_mah} mAh ({round(r.charger_fcc_mah / r.design_capacity_mah * 100, 1)}%)"
                if r.charger_fcc_mah and r.design_capacity_mah
                else (f"{r.charger_fcc_mah} mAh" if r.charger_fcc_mah else "--")
            )
        )
        self.left_rows["gauge_fcc"].config(
            text=(
                f"{r.gauge_fcc_mah} mAh ({r.gauge_health_pct}%)"
                if r.gauge_fcc_mah and r.gauge_health_pct
                else (f"{r.gauge_fcc_mah} mAh" if r.gauge_fcc_mah else "--")
            )
        )
        ct_str = "--"
        if r.charge_time_fcc_mah or r.charge_time_fcc_ratio:
            ct_str = f"{r.charge_time_fcc_mah or '--'} mAh / {r.charge_time_fcc_ratio or '--'}%"
        self.left_rows["charge_time_fcc"].config(text=ct_str)
        self.left_rows["baseline_soh"].config(text=f"{r.ui_baseline_soh}%" if r.ui_baseline_soh is not None else "--")
        self.left_rows["batt_soh"].config(text=f"{r.gauge_batt_soh}%" if r.gauge_batt_soh is not None else "--")
        self.left_rows["cycle"].config(text=f"{r.cycle_count} 次" if r.cycle_count is not None else "--")
        self.left_rows["root_extra"].config(
            text=(
                f"Qmax={r.root_sysfs.get('oplus_batt_qmax', '--')}, vbat_uv={r.root_sysfs.get('oplus_vbat_uv', '--')}"
                if r.root_sysfs
                else "未 Root（仅使用免 Root 通道）"
            )
        )

        # Right details
        self.right_rows["status"].config(text=f"{r.charging_status or '--'} · {r.plug_source or '--'}")
        fast_txt = "是" if r.fast_charge else ("否" if r.fast_charge is False else "--")
        pwr_txt = f" ({r.cpa_power_w}W)" if r.cpa_power_w else ""
        self.right_rows["fast"].config(text=f"{fast_txt}{pwr_txt}")
        real_txt = f"{r.gauge_real_soc}%" if r.gauge_real_soc is not None else "--"
        res_txt = f" (预留 {r.reserve_soc}%)" if r.reserve_soc is not None else ""
        self.right_rows["ui_vs_real_soc"].config(
            text=f"{r.ui_level if r.ui_level is not None else '--'}% / {real_txt}{res_txt}"
        )
        self.right_rows["rm"].config(text=f"{rm} mAh" if rm is not None else "--")
        self.right_rows["cc_counter"].config(
            text=f"{r.charge_counter_mah} mAh" if r.charge_counter_mah is not None else "--"
        )
        self.right_rows["voltage"].config(
            text=f"{r.voltage_mv or '--'} mV / {r.charger_voltage_mv or '--'} mV"
        )
        self.right_rows["current_power"].config(
            text=f"{r.current_ma if r.current_ma is not None else '--'} mA / {r.power_watts if r.power_watts is not None else '--'} W"
        )
        self.right_rows["temp"].config(
            text=f"{r.batt_temp_c if r.batt_temp_c is not None else '--'} °C / {r.phone_temp_c if r.phone_temp_c is not None else '--'} °C"
        )

        # Notes & snippets
        log_lines: list[str] = []
        for w in r.warnings:
            log_lines.append(f"[提示] {w}")
        if r.log_source:
            log_lines.append(f"[日志来源] {r.log_source}")
        if r.root_sysfs:
            log_lines.append("[Root Sysfs] " + ", ".join(f"{k}={v}" for k, v in r.root_sysfs.items()))
        if r.sysfs:
            log_lines.append("[power_supply] " + ", ".join(f"{k}={v}" for k, v in r.sysfs.items()))
        for label, snippet in r.raw_snippets.items():
            log_lines.append(f"[{label}] {snippet}")
        if not log_lines:
            log_lines.append("暂无额外日志片段。")

        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.insert("1.0", "\n\n".join(log_lines))
        self.log_text.configure(state=tk.DISABLED)

    def _copy_report(self) -> None:
        if not self.current_report:
            return
        text = format_report_text(self.current_report)
        self.clipboard_clear()
        self.clipboard_append(text)
        self.status_label.config(text="完整诊断报告已复制到剪贴板")


def main() -> None:
    app = BatteryMonitorApp()
    app.mainloop()


if __name__ == "__main__":
    main()
