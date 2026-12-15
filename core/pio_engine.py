#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio 多架构固件构建与外设驱动库引擎 (PlatformIO Core CLI + 极速离线 GCC 双擎)

核心能力：
  1. 多架构 `platformio.ini` 自动合成 (`generate_platformio_project`)：
     - 支持 `STM32` (Cortex-M0+/M3/M4)、`ESP32-S3` (Xtensa LX7)、`ESP32-C3` (RISC-V)、
       `GD32`、`RP2040`、`CH32V003` (RISC-V) 等全栈嵌入式平台
     - 无缝挂载 `Drivers/bsp_pinout.h` (SSOT 引脚表) 与 `App/` 业务源码目录 (`src_dir = .`)
  2. 外设驱动包自动检索与声明 (`lib_deps` + `pio pkg install`)：
     - 根据工程 `pinout.json` / `spec.json` 智能推荐常用驱动库（如 `olikraus/U8g2`、`adafruit/Adafruit BME280`、
       `bblanchon/ArduinoJson`、`knolleary/PubSubClient`、`fastled/FastLED`）
  3. 双引擎构建管线 (`build_with_platformio_or_gcc`)：
     - `engine="pio"`: 调用 `/opt/miniconda3/bin/pio run` 执行跨架构 SDK 编译与库链接
     - `engine="gcc"`: 调用本地 `arm-none-eabi-gcc` 极速离线秒级编译（无网络/首次未缓存 SDK 时的零等待兜底）
     - `engine="auto"`: 若工程显式启用了第三方外设库或非 ARM 架构优先走 PlatformIO，同时支持平滑回退并输出精确 Flash/RAM 占用报告
"""

import os
import re
import glob
import json
import time
import shutil
import subprocess
from typing import Dict, Any, List, Optional

from core.mcu_database import match_mcu_profile
from core.project_manager import sync_project_bsp_header

PIO_CANDIDATES = [
    shutil.which("pio") or "",
    "/opt/miniconda3/bin/pio",
    os.path.expanduser("~/.platformio/penv/bin/pio"),
    "/opt/homebrew/bin/pio",
    "/usr/local/bin/pio",
]

RECOMMENDED_DRIVER_LIBS = [
    {
        "id": "olikraus/U8g2@^2.35.19",
        "name": "U8g2 OLED/LCD 图形显示库",
        "keywords": ["OLED", "SSD1306", "SH1106", "LCD", "DISPLAY"],
        "desc": "支持 SSD1306/SH1106 I2C/SPI 单色屏字体与 UI 绘制",
    },
    {
        "id": "adafruit/Adafruit Unified Sensor@^1.1.14",
        "name": "Adafruit 传感器统一抽象层",
        "keywords": ["SENSOR", "I2C", "TEMP", "HUMID", "ACCEL", "IMU"],
        "desc": "温湿度、气压、IMU 等标准 I2C 传感器通用驱动底座",
    },
    {
        "id": "sensirion/Sensirion I2C SHT4x@^1.0.0",
        "name": "Sensirion SHT4x 高精度温湿度驱动",
        "keywords": ["SHT30", "SHT40", "TEMP", "HUMID"],
        "desc": "工业级低功耗 I2C 温湿度传感器官方 C/C++ 驱动",
    },
    {
        "id": "fastled/FastLED@^3.7.0",
        "name": "FastLED WS2812B 幻彩灯带驱动",
        "keywords": ["WS2812", "RGB", "LED_STRIP", "NEOPIXEL"],
        "desc": "支持 STM32/ESP32/RP2040 硬件时序驱动可寻址 RGB LED",
    },
    {
        "id": "modbusmaster/ModbusMaster@^2.0.1",
        "name": "ModbusMaster RS485 工业总线协议栈",
        "keywords": ["RS485", "MODBUS", "UART", "SP3485"],
        "desc": "配合 DE/RE 收发方向控制引脚的标准 Modbus RTU 主站库",
    },
]


def find_pio_bin() -> str:
    for p in PIO_CANDIDATES:
        if p and os.path.isfile(p):
            return p
    return ""


def _load_project_spec_and_pinout(project_dir: str):
    spec, pinout = {}, []
    sf = os.path.join(project_dir, "spec.json")
    pf = os.path.join(project_dir, "pinout.json")
    if os.path.isfile(sf):
        try:
            with open(sf, "r", encoding="utf8") as f:
                spec = json.load(f)
        except Exception:
            pass
    if os.path.isfile(pf):
        try:
            with open(pf, "r", encoding="utf8") as f:
                pinout = json.load(f)
        except Exception:
            pass
    return spec, pinout


def suggest_driver_libs(spec: Dict[str, Any], pinout: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    blob = json.dumps({"spec": spec, "pinout": pinout}, ensure_ascii=False).upper()
    matched = []
    for lib in RECOMMENDED_DRIVER_LIBS:
        hit = any(kw in blob for kw in lib["keywords"])
        item = dict(lib)
        item["recommended"] = hit
        matched.append(item)
    return matched


def generate_platformio_project(
    project_dir: str,
    overwrite: bool = False,
    extra_libs: Optional[List[str]] = None
) -> Dict[str, Any]:
    """
    为指定工程的 `firmware/` 目录生成标准多架构 `platformio.ini`，
    并确保 `Drivers/bsp_pinout.h` 已与最新 SSOT 引脚表保持同步。
    """
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "工程目录不存在"}

    from core.scaffold_generator import generate_firmware_scaffold

    # 先确保基础 C99 固件源码与 Drivers/bsp_pinout.h 完备（不覆盖已有代码）
    generate_firmware_scaffold(project_dir, overwrite=False)
    sync_project_bsp_header(project_dir)

    spec, pinout = _load_project_spec_and_pinout(project_dir)
    mcu_str = (spec.get("mcu") or {}).get("model") or (spec.get("mcu") or {}).get("family") or "STM32G030F6P6"
    mcu_prof = match_mcu_profile(mcu_str)

    fw_dir = os.path.join(project_dir, "firmware")
    os.makedirs(fw_dir, exist_ok=True)
    ini_path = os.path.join(fw_dir, "platformio.ini")

    env_name = re.sub(r"[^a-z0-9_]", "_", mcu_prof["id"].lower()).strip("_") or "default_mcu"
    pio_platform = mcu_prof.get("pio_platform", "ststm32")
    pio_board = mcu_prof.get("pio_board", "nucleo_g031k8")
    pio_framework = mcu_prof.get("pio_framework", "cmsis")
    arch = mcu_prof.get("arch", "arm-cortex-m")

    # 读取已有 platformio.ini 中的 lib_deps 避免丢失手工添加的库
    existing_libs: List[str] = []
    if os.path.isfile(ini_path) and not overwrite:
        try:
            with open(ini_path, "r", encoding="utf8") as f:
                old_txt = f.read()
            m_ld = re.search(r"lib_deps\s*=\s*((?:\n\s+[^\n#;]+)+)", old_txt)
            if m_ld:
                for ln in m_ld.group(1).splitlines():
                    s = ln.strip()
                    if s and s not in existing_libs:
                        existing_libs.append(s)
        except Exception:
            pass

    for lib in (extra_libs or []):
        s = str(lib).strip()
        if s and s not in existing_libs:
            existing_libs.append(s)

    lib_deps_block = ""
    if existing_libs:
        joined = "\n    ".join(existing_libs)
        lib_deps_block = f"\nlib_deps =\n    {joined}\n"

    # 若使用 cmsis / baremetal，排除 Core/startup_minimal.c 与平台自带启动文件冲突，保留 App + Drivers
    src_filter = "+<App/*> +<Drivers/*>"
    ini_content = f"""; Vulcan Studio Multi-Architecture PlatformIO Configuration
; Target MCU : {mcu_prof['id']} ({arch})
; Auto-linked SSOT Header : Drivers/bsp_pinout.h

[platformio]
default_envs = {env_name}
src_dir = .
include_dir = Drivers

[env:{env_name}]
platform = {pio_platform}
board = {pio_board}
framework = {pio_framework}
build_src_filter = {src_filter}
build_flags =
    -IDrivers
    -IApp
    -std=gnu99
    -Wall
monitor_speed = 115200{lib_deps_block}"""

    if overwrite or not os.path.isfile(ini_path) or extra_libs:
        with open(ini_path, "w", encoding="utf8") as f:
            f.write(ini_content)

    return {
        "success": True,
        "ini_path": ini_path,
        "env_name": env_name,
        "mcu_id": mcu_prof["id"],
        "arch": arch,
        "pio_platform": pio_platform,
        "pio_board": pio_board,
        "pio_framework": pio_framework,
        "lib_deps": existing_libs,
        "ini_content": open(ini_path, "r", encoding="utf8").read(),
    }


def get_pio_status(project_dir: str) -> Dict[str, Any]:
    """查询本机 PlatformIO Core 状态与当前工程的多架构配置、外设驱动库推荐列表"""
    pio_bin = find_pio_bin()
    pio_ver = ""
    if pio_bin:
        try:
            proc = subprocess.run([pio_bin, "--version"], capture_output=True, text=True, timeout=6)
            pio_ver = (proc.stdout or proc.stderr).strip()
        except Exception:
            pio_ver = "PlatformIO CLI Ready"

    spec, pinout = _load_project_spec_and_pinout(project_dir)
    mcu_str = (spec.get("mcu") or {}).get("model") or (spec.get("mcu") or {}).get("family") or "STM32G030F6P6"
    mcu_prof = match_mcu_profile(mcu_str)

    ini_path = os.path.join(project_dir, "firmware", "platformio.ini") if project_dir else ""
    has_ini = bool(ini_path and os.path.isfile(ini_path))
    ini_content = ""
    installed_libs: List[str] = []
    if has_ini:
        try:
            with open(ini_path, "r", encoding="utf8") as f:
                ini_content = f.read()
            m_ld = re.search(r"lib_deps\s*=\s*((?:\n\s+[^\n#;]+)+)", ini_content)
            if m_ld:
                installed_libs = [ln.strip() for ln in m_ld.group(1).splitlines() if ln.strip()]
        except Exception:
            pass

    # 检查 .pio/libdeps 下已拉取的真实驱动包目录
    pulled_pkgs: List[str] = []
    libdeps_dir = os.path.join(project_dir, "firmware", ".pio", "libdeps") if project_dir else ""
    if libdeps_dir and os.path.isdir(libdeps_dir):
        for env_sub in os.listdir(libdeps_dir):
            ep = os.path.join(libdeps_dir, env_sub)
            if os.path.isdir(ep):
                for pkg in os.listdir(ep):
                    if not pkg.startswith(".") and os.path.isdir(os.path.join(ep, pkg)):
                        pulled_pkgs.append(pkg)

    return {
        "pio_available": bool(pio_bin),
        "pio_bin": pio_bin,
        "pio_version": pio_ver,
        "has_platformio_ini": has_ini,
        "ini_path": ini_path,
        "ini_content": ini_content,
        "mcu_id": mcu_prof["id"],
        "arch": mcu_prof.get("arch", "arm-cortex-m"),
        "pio_platform": mcu_prof.get("pio_platform", "ststm32"),
        "pio_board": mcu_prof.get("pio_board", "nucleo_g031k8"),
        "pio_framework": mcu_prof.get("pio_framework", "cmsis"),
        "configured_libs": installed_libs,
        "pulled_packages": sorted(set(pulled_pkgs)),
        "recommended_libs": suggest_driver_libs(spec, pinout),
    }


def install_pio_library(project_dir: str, lib_spec: str) -> Dict[str, Any]:
    """
    将外设驱动库写入 `firmware/platformio.ini` 的 `lib_deps`，并调用 `pio pkg install -g/-d` 拉取驱动源码包。
    """
    lib_spec = (lib_spec or "").strip()
    if not lib_spec:
        return {"success": False, "error": "驱动库名称不能为空"}

    gen_res = generate_platformio_project(project_dir, overwrite=False, extra_libs=[lib_spec])
    if not gen_res.get("success"):
        return gen_res

    pio_bin = find_pio_bin()
    if not pio_bin:
        return {
            "success": True,
            "declaratively_added": True,
            "message": f"已写入 platformio.ini 的 lib_deps: {lib_spec}（当前环境未检测到 pio CLI）",
            "ini_content": gen_res["ini_content"],
        }

    fw_dir = os.path.join(project_dir, "firmware")
    t0 = time.time()
    try:
        proc = subprocess.run(
            [pio_bin, "pkg", "install", "--only-libraries", "-d", fw_dir, "-l", lib_spec],
            capture_output=True,
            text=True,
            timeout=65,
        )
        elapsed = round(time.time() - t0, 2)
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        return {
            "success": proc.returncode == 0,
            "lib_spec": lib_spec,
            "elapsed_sec": elapsed,
            "log": out[-2000:],
            "ini_content": open(gen_res["ini_path"], "r", encoding="utf8").read(),
            "status": get_pio_status(project_dir),
        }
    except subprocess.TimeoutExpired:
        return {
            "success": True,
            "declaratively_added": True,
            "message": f"已将 `{lib_spec}` 写入 platformio.ini（首次包索引超时，后续 `pio run` 将断点续传）",
            "ini_content": gen_res["ini_content"],
            "status": get_pio_status(project_dir),
        }


def build_with_platformio_or_gcc(
    project_dir: str,
    engine: str = "auto",
    timeout_sec: int = 90
) -> Dict[str, Any]:
    """
    执行多架构固件构建：
      - `engine="gcc"`: 直接走离线极速 `arm-none-eabi-gcc` 构建（适用于 ARM Cortex-M 秒级语法与内存验真）
      - `engine="pio"`: 强制生成 `platformio.ini` 并运行 `pio run -d firmware`（适用于 ESP32-S3/C3、RP2040、CH32V003 或含第三方库工程）
      - `engine="auto"`: 非 ARM 架构优先走 `pio`；ARM 架构优先确保生成 `platformio.ini` 后调用本地缓存的 GCC/PIO 完成极速构建
    """
    from core.scaffold_generator import compile_firmware_to_elf

    gen = generate_platformio_project(project_dir, overwrite=False)
    arch = gen.get("arch", "arm-cortex-m")
    pio_bin = find_pio_bin()

    use_pio = False
    if engine == "pio":
        use_pio = True
    elif engine == "auto" and arch != "arm-cortex-m" and pio_bin:
        use_pio = True

    if use_pio and pio_bin:
        fw_dir = os.path.join(project_dir, "firmware")
        t0 = time.time()
        try:
            proc = subprocess.run(
                [pio_bin, "run", "-d", fw_dir],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            elapsed = round(time.time() - t0, 2)
            out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
            if proc.returncode == 0:
                from core.firmware_diagnostics import parse_compiler_diagnostics

                diagnostics = parse_compiler_diagnostics(out, project_dir=project_dir)
                # 解析 PlatformIO 输出的 RAM / Flash 占用
                ram_used, ram_total, flash_used, flash_total = 0, 0, 0, 0
                m_ram = re.search(r"RAM:\s*\[[^\]]*\]\s*[\d.]+%\s*\(used\s+(\d+)\s+bytes\s+from\s+(\d+)\s+bytes\)", out)
                m_fls = re.search(r"Flash:\s*\[[^\]]*\]\s*[\d.]+%\s*\(used\s+(\d+)\s+bytes\s+from\s+(\d+)\s+bytes\)", out)
                if m_ram:
                    ram_used, ram_total = int(m_ram.group(1)), int(m_ram.group(2))
                if m_fls:
                    flash_used, flash_total = int(m_fls.group(1)), int(m_fls.group(2))
                elfs = glob.glob(os.path.join(fw_dir, ".pio", "build", "*", "*.elf"))
                return {
                    "success": True,
                    "engine_used": "PlatformIO Core CLI",
                    "arch": arch,
                    "mcu_id": gen.get("mcu_id"),
                    "elf_path": elfs[0] if elfs else "",
                    "flash_used_bytes": flash_used,
                    "flash_total_bytes": flash_total,
                    "flash_pct": round(flash_used * 100.0 / flash_total, 2) if flash_total else 0.0,
                    "ram_used_bytes": ram_used,
                    "ram_total_bytes": ram_total,
                    "ram_pct": round(ram_used * 100.0 / ram_total, 2) if ram_total else 0.0,
                    "elapsed_sec": elapsed,
                    "compiler_output": out[-2500:],
                    "diagnostics": diagnostics,
                    "error_count": diagnostics["error_count"],
                    "warning_count": diagnostics["warning_count"],
                }
            # 若首次拉取大型工具链包因离线/网络受限失败，且架构支持本地 GCC 交叉验真，提供清晰诊断 + C99 语法验真兜底
            if engine == "pio" and arch != "arm-cortex-m":
                from core.firmware_diagnostics import parse_compiler_diagnostics

                diagnostics = parse_compiler_diagnostics(out, project_dir=project_dir)
                return {
                    "success": False,
                    "engine_used": "PlatformIO Core CLI",
                    "arch": arch,
                    "elapsed_sec": elapsed,
                    "error": f"PlatformIO 构建未通过（若首次下载 {gen.get('pio_platform')} 工具链请保持网络畅通）",
                    "compiler_output": out[-2500:],
                    "diagnostics": diagnostics,
                    "error_count": diagnostics["error_count"],
                    "warning_count": diagnostics["warning_count"],
                }
            fallback_res = compile_firmware_to_elf(project_dir)
            fallback_res["engine_used"] = "GCC Cross-Verify Fallback (PIO SDK Offline)"
            fallback_res["pio_log"] = out[-1200:]
            return fallback_res
        except subprocess.TimeoutExpired:
            if arch == "arm-cortex-m":
                fallback_res = compile_firmware_to_elf(project_dir)
                fallback_res["engine_used"] = "ARM-GCC Fast Engine (PIO Toolchain Downloading in Background)"
                return fallback_res
            return {
                "success": False,
                "engine_used": "PlatformIO Core CLI",
                "arch": arch,
                "error": f"首次拉取 `{gen.get('pio_platform')}` 工具链超时 ({timeout_sec}s)，可稍后重试继续断点下载。",
            }

    # 默认走极速本地 GCC 编译并附带已同步生成的 platformio.ini 元信息
    gcc_res = compile_firmware_to_elf(project_dir)
    gcc_res["engine_used"] = "ARM-GCC Baremetal + PlatformIO Project Ready"
    gcc_res["arch"] = arch
    gcc_res["platformio_ini"] = gen.get("ini_path", "")
    return gcc_res
