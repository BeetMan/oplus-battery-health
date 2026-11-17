#!/usr/bin/env python3
"""Build a standalone macOS .app bundle for OPlus 电池健康."""

from __future__ import annotations

import math
import os
import shutil
import struct
import subprocess
import tempfile
import zlib

APP_NAME = "OPlus电池健康"
BUNDLE_ID = "com.oplus.battery.monitor"
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
APP_PATH = os.path.join(ROOT_DIR, f"{APP_NAME}.app")


def _write_png(path: str, width: int, height: int, rgba_bytes: bytes) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw_rows = bytearray()
    stride = width * 4
    for y in range(height):
        raw_rows.append(0)
        raw_rows.extend(rgba_bytes[y * stride : (y + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


def _generate_icon_png(path: str, size: int = 512) -> None:
    """Render a crisp macOS-style battery icon (emerald gradient + white battery & pulse)."""
    buf = bytearray(size * size * 4)
    margin = size * 0.08
    box_min = margin
    box_max = size - margin
    radius = size * 0.20

    # Battery outer rect
    bx1, bx2 = size * 0.26, size * 0.70
    by1, by2 = size * 0.31, size * 0.69
    b_rad = size * 0.055
    stroke = size * 0.038

    # Battery nub (positive terminal)
    nx1, nx2 = size * 0.70, size * 0.765
    ny1, ny2 = size * 0.42, size * 0.58

    # Inner charge bar (88% stylized)
    fx1, fx2 = bx1 + stroke * 1.45, bx2 - stroke * 1.6
    fy1, fy2 = by1 + stroke * 1.45, by2 - stroke * 1.45

    def rounded_rect_sdf(px: float, py: float, x1: float, y1: float, x2: float, y2: float, r: float) -> float:
        cx = (x1 + x2) * 0.5
        cy = (y1 + y2) * 0.5
        hx = (x2 - x1) * 0.5 - r
        hy = (y2 - y1) * 0.5 - r
        dx = abs(px - cx) - hx
        dy = abs(py - cy) - hy
        return math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0) - r

    for y in range(size):
        t_y = y / (size - 1)
        for x in range(size):
            d_bg = rounded_rect_sdf(x + 0.5, y + 0.5, box_min, box_min, box_max, box_max, radius)
            if d_bg > 1.0:
                continue

            # Anti-aliased outer alpha
            alpha = max(0.0, min(1.0, 1.0 - d_bg))
            t_x = x / (size - 1)
            grad = 0.5 * t_x + 0.5 * t_y

            # Emerald-teal gradient
            r = int(12 + (16 - 12) * grad)
            g = int(185 + (135 - 185) * grad)
            b = int(129 + (115 - 129) * grad)

            # Battery body outline
            d_batt = rounded_rect_sdf(x + 0.5, y + 0.5, bx1, by1, bx2, by2, b_rad)
            on_outline = -stroke <= d_batt <= 0.8

            # Terminal nub
            d_nub = rounded_rect_sdf(x + 0.5, y + 0.5, nx1, ny1, nx2, ny2, size * 0.02)
            on_nub = d_nub <= 0.8 and (x + 0.5) >= bx2 - 1.0

            # Inner charge fill
            d_fill = rounded_rect_sdf(x + 0.5, y + 0.5, fx1, fy1, fx2, fy2, size * 0.022)
            in_fill = d_fill <= 0.6

            if on_outline or on_nub:
                r, g, b = 255, 255, 255
            elif in_fill:
                # Bright mint-white fill with subtle vertical bar look
                r, g, b = 228, 255, 242

            idx = (y * size + x) * 4
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b
            buf[idx + 3] = int(round(alpha * 255))

    _write_png(path, size, size, bytes(buf))


def _build_icns(tmp_dir: str, out_icns: str, out_png: str) -> None:
    _generate_icon_png(out_png, size=512)
    iconset = os.path.join(tmp_dir, "AppIcon.iconset")
    os.makedirs(iconset, exist_ok=True)
    sizes = [16, 32, 64, 128, 256, 512]
    for s in sizes:
        subprocess.run(
            ["sips", "-z", str(s), str(s), out_png, "--out", os.path.join(iconset, f"icon_{s}x{s}.png")],
            check=True,
            capture_output=True,
        )
        if s <= 256:
            s2 = s * 2
            subprocess.run(
                ["sips", "-z", str(s2), str(s2), out_png, "--out", os.path.join(iconset, f"icon_{s}x{s}@2x.png")],
                check=True,
                capture_output=True,
            )
    shutil.copy2(out_png, os.path.join(iconset, "icon_256x256@2x.png"))
    subprocess.run(["iconutil", "-c", "icns", iconset, "-o", out_icns], check=True)


def _compile_launcher(tmp_dir: str, out_bin: str) -> None:
    c_src = os.path.join(tmp_dir, "launcher.c")
    code = r'''
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int is_executable(const char *path) {
    return path && access(path, X_OK) == 0;
}

static int has_tkinter(const char *py) {
    if (!is_executable(py)) return 0;
    char cmd[PATH_MAX + 64];
    snprintf(cmd, sizeof(cmd), "\"%s\" -c \"import tkinter\" >/dev/null 2>&1", py);
    return system(cmd) == 0;
}

int main(int argc, char *argv[]) {
    (void)argc;
    (void)argv;
    char exe_buf[PATH_MAX];
    uint32_t size = sizeof(exe_buf);
    if (_NSGetExecutablePath(exe_buf, &size) != 0) {
        return 1;
    }
    char real_exe[PATH_MAX];
    if (!realpath(exe_buf, real_exe)) {
        return 1;
    }

    // real_exe = .../Contents/MacOS/OPlusBatteryLauncher
    char *slash = strrchr(real_exe, '/');
    if (!slash) return 1;
    *slash = '\0';
    slash = strrchr(real_exe, '/');
    if (!slash) return 1;
    *slash = '\0';

    char script_path[PATH_MAX];
    snprintf(script_path, sizeof(script_path), "%s/Resources/battery_gui.py", real_exe);

    char res_dir[PATH_MAX];
    snprintf(res_dir, sizeof(res_dir), "%s/Resources", real_exe);
    chdir(res_dir);

    const char *candidates[] = {
        "/usr/local/bin/python3",
        "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3",
        "/opt/homebrew/bin/python3",
        "/usr/bin/python3",
        NULL
    };

    const char *chosen = NULL;
    for (int i = 0; candidates[i] != NULL; i++) {
        if (has_tkinter(candidates[i])) {
            chosen = candidates[i];
            break;
        }
    }

    if (!chosen) {
        system("osascript -e 'display alert \"未找到支持 tkinter 的 Python 3\" message \"请先安装 python.org 的 Python 3 或确保 /usr/bin/python3 可用。\"' >/dev/null 2>&1");
        return 1;
    }

    char *new_argv[] = { (char *)chosen, script_path, NULL };
    execv(chosen, new_argv);
    return 1;
}
'''
    with open(c_src, "w", encoding="utf-8") as f:
        f.write(code)

    subprocess.run(
        ["/usr/bin/clang", "-O2", "-arch", "arm64", "-arch", "x86_64", c_src, "-o", out_bin],
        check=True,
    )


def build() -> None:
    if os.path.exists(APP_PATH):
        shutil.rmtree(APP_PATH)

    contents = os.path.join(APP_PATH, "Contents")
    macos_dir = os.path.join(contents, "MacOS")
    res_dir = os.path.join(contents, "Resources")
    os.makedirs(macos_dir, exist_ok=True)
    os.makedirs(res_dir, exist_ok=True)

    launcher_name = "OPlusBatteryLauncher"
    with tempfile.TemporaryDirectory() as tmp:
        _compile_launcher(tmp, os.path.join(macos_dir, launcher_name))
        _build_icns(
            tmp,
            os.path.join(res_dir, "AppIcon.icns"),
            os.path.join(res_dir, "AppIcon.png"),
        )

    for fname in ("battery_core.py", "battery_gui.py"):
        shutil.copy2(os.path.join(ROOT_DIR, fname), os.path.join(res_dir, fname))

    # Bundle universal adb binary if available
    for adb_cand in ("/opt/homebrew/bin/adb", "/usr/local/bin/adb"):
        if os.path.isfile(adb_cand) and os.access(adb_cand, os.X_OK):
            dst_adb = os.path.join(res_dir, "adb")
            shutil.copy2(adb_cand, dst_adb)
            os.chmod(dst_adb, 0o755)
            break

    info_plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>zh_CN</string>
    <key>CFBundleDisplayName</key>
    <string>{APP_NAME}</string>
    <key>CFBundleExecutable</key>
    <string>{launcher_name}</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>{BUNDLE_ID}</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>{APP_NAME}</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSMinimumSystemVersion</key>
    <string>12.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
"""
    with open(os.path.join(contents, "Info.plist"), "w", encoding="utf-8") as f:
        f.write(info_plist)

    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", APP_PATH], check=True)
    print(f"Built: {APP_PATH}")


if __name__ == "__main__":
    build()
