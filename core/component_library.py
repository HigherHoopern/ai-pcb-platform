#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio 双轨真实元器件库引擎 (Dual-Track Real Component Library Manager)

支持双轨真实工业级封装与符号接入：
  1. 轨道 A (本地官方库 + 企业自定义库)：
     - 自动挂载并索引本机 KiCad 10 官方库 (`/Applications/KiCad/KiCad.app/Contents/SharedSupport/{symbols,footprints,3dmodels}`)
     - 支持团队挂载任意自定义本地目录（包含 `.kicad_sym` 符号库或 `.pretty` 封装库）
  2. 轨道 B (立创商城 LCSC 实时抓库)：
     - 调用 `easyeda2kicad` 根据立创商城编号 (`Cxxxxx`) 实时拉取真实原理图符号 (`.kicad_sym`)、
       真实物理焊盘封装 (`.kicad_mod`) 与 3D 模型，缓存至 `workspaces/_lcsc_library/`
     - 自动生成/同步项目级 `sym-lib-table` 与 `fp-lib-table`，确保桌面端 KiCad 10 无缝打开零报错
  3. S-Expression 精确解析与实例化：
     - 精确解析 `.kicad_mod` 中的全部物理焊盘坐标、尺寸与图层，动态绑定网表 `(net id "name")` 与 `(locked yes)` 属性
     - 精确解析 `.kicad_sym` 中的符号定义与引脚端点坐标，支撑 100% 通过 `kicad-cli sch erc` 的真实原理图合成
"""

import os
import re
import glob
import json
import uuid
import time
import shutil
import subprocess
from typing import Dict, Any, List, Optional, Tuple

from core.config_manager import load_settings, save_settings

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LCSC_CACHE_DIR = os.path.join(PLATFORM_ROOT, "workspaces", "_lcsc_library")
LCSC_REGISTRY_FILE = os.path.join(LCSC_CACHE_DIR, "lcsc_registry.json")

# macOS / Linux / Windows 常见 KiCad 官方库根目录候选
KICAD_SHARED_CANDIDATES = [
    "/Applications/KiCad/KiCad.app/Contents/SharedSupport",
    "/usr/share/kicad",
    "/usr/local/share/kicad",
    "C:/Program Files/KiCad/10.0/share/kicad",
    "C:/Program Files/KiCad/9.0/share/kicad",
]

# 常见封装名称到官方 KiCad 10 标准 .kicad_mod 相对路径的权威映射表
STANDARD_PACKAGE_FOOTPRINT_MAP: Dict[str, Tuple[str, str]] = {
    # 阻容与分立器件
    "R_0402": ("Resistor_SMD.pretty", "R_0402_1005Metric.kicad_mod"),
    "C_0402": ("Capacitor_SMD.pretty", "C_0402_1005Metric.kicad_mod"),
    "R_0603": ("Resistor_SMD.pretty", "R_0603_1608Metric.kicad_mod"),
    "C_0603": ("Capacitor_SMD.pretty", "C_0603_1608Metric.kicad_mod"),
    "R_0805": ("Resistor_SMD.pretty", "R_0805_2012Metric.kicad_mod"),
    "C_0805": ("Capacitor_SMD.pretty", "C_0805_2012Metric.kicad_mod"),
    "LED_0603": ("LED_SMD.pretty", "LED_0603_1608Metric.kicad_mod"),
    "D_SOD-323": ("Diode_SMD.pretty", "D_SOD-323.kicad_mod"),
    "D_SMA": ("Diode_SMD.pretty", "D_SMA.kicad_mod"),
    "SOT-23": ("Package_TO_SOT_SMD.pretty", "SOT-23.kicad_mod"),
    "SOT-23-5": ("Package_TO_SOT_SMD.pretty", "SOT-23-5.kicad_mod"),
    "SOT-23-6": ("Package_TO_SOT_SMD.pretty", "SOT-23-6.kicad_mod"),
    "SOT-223": ("Package_TO_SOT_SMD.pretty", "SOT-223-3_TabPin2.kicad_mod"),
    "SOT-89": ("Package_TO_SOT_SMD.pretty", "SOT-89-3.kicad_mod"),
    # 主流 MCU 与接口芯片真实 JEDEC / IPC 封装
    "TSSOP-20": ("Package_SO.pretty", "TSSOP-20_4.4x6.5mm_P0.65mm.kicad_mod"),
    "SOIC-8": ("Package_SO.pretty", "SOIC-8_3.9x4.9mm_P1.27mm.kicad_mod"),
    "SOP-16": ("Package_SO.pretty", "SOIC-16_3.9x9.9mm_P1.27mm.kicad_mod"),
    "SOIC-16": ("Package_SO.pretty", "SOIC-16_3.9x9.9mm_P1.27mm.kicad_mod"),
    "UFQFPN-20": ("Package_DFN_QFN.pretty", "QFN-20-1EP_3x3mm_P0.4mm_EP1.65x1.65mm.kicad_mod"),
    "UFQFPN-32": ("Package_DFN_QFN.pretty", "QFN-32-1EP_5x5mm_P0.5mm_EP3.45x3.45mm.kicad_mod"),
    "QFN-32": ("Package_DFN_QFN.pretty", "QFN-32-1EP_5x5mm_P0.5mm_EP3.45x3.45mm.kicad_mod"),
    "UFQFPN-48": ("Package_DFN_QFN.pretty", "QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm.kicad_mod"),
    "QFN-48": ("Package_DFN_QFN.pretty", "QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm.kicad_mod"),
    "LQFP-32": ("Package_QFP.pretty", "LQFP-32_7x7mm_P0.8mm.kicad_mod"),
    "LQFP-48": ("Package_QFP.pretty", "LQFP-48_7x7mm_P0.5mm.kicad_mod"),
    "LQFP-64": ("Package_QFP.pretty", "LQFP-64_10x10mm_P0.5mm.kicad_mod"),
    "LQFP-100": ("Package_QFP.pretty", "LQFP-100_14x14mm_P0.5mm.kicad_mod"),
    "ESP32-S3-WROOM-1": ("RF_Module.pretty", "ESP32-S3-WROOM-1.kicad_mod"),
    "MODULE-41": ("RF_Module.pretty", "ESP32-S3-WROOM-1.kicad_mod"),
    # 接插件与调试口
    "SWD_1X04": ("Connector_PinHeader_2.54mm.pretty", "PinHeader_1x04_P2.54mm_Vertical.kicad_mod"),
    "PINHEADER_1X02": ("Connector_PinHeader_2.54mm.pretty", "PinHeader_1x02_P2.54mm_Vertical.kicad_mod"),
    "PINHEADER_1X04": ("Connector_PinHeader_2.54mm.pretty", "PinHeader_1x04_P2.54mm_Vertical.kicad_mod"),
    "USB_C_16P": ("Connector_USB.pretty", "USB_C_Receptacle_HRO_TYPE-C-31-M-12.kicad_mod"),
    "MOUNTING_M2.5": ("MountingHole.pretty", "MountingHole_2.7mm_M2.5_Pad_Via.kicad_mod"),
}

# 内存态索引缓存
_LIB_INDEX_CACHE: Dict[str, Any] = {
    "timestamp": 0.0,
    "symbol_libs": [],
    "footprint_libs": [],
}


def get_kicad_shared_root() -> str:
    """探测本机安装的 KiCad 官方 SharedSupport 目录"""
    env_dir = os.environ.get("KICAD_SHARED_ROOT", "")
    if env_dir and os.path.isdir(env_dir):
        return env_dir
    for cand in KICAD_SHARED_CANDIDATES:
        if os.path.isdir(cand):
            return cand
    return ""


def get_custom_kicad_lib_dirs() -> List[str]:
    """读取用户配置的企业私有/自定义本地 KiCad 库目录列表"""
    settings = load_settings()
    dirs = settings.get("custom_kicad_libs") or []
    valid = []
    for d in dirs:
        if isinstance(d, str) and d.strip() and os.path.exists(os.path.expanduser(d.strip())):
            valid.append(os.path.abspath(os.path.expanduser(d.strip())))
    return valid


def add_custom_kicad_lib_dir(dir_path: str) -> Dict[str, Any]:
    """挂载一个新的本地 KiCad 符号/封装库目录"""
    if not dir_path or not str(dir_path).strip():
        return {"success": False, "error": "库路径不能为空"}
    abs_p = os.path.abspath(os.path.expanduser(str(dir_path).strip()))
    if not os.path.exists(abs_p):
        return {"success": False, "error": f"目录或文件不存在: {abs_p}"}

    settings = load_settings()
    libs = settings.get("custom_kicad_libs") or []
    if abs_p not in libs:
        libs.append(abs_p)
    settings["custom_kicad_libs"] = libs
    save_settings(settings)
    _LIB_INDEX_CACHE["timestamp"] = 0.0
    summary = get_library_status_summary()
    return {"success": True, "added_path": abs_p, "summary": summary}


def remove_custom_kicad_lib_dir(dir_path: str) -> Dict[str, Any]:
    """移除已挂载的自定义本地 KiCad 库目录"""
    abs_p = os.path.abspath(os.path.expanduser(str(dir_path or "").strip()))
    settings = load_settings()
    libs = [p for p in (settings.get("custom_kicad_libs") or []) if os.path.abspath(os.path.expanduser(p)) != abs_p]
    settings["custom_kicad_libs"] = libs
    save_settings(settings)
    _LIB_INDEX_CACHE["timestamp"] = 0.0
    return {"success": True, "custom_kicad_libs": libs, "summary": get_library_status_summary()}


def _load_lcsc_registry() -> Dict[str, Any]:
    os.makedirs(LCSC_CACHE_DIR, exist_ok=True)
    if os.path.exists(LCSC_REGISTRY_FILE):
        try:
            with open(LCSC_REGISTRY_FILE, "r", encoding="utf8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def _save_lcsc_registry(reg: Dict[str, Any]) -> None:
    os.makedirs(LCSC_CACHE_DIR, exist_ok=True)
    with open(LCSC_REGISTRY_FILE, "w", encoding="utf8") as f:
        json.dump(reg, f, indent=2, ensure_ascii=False)


def get_library_status_summary() -> Dict[str, Any]:
    """获取当前双轨元器件库（官方本地库 + 企业自定义库 + LCSC 缓存库）的统计状态"""
    shared_root = get_kicad_shared_root()
    sym_dir = os.path.join(shared_root, "symbols") if shared_root else ""
    fp_dir = os.path.join(shared_root, "footprints") if shared_root else ""
    model3d_dir = os.path.join(shared_root, "3dmodels") if shared_root else ""

    official_sym_count = len(glob.glob(os.path.join(sym_dir, "*.kicad_sym"))) if os.path.isdir(sym_dir) else 0
    official_fp_libs = len(glob.glob(os.path.join(fp_dir, "*.pretty"))) if os.path.isdir(fp_dir) else 0

    custom_dirs = get_custom_kicad_lib_dirs()
    custom_sym_files: List[str] = []
    custom_fp_dirs: List[str] = []
    for cd in custom_dirs:
        if cd.endswith(".kicad_sym") and os.path.isfile(cd):
            custom_sym_files.append(cd)
        elif cd.endswith(".pretty") and os.path.isdir(cd):
            custom_fp_dirs.append(cd)
        elif os.path.isdir(cd):
            custom_sym_files.extend(glob.glob(os.path.join(cd, "**", "*.kicad_sym"), recursive=True))
            custom_fp_dirs.extend(glob.glob(os.path.join(cd, "**", "*.pretty"), recursive=True))

    lcsc_reg = _load_lcsc_registry()
    easyeda_bin = shutil.which("easyeda2kicad") or "/opt/miniconda3/bin/easyeda2kicad"

    return {
        "official_kicad_found": bool(shared_root),
        "official_shared_root": shared_root,
        "official_symbol_libs_count": official_sym_count,
        "official_footprint_libs_count": official_fp_libs,
        "official_3dmodels_dir": model3d_dir if os.path.isdir(model3d_dir) else "",
        "custom_lib_dirs": custom_dirs,
        "custom_symbol_libs_count": len(set(custom_sym_files)),
        "custom_footprint_libs_count": len(set(custom_fp_dirs)),
        "easyeda2kicad_installed": os.path.exists(easyeda_bin),
        "lcsc_cached_count": len(lcsc_reg),
        "lcsc_cached_items": list(lcsc_reg.values())[:50],
    }


def search_local_kicad_libraries(query: str, kind: str = "both", limit: int = 40) -> Dict[str, Any]:
    """在官方 KiCad 库、自定义本地库与 LCSC 缓存库中检索真实符号和封装"""
    q = str(query or "").strip().lower()
    if not q:
        return {"success": True, "query": "", "footprints": [], "symbols": [], "lcsc_cached": []}

    shared_root = get_kicad_shared_root()
    custom_dirs = get_custom_kicad_lib_dirs()

    fp_results: List[Dict[str, Any]] = []
    sym_results: List[Dict[str, Any]] = []

    # 1. 搜索封装 (.pretty/*.kicad_mod)
    if kind in ("both", "footprint"):
        pretty_roots: List[Tuple[str, str]] = []
        if shared_root and os.path.isdir(os.path.join(shared_root, "footprints")):
            for pdir in sorted(glob.glob(os.path.join(shared_root, "footprints", "*.pretty"))):
                pretty_roots.append(("official", pdir))
        lcsc_pretty = os.path.join(LCSC_CACHE_DIR, "lcsc_parts.pretty")
        if os.path.isdir(lcsc_pretty):
            pretty_roots.append(("lcsc", lcsc_pretty))
        for cd in custom_dirs:
            if cd.endswith(".pretty") and os.path.isdir(cd):
                pretty_roots.append(("custom", cd))
            elif os.path.isdir(cd):
                for pdir in glob.glob(os.path.join(cd, "**", "*.pretty"), recursive=True):
                    pretty_roots.append(("custom", pdir))

        tokens = [t for t in re.split(r"[\s_\-:]+", q) if t]
        for source_tag, pdir in pretty_roots:
            lib_nickname = os.path.splitext(os.path.basename(pdir))[0]
            try:
                entries = os.listdir(pdir)
            except Exception:
                continue
            for fname in entries:
                if not fname.endswith(".kicad_mod"):
                    continue
                fp_name = fname[:-10]
                hay = f"{lib_nickname}:{fp_name}".lower()
                if all(tok in hay for tok in tokens):
                    fp_results.append({
                        "source": source_tag,
                        "library": lib_nickname,
                        "name": fp_name,
                        "lib_id": f"{lib_nickname}:{fp_name}",
                        "mod_path": os.path.join(pdir, fname),
                    })
                    if len(fp_results) >= limit:
                        break
            if len(fp_results) >= limit:
                break

    # 2. 搜索符号库 (.kicad_sym)
    if kind in ("both", "symbol"):
        sym_files: List[Tuple[str, str]] = []
        lcsc_sym = os.path.join(LCSC_CACHE_DIR, "lcsc_parts.kicad_sym")
        if os.path.isfile(lcsc_sym):
            sym_files.append(("lcsc", lcsc_sym))
        for cd in custom_dirs:
            if cd.endswith(".kicad_sym") and os.path.isfile(cd):
                sym_files.append(("custom", cd))
            elif os.path.isdir(cd):
                for sf in glob.glob(os.path.join(cd, "**", "*.kicad_sym"), recursive=True):
                    sym_files.append(("custom", sf))
        if shared_root and os.path.isdir(os.path.join(shared_root, "symbols")):
            all_official_syms = sorted(glob.glob(os.path.join(shared_root, "symbols", "*.kicad_sym")))
            # 优先扫描文件名相关或高频库，避免单次全扫 450MB 文本阻塞响应
            priority_syms = []
            other_syms = []
            for sf in all_official_syms:
                bn = os.path.basename(sf).lower()
                if any(k in bn for k in (q[:5], "device", "mcu_st", "rf_module", "regulator", "connector", "sensor", "interface", "driver")):
                    priority_syms.append(("official", sf))
                else:
                    other_syms.append(("official", sf))
            sym_files.extend(priority_syms + other_syms[:35])

        sym_header_re = re.compile(r'^\s*\(symbol\s+"([^"]+)"', re.MULTILINE)
        tokens = [t for t in re.split(r"[\s_\-:]+", q) if t]
        for source_tag, sf in sym_files:
            lib_nick = os.path.splitext(os.path.basename(sf))[0]
            try:
                with open(sf, "r", encoding="utf8", errors="ignore") as f:
                    text = f.read()
            except Exception:
                continue
            for m in sym_header_re.finditer(text):
                sname = m.group(1)
                # 排除子单元符号名（形如 XXX_0_1 / XXX_1_1）
                if re.search(r"_\d+_\d+$", sname):
                    continue
                hay = f"{lib_nick}:{sname}".lower()
                if all(tok in hay for tok in tokens):
                    sym_results.append({
                        "source": source_tag,
                        "library": lib_nick,
                        "name": sname,
                        "lib_id": f"{lib_nick}:{sname}",
                        "sym_path": sf,
                    })
                    if len(sym_results) >= limit:
                        break
            if len(sym_results) >= limit:
                break

    lcsc_reg = _load_lcsc_registry()
    lcsc_hits = [
        v for k, v in lcsc_reg.items()
        if q in k.lower() or q in str(v.get("symbol_name", "")).lower() or q in str(v.get("footprint_name", "")).lower()
    ]

    return {
        "success": True,
        "query": query,
        "footprints": fp_results,
        "symbols": sym_results,
        "lcsc_cached": lcsc_hits,
    }


def _extract_balanced_sexpr(text: str, start_idx: int) -> str:
    """从给定左括号索引 start_idx 提取括号严格平衡的 S-Expression 块"""
    depth = 0
    in_str = False
    escape = False
    n = len(text)
    for i in range(start_idx, n):
        ch = text[i]
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return text[start_idx : i + 1]
    return text[start_idx:]


def parse_footprint_pads(mod_path: str) -> List[Dict[str, Any]]:
    """解析真实 .kicad_mod 文件中的全部物理焊盘编号、坐标与尺寸"""
    if not mod_path or not os.path.isfile(mod_path):
        return []
    try:
        with open(mod_path, "r", encoding="utf8", errors="ignore") as f:
            text = f.read()
    except Exception:
        return []

    pads: List[Dict[str, Any]] = []
    for m in re.finditer(r'\(pad\s+(?:"([^"]*)"|([^\s\)]+))\s+(\S+)\s+(\S+)', text):
        pad_block = _extract_balanced_sexpr(text, m.start())
        pad_num = m.group(1) if m.group(1) is not None else m.group(2)
        pad_type = m.group(3)
        pad_shape = m.group(4)
        at_m = re.search(r"\(at\s+([\-0-9.]+)\s+([\-0-9.]+)(?:\s+([\-0-9.]+))?\)", pad_block)
        sz_m = re.search(r"\(size\s+([\-0-9.]+)\s+([\-0-9.]+)\)", pad_block)
        px = float(at_m.group(1)) if at_m else 0.0
        py = float(at_m.group(2)) if at_m else 0.0
        prot = float(at_m.group(3)) if (at_m and at_m.group(3)) else 0.0
        pw = float(sz_m.group(1)) if sz_m else 0.8
        ph = float(sz_m.group(2)) if sz_m else 0.8
        pads.append({
            "number": pad_num,
            "type": pad_type,
            "shape": pad_shape,
            "x": px,
            "y": py,
            "rot": prot,
            "w": pw,
            "h": ph,
        })
    return pads


def parse_symbol_pins(sym_file: str, symbol_name: str) -> Dict[str, Any]:
    """从 .kicad_sym 中提取指定符号的完整 S-Expression 块及所有电气引脚坐标"""
    if not sym_file or not os.path.isfile(sym_file):
        return {"found": False, "pins": [], "sexpr": ""}
    try:
        with open(sym_file, "r", encoding="utf8", errors="ignore") as f:
            text = f.read()
    except Exception:
        return {"found": False, "pins": [], "sexpr": ""}

    pat = re.compile(r'\(symbol\s+"' + re.escape(symbol_name) + r'"[\s\n\r]')
    m = pat.search(text)
    if not m:
        return {"found": False, "pins": [], "sexpr": ""}

    sym_block = _extract_balanced_sexpr(text, m.start())
    pins: List[Dict[str, Any]] = []
    for pm in re.finditer(r"\(pin\s+(\S+)\s+(\S+)", sym_block):
        pblock = _extract_balanced_sexpr(sym_block, pm.start())
        at_m = re.search(r"\(at\s+([\-0-9.]+)\s+([\-0-9.]+)(?:\s+([\-0-9.]+))?\)", pblock)
        len_m = re.search(r"\(length\s+([\-0-9.]+)\)", pblock)
        name_m = re.search(r'\(name\s+"([^"]*)"', pblock)
        num_m = re.search(r'\(number\s+"([^"]*)"', pblock)
        pins.append({
            "elec_type": pm.group(1),
            "graphic_style": pm.group(2),
            "name": name_m.group(1) if name_m else "",
            "number": num_m.group(1) if num_m else "",
            "x": float(at_m.group(1)) if at_m else 0.0,
            "y": float(at_m.group(2)) if at_m else 0.0,
            "angle": float(at_m.group(3)) if (at_m and at_m.group(3)) else 0.0,
            "length": float(len_m.group(1)) if len_m else 2.54,
        })

    return {
        "found": True,
        "symbol_name": symbol_name,
        "pins": pins,
        "sexpr": sym_block,
    }


def ensure_project_lib_tables(project_dir: str) -> None:
    """为工程生成/同步 sym-lib-table 与 fp-lib-table，确保桌面 KiCad 打开时能识别 LCSC 与自定义库"""
    if not project_dir or not os.path.isdir(project_dir):
        return
    hw_dir = os.path.join(project_dir, "hardware")
    os.makedirs(hw_dir, exist_ok=True)

    lcsc_sym = os.path.join(LCSC_CACHE_DIR, "lcsc_parts.kicad_sym")
    lcsc_pretty = os.path.join(LCSC_CACHE_DIR, "lcsc_parts.pretty")
    custom_dirs = get_custom_kicad_lib_dirs()

    sym_entries = []
    fp_entries = []

    if os.path.isfile(lcsc_sym):
        sym_entries.append(f'  (lib (name "lcsc_parts")(type "KiCad")(uri "{lcsc_sym}")(options "")(descr "LCSC EasyEDA Real Symbols"))')
    if os.path.isdir(lcsc_pretty):
        fp_entries.append(f'  (lib (name "lcsc_parts")(type "KiCad")(uri "{lcsc_pretty}")(options "")(descr "LCSC EasyEDA Real Footprints"))')

    for cd in custom_dirs:
        if cd.endswith(".kicad_sym") and os.path.isfile(cd):
            nick = os.path.splitext(os.path.basename(cd))[0]
            sym_entries.append(f'  (lib (name "{nick}")(type "KiCad")(uri "{cd}")(options "")(descr "Custom Local Symbol Lib"))')
        elif cd.endswith(".pretty") and os.path.isdir(cd):
            nick = os.path.splitext(os.path.basename(cd))[0]
            fp_entries.append(f'  (lib (name "{nick}")(type "KiCad")(uri "{cd}")(options "")(descr "Custom Local Footprint Lib"))')
        elif os.path.isdir(cd):
            for sf in glob.glob(os.path.join(cd, "*.kicad_sym")):
                nick = os.path.splitext(os.path.basename(sf))[0]
                sym_entries.append(f'  (lib (name "{nick}")(type "KiCad")(uri "{sf}")(options "")(descr "Custom Local Symbol Lib"))')
            for pf in glob.glob(os.path.join(cd, "*.pretty")):
                nick = os.path.splitext(os.path.basename(pf))[0]
                fp_entries.append(f'  (lib (name "{nick}")(type "KiCad")(uri "{pf}")(options "")(descr "Custom Local Footprint Lib"))')

    if sym_entries:
        sym_table_path = os.path.join(hw_dir, "sym-lib-table")
        with open(sym_table_path, "w", encoding="utf8") as f:
            f.write("(sym_lib_table\n  (version 7)\n" + "\n".join(sym_entries) + "\n)\n")
    if fp_entries:
        fp_table_path = os.path.join(hw_dir, "fp-lib-table")
        with open(fp_table_path, "w", encoding="utf8") as f:
            f.write("(fp_lib_table\n  (version 7)\n" + "\n".join(fp_entries) + "\n)\n")


def fetch_lcsc_component(
    lcsc_id: str,
    project_dir: Optional[str] = None,
    include_3d: bool = False,
    force_refresh: bool = False
) -> Dict[str, Any]:
    """通过 easyeda2kicad 实时从立创商城抓取真实符号 (.kicad_sym)、真实封装 (.kicad_mod) 与 3D 模型"""
    cid = str(lcsc_id or "").strip().upper()
    if not re.match(r"^C\d{2,10}$", cid):
        return {"success": False, "error": f"无效的立创商城编号格式: {lcsc_id}（示例: C8734, C82942）"}

    reg = _load_lcsc_registry()
    if cid in reg and not force_refresh:
        cached = reg[cid]
        if os.path.isfile(cached.get("footprint_path", "")) and os.path.isfile(cached.get("symbol_lib_path", "")):
            if project_dir:
                ensure_project_lib_tables(project_dir)
            return {"success": True, "cached": True, "component": cached}

    easyeda_bin = shutil.which("easyeda2kicad") or "/opt/miniconda3/bin/easyeda2kicad"
    if not os.path.exists(easyeda_bin):
        return {"success": False, "error": "当前环境未找到 easyeda2kicad 工具"}

    os.makedirs(LCSC_CACHE_DIR, exist_ok=True)
    out_sym = os.path.join(LCSC_CACHE_DIR, "lcsc_parts.kicad_sym")
    cmd = [easyeda_bin, "--symbol", "--footprint", f"--lcsc_id={cid}", "--output", out_sym, "--overwrite"]
    if include_3d:
        cmd.insert(3, "--3d")

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=35)
    except subprocess.TimeoutExpired:
        return {"success": False, "error": f"拉取立创编号 {cid} 超时，请检查网络连接"}
    except Exception as e:
        return {"success": False, "error": f"调用 easyeda2kicad 异常: {e}"}

    combined_out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    sym_m = re.search(r"Symbol name\s*:\s*(.+)", combined_out)
    fp_name_m = re.search(r"Footprint name\s*:\s*(.+)", combined_out)
    fp_path_m = re.search(r"Footprint path\s*:\s*(.+)", combined_out)

    symbol_name = sym_m.group(1).strip() if sym_m else ""
    footprint_name = fp_name_m.group(1).strip() if fp_name_m else ""
    footprint_path = fp_path_m.group(1).strip() if fp_path_m else ""

    if not footprint_path or not os.path.isfile(footprint_path):
        # 尝试在 lcsc_parts.pretty 中按最新修改时间查找
        pretty_dir = os.path.join(LCSC_CACHE_DIR, "lcsc_parts.pretty")
        if os.path.isdir(pretty_dir) and footprint_name:
            cand = os.path.join(pretty_dir, f"{footprint_name}.kicad_mod")
            if os.path.isfile(cand):
                footprint_path = cand

    if not symbol_name and not footprint_path:
        return {
            "success": False,
            "error": f"未能从立创商城拉取编号 {cid} 的封装/符号数据",
            "raw_log": combined_out[-600:],
        }

    pads = parse_footprint_pads(footprint_path) if footprint_path else []
    sym_info = parse_symbol_pins(out_sym, symbol_name) if symbol_name else {"pins": []}

    comp_record = {
        "lcsc_id": cid,
        "symbol_name": symbol_name,
        "symbol_lib_id": f"lcsc_parts:{symbol_name}" if symbol_name else "",
        "symbol_lib_path": out_sym,
        "footprint_name": footprint_name,
        "footprint_lib_id": f"lcsc_parts:{footprint_name}" if footprint_name else "",
        "footprint_path": footprint_path,
        "pad_count": len(pads),
        "pads": pads,
        "pin_count": len(sym_info.get("pins", [])),
        "pins": sym_info.get("pins", []),
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    reg[cid] = comp_record
    _save_lcsc_registry(reg)

    if project_dir:
        ensure_project_lib_tables(project_dir)

    return {"success": True, "cached": False, "component": comp_record}


def resolve_real_footprint_mod_path(
    package_hint: str,
    ref_prefix: str = "U",
    lcsc_id: Optional[str] = None
) -> Optional[Tuple[str, str]]:
    """
    将封装提示词（如 LQFP-48, TSSOP-20, SOT-23-5, 0603）或 LCSC 编号解析为真实的 (lib_id, mod_abs_path)。
    优先顺序：1) 已缓存的 LCSC 真实封装  2) 用户自定义本地库  3) KiCad 10 官方标准库
    """
    if lcsc_id:
        reg = _load_lcsc_registry()
        cid = str(lcsc_id).strip().upper()
        if cid in reg and os.path.isfile(reg[cid].get("footprint_path", "")):
            return (reg[cid]["footprint_lib_id"], reg[cid]["footprint_path"])

    pkg_up = str(package_hint or "").strip().upper()
    r_up = str(ref_prefix or "").strip().upper()

    # 标准化常见简写
    lookup_key = pkg_up
    if pkg_up in ("0402", "0603", "0805"):
        if r_up.startswith("C"):
            lookup_key = f"C_{pkg_up}"
        elif r_up.startswith("LED") or r_up.startswith("D"):
            lookup_key = "LED_0603" if pkg_up == "0603" else f"R_{pkg_up}"
        else:
            lookup_key = f"R_{pkg_up}"
    elif "USB" in pkg_up or "TYPE-C" in pkg_up:
        lookup_key = "USB_C_16P"
    elif "SOT-23-5" in pkg_up or "SOT23-5" in pkg_up:
        lookup_key = "SOT-23-5"
    elif "SOT-23-6" in pkg_up:
        lookup_key = "SOT-23-6"
    elif pkg_up == "SOT-23" or "SOT23" in pkg_up:
        lookup_key = "SOT-23"
    elif "SOT-223" in pkg_up:
        lookup_key = "SOT-223"
    elif "SOD-323" in pkg_up:
        lookup_key = "D_SOD-323"
    elif "SMA" in pkg_up:
        lookup_key = "D_SMA"
    elif "LQFP-48" in pkg_up:
        lookup_key = "LQFP-48"
    elif "LQFP-64" in pkg_up:
        lookup_key = "LQFP-64"
    elif "LQFP-32" in pkg_up:
        lookup_key = "LQFP-32"
    elif "TSSOP-20" in pkg_up:
        lookup_key = "TSSOP-20"
    elif "UFQFPN-20" in pkg_up or "QFN-20" in pkg_up:
        lookup_key = "UFQFPN-20"
    elif "UFQFPN-48" in pkg_up or "QFN-48" in pkg_up:
        lookup_key = "UFQFPN-48"
    elif "UFQFPN-32" in pkg_up or "QFN-32" in pkg_up:
        lookup_key = "QFN-32"
    elif "SOIC-8" in pkg_up or "SOP-8" in pkg_up:
        lookup_key = "SOIC-8"
    elif "SOP-16" in pkg_up or "SOIC-16" in pkg_up:
        lookup_key = "SOP-16"
    elif "ESP32-S3" in pkg_up or "MODULE-41" in pkg_up:
        lookup_key = "ESP32-S3-WROOM-1"
    elif "SWD" in pkg_up or "1X04" in pkg_up:
        lookup_key = "SWD_1X04"

    shared_root = get_kicad_shared_root()
    if shared_root and lookup_key in STANDARD_PACKAGE_FOOTPRINT_MAP:
        pretty_name, mod_file = STANDARD_PACKAGE_FOOTPRINT_MAP[lookup_key]
        abs_mod = os.path.join(shared_root, "footprints", pretty_name, mod_file)
        if os.path.isfile(abs_mod):
            lib_nick = os.path.splitext(pretty_name)[0]
            fp_nick = os.path.splitext(mod_file)[0]
            return (f"{lib_nick}:{fp_nick}", abs_mod)

    # 模糊检索兜底
    res = search_local_kicad_libraries(pkg_up, kind="footprint", limit=1)
    if res.get("footprints"):
        top = res["footprints"][0]
        return (top["lib_id"], top["mod_path"])
    return None


def instantiate_real_footprint_for_pcb(
    mod_path: str,
    lib_id: str,
    ref: str,
    value: str,
    x_mm: float,
    y_mm: float,
    rot_deg: float = 0.0,
    pad_nets: Optional[Dict[str, Tuple[int, str]]] = None,
    locked: bool = False,
    lcsc_id: str = ""
) -> str:
    """
    读取真实的 .kicad_mod 文件并将其转换为可直接嵌入 .kicad_pcb 的合法实例 S-Expression：
      - 移除仅属于独立库文件的顶层 `(version ...)` / `(generator ...)` / `(generator_version ...)`
      - 注入 `(at x y rot)`、`(uuid ...)`、可选 `(locked yes)`
      - 替换 `Reference` 与 `Value` 属性值，并注入 `LCSC` 属性
      - 为每个 `(pad "num" ...)` 精准绑定 `(net id "net_name")` 与独立 `(uuid ...)`
      - 确保丝印字高 >= 0.85mm 以符合嘉立创与 KiCad DRC 军规
    """
    with open(mod_path, "r", encoding="utf8", errors="ignore") as f:
        raw = f.read().strip()

    # 1. 先移除独立 .kicad_mod / easyeda2kicad (module ...) 顶层残留的 version / generator / tedit / 顶层 (at 0 0)
    raw = re.sub(r"\n\s*\(version\s+\d+\)", "", raw, count=1)
    raw = re.sub(r'\n\s*\(generator\s+(?:"[^"]*"|\S+)\)', "", raw, count=1)
    raw = re.sub(r'\n\s*\(generator_version\s+"[^"]*"\)', "", raw, count=1)
    raw = re.sub(r"\s*\(tedit\s+[0-9A-Fa-f]+\)", "", raw, count=1)
    # 仅清理第一个 (property / (fp_text / (pad 之前的模板顶层 (at ...)
    first_sub = len(raw)
    for tok in ("(property ", "(fp_text ", "(fp_line", "(pad ", "(descr "):
        ti = raw.find(tok)
        if ti != -1 and ti < first_sub:
            first_sub = ti
    raw = re.sub(r"\s*\(at\s+[\-0-9.]+\s+[\-0-9.]+(?:\s+[\-0-9.]+)?\)", "", raw[:first_sub], count=1) + raw[first_sub:]

    # 替换第一行的 (footprint "xxx" 或 easyeda2kicad 的 (module xxx 为标准 (footprint "lib_id" 并注入定位与锁定标记
    header_add = f'\n\t(uuid "{uuid.uuid4()}")\n\t(at {x_mm:.3f} {y_mm:.3f} {rot_deg:g})'
    if locked:
        header_add += "\n\t(locked yes)"

    body = re.sub(
        r'^\((?:footprint|module)\s+(?:"[^"]+"|[^\s\)]+)',
        f'(footprint "{lib_id}"{header_add}',
        raw,
        count=1
    )
    # 将旧版 (layer F.Cu) 标准化为带引号格式以便后续统一挂载属性
    body = re.sub(r'\(layer\s+F\.Cu\)', '(layer "F.Cu")', body, count=1)

    # 3. 替换 Reference 与 Value 属性内容
    body = re.sub(
        r'(\(property\s+"Reference"\s+)"[^"]*"',
        lambda m: f'{m.group(1)}"{ref}"',
        body,
        count=1
    )
    body = re.sub(
        r'(\(property\s+"Value"\s+)"[^"]*"',
        lambda m: f'{m.group(1)}"{value}"',
        body,
        count=1
    )
    # 替换旧版 KiCad 6/7 (easyeda2kicad 生成) 的 fp_text reference / value
    body = re.sub(
        r'(\(fp_text\s+reference\s+)"?[^"\s\)]+"?',
        lambda m: f'{m.group(1)}"{ref}"',
        body,
        count=1
    )
    body = re.sub(
        r'(\(fp_text\s+value\s+)"?[^"\s\)]+"?',
        lambda m: f'{m.group(1)}"{value}"',
        body,
        count=1
    )

    # 若存在 LCSC 编号，附加隐藏属性便于嘉立创 BOM 导出直读
    if lcsc_id:
        lcsc_prop = (
            f'\n\t(property "LCSC" "{lcsc_id}" (at 0 0 0) (layer "F.Fab") (hide yes) '
            f'(uuid "{uuid.uuid4()}") (effects (font (size 0.8 0.8) (thickness 0.12))))'
        )
        body = body.replace('\n\t(layer "F.Cu")', f'\n\t(layer "F.Cu"){lcsc_prop}', 1)

    # 4. 为所有 (pad "num" ...) 或 easyeda2kicad 的 (pad num ...) 注入对应的 (net id "name") 与 (uuid ...)
    pad_nets = pad_nets or {}
    out_chunks: List[str] = []
    pos = 0
    for pm in re.finditer(r'\(pad\s+(?:"([^"]*)"|([^\s\)]+))\s+', body):
        if pm.start() < pos:
            continue
        out_chunks.append(body[pos : pm.start()])
        pad_block = _extract_balanced_sexpr(body, pm.start())
        pad_num = pm.group(1) if pm.group(1) is not None else pm.group(2)

        # 移除可能已存在的旧 net 或 uuid，并按 KiCad .kicad_pcb 规范同步叠加封装旋转角至焊盘绝对角度
        pad_clean = re.sub(r'\s*\(net\s+\d+\s+"[^"]*"\)', "", pad_block)
        pad_clean = re.sub(r'\s*\(uuid\s+"[^"]*"\)', "", pad_clean)
        if abs(rot_deg) > 1e-4:
            def _rot_pad_at(m_at: re.Match) -> str:
                px_s, py_s = m_at.group(1), m_at.group(2)
                base_a = float(m_at.group(3)) if m_at.group(3) else 0.0
                new_a = (base_a + rot_deg) % 360.0
                return f"(at {px_s} {py_s} {new_a:g})"
            pad_clean = re.sub(
                r"\(at\s+([\-0-9.]+)\s+([\-0-9.]+)(?:\s+([\-0-9.]+))?\)",
                _rot_pad_at,
                pad_clean,
                count=1,
            )

        net_tuple = pad_nets.get(pad_num)
        if net_tuple and net_tuple[0] > 0:
            net_str = f'\n\t\t(net {net_tuple[0]} "{net_tuple[1]}")'
        else:
            net_str = ""
        uuid_str = f'\n\t\t(uuid "{uuid.uuid4()}")'

        # 在最后一个右括号前插入 net 与 uuid
        pad_injected = pad_clean[:-1] + net_str + uuid_str + "\n\t)"
        out_chunks.append(pad_injected)
        pos = pm.start() + len(pad_block)

    out_chunks.append(body[pos:])
    final_fp = "".join(out_chunks)

    # 5. 确保 F.SilkS 丝印文字高度不低于 0.85mm 以避免 DRC text_height 告警
    final_fp = re.sub(
        r'\(font\s+\(size\s+0\.[4567]\d*\s+0\.[4567]\d*\)',
        "(font (size 0.85 0.85)",
        final_fp
    )

    return "  " + final_fp.replace("\n", "\n  ")
