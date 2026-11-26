# OPlus Battery Health（OPPO / OnePlus / Realme 电池健康检测工具）

一个轻量级、**免 Root** 的 Windows / macOS 桌面工具与命令行脚本，通过 **有线 USB / 无线 ADB** 读取 OPPO、一加、真我设备的满充容量（FCC）、循环次数（Cycle Count）及多口径健康度（SOH）。

> 在较新的 ColorOS / OxygenOS 上，SELinux 可能屏蔽普通 shell 直接读取电池节点。本工具会解析系统服务暴露的遥测日志与调试接口；已 Root 的设备还会自动补充读取底层 sysfs 节点。

## 核心功能

- 有线 USB 与无线 ADB，支持无线配对、连接及 mDNS 自动发现。
- 对比设计容量、ChargerInfo FCC、驱动 FCC（`batt_fcc`）、charge_time FCC、系统健康度基线与驱动 SOH。
- 读取循环次数（`batt_cc`）、真实 SOC、剩余容量、电压、电流、功率和温度。
- 兼容两代固件的电量计输出：旧固件的 `ostats_tpd` GaugeInfo 行，以及 ColorOS 17 起**拔掉充电器瞬间**写入的 `BSP_KEVENT_RECORD` charge_monitor 记录；真实 SOC / 显示电量取自 `ostats_pullerd` 的 `realLevel / uiLevel`。
- 电量计记录持久缓存：循环次数等低频数据抓到一次后按设备保存，换无线端口或重启程序都不会丢。
- **常驻监听 logcat**：启动后持续采集并落盘，不再依赖只能保留十几秒的环形缓冲区快照。
- **抓包 30 秒**：记录全部日志并筛出含 `fcc / cc / soh / soc` 的行，附标签统计，用来确认新固件把电量计数据挪到了哪个标签。
- 一键调大手机日志缓冲区（`adb logcat -G 4M`，重启后恢复），以及免 Root 的 `power_supply` 节点读取与权限查看。
- Windows 目录版可内置官方 ADB，无需另外安装 Python 或 Platform Tools，也无需在临时目录解压。
- 支持 Windows Per-Monitor V2 HiDPI，按 100% / 150% / 200% 等显示缩放调整字体与窗口，并在跨显示器时更新。

## Windows 使用

### 方式一：直接运行独立 EXE

1. 获取或自行构建 `dist/OPlusBatteryHealth-Windows.zip`，并完整解压。
2. 进入解压目录，双击 `OPlusBatteryHealth.exe`；无需安装 Python，默认构建会内置 Windows ADB。请保留同目录下的 `_internal` 文件夹。
3. 手机开启「开发者选项 → USB 调试」，连接电脑并在手机上允许调试授权。
4. 点击「扫描设备」，再点击「刷新数据」。

### 方式二：从源码运行

安装 [Python 3.9+](https://www.python.org/downloads/windows/)（安装时保留 Tcl/Tk 和 Python Launcher），然后双击 `启动电池检测.bat`，或执行：

```bat
py -3 battery_gui.py
```

源码运行需要 ADB，可通过以下任一方式提供：

- 将完整 Platform Tools 放到项目下的 `platform-tools` 文件夹（需包含 `adb.exe` 与配套 DLL）；
- 将 `adb.exe` 所在目录加入系统 `PATH`；
- 设置环境变量 `OPLUS_ADB` 为 `adb.exe` 的完整路径。

官方下载：<https://developer.android.com/tools/releases/platform-tools>

### 构建 Windows EXE

双击 `build_windows.bat`，或执行：

```bat
py -3 -m pip install -r requirements-build.txt
py -3 build_windows.py
```

脚本优先使用本机 ADB；找不到时自动从 Google 官方地址下载并打包。程序位于 `dist/OPlusBatteryHealth/OPlusBatteryHealth.exe`，同时生成便于分发的 `dist/OPlusBatteryHealth-Windows.zip`。目录版启动时不会在 `%TEMP%` 中解压。

可选参数：

```bat
py -3 build_windows.py --adb-dir "C:\path\to\platform-tools"
py -3 build_windows.py --no-adb
```

`--no-adb` 会减小体积，但目标电脑必须自行提供 ADB。

### Windows 命令行报告

```bat
py -3 battery_core.py
```

## macOS 使用

直接运行：

```bash
python3 battery_gui.py
```

也可以双击 `启动电池检测.command`。仅输出命令行报告：

```bash
python3 battery_core.py
```

打包 macOS `.app`：

```bash
python3 build_app.py
```

## 无线调试提示

1. 在手机打开「开发者选项 → 无线调试」。
2. 点击工具中的「无线配对/连接」。首次配对时，在手机点击「使用配对码配对设备」，填入配对地址和 6 位配对码。
3. 若提示「未读到循环次数 / 驱动 batt_soh」：新固件只在**拔掉充电器的那一刻**写一条 charge_monitor 记录，而 logcat 环形缓冲区通常只有 256 KiB（约十几秒），点刷新时早就没了。勾选「常驻监听 logcat」，拔掉再插回充电器，等几秒后刷新；或点「抓包 30 秒」并在倒计时内拔插充电器。旧固件则依赖 `ostats_tpd` 的 GaugeInfo 行。仍没有就看抓包结果的标签统计，把陌生的新标签补充进 `battery_core.LOGCAT_TAGS`。
4. 也可以先点「调大日志缓冲区 (4M)」让快照保留更久，或点「查看节点权限」看 `charge_full` / `cycle_count` 等节点是否对免 Root 可读（Find N3 的 ColorOS 17 上整个目录对 shell 都是 `Permission denied`）。

常驻监听的原始日志和抓包结果保存在 `~/.oplus_battery_health/logs/`（可用环境变量 `OPLUS_BATTERY_DATA_DIR` 改位置），电量计记录缓存在同目录的 `gauge_cache.json`。

## 测试

```bash
python -m unittest discover -v
```

## 许可证

[MIT License](LICENSE)
