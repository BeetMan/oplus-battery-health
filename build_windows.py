#!/usr/bin/env python3
"""Build a standalone Windows EXE with an optional bundled ADB."""

from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

from build_app import _generate_icon_png

ROOT_DIR = Path(__file__).resolve().parent
APP_NAME = "OPlusBatteryHealth"
PLATFORM_TOOLS_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"


def _validate_adb_dir(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    if path.is_file() and path.name.lower() == "adb.exe":
        path = path.parent
    if not (path / "adb.exe").is_file():
        raise SystemExit(f"未在 {path} 找到 adb.exe；请指定 Platform Tools 目录。")
    return path


def _download_platform_tools(directory: Path) -> Path:
    archive = directory / "platform-tools.zip"
    print(f"正在下载官方 Windows Platform Tools: {PLATFORM_TOOLS_URL}")
    request = urllib.request.Request(PLATFORM_TOOLS_URL, headers={"User-Agent": "OPlusBatteryHealth/1.0"})
    with urllib.request.urlopen(request, timeout=90) as response, archive.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            output.write(chunk)
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(directory)
    return _validate_adb_dir(directory / "platform-tools")


def _write_windows_icon(png_path: Path, ico_path: Path) -> None:
    """Create a PNG-backed ICO without requiring Pillow."""
    _generate_icon_png(str(png_path), size=256)
    png = png_path.read_bytes()
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 22)
    ico_path.write_bytes(header + entry + png)


def build(adb_arg: str | None, no_adb: bool) -> Path:
    if sys.platform != "win32":
        raise SystemExit("Windows EXE 请在 Windows 上构建。")
    if importlib.util.find_spec("PyInstaller") is None:
        raise SystemExit("缺少 PyInstaller，请先运行: py -3 -m pip install -r requirements-build.txt")

    with tempfile.TemporaryDirectory(prefix="oplus-battery-build-") as temp:
        temp_dir = Path(temp)
        adb_dir: Path | None = None
        if not no_adb:
            if adb_arg:
                adb_dir = _validate_adb_dir(adb_arg)
            else:
                from battery_core import find_adb

                existing_adb = find_adb()
                if existing_adb and existing_adb.lower().endswith(".exe"):
                    adb_dir = _validate_adb_dir(existing_adb)
                else:
                    adb_dir = _download_platform_tools(temp_dir)

        png_path = temp_dir / "AppIcon.png"
        ico_path = temp_dir / "AppIcon.ico"
        _write_windows_icon(png_path, ico_path)

        work_dir = ROOT_DIR / "build" / "windows"
        work_dir.mkdir(parents=True, exist_ok=True)
        command = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onedir",
            "--windowed",
            "--name",
            APP_NAME,
            "--distpath",
            str(ROOT_DIR / "dist"),
            "--workpath",
            str(work_dir),
            "--specpath",
            str(work_dir),
            "--icon",
            str(ico_path),
            "--add-data",
            f"{png_path}{os.pathsep}.",
        ]
        if adb_dir:
            command.extend(["--add-data", f"{adb_dir}{os.pathsep}platform-tools"])
        command.append(str(ROOT_DIR / "battery_gui.py"))
        subprocess.run(command, cwd=ROOT_DIR, check=True)

    output = ROOT_DIR / "dist" / APP_NAME / f"{APP_NAME}.exe"
    if not output.is_file():
        raise SystemExit("PyInstaller 未生成预期的 EXE。")
    archive = shutil.make_archive(
        str(ROOT_DIR / "dist" / f"{APP_NAME}-Windows"), "zip", root_dir=output.parent
    )
    print(f"构建完成: {output}")
    print(f"Windows 压缩包: {archive}")
    print("已内置 ADB。" if adb_dir else "未内置 ADB；运行时需要自行安装 Platform Tools。")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb-dir", help="包含 adb.exe 的 Windows Platform Tools 目录")
    parser.add_argument("--no-adb", action="store_true", help="不内置 ADB（运行时从 PATH 或程序目录查找）")
    args = parser.parse_args()
    build(args.adb_dir, args.no_adb)


if __name__ == "__main__":
    main()
