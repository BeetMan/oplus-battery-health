# OPlus Battery Health（OPPO / OnePlus / Realme 电池健康检测工具）

一个轻量级、**免 Root** 的 Windows / macOS 桌面工具与命令行脚本，通过 **有线 USB / 无线 ADB** 读取 OPPO、一加、真我设备的满充容量（FCC）、循环次数（Cycle Count）及多口径健康度（SOH）。

> 在较新的 ColorOS / OxygenOS 上，SELinux 可能屏蔽普通 shell 直接读取电池节点。本工具会解析系统服务暴露的遥测日志与调试接口；已 Root 的设备还会自动补充读取底层 sysfs 节点。

## 核心功能

- 有线 USB 与无线 ADB，支持无线配对、连接及 mDNS 自动发现。
- 对比设计容量、ChargerInfo FCC、GaugeInfo FCC、charge_time FCC、系统健康度基线与驱动 SOH。
- 读取循环次数、真实 SOC、剩余容量、电压、电流、功率和温度。
- 会话内缓存 GaugeInfo，避免 logcat 环形缓冲滚动后丢失循环次数。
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
3. 若提示暂无 GaugeInfo，保持连接并插拔一次充电器，等待数秒后刷新。

## 测试

```bash
python -m unittest discover -v
```

## 许可证

[MIT License](LICENSE)
