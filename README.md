# OPlus Battery Health (OPPO / OnePlus / Realme 电池健康检测工具)

一个轻量级、**免 Root** 的 macOS 桌面工具与命令行脚本，用于通过 **有线 USB / 无线 ADB** 读取 OPPO、一加（OnePlus）、真我（Realme）设备的真实电池容量（FCC）、循环次数（Cycle Count）及多口径健康度（SOH）。

> **为什么需要这个工具？**
> 在较新的 ColorOS / OxygenOS 上，SELinux 会屏蔽普通 shell 读取 `/sys/class/power_supply/battery/` 与 `/sys/class/oplus_chg/battery/`；同时部分硅碳负极或双电芯机型在系统设置、驱动 SOH 与实际可用容量之间存在差异。本工具通过解析系统服务暴露的遥测日志与调试接口，在**免 Root** 状态下即可对比多项核心指标。

## 核心功能

- **有线 & 无线 ADB 全支持**：自动识别 USB 与无线 TLS ADB 设备，内置「无线配对 / 连接」弹窗（支持 `adb mdns services` 自动发现端口并完成 `adb pair` + `adb connect`）。
- **多口径电池容量与健康度对比**：
  - 出厂设计容量（`dumpsys batterystats`）
  - `ChargerInfo` 满充容量（`batteryFcc`）及折算健康度
  - `GaugeInfo`（`ostats_tpd`）电量计底层 `batt_fcc`、`batt_soh`、**循环次数 `batt_cc`** 及底层真实 `soc`
  - `charge_time` 服务中的 `fcc`、`fcc_ratio` 与隐藏预留 `reserve_soc`
  - 系统设置健康度基线（`settings get global battery_tip_health_baseline_soh`）
  - 若设备已 Root，自动补充读取 `/sys/class/oplus_chg/battery/` 下的 `batt_qmax`、`vbat_uv`、`battery_sn`、`battery_manu_date` 等节点。
- **会话内缓存**：捕获过一次 `GaugeInfo`（循环次数与驱动 `batt_soh`）后会在本次运行期间保留，不会因 `logcat` 环形缓冲滚动而丢失。
- **零第三方依赖**：纯 Python 标准库实现（`tkinter` + `adb`），并可一键打包为原生 macOS `.app` 应用。

## 环境要求

- **macOS**（命令行核心 `battery_core.py` 也可在 Linux / Windows 上运行）
- **Python 3.9+**（GUI 需要带 `tkinter` 的 Python 环境）
- **Android `adb`**（例如通过 `brew install android-platform-tools` 安装）

## 快速开始

### 1. 直接运行图形界面
```bash
python3 battery_gui.py
```
或在 macOS Finder 中双击 [启动电池检测.command](启动电池检测.command)。

### 2. 仅命令行输出报告
```bash
python3 battery_core.py
```

### 3. 打包为 macOS `.app` 应用
```bash
python3 build_app.py
```
运行后会在当前目录生成自包含通用二进制启动器的 `OPlus电池健康.app`（自动携带本机 `adb` 与自绘图标，可直接拖入「应用程序」文件夹）。

## 无线调试使用提示

1. 在手机打开 **「开发者选项 → 无线调试」**。
2. 在工具中点击 **「无线配对/连接」**，如果首次配对，在手机点击 **「使用配对码配对设备」** 并保持弹窗打开，将 6 位配对码填入工具即可完成配对并自动连接。
3. 若提示 `当前 logcat 缓冲区暂无 GaugeInfo 埋点`，在保持连接的状态下插拔一次充电器并等待数秒再点击 **「刷新数据」**，即可捕获循环次数与驱动 `batt_soh`。

## 许可证

[MIT License](LICENSE)
