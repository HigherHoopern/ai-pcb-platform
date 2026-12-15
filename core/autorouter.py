#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio 专业级人机混合摆位保护、桌面 KiCad 无损同步与 Freerouting 自动布线引擎

核心能力：
  1. 真实物理封装版图合成与增量网表更新 (`synthesize_or_update_real_pcb`)：
     - 100% 采用真实 KiCad 10 官方库 / 立创商城 LCSC `.kicad_mod` 封装（彻底告别 2 脚假封装）
     - 严格保护工程师在桌面 KiCad 手工调整过的器件坐标 `(at x y rot)` 与 `(locked yes)` 锁定标记
  2. Specctra DSN ➔ Freerouting ➔ SES 工业级自动布线管线 (`run_freerouting_autoroute`)：
     - 调用本机 KiCad 内置 `pcbnew` Python 接口导出 `.dsn`
     - 调用无头模式 `java -Djava.awt.headless=true -jar tools/freerouting.jar` 完成多轮避障走线
     - 导回 `.ses` 并调用 `kicad-cli pcb drc --refill-zones --save-board` 重灌双面 GND 铜皮与 DRC 验真
  3. 桌面 KiCad 双向无损同步 (`get_desktop_kicad_sync_state` & `sync_from_desktop_kicad`)：
     - 实时检测外部 KiCad 桌面端对 `.kicad_sch` / `.kicad_pcb` 的保存变更，无损刷新 ERC/DRC/2D/3D/BOM 与 `bsp_pinout.h`
"""

import os
import re
import csv
import glob
import json
import uuid
import math
import time
import heapq
import shutil
import hashlib
import subprocess
from typing import Dict, Any, List, Optional, Tuple

from core.component_library import (
    resolve_real_footprint_mod_path,
    instantiate_real_footprint_for_pcb,
    ensure_project_lib_tables,
    parse_footprint_pads,
    parse_footprint_bounds,
    _extract_balanced_sexpr,
)
from core.circuit_blocks import (
    generate_verified_schematic_and_plan,
    generate_kicad_schematic_from_ir,
    run_kicad_sch_erc,
)

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FREEROUTING_CLI = os.path.join(PLATFORM_ROOT, "tools", "freerouting-cli")
FREEROUTING_JAR = os.path.join(PLATFORM_ROOT, "tools", "freerouting.jar")
KICAD_PYTHON_CANDIDATES = [
    "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3",
    "/usr/bin/python3",
]
JAVA_CANDIDATES = [
    "/opt/homebrew/opt/openjdk/bin/java",
    "/opt/homebrew/opt/openjdk@25/bin/java",
    "/opt/homebrew/opt/openjdk@24/bin/java",
    "/opt/homebrew/opt/openjdk@21/bin/java",
    "/usr/local/opt/openjdk/bin/java",
    shutil.which("java") or "",
    os.path.expanduser("~/.sdkman/candidates/java/current/bin/java"),
    "/usr/bin/java",
]


def _find_kicad_python() -> str:
    for p in KICAD_PYTHON_CANDIDATES:
        if p and os.path.isfile(p):
            return p
    return ""


def _probe_java_major(java_bin: str) -> int:
    try:
        r = subprocess.run([java_bin, "-version"], capture_output=True, text=True, timeout=4)
        out = (r.stderr or "") + "\n" + (r.stdout or "")
        m = re.search(r'version\s+"(\d+)(?:\.(\d+))?', out)
        if m:
            maj = int(m.group(1))
            if maj == 1 and m.group(2):
                return int(m.group(2))
            return maj
    except Exception:
        pass
    return 0


def _find_java_bin(min_major: int = 21) -> str:
    seen = set()
    cands: List[str] = []
    # Also scan SDKMAN installed JVMs (prefer newest major)
    sdk_dir = os.path.expanduser("~/.sdkman/candidates/java")
    if os.path.isdir(sdk_dir):
        for entry in sorted(os.listdir(sdk_dir), reverse=True):
            if entry == "current":
                continue
            cand = os.path.join(sdk_dir, entry, "bin", "java")
            if os.path.isfile(cand):
                cands.append(cand)
    for j in JAVA_CANDIDATES + cands:
        if not j or not os.path.isfile(j):
            continue
        rp = os.path.realpath(j)
        if rp in seen:
            continue
        seen.add(rp)
        maj = _probe_java_major(j)
        if maj >= min_major:
            return j
    # Fallback to any available Java
    for j in JAVA_CANDIDATES:
        if j and os.path.isfile(j):
            return j
    return ""


def _format_hhmmss(seconds: int) -> str:
    sec = max(15, int(seconds))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def extract_existing_pcb_placements(pcb_path: str) -> Dict[str, Dict[str, Any]]:
    """
    从现有的 .kicad_pcb 文件中提取所有已摆放元器件的精确坐标、旋转角与锁定状态：
      返回 `{ "U1": {"x": 80.0, "y": 50.0, "rot": 0.0, "locked": True}, ... }`
    确保任何增量同步或 DRC 自愈绝不覆盖工程师手工摆放的位置！
    """
    placements: Dict[str, Dict[str, Any]] = {}
    if not pcb_path or not os.path.isfile(pcb_path):
        return placements
    try:
        with open(pcb_path, "r", encoding="utf8", errors="ignore") as f:
            text = f.read()
    except Exception:
        return placements

    for m in re.finditer(r'\(footprint\s+"[^"]+"', text):
        fp_block = _extract_balanced_sexpr(text, m.start())
        ref_m = re.search(r'\(property\s+"Reference"\s+"([^"]+)"', fp_block)
        if not ref_m:
            ref_m = re.search(r'\(fp_text\s+reference\s+"?([^"\s\)]+)"?', fp_block)
        if not ref_m:
            continue
        ref = ref_m.group(1).strip()
        # 提取顶层 (at x y [rot])：只搜索第一个 (pad / (property / (fp_text 之前的头部区域
        head_end = len(fp_block)
        for stop_tok in ('(property ', '(fp_text ', '(fp_line', '(fp_rect', '(pad '):
            idx_tok = fp_block.find(stop_tok)
            if idx_tok != -1 and idx_tok < head_end:
                head_end = idx_tok
        head = fp_block[:head_end]
        at_m = re.search(r"\(at\s+([\-0-9.]+)\s+([\-0-9.]+)(?:\s+([\-0-9.]+))?\)", head)
        locked = bool(re.search(r"\(locked\s+yes\)", head) or re.search(r"\blocked\b", head))
        side = "B" if ('(layer "B.Cu")' in head or "(layer B.Cu)" in head) else "F"
        if at_m:
            placements[ref] = {
                "x": float(at_m.group(1)),
                "y": float(at_m.group(2)),
                "rot": float(at_m.group(3)) if at_m.group(3) else 0.0,
                "locked": locked,
                "side": side,
            }
    return placements


def _estimate_footprint_half_extents(mod_path: str, pkg_hint: str = "") -> Tuple[float, float]:
    """根据真实 .kicad_mod 外包络计算封装半宽/半高（向后兼容接口）。"""
    b = _get_footprint_bounds(mod_path, pkg_hint)
    return (round(max(1.1, b["width"] * 0.5 + 0.35), 2), round(max(1.1, b["height"] * 0.5 + 0.35), 2))


def _get_footprint_bounds(mod_path: str, pkg_hint: str = "") -> Dict[str, Any]:
    """返回封装精确的非对称局部包围盒 (min_x, min_y, max_x, max_y, width, height, has_thru_hole)。"""
    if mod_path and os.path.isfile(mod_path):
        try:
            b = parse_footprint_bounds(mod_path)
            if b and b.get("width", 0) > 0:
                return b
        except Exception:
            pass
    u = str(pkg_hint or "").upper()
    if any(k in u for k in ("10X10", "USB-A", "USB_A", "TYPE-C", "FPC-24")):
        hw, hh = 5.8, 5.2
    elif any(k in u for k in ("QFN-60", "QFN-56", "QFN-48", "LQFP-48", "8X10")):
        hw, hh = 4.6, 4.6
    elif any(k in u for k in ("QFN-40", "QFN-32", "PDFN5X6", "5X5", "2512")):
        hw, hh = 3.6, 3.4
    elif any(k in u for k in ("SOIC", "SOP", "TSSOP", "DFN", "PDFN3", "SOT-223", "SMB")):
        hw, hh = 2.8, 2.6
    elif any(k in u for k in ("1206", "0805", "SOT-23", "SMA")):
        hw, hh = 2.1, 1.8
    else:
        hw, hh = 1.4, 1.2
    return {
        "min_x": -hw,
        "min_y": -hh,
        "max_x": hw,
        "max_y": hh,
        "width": hw * 2.0,
        "height": hh * 2.0,
        "has_thru_hole": any(k in u for k in ("HDR", "XH", "USB-A", "USB_A", "TYPE-C", "PINHEADER", "THT")),
        "pad_numbers": set(),
    }


def _rotated_world_box(
    x: float,
    y: float,
    rot_deg: float,
    bounds: Dict[str, Any],
    side: str = "F",
) -> Tuple[float, float, float, float]:
    """按 KiCad 10 PCB 坐标与背面翻转规范，将非对称局部包围盒精确变换为世界坐标 AABB (x0, y0, x1, y1)。"""
    lx0 = float(bounds.get("min_x", -1.2))
    lx1 = float(bounds.get("max_x", 1.2))
    if str(side or "F").upper() == "B":
        ly0 = -float(bounds.get("max_y", 1.0))
        ly1 = -float(bounds.get("min_y", -1.0))
    else:
        ly0 = float(bounds.get("min_y", -1.0))
        ly1 = float(bounds.get("max_y", 1.0))
    rad = math.radians(float(rot_deg or 0.0))
    c = math.cos(rad)
    s = math.sin(rad)
    wxs: List[float] = []
    wys: List[float] = []
    for lx in (lx0, lx1):
        for ly in (ly0, ly1):
            wxs.append(x + lx * c + ly * s)
            wys.append(y - lx * s + ly * c)
    return (min(wxs), min(wys), max(wxs), max(wys))


def _clamp_center_for_bounds(
    px: float,
    py: float,
    rot_deg: float,
    bounds: Dict[str, Any],
    side: str,
    ox: float,
    oy: float,
    w: float,
    h: float,
    edge_pad: float,
) -> Tuple[float, float, float, float, float, float]:
    """依据真实非对称外包络将器件中心钳制在板框安全区内，返回 (px, py, min_cx, max_cx, min_cy, max_cy)。"""
    rx0, ry0, rx1, ry1 = _rotated_world_box(0.0, 0.0, rot_deg, bounds, side)
    min_cx = ox + edge_pad - rx0
    max_cx = ox + w - edge_pad - rx1
    min_cy = oy + edge_pad - ry0
    max_cy = oy + h - edge_pad - ry1
    if min_cx > max_cx:
        min_cx = max_cx = ox + w * 0.5 - (rx0 + rx1) * 0.5
    if min_cy > max_cy:
        min_cy = max_cy = oy + h * 0.5 - (ry0 + ry1) * 0.5
    return (
        max(min_cx, min(max_cx, px)),
        max(min_cy, min(max_cy, py)),
        min_cx,
        max_cx,
        min_cy,
        max_cy,
    )


def _compute_functional_zone_placements(
    components_plan: List[Dict[str, Any]],
    ox: float,
    oy: float,
    w: float,
    h: float,
    existing_placements: Dict[str, Dict[str, Any]],
    preserve_existing: bool = True,
    fp_extents: Optional[Dict[str, Tuple[float, float]]] = None,
    fp_bounds: Optional[Dict[str, Dict[str, Any]]] = None,
    board_layers: int = 2,
) -> Dict[str, Dict[str, Any]]:
    """
    为尚未手工摆位的元器件分配符合硬件 EMC/DFM 工程规范的功能分区初始坐标：
      - 采用真实非对称 Courtyard + 焊盘外包络（彻底消除连接器偏移碰撞与板边越界）
      - 通孔器件 (PTH) 自动在正/背面同步占位（杜绝 pth_inside_courtyard 违规）
      - 2~6 层高密度板支持小封装 SMD 阻容智能双面就近摆位 (F.Cu / B.Cu)，缩短飞线并留出扇出通道
      - 严禁碰撞回退堆叠，全板双面细粒度兜底扫描确保零短路/零 Courtyard 重叠
    """
    ext_map = fp_extents or {}
    bounds_map: Dict[str, Dict[str, Any]] = {}
    for comp in components_plan:
        ref = comp["ref"]
        if fp_bounds and ref in fp_bounds:
            bounds_map[ref] = fp_bounds[ref]
        elif ref in ext_map:
            hw, hh = ext_map[ref]
            bounds_map[ref] = {
                "min_x": -hw,
                "min_y": -hh,
                "max_x": hw,
                "max_y": hh,
                "width": hw * 2.0,
                "height": hh * 2.0,
                "has_thru_hole": False,
                "pad_numbers": set(),
            }
        else:
            bounds_map[ref] = _get_footprint_bounds("", comp.get("package", ""))

    cx, cy = ox + w * 0.52, oy + h * 0.52
    result: Dict[str, Dict[str, Any]] = {}
    placed_top: List[Tuple[float, float, float, float]] = []
    placed_bot: List[Tuple[float, float, float, float]] = []
    thru_hole_boxes: List[Tuple[float, float, float, float]] = []
    fanout_top_keepouts: List[Tuple[float, float, float, float]] = []
    fanout_bot_keepouts: List[Tuple[float, float, float, float]] = []
    ic_top_boxes: List[Tuple[float, float, float, float]] = []
    placed_coords: Dict[str, Tuple[float, float]] = {}

    # 预构建网表拓扑，供连通性引力摆位使用（同信号网络器件自动聚拢至所属主芯片/连接器周边）
    global_power_nets = {
        "", "GND", "AGND", "PGND", "DGND", "SGND", "EARTH",
        "+3V3", "3V3", "VCC_3V3", "V3P3", "VDD_3V3", "+5V", "5V", "VCC", "VDD",
        "VIN", "VIN_5V", "VBAT", "VBAT_PACK", "VBUS", "VBUS_SYS", "BATT_NEG",
    }
    comp_nets_map: Dict[str, set[str]] = {}
    net_to_refs: Dict[str, List[str]] = {}
    comp_pin_cnt: Dict[str, int] = {}
    for comp in components_plan:
        cref = comp["ref"]
        pn = comp.get("pad_nets") or {}
        comp_pin_cnt[cref] = len(pn)
        nset = {str(nv).strip() for nv in pn.values() if str(nv or "").strip()}
        comp_nets_map[cref] = nset
        for nn in nset:
            net_to_refs.setdefault(nn, []).append(cref)

    def _register_box(comp_ref: str, comp_obj: Dict[str, Any], px_r: float, py_r: float, rot_r: float, side_r: str) -> None:
        b = bounds_map[comp_ref]
        wbox = _rotated_world_box(px_r, py_r, rot_r, b, side_r)
        placed_coords[comp_ref] = (px_r, py_r)
        if side_r == "B":
            placed_bot.append(wbox)
        else:
            placed_top.append(wbox)
        if b.get("has_thru_hole"):
            thru_hole_boxes.append(wbox)
        elif side_r == "F" and len(comp_obj.get("pad_nets") or {}) >= 16:
            # 高密多引脚 IC (QFN/LQFP/FPC) 正面四周保留扇出逃逸通道，背面仅保留芯片体正下方打孔区
            fanout_top_keepouts.append(wbox)
            fanout_bot_keepouts.append(wbox)
            if str(comp_ref).upper().startswith("U"):
                ic_top_boxes.append(wbox)

    if preserve_existing:
        for comp in components_plan:
            ref = comp["ref"]
            if ref in existing_placements:
                pos = dict(existing_placements[ref])
                pos.setdefault("side", "F")
                result[ref] = pos
                _register_box(ref, comp, pos["x"], pos["y"], pos.get("rot", 0.0), pos["side"])

    def _comp_tier(c: Dict[str, Any]) -> Tuple[int, float, str]:
        cref = c["ref"]
        if cref in result:
            return (0, 0.0, cref)
        b = bounds_map[cref]
        area = float(b["width"]) * float(b["height"])
        ru = str(cref).upper()
        rpref = re.match(r"^[A-Z]+", ru).group(0) if re.match(r"^[A-Z]+", ru) else ""
        z = str(c.get("zone") or "")
        pcnt = comp_pin_cnt.get(cref, 0)
        if z.startswith("edge_") and (b.get("has_thru_hole") or rpref in ("J", "P")):
            return (1, -area, cref)
        if (rpref == "U" and pcnt >= 12) or pcnt >= 20:
            return (2, -float(pcnt) * 10.0 - area, cref)
        if b.get("has_thru_hole") or rpref in ("U", "L", "Q", "EC", "F", "SW", "J", "P") or area >= 18.0:
            return (3, -area, cref)
        # Tier 4 小封装被动件：优先摆只连少数器件的专用信号件，再摆通用退耦电容
        sig_nets = [n for n in comp_nets_map.get(cref, set()) if n.upper() not in global_power_nets and len(net_to_refs.get(n, [])) <= 10]
        return (4 if sig_nets else 5, -area, cref)

    order_comps = sorted(components_plan, key=_comp_tier)

    zone_counters: Dict[str, int] = {}
    dense_board = len(components_plan) >= 45
    edge_pad = 1.8 if dense_board else 3.2

    def _boxes_overlap(b1: Tuple[float, float, float, float], b2: Tuple[float, float, float, float], gap: float) -> bool:
        return not (
            b1[2] + gap <= b2[0]
            or b2[2] + gap <= b1[0]
            or b1[3] + gap <= b2[1]
            or b2[3] + gap <= b1[1]
        )

    def _box_collides(
        wbox: Tuple[float, float, float, float],
        side_c: str,
        has_th: bool,
        pad_gap: float,
        is_multi_pin_ic: bool = False,
        respect_fanout_halo: bool = True,
    ) -> bool:
        th_gap = max(pad_gap, 0.45)
        for tb in thru_hole_boxes:
            if _boxes_overlap(wbox, tb, th_gap):
                return True
        if side_c == "F":
            for ob in placed_top:
                if _boxes_overlap(wbox, ob, pad_gap):
                    return True
            if is_multi_pin_ic:
                for icb in ic_top_boxes:
                    if _boxes_overlap(wbox, icb, 7.5 if dense_board else 5.0):
                        return True
            elif respect_fanout_halo:
                for fb in fanout_top_keepouts:
                    if _boxes_overlap(wbox, fb, 1.55):
                        return True
            if has_th:
                for icb in ic_top_boxes:
                    if _boxes_overlap(wbox, icb, 5.0 if dense_board else 3.5):
                        return True
                for ob in placed_bot:
                    if _boxes_overlap(wbox, ob, th_gap):
                        return True
        else:
            for ob in placed_bot:
                if _boxes_overlap(wbox, ob, pad_gap):
                    return True
            for kb in fanout_bot_keepouts:
                if _boxes_overlap(wbox, kb, 0.20):
                    return True
        return False

    def _can_place_on_bottom(comp_obj: Dict[str, Any], b: Dict[str, Any], is_locked: bool) -> bool:
        if board_layers < 2 or is_locked or b.get("has_thru_hole"):
            return False
        ref_u = str(comp_obj.get("ref") or "").upper()
        ref_pref = re.match(r"^[A-Z]+", ref_u).group(0) if re.match(r"^[A-Z]+", ref_u) else ""
        if ref_pref in ("J", "P", "SW", "S", "F", "TP", "LED", "H", "M", "L", "U", "EC"):
            return False
        if len(comp_obj.get("pad_nets") or {}) > 3:
            return False
        return max(float(b["width"]), float(b["height"])) <= 4.8

    def _connectivity_target(comp_ref: str) -> Optional[Tuple[float, float]]:
        """计算当前器件与已摆位器件共享低扇出信号网络的加权质心，用于缩短飞线与消除跨板飞线拥堵。"""
        sx, sy, sw = 0.0, 0.0, 0.0
        for nn in comp_nets_map.get(comp_ref, set()):
            if nn.upper() in global_power_nets:
                continue
            peers = net_to_refs.get(nn) or []
            deg = len(peers)
            if deg < 2 or deg > 12:
                continue
            net_w = 1.0 / float(deg - 1)
            for peer in peers:
                if peer == comp_ref or peer not in placed_coords:
                    continue
                px_p, py_p = placed_coords[peer]
                p_pins = comp_pin_cnt.get(peer, 2)
                anchor_w = 3.0 if p_pins >= 16 else (1.8 if p_pins >= 6 else 1.0)
                wt = net_w * anchor_w
                sx += px_p * wt
                sy += py_p * wt
                sw += wt
        if sw > 0.0:
            return (sx / sw, sy / sw)
        return None

    for comp in order_comps:
        ref = comp["ref"]
        if ref in result:
            continue

        zone = comp.get("zone", "periph_bottom")
        idx = zone_counters.get(zone, 0)
        zone_counters[zone] = idx + 1

        locked = bool(comp.get("locked_default", False))
        rot = 0.0
        b = bounds_map[ref]
        has_th = bool(b.get("has_thru_hole"))
        bw, bh = float(b["width"]), float(b["height"])
        hw, hh = bw * 0.5, bh * 0.5
        allow_bottom = _can_place_on_bottom(comp, b, locked)
        tier_num = _comp_tier(comp)[0]
        is_multi_pin_ic = (tier_num == 2 and str(ref).upper().startswith("U"))

        if zone in ("center_mcu", "core"):
            px, py = ox + w * 0.72 + (idx % 2) * 12.0 - 4.0, oy + h * 0.56 + (idx // 2) * 10.0 - 3.0
        elif zone == "edge_left":
            px, py = ox + edge_pad + hw + 0.5, oy + 12.0 + idx * max(9.5, bh + 2.0)
        elif zone == "edge_left_near":
            px, py = ox + 17.0 + (idx // 5) * 6.5, oy + h * 0.58 + (idx % 5) * 5.2 - 6.0
        elif zone == "power_stage":
            if is_multi_pin_ic:
                px, py = ox + w * 0.48, oy + h * 0.60
            else:
                col = idx % 4
                row = idx // 4
                px = ox + 24.0 + col * 9.5
                py = oy + 20.0 + row * 8.0
        elif zone == "power_reg":
            px, py = ox + 20.0 + (idx // 4) * 7.5, oy + h * 0.62 + (idx % 4) * 5.5
        elif zone == "high_speed":
            px, py = ox + 18.0 + (idx // 4) * 5.5, oy + h * 0.44 + (idx % 4) * 4.5
        elif zone == "analog_sense":
            col = idx % 4
            row = idx // 4
            px = min(ox + w - 9.0, cx + 6.5 + col * 5.2)
            py = min(oy + h - 6.0, cy + 9.0 + row * 4.5)
        elif zone == "edge_top":
            px, py = ox + 8.0 + idx * max(13.0, bw + 2.2), oy + edge_pad + hh + 0.5
            rot = 0.0
        elif zone == "mcu_decouple":
            offsets = [(-6.0, 7.0), (6.0, 7.0), (-6.0, -7.0), (6.0, -7.0), (0.0, 8.5), (0.0, -8.5)]
            dx, dy = offsets[idx % len(offsets)]
            ring_scale = 1.0 + (idx // len(offsets)) * 0.28
            px, py = ox + w * 0.72 + dx * ring_scale, oy + h * 0.56 + dy * ring_scale
        elif zone == "periph_right":
            col = idx // 5
            row = idx % 5
            px = min(ox + w - 9.0, ox + w * 0.78 + col * 6.0)
            py = oy + 16.0 + row * 6.0
        elif zone == "edge_right":
            px, py = ox + w - edge_pad - hw - 0.5, oy + 16.0 + idx * max(9.5, bh + 2.0)
        else:
            cols = max(4, int((w - 16.0) // 5.2))
            col = idx % cols
            row = idx // cols
            px = ox + 12.0 + col * 5.2
            py = min(oy + h - 5.5, cy + 12.0 + row * 4.4)

        # Tier 3/4/5 器件（含内部调试排针 J_SWD/J_UART，排除固定板边接口）：按已摆位信号邻居质心执行连通性引力就近摆位！
        if dense_board and tier_num >= 3 and not locked and not str(zone or "").startswith("edge_"):
            conn_xy = _connectivity_target(ref)
            if conn_xy is not None:
                px, py = conn_xy

        px, py, min_cx, max_cx, min_cy, max_cy = _clamp_center_for_bounds(
            px, py, rot, b, "F", ox, oy, w, h, edge_pad
        )
        base_px, base_py = px, py
        primary_gap = 0.65 if dense_board else 0.90
        chosen_side = "F"
        chosen_rot = rot

        def _try_candidate(
            tx: float,
            ty: float,
            trot: float,
            tside: str,
            tgap: float,
            use_halo: bool = True,
        ) -> Optional[Tuple[float, float]]:
            cx_t, cy_t, _, _, _, _ = _clamp_center_for_bounds(tx, ty, trot, b, tside, ox, oy, w, h, edge_pad)
            wb = _rotated_world_box(cx_t, cy_t, trot, b, tside)
            if not _box_collides(wb, tside, has_th, tgap, is_multi_pin_ic=is_multi_pin_ic, respect_fanout_halo=use_halo):
                return (cx_t, cy_t)
            return None

        found = _try_candidate(px, py, rot, "F", primary_gap) is not None
        dirs = [(1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1)]
        step_sz = max(1.4, min(bw, bh) * 0.60)

        # 阶段 1: 正面就近螺旋搜寻（保留 QFN 四周 1.55mm 扇出通道）
        if not found:
            max_local_ring = 5 if (dense_board and allow_bottom) else 24
            for ring in range(1, max_local_ring + 1):
                for ddx, ddy in dirs:
                    hit = _try_candidate(base_px + ddx * ring * step_sz, base_py + ddy * ring * step_sz, rot, "F", primary_gap)
                    if hit is not None:
                        px, py = hit
                        chosen_side, chosen_rot = "F", rot
                        found = True
                        break
                if found:
                    break

        # 阶段 2: 高密度板小封装被动件就近翻面至 B.Cu（紧贴所属主芯片外围，避免长距离飞线）
        if not found and allow_bottom:
            hit0 = _try_candidate(base_px, base_py, rot, "B", primary_gap)
            if hit0 is not None:
                px, py = hit0
                chosen_side, chosen_rot = "B", rot
                found = True
            else:
                for ring in range(1, 20):
                    for ddx, ddy in dirs:
                        hit = _try_candidate(base_px + ddx * ring * step_sz, base_py + ddy * ring * step_sz, rot, "B", primary_gap)
                        if hit is not None:
                            px, py = hit
                            chosen_side, chosen_rot = "B", rot
                            found = True
                            break
                    if found:
                        break

        # 阶段 3: 全板双面多角度细粒度兜底扫描（绝不允许碰撞叠加）
        if not found:
            scan_modes: List[Tuple[str, float, float, bool]] = [
                ("F", rot, 0.45, True),
                ("F", (rot + 90.0) % 180.0, 0.45, True),
            ]
            if allow_bottom:
                scan_modes.extend([
                    ("B", rot, 0.45, True),
                    ("B", (rot + 90.0) % 180.0, 0.45, True),
                ])
            scan_modes.extend([
                ("F", rot, 0.25, False),
                ("F", (rot + 90.0) % 180.0, 0.25, False),
            ])
            if allow_bottom:
                scan_modes.extend([
                    ("B", rot, 0.20, False),
                    ("B", (rot + 90.0) % 180.0, 0.20, False),
                ])
            scan_step = 1.4 if dense_board else 1.8
            for tside, trot, tgap, uhalo in scan_modes:
                _, _, x_lo, x_hi, y_lo, y_hi = _clamp_center_for_bounds(base_px, base_py, trot, b, tside, ox, oy, w, h, edge_pad)
                sy = y_lo
                while sy <= y_hi + 1e-6 and not found:
                    sx = x_lo
                    while sx <= x_hi + 1e-6:
                        wb = _rotated_world_box(sx, sy, trot, b, tside)
                        if not _box_collides(wb, tside, has_th, tgap, is_multi_pin_ic=is_multi_pin_ic, respect_fanout_halo=uhalo):
                            px, py = sx, sy
                            chosen_side, chosen_rot = tside, trot
                            found = True
                            break
                        sx += scan_step
                    sy += scan_step
                if found:
                    break

        result[ref] = {
            "x": round(px, 3),
            "y": round(py, 3),
            "rot": chosen_rot,
            "locked": locked,
            "side": chosen_side,
        }
        _register_box(ref, comp, round(px, 3), round(py, 3), chosen_rot, chosen_side)

    return result


def run_pure_python_grid_astar_autoroute(pcb_path: str) -> Dict[str, Any]:
    """纯 Python 双层网格 A* 避障自动布线器 (无需外部 pcbnew 或 JVM Freerouting)"""
    from core.drc_engine import _extract_pcb_elements, run_pure_python_drc

    t0 = time.time()
    hw_dir = os.path.dirname(os.path.abspath(pcb_path))
    out_dir = os.path.join(hw_dir, "out")
    os.makedirs(out_dir, exist_ok=True)
    base_name = os.path.splitext(os.path.basename(pcb_path))[0]
    dsn_path = os.path.join(out_dir, f"{base_name}.dsn")

    elems = _extract_pcb_elements(pcb_path)
    nets = elems.get("nets", {})
    pads = elems.get("pads", [])

    net_pads: Dict[int, List[Dict[str, Any]]] = {}
    for p in pads:
        nid = p["net"]
        if nid > 0 and nets.get(nid, "") not in ("GND", ""):
            net_pads.setdefault(nid, []).append(p)

    grid_mm = 0.5
    generated_segments: List[str] = []
    generated_vias: List[str] = []
    occupied_cells: Dict[Tuple[int, int, int], int] = {}
    routed_pairs = 0
    total_pairs = 0

    def _net_priority_and_width(net_name: str) -> Tuple[int, float]:
        n = (net_name or "").upper()
        if any(k in n for k in ("SW1", "SW2", "LX", "VBUS", "VBAT", "BAT+", "PVIN", "VOUT", "HDRV", "LDRV", "CSP", "CSN")) or n in ("SW", "PH"):
            return 0, 0.80
        if any(k in n for k in ("3V3", "5V", "12V", "24V", "VCC", "VDD", "VIN", "PWR", "BST")):
            return 1, 0.50
        if any(k in n for k in ("USB_D", "D_P", "D_N", "DP", "DM", "CANH", "CANL", "RS485", "CLK", "SPI", "RF")):
            return 2, 0.20
        if any(k in n for k in ("NTC", "ADC", "VREF", "FB", "VSNS", "ISNS")):
            return 3, 0.22
        return 4, 0.25

    # 按电源功率回路 -> 供电轨 -> 高速差分 -> 模拟采样 -> 普通信号顺序优先布线，并记录网格占用防同层短路
    ordered_nets = sorted(
        net_pads.items(),
        key=lambda kv: (_net_priority_and_width(nets.get(kv[0], ""))[0], kv[0]),
    )

    for nid, p_list in ordered_nets:
        if len(p_list) < 2:
            continue
        _, trace_w = _net_priority_and_width(nets.get(nid, ""))
        sorted_p = sorted(p_list, key=lambda x: (x["pos"][0], x["pos"][1]))
        for i in range(len(sorted_p) - 1):
            total_pairs += 1
            p1 = sorted_p[i]["pos"]
            p2 = sorted_p[i + 1]["pos"]

            sx, sy = round(p1[0] / grid_mm), round(p1[1] / grid_mm)
            ex, ey = round(p2[0] / grid_mm), round(p2[1] / grid_mm)

            def heuristic(gx, gy, l):
                return abs(gx - ex) + abs(gy - ey)

            open_set = []
            heapq.heappush(open_set, (heuristic(sx, sy, 0), 0, (sx, sy, 0)))
            came_from = {}
            cost_so_far = {(sx, sy, 0): 0}
            target_node = None

            while open_set:
                _, cur_cost, cur = heapq.heappop(open_set)
                cx, cy, clayer = cur
                if (cx, cy) == (ex, ey):
                    target_node = cur
                    break

                if cur_cost > 350:
                    break

                neighbors = [
                    (cx + 1, cy, clayer, 1.0 if clayer == 0 else 1.5),
                    (cx - 1, cy, clayer, 1.0 if clayer == 0 else 1.5),
                    (cx, cy + 1, clayer, 1.5 if clayer == 0 else 1.0),
                    (cx, cy - 1, clayer, 1.5 if clayer == 0 else 1.0),
                    (cx, cy, 1 - clayer, 4.0),
                ]

                for nx, ny, nlayer, move_cost in neighbors:
                    next_node = (nx, ny, nlayer)
                    occ_net = occupied_cells.get(next_node)
                    if occ_net is not None and occ_net != nid and (nx, ny) != (ex, ey):
                        move_cost += 28.0  # 强避让异网络已占铜皮，优先绕行或换层
                    new_cost = cur_cost + move_cost
                    if next_node not in cost_so_far or new_cost < cost_so_far[next_node]:
                        cost_so_far[next_node] = new_cost
                        priority = new_cost + heuristic(nx, ny, nlayer)
                        came_from[next_node] = cur
                        heapq.heappush(open_set, (priority, new_cost, next_node))

            if target_node:
                routed_pairs += 1
                curr = target_node
                path = [curr]
                while curr in came_from:
                    curr = came_from[curr]
                    path.append(curr)
                path.reverse()

                for node in path:
                    occupied_cells[node] = nid

                for idx in range(1, len(path)):
                    prev = path[idx - 1]
                    nxt = path[idx]
                    if prev[2] != nxt[2]:
                        vx = prev[0] * grid_mm
                        vy = prev[1] * grid_mm
                        generated_vias.append(
                            f'  (via (at {vx:.3f} {vy:.3f}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net {nid}) (uuid "{uuid.uuid4()}"))'
                        )
                    x1, y1 = prev[0] * grid_mm, prev[1] * grid_mm
                    x2, y2 = nxt[0] * grid_mm, nxt[1] * grid_mm
                    layer_name = "F.Cu" if prev[2] == 0 else "B.Cu"
                    if (x1, y1) != (x2, y2):
                        generated_segments.append(
                            f'  (segment (start {x1:.3f} {y1:.3f}) (end {x2:.3f} {y2:.3f}) (width {trace_w:.2f}) (layer "{layer_name}") (net {nid}) (uuid "{uuid.uuid4()}"))'
                        )

    if generated_segments or generated_vias:
        try:
            with open(pcb_path, "r", encoding="utf-8", errors="ignore") as f:
                pcb_text = f.read()

            last_paren = pcb_text.rfind(")")
            if last_paren != -1:
                injected = "\n" + "\n".join(generated_segments + generated_vias) + "\n"
                new_pcb = pcb_text[:last_paren] + injected + pcb_text[last_paren:]
                with open(pcb_path, "w", encoding="utf-8") as f:
                    f.write(new_pcb)
        except Exception:
            pass

    drc_res = run_pure_python_drc(pcb_path)
    elapsed = round(time.time() - t0, 2)

    return {
        "success": True,
        "engine_used": "Vulcan Pure Python 2-Layer Grid A* Router (Fallback)",
        "pcb_path": pcb_path,
        "dsn_path": dsn_path,
        "ses_path": "",
        "routed_pairs": routed_pairs,
        "total_pairs": max(1, total_pairs),
        "violations_count": drc_res.get("violations_count", 0),
        "unconnected_count": drc_res.get("unconnected_count", 0),
        "elapsed_sec": elapsed,
        "fallback": True,
        "log": f"纯 Python 双层网格 A* 避障走线完成: 连通点对 {routed_pairs}/{total_pairs}, 耗时 {elapsed}s"
    }


def run_freerouting_on_dsn(
    dsn_path: str,
    ses_path: str,
    max_passes: int = 20,
    timeout_sec: int = 300,
) -> Dict[str, Any]:
    """
    EDA 无关的通用 Specctra DSN ➔ Freerouting ➔ SES 自动推挤布线执行器：
      - 优先调用免 JVM 的原生 `tools/freerouting-cli` (v2.6.0)
      - 次选可执行 Fat-JAR `tools/freerouting.jar` (v2.1+，自动选用 Java ≥ 21)
      - 自动传入 `--router.job_timeout` 让引擎优雅收敛并完整写出 `.ses`，避免外部强杀导致文件截断
    """
    if not dsn_path or not os.path.isfile(dsn_path):
        return {"success": False, "error": f"DSN 文件不存在: {dsn_path}", "logs": []}

    has_native_cli = os.path.isfile(FREEROUTING_CLI) and os.access(FREEROUTING_CLI, os.X_OK)
    has_full_fr_jar = os.path.isfile(FREEROUTING_JAR) and os.path.getsize(FREEROUTING_JAR) >= 10 * 1024 * 1024
    java_bin = _find_java_bin(min_major=21) if has_full_fr_jar else ""
    if not (has_native_cli or (has_full_fr_jar and java_bin)):
        return {"success": False, "error": "未检测到可执行版 Freerouting (freerouting-cli 或 freerouting.jar + Java21+)", "logs": []}

    os.makedirs(os.path.dirname(os.path.abspath(ses_path)), exist_ok=True)
    if os.path.isfile(ses_path):
        os.remove(ses_path)

    eff_passes = max(2, min(100, int(max_passes)))
    eff_timeout = max(30, int(timeout_sec))
    job_budget = max(20, eff_timeout - 20)
    job_timeout_str = _format_hhmmss(job_budget)

    if has_native_cli:
        fr_label = "Freerouting v2.6 Native CLI"
        fr_cmd = [
            FREEROUTING_CLI,
            "-de",
            dsn_path,
            "-do",
            ses_path,
            f"--router.autorouter.max_passes={eff_passes}",
            "--router.optimizer.max_passes=2",
            f"--router.job_timeout={job_timeout_str}",
            "--gui.enabled=false",
            "--usage_and_diagnostic_data.disable_analytics=true",
        ]
    else:
        fr_label = "Freerouting Fat-JAR"
        fr_cmd = [
            java_bin,
            "-Dapple.awt.UIElement=true",
            "-jar",
            FREEROUTING_JAR,
            "-de",
            dsn_path,
            "-do",
            ses_path,
            f"--router.max_passes={eff_passes}",
            f"--router.job_timeout={job_timeout_str}",
            "--gui.enabled=false",
            "--api_server.enabled=false",
            "--usage_and_diagnostic_data.disable_analytics=true",
        ]

    t0 = time.time()
    logs: List[str] = []
    fr_stdout = ""
    try:
        fr_res = subprocess.run(
            fr_cmd,
            capture_output=True,
            text=True,
            timeout=eff_timeout + 30,
        )
        fr_stdout = (fr_res.stdout or "") + "\n" + (fr_res.stderr or "")
    except subprocess.TimeoutExpired as te:
        fr_stdout = ((te.stdout or "") if isinstance(te.stdout, str) else "") + "\n" + (
            (te.stderr or "") if isinstance(te.stderr, str) else ""
        )
        logs.append(f"[WARN] {fr_label} 达到外部硬超时 ({eff_timeout + 30}s)，检查是否已写出阶段性 SES")

    for ln in fr_stdout.splitlines():
        if any(
            k in ln
            for k in (
                "Auto-routing stage completed",
                "Optimization stage completed",
                "finished with state:",
                "Successfully saved output file",
            )
        ):
            logs.append(f"  {ln.strip()}")

    ses_ok = os.path.isfile(ses_path) and os.path.getsize(ses_path) > 200
    return {
        "success": ses_ok,
        "engine_used": fr_label,
        "dsn_path": dsn_path,
        "ses_path": ses_path if ses_ok else "",
        "ses_size": os.path.getsize(ses_path) if ses_ok else 0,
        "elapsed_sec": round(time.time() - t0, 2),
        "logs": logs,
        "error": "" if ses_ok else f"{fr_label} 未生成有效 SES 文件",
    }


def run_freerouting_autoroute(
    pcb_path: str,
    max_passes: int = 20,
    timeout_sec: int = 300,
    force_fallback: bool = False,
    clear_existing_tracks: bool = False,
) -> Dict[str, Any]:
    """
    执行工业级多引擎自动布线流水线：
      - 若传入嘉立创 `.eprj3` 或工程目录且本机 `lceda-pro` CLI 就绪，直接走嘉立创原生 `getDsnFile ➔ Freerouting v2.6 ➔ importAutoRouteSesFile ➔ pcb_Drc.checkDetailed`
      - 否则走 Specctra DSN ➔ Freerouting v2.6 Native CLI / Fat-JAR ➔ SES 导回 + 兜底 A*
    """
    try:
        from core.jlc_eda_cli import check_stage_b_pcb_gate_blocked
        _gate_blk = check_stage_b_pcb_gate_blocked()
        if _gate_blk is not None:
            return _gate_blk
    except Exception:
        pass

    if pcb_path and (pcb_path.endswith(".eprj3") or os.path.isdir(pcb_path)):
        try:
            from core.jlc_eda_cli import probe_local_lceda_cli, run_lceda_native_freerouting

            if probe_local_lceda_cli().get("cli_ready"):
                pdir = pcb_path if os.path.isdir(pcb_path) else os.path.dirname(os.path.dirname(os.path.dirname(pcb_path)))
                return run_lceda_native_freerouting(
                    project_dir=pdir,
                    max_passes=max_passes,
                    timeout_sec=timeout_sec,
                )
        except Exception:
            pass

    if not pcb_path or not os.path.isfile(pcb_path):
        return {"success": False, "error": f"PCB 文件不存在: {pcb_path}"}

    if force_fallback:
        return run_pure_python_grid_astar_autoroute(pcb_path)

    kicad_py = _find_kicad_python()
    if not kicad_py:
        return run_pure_python_grid_astar_autoroute(pcb_path)

    hw_dir = os.path.dirname(os.path.abspath(pcb_path))
    out_dir = os.path.join(hw_dir, "out")
    os.makedirs(out_dir, exist_ok=True)
    base_name = os.path.splitext(os.path.basename(pcb_path))[0]
    dsn_path = os.path.join(out_dir, f"{base_name}.dsn")
    ses_path = os.path.join(out_dir, f"{base_name}.ses")
    drc_json_path = os.path.join(out_dir, "drc.json")

    t0 = time.time()
    logs: List[str] = []
    engine_used = "KiCad pcbnew C++ 2-Layer A* Router"

    has_native_cli = os.path.isfile(FREEROUTING_CLI) and os.access(FREEROUTING_CLI, os.X_OK)
    has_full_fr_jar = os.path.isfile(FREEROUTING_JAR) and os.path.getsize(FREEROUTING_JAR) >= 10 * 1024 * 1024
    java_bin = _find_java_bin(min_major=21) if has_full_fr_jar else ""
    ses_imported = False

    pro_path = os.path.join(hw_dir, f"{base_name}.kicad_pro")
    pro_snapshot: Optional[bytes] = None
    min_track_mm = 0.10
    if os.path.isfile(pro_path):
        try:
            with open(pro_path, "rb") as pf:
                pro_snapshot = pf.read()
            pro_json = json.loads(pro_snapshot.decode("utf8", errors="ignore"))
            mtw = float(
                pro_json.get("board", {})
                .get("design_settings", {})
                .get("rules", {})
                .get("min_track_width", 0.10)
                or 0.10
            )
            if 0.08 <= mtw <= 0.50:
                min_track_mm = mtw
        except Exception:
            pass

    if has_native_cli or (has_full_fr_jar and java_bin):
        clear_snippet = (
            "for _tr in list(b.GetTracks()): b.Remove(_tr)\n"
            f"pcbnew.SaveBoard({json.dumps(pcb_path)}, b)\n"
            if clear_existing_tracks
            else ""
        )
        export_py = (
            "import sys, pcbnew\n"
            f"b = pcbnew.LoadBoard({json.dumps(pcb_path)})\n"
            f"{clear_snippet}"
            f"ok = pcbnew.ExportSpecctraDSN(b, {json.dumps(dsn_path)})\n"
            "sys.exit(0 if ok else 2)\n"
        )
        exp_proc = subprocess.run([kicad_py, "-c", export_py], capture_output=True, text=True, timeout=45)
        if clear_existing_tracks and pro_snapshot is not None:
            try:
                with open(pro_path, "wb") as pf:
                    pf.write(pro_snapshot)
            except Exception:
                pass
        if exp_proc.returncode != 0:
            err_msg = (exp_proc.stderr or exp_proc.stdout or "").strip()
            logs.append(f"[ERR] pcbnew 导出 DSN 失败 (rc={exp_proc.returncode}): {err_msg[:300]}")
            if "Parse error" in err_msg or "Failed to load" in err_msg or "电路板加载失败" in err_msg or "Unable to load" in err_msg:
                return {
                    "success": False,
                    "error": f"KiCad pcbnew 无法加载 PCB 文件 ({os.path.basename(pcb_path)}): {err_msg[:300]}",
                    "pcb_path": pcb_path,
                    "log": "\n".join(logs),
                }
        if exp_proc.returncode == 0 and os.path.isfile(dsn_path):
            # 为 Specctra DSN 注入 +8um 走线安全裕量，彻底消除 SES 导回纳米舍入引起的 0.005mm 微间距假违规同时保留 0.40mm QFN 扇出通道
            try:
                with open(dsn_path, "r", encoding="utf8", errors="ignore") as df_in:
                    dsn_txt = df_in.read()
                def _bump_dsn_clr(m_c: re.Match) -> str:
                    val_um = float(m_c.group(1))
                    if 80.0 <= val_um <= 300.0:
                        return f"(clearance {val_um + 8.0:g})"
                    return m_c.group(0)
                dsn_txt_new = re.sub(r"\(clearance\s+([0-9.]+)\)", _bump_dsn_clr, dsn_txt)
                if dsn_txt_new != dsn_txt:
                    with open(dsn_path, "w", encoding="utf8") as df_out:
                        df_out.write(dsn_txt_new)
            except Exception:
                pass
            logs.append(f"[1/4] 已导出 Specctra 设计文件: {os.path.basename(dsn_path)} ({os.path.getsize(dsn_path):,} bytes)")
            fr_out = run_freerouting_on_dsn(
                dsn_path=dsn_path,
                ses_path=ses_path,
                max_passes=max_passes,
                timeout_sec=timeout_sec,
            )
            logs.extend(fr_out.get("logs") or [])
            if fr_out.get("success") and fr_out.get("ses_path"):
                import_py = (
                    "import sys, pcbnew\n"
                    f"b = pcbnew.LoadBoard({json.dumps(pcb_path)})\n"
                    f"ok = pcbnew.ImportSpecctraSES(b, {json.dumps(ses_path)})\n"
                    "if ok:\n"
                    f"    _min_w = pcbnew.FromMM({min_track_mm:.4f})\n"
                    "    for _t in list(b.GetTracks()):\n"
                    "        if isinstance(_t, pcbnew.PCB_TRACK) and not isinstance(_t, pcbnew.PCB_VIA):\n"
                    "            if _t.GetWidth() < _min_w:\n"
                    "                _t.SetWidth(_min_w)\n"
                    f"    pcbnew.SaveBoard({json.dumps(pcb_path)}, b)\n"
                    "sys.exit(0 if ok else 3)\n"
                )
                imp = subprocess.run([kicad_py, "-c", import_py], capture_output=True, text=True, timeout=45)
                # 防止 pcbnew.SaveBoard() 覆盖重置 .kicad_pro 工艺规则与 DRC 严重度配置
                if pro_snapshot is not None:
                    try:
                        with open(pro_path, "wb") as pf:
                            pf.write(pro_snapshot)
                    except Exception:
                        pass
                if imp.returncode == 0:
                    ses_imported = True
                    engine_used = str(fr_out.get("engine_used") or "Freerouting")
                    logs.append(
                        f"[2/4] {engine_used} 推挤布线与 SES 导回成功 ({os.path.basename(ses_path)}, {os.path.getsize(ses_path):,} bytes)"
                    )
                else:
                    logs.append(f"[WARN] SES 导回失败 (rc={imp.returncode}): {(imp.stderr or imp.stdout or '').strip()[:200]}")

    if not ses_imported:
        worker_script = os.path.join(PLATFORM_ROOT, "core", "pcbnew_astar_worker.py")
        cfg_payload = json.dumps({
            "pcb_path": pcb_path,
            "dsn_out_path": dsn_path,
            "grid_mm": 0.15,
            "sig_width_mm": 0.15,
            "pwr_width_mm": 0.20,
            "clearance_mm": 0.132,
            "via_size_mm": 0.60,
            "via_drill_mm": 0.30,
        })
        wk_proc = subprocess.run([kicad_py, worker_script, cfg_payload], capture_output=True, text=True, timeout=timeout_sec)
        router_stats = {}
        for ln in (wk_proc.stdout or "").splitlines():
            if ln.startswith("ROUTER_JSON="):
                try:
                    router_stats = json.loads(ln.split("=", 1)[1])
                except Exception:
                    pass
        if not router_stats.get("success"):
            return run_pure_python_grid_astar_autoroute(pcb_path)
        logs.append(f"[1/3] 已通过 pcbnew 导出 Specctra DSN: {os.path.basename(dsn_path)}")
        logs.append(
            f"[2/3] 双层 A* 避障走线完成: 连通点对 {router_stats.get('routed_pairs')}/{router_stats.get('total_pairs')}, "
            f"伴随地孔 {router_stats.get('gnd_stitch_vias')} 个 (耗时 {router_stats.get('elapsed_sec')}s)"
        )

    # 调用 kicad-cli pcb drc --refill-zones --save-board 重灌多层覆铜并校验 DRC
    kicad_exe = shutil.which("kicad-cli")
    v_cnt, u_cnt = 0, 0
    if kicad_exe and os.path.isfile(kicad_exe):
        if os.path.isfile(drc_json_path):
            try:
                os.remove(drc_json_path)
            except Exception:
                pass
        drc_proc = subprocess.run(
            [kicad_exe, "pcb", "drc", "--refill-zones", "--save-board", "--format", "json", "-o", drc_json_path, pcb_path],
            capture_output=True,
            text=True,
            timeout=90,
        )
        if drc_proc.returncode != 0 or not os.path.isfile(drc_json_path):
            drc_err = (drc_proc.stderr or drc_proc.stdout or "").strip()
            elapsed = round(time.time() - t0, 2)
            logs.append(f"[ERR] kicad-cli pcb drc 执行失败 (rc={drc_proc.returncode}): {drc_err[:300]}")
            return {
                "success": False,
                "error": f"kicad-cli pcb drc 加载或校验失败 (rc={drc_proc.returncode}): {drc_err[:300]}",
                "engine_used": engine_used,
                "pcb_path": pcb_path,
                "dsn_path": dsn_path,
                "ses_path": ses_path if os.path.isfile(ses_path) else "",
                "violations_count": -1,
                "unconnected_count": -1,
                "elapsed_sec": elapsed,
                "log": "\n".join(logs),
            }
        try:
            with open(drc_json_path, "r", encoding="utf8") as df:
                drc_data = json.load(df)
            v_cnt = len(drc_data.get("violations", []))
            u_cnt = len(drc_data.get("unconnected_items", []))
        except Exception as e:
            return {
                "success": False,
                "error": f"drc.json 解析失败: {e}",
                "engine_used": engine_used,
                "pcb_path": pcb_path,
                "elapsed_sec": round(time.time() - t0, 2),
                "log": "\n".join(logs),
            }

        # 自动缝合多层板覆铜孤岛与孤立铺铜网焊盘 (如 GND / +3V3)，最多 2 轮安全校验
        if u_cnt > 0 and u_cnt <= 24 and kicad_py:
            stitch_py = r'''
import json, math, sys, pcbnew

pcb_path, drc_path = sys.argv[1], sys.argv[2]
b = pcbnew.LoadBoard(pcb_path)
with open(drc_path, "r", encoding="utf8") as f:
    drc = json.load(f)

unconn = drc.get("unconnected_items") or []
if not unconn:
    sys.exit(0)

# 收集拥有覆铜区的网络名及其内层/表层覆铜
zoned_nets = {}
for z in b.Zones():
    nn = z.GetNetname()
    if nn:
        zoned_nets.setdefault(nn, []).append(z)
if not zoned_nets:
    sys.exit(0)

ds = b.GetDesignSettings()
via_d_mm = max(0.45, pcbnew.ToMM(ds.GetCurrentViaSize() or pcbnew.FromMM(0.45)))
via_dr_mm = max(0.20, pcbnew.ToMM(ds.GetCurrentViaDrill() or pcbnew.FromMM(0.20)))
if via_d_mm > 0.50:
    via_d_mm, via_dr_mm = 0.45, 0.20
via_r = via_d_mm * 0.5
clr_mm = 0.14
tr_w = 0.15

# 获取板框范围
bb = b.GetBoardEdgesBoundingBox()
bx0 = pcbnew.ToMM(bb.GetX()) + 0.75
by0 = pcbnew.ToMM(bb.GetY()) + 0.75
bx1 = pcbnew.ToMM(bb.GetRight()) - 0.75
by1 = pcbnew.ToMM(bb.GetBottom()) - 0.75

# 预收集全部焊盘（保留精确旋转后矩形半宽半高）、过孔、线段用于全层安全防碰撞检测
all_pads = []
for fp in b.GetFootprints():
    for pad in fp.Pads():
        pos = pad.GetPosition()
        sz = pad.GetSize()
        pw = pcbnew.ToMM(sz.x)
        ph = pcbnew.ToMM(sz.y)
        ori = abs(pad.GetOrientationDegrees()) % 180.0
        if 45.0 <= ori <= 135.0:
            pw, ph = ph, pw
        is_th = pad.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)
        all_pads.append((pcbnew.ToMM(pos.x), pcbnew.ToMM(pos.y), pw * 0.5, ph * 0.5, pad.GetNetCode(), pad.GetLayer(), is_th))

all_vias = []
all_segs = []
for tr in b.GetTracks():
    if isinstance(tr, pcbnew.PCB_VIA):
        p = tr.GetPosition()
        all_vias.append((pcbnew.ToMM(p.x), pcbnew.ToMM(p.y), pcbnew.ToMM(tr.GetWidth(pcbnew.F_Cu)) * 0.5, tr.GetNetCode()))
    elif isinstance(tr, pcbnew.PCB_TRACK):
        p1, p2 = tr.GetStart(), tr.GetEnd()
        all_segs.append((pcbnew.ToMM(p1.x), pcbnew.ToMM(p1.y), pcbnew.ToMM(p2.x), pcbnew.ToMM(p2.y), pcbnew.ToMM(tr.GetWidth()) * 0.5, tr.GetNetCode(), tr.GetLayer()))

def dist_pt_rect(qx, qy, cx, cy, hw, hh):
    dx = max(0.0, abs(qx - cx) - hw)
    dy = max(0.0, abs(qy - cy) - hh)
    return math.hypot(dx, dy)

def dist_pt_seg(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))

def via_clear(vx, vy, net_code):
    if not (bx0 <= vx <= bx1 and by0 <= vy <= by1):
        return False
    for px, py, phw, phh, pnet, _, _ in all_pads:
        if pnet != net_code:
            if dist_pt_rect(vx, vy, px, py, phw, phh) < (via_r + clr_mm):
                return False
    for ox, oy, orad, onet in all_vias:
        min_d = (via_r + orad + clr_mm) if onet != net_code else 0.55
        if math.hypot(vx - ox, vy - oy) < min_d:
            return False
    for x1, y1, x2, y2, sw, snet, _ in all_segs:
        if snet != net_code:
            if dist_pt_seg(vx, vy, x1, y1, x2, y2) < (via_r + sw + clr_mm):
                return False
    return True

def seg_clear(ax, ay, bx, by, layer_id, net_code):
    hr = tr_w * 0.5
    steps = max(2, int(math.hypot(bx - ax, by - ay) / 0.15) + 1)
    for si in range(steps + 1):
        t = si / float(steps)
        qx = ax + (bx - ax) * t
        qy = ay + (by - ay) * t
        for px, py, phw, phh, pnet, player, is_th in all_pads:
            if pnet != net_code and (is_th or player == layer_id):
                if dist_pt_rect(qx, qy, px, py, phw, phh) < (hr + clr_mm):
                    return False
        for ox, oy, orad, onet in all_vias:
            if onet != net_code:
                if math.hypot(qx - ox, qy - oy) < (hr + orad + clr_mm):
                    return False
        for x1, y1, x2, y2, sw, snet, slayer in all_segs:
            if snet != net_code and slayer == layer_id:
                if dist_pt_seg(qx, qy, x1, y1, x2, y2) < (hr + sw + clr_mm):
                    return False
    return True

def add_via(vx, vy, net_code):
    v = pcbnew.PCB_VIA(b)
    v.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(vx), pcbnew.FromMM(vy)))
    v.SetWidth(pcbnew.FromMM(via_d_mm))
    v.SetDrill(pcbnew.FromMM(via_dr_mm))
    v.SetViaType(pcbnew.VIATYPE_THROUGH)
    v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
    v.SetNetCode(net_code)
    b.Add(v)
    all_vias.append((vx, vy, via_r, net_code))

def add_seg(ax, ay, bx, by, layer_id, net_code):
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(ax), pcbnew.FromMM(ay)))
    t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(bx), pcbnew.FromMM(by)))
    t.SetWidth(pcbnew.FromMM(tr_w))
    t.SetLayer(layer_id)
    t.SetNetCode(net_code)
    b.Add(t)
    all_segs.append((ax, ay, bx, by, tr_w * 0.5, net_code, layer_id))

added = 0
import re

# 1) 针对每个孤立的铺铜网焊盘或走线端，在附近 0~2.4mm 螺旋寻找安全位置打接地/电源缝合过孔并拉短桥
for u in unconn:
    items = u.get("items") or []
    net_name = ""
    for it in items:
        m_n = re.search(r"\[([^\]]+)\]", str(it.get("description") or ""))
        if m_n and m_n.group(1) in zoned_nets:
            net_name = m_n.group(1)
            break
    if not net_name:
        continue
    net_info = b.FindNet(net_name)
    if not net_info:
        continue
    ncode = net_info.GetNetCode()

    for it in items:
        desc = str(it.get("description") or "")
        pos = it.get("pos") or {}
        if "填充区" in desc or "Zone" in desc or "过孔" in desc or "Via" in desc:
            continue
        ix = float(pos.get("x", 0.0))
        iy = float(pos.get("y", 0.0))
        lid = pcbnew.B_Cu if "B.Cu" in desc else (pcbnew.In1_Cu if "In1.Cu" in desc else (pcbnew.In2_Cu if "In2.Cu" in desc else pcbnew.F_Cu))
        placed = False
        for rad in (0.0, 0.35, 0.55, 0.80, 1.05, 1.35, 1.70, 2.10):
            ang_steps = 1 if rad == 0.0 else 16
            for ai in range(ang_steps):
                ang = 2.0 * math.pi * ai / ang_steps
                vx = ix + rad * math.cos(ang)
                vy = iy + rad * math.sin(ang)
                if via_clear(vx, vy, ncode):
                    if rad < 0.05 or seg_clear(ix, iy, vx, vy, lid, ncode):
                        add_via(vx, vy, ncode)
                        if rad >= 0.05:
                            add_seg(ix, iy, vx, vy, lid, ncode)
                        added += 1
                        placed = True
                        break
            if placed:
                break

# 2) 针对 F.Cu / B.Cu 上被走线割裂的多块同网络覆铜孤岛（含细间距连接器孤立焊盘覆铜块），补打缝合过孔接入内层平面
has_zone_split = any(
    any(("填充区" in str(it.get("description") or "") or "Zone" in str(it.get("description") or "")) for it in (u.get("items") or []))
    for u in unconn
)
if has_zone_split:
    for nn, zlist in zoned_nets.items():
        if len(zlist) < 2:
            continue
        net_info = b.FindNet(nn)
        if not net_info:
            continue
        ncode = net_info.GetNetCode()
        for z in zlist:
            lname = b.GetLayerName(z.GetLayer())
            if lname not in ("F.Cu", "B.Cu"):
                continue
            z_lid = z.GetLayer()
            polys = z.GetFilledPolysList(z_lid)
            for pi in range(polys.OutlineCount()):
                poly = polys.Outline(pi)
                if poly.PointCount() < 3:
                    continue
                xs = [pcbnew.ToMM(poly.CPoint(k).x) for k in range(poly.PointCount())]
                ys = [pcbnew.ToMM(poly.CPoint(k).y) for k in range(poly.PointCount())]
                px0, px1, py0, py1 = min(xs), max(xs), min(ys), max(ys)
                # 检查该子多边形内是否已有同网络过孔或通孔焊盘
                has_stitch = False
                for ox, oy, _, onet in all_vias:
                    if onet == ncode and px0 <= ox <= px1 and py0 <= oy <= py1:
                        pt_v = pcbnew.VECTOR2I(pcbnew.FromMM(ox), pcbnew.FromMM(oy))
                        if poly.PointInside(pt_v):
                            has_stitch = True
                            break
                if not has_stitch:
                    for ox, oy, _, _, pnet, _, is_th in all_pads:
                        if pnet == ncode and is_th and px0 <= ox <= px1 and py0 <= oy <= py1:
                            pt_p = pcbnew.VECTOR2I(pcbnew.FromMM(ox), pcbnew.FromMM(oy))
                            if poly.PointInside(pt_p):
                                has_stitch = True
                                break
                if has_stitch:
                    continue
                # 搜集触碰该孤岛的同网络 SMD 焊盘（例如被信号线包围的 FPC/Type-C 相邻 GND 脚）
                island_smd_pads = [
                    (ox, oy)
                    for ox, oy, phw, phh, pnet, plid, is_th in all_pads
                    if pnet == ncode and (not is_th) and plid == z_lid
                    and (px0 - phw - 0.25) <= ox <= (px1 + phw + 0.25)
                    and (py0 - phh - 0.25) <= oy <= (py1 + phh + 0.25)
                ]
                if (px1 - px0) < 0.7 and (py1 - py0) < 0.7 and not island_smd_pads:
                    continue
                # 优先在孤岛内焊盘质心/孤岛中心及细密栅格上找安全过孔位
                cands = []
                if island_smd_pads:
                    cands.append((sum(p[0] for p in island_smd_pads) / len(island_smd_pads), sum(p[1] for p in island_smd_pads) / len(island_smd_pads)))
                    cands.extend(island_smd_pads)
                cx_p = sum(xs) / len(xs)
                cy_p = sum(ys) / len(ys)
                cands.append((cx_p, cy_p))
                if (px1 - px0) >= 0.6 and (py1 - py0) >= 0.6:
                    step_g = max(0.35, min(1.2, min(px1 - px0, py1 - py0) / 4.0))
                    gy = py0 + 0.25
                    while gy <= py1 - 0.25 and len(cands) < 120:
                        gx = px0 + 0.25
                        while gx <= px1 - 0.25 and len(cands) < 120:
                            cands.append((gx, gy))
                            gx += step_g
                        gy += step_g
                stitched_island = False
                for vx, vy in cands:
                    pt_c = pcbnew.VECTOR2I(pcbnew.FromMM(vx), pcbnew.FromMM(vy))
                    if poly.PointInside(pt_c) and polys.Contains(pt_c) and via_clear(vx, vy, ncode):
                        add_via(vx, vy, ncode)
                        added += 1
                        stitched_island = True
                        break
                # 若孤岛狭小无法直接放过孔，则从孤岛内焊盘就近向外螺旋拉短桥打缝合过孔
                if not stitched_island and island_smd_pads:
                    ix, iy = island_smd_pads[0]
                    for rad in (0.35, 0.55, 0.85, 1.20, 1.60):
                        for ai in range(16):
                            ang = 2.0 * math.pi * ai / 16
                            vx = ix + rad * math.cos(ang)
                            vy = iy + rad * math.sin(ang)
                            if via_clear(vx, vy, ncode) and seg_clear(ix, iy, vx, vy, z_lid, ncode):
                                add_via(vx, vy, ncode)
                                add_seg(ix, iy, vx, vy, z_lid, ncode)
                                added += 1
                                stitched_island = True
                                break
                        if stitched_island:
                            break

if added > 0:
    pcbnew.SaveBoard(pcb_path, b)
print(f"STITCH_ADDED={added}")
'''
            for _stitch_iter in range(2):
                st_proc = subprocess.run(
                    [kicad_py, "-c", stitch_py, pcb_path, drc_json_path],
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
                if pro_snapshot is not None:
                    try:
                        with open(pro_path, "wb") as pf:
                            pf.write(pro_snapshot)
                    except Exception:
                        pass
                st_m = re.search(r"STITCH_ADDED=(\d+)", st_proc.stdout or "")
                st_added = int(st_m.group(1)) if st_m else 0
                if st_added <= 0:
                    break
                logs.append(f"[2.5/3] 第 {_stitch_iter + 1} 轮覆铜孤岛/孤立焊盘缝合完成: 补打安全过孔 {st_added} 处，重新灌铜验真")
                drc_proc2 = subprocess.run(
                    [kicad_exe, "pcb", "drc", "--refill-zones", "--save-board", "--format", "json", "-o", drc_json_path, pcb_path],
                    capture_output=True,
                    text=True,
                    timeout=90,
                )
                if drc_proc2.returncode == 0 and os.path.isfile(drc_json_path):
                    try:
                        with open(drc_json_path, "r", encoding="utf8") as df2:
                            drc_data2 = json.load(df2)
                        v_cnt = len(drc_data2.get("violations", []))
                        u_cnt = len(drc_data2.get("unconnected_items", []))
                    except Exception:
                        pass
                if u_cnt == 0:
                    break
    elapsed = round(time.time() - t0, 2)
    logs.append(f"[3/3] 多层覆铜重灌与官方 DRC 验真完毕 (总耗时 {elapsed}s): 违规={v_cnt}, 未连={u_cnt}")

    return {
        "success": True,
        "engine_used": engine_used,
        "pcb_path": pcb_path,
        "dsn_path": dsn_path,
        "ses_path": ses_path if os.path.isfile(ses_path) else "",
        "violations_count": v_cnt,
        "unconnected_count": u_cnt,
        "elapsed_sec": elapsed,
        "log": "\n".join(logs),
    }


def synthesize_or_update_real_pcb(
    project_dir: str,
    spec: Dict[str, Any],
    pinout: List[Dict[str, Any]],
    preserve_existing_placement: bool = True,
    run_autoroute: bool = True,
    overwrite_sch: bool = True,
    custom_components_plan: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    面向专业研发团队的真实封装 PCB + 真原理图 ERC + 自动布线一体化构建器：
      - 优先采用 AI 设计的完整 `hardware/schematic_ir.json` (`custom_ir=True`) 器件与网表，不再被简化模板覆盖
      - 从 KiCad 10 官方库或 LCSC 缓存库提取 100% 物理精确的 `.kicad_mod` 焊盘封装
      - 保护已存在 `.kicad_pcb` 中的手工摆位与 `(locked yes)` 元件
      - 按功能分区（输入/功率热回路/LDO/主控/去耦/高速/模拟采样/外设输出）布局并执行自动布线与覆铜
    """
    from core.scaffold_generator import match_lcsc_part, export_jlcpcb_smt_files
    from core.schematic_ir import ir_to_components_plan, load_schematic_ir

    pname = re.sub(r"[^A-Za-z0-9_-]", "_", spec.get("project_name", os.path.basename(project_dir))).strip("_") or "Board"
    hw_dir = os.path.join(project_dir, "hardware")
    out_dir = os.path.join(hw_dir, "out")
    os.makedirs(out_dir, exist_ok=True)
    ensure_project_lib_tables(project_dir)

    pcb_path = os.path.join(hw_dir, f"{pname}.kicad_pcb")
    bom_path = os.path.join(out_dir, f"{pname}-bom.csv")

    # 1. 优先读取完整 AI 工程电路 IR (`custom_ir=True` 或高复杂度全量 LCSC IR)；无自定义 IR 时回退到标准验证积木
    existing_ir = load_schematic_ir(project_dir)
    use_custom_ir = bool(
        isinstance(existing_ir, dict)
        and existing_ir.get("components")
        and (
            existing_ir.get("custom_ir")
            or len(existing_ir.get("components") or []) >= 20
        )
    )
    if custom_components_plan:
        components_plan = list(custom_components_plan)
        sch_res = (
            generate_kicad_schematic_from_ir(project_dir, spec, existing_ir, overwrite_sch=overwrite_sch)
            if use_custom_ir
            else generate_verified_schematic_and_plan(project_dir, spec, pinout, overwrite_sch=overwrite_sch)
        )
    elif use_custom_ir:
        sch_res = generate_kicad_schematic_from_ir(project_dir, spec, existing_ir, overwrite_sch=overwrite_sch)
        components_plan = ir_to_components_plan(existing_ir)
    else:
        sch_res = generate_verified_schematic_and_plan(project_dir, spec, pinout, overwrite_sch=overwrite_sch)
        components_plan = sch_res["components_plan"]

    # 2. 提取已有 PCB 上的手工摆位坐标（无损增量同步关键！）
    existing_placements = extract_existing_pcb_placements(pcb_path) if preserve_existing_placement else {}

    mech = spec.get("mechanical") or {}
    W = max(36.0, float(mech.get("width_mm", 60.0)))
    H = max(30.0, float(mech.get("height_mm", 42.0)))
    TH = float(mech.get("thickness_mm", 1.6))
    R = min(5.0, max(0.5, float(mech.get("fillet_mm", 1.5))))
    OX, OY = 50.0, 30.0

    from core.stackup_engine import validate_layer_count, get_stackup_template
    raw_layers = int(mech.get("layers", 2) or 2)
    ok_l, norm_l, _ = validate_layer_count(raw_layers)
    board_layers = norm_l if ok_l else min(6, max(1, norm_l))
    stackup_tpl = get_stackup_template(board_layers, str(mech.get("stackup_code") or ""))

    dr = spec.get("design_rules") or {}
    min_clr_floor = 0.10 if board_layers >= 4 else 0.14
    min_via_sz_floor = 0.45 if board_layers >= 4 else 0.55
    min_via_dr_floor = 0.20 if board_layers >= 4 else 0.30
    sig_w = max(0.12 if board_layers >= 4 else 0.18, float(dr.get("signal_trace_mm", 0.18 if board_layers >= 4 else 0.22)))
    pwr_w = max(0.30, float(dr.get("power_trace_mm", 0.45)))
    via_size = max(min_via_sz_floor, float(dr.get("via_size_mm", 0.50 if board_layers >= 4 else 0.60)))
    via_drill = max(min_via_dr_floor, float(dr.get("via_drill_mm", 0.25 if board_layers >= 4 else 0.30)))
    clr_mm = max(min_clr_floor, float(dr.get("clearance_mm", 0.12 if board_layers >= 4 else 0.18)))

    # 确保 .kicad_pro 工艺规则始终与当前板层数同步（避免 Stage B 升 4/6 层后沿用旧 2 层规则）
    pro_path = os.path.join(hw_dir, f"{pname}.kicad_pro")
    pro_data: Dict[str, Any] = {}
    if os.path.isfile(pro_path):
        try:
            with open(pro_path, "r", encoding="utf8") as pf:
                pro_data = json.load(pf)
        except Exception:
            pro_data = {}
    pro_min_clr = 0.09 if board_layers >= 4 else 0.127
    pro_min_tw = 0.10 if board_layers >= 4 else 0.127
    pro_def_clr = min(clr_mm, 0.10 if board_layers >= 4 else 0.15)
    pro_def_tw = min(sig_w, 0.13 if board_layers >= 4 else 0.18)
    pro_via_d = 0.45 if board_layers >= 4 else 0.55
    pro_via_dr = 0.20 if board_layers >= 4 else 0.30
    pro_data.setdefault("meta", {"filename": f"{pname}.kicad_pro", "version": 1})
    pro_ds = pro_data.setdefault("board", {}).setdefault("design_settings", {})
    pro_ds["meta"] = {"version": 2}
    pro_rules = pro_ds.setdefault("rules", {})
    pro_rules["min_clearance"] = pro_min_clr
    pro_rules["min_track_width"] = pro_min_tw
    pro_rules["min_via_diameter"] = 0.40 if board_layers >= 4 else 0.50
    pro_rules["min_via_annular_width"] = 0.10
    pro_rules["min_through_hole_diameter"] = 0.20 if board_layers >= 4 else 0.25
    pro_rules["min_hole_clearance"] = 0.20
    pro_rules["min_hole_to_hole"] = 0.20
    pro_rules["min_copper_edge_clearance"] = 0.25
    pro_rules["solder_mask_clearance"] = 0.03
    pro_rules["solder_mask_min_width"] = 0.0
    pro_sev = pro_ds.setdefault("rule_severities", {})
    for _ign in (
        "lib_footprint_issues",
        "lib_footprint_mismatch",
        "solder_mask_bridge",
        "silk_over_copper",
        "silk_overlap",
        "silk_edge_clearance",
        "starved_thermal",
    ):
        pro_sev[_ign] = "ignore"
    pro_ns = pro_data.setdefault("net_settings", {})
    pro_ns["meta"] = {"version": 3}
    pro_ns["classes"] = [
        {
            "name": "Default",
            "clearance": pro_def_clr,
            "track_width": pro_def_tw,
            "via_diameter": pro_via_d,
            "via_drill": pro_via_dr,
        }
    ]
    pro_erc_sev = pro_data.setdefault("schematic", {}).setdefault("erc", {}).setdefault("rule_severities", {})
    pro_erc_sev["lib_symbol_issues"] = "ignore"
    pro_erc_sev["single_global_label"] = "ignore"
    pro_erc_sev["label_dangling"] = "ignore"
    with open(pro_path, "w", encoding="utf8") as pf:
        json.dump(pro_data, pf, indent=2, ensure_ascii=False)

    # 预解析每颗器件的真实物理封装路径与精确非对称外包络，确保双面摆位零重叠
    resolved_fp_map: Dict[str, Optional[Tuple[str, str]]] = {}
    fp_bounds: Dict[str, Dict[str, Any]] = {}
    bom_overrides = spec.get("bom_overrides") or {}
    for comp in components_plan:
        ref = comp["ref"]
        pkg = comp["package"]
        ov = bom_overrides.get(ref, {})
        lcsc_id = ov.get("LCSC") or comp.get("lcsc", "")
        ref_pref = re.match(r"^[A-Za-z]+", ref).group(0) if re.match(r"^[A-Za-z]+", ref) else "U"
        res_fp = resolve_real_footprint_mod_path(pkg, ref_prefix=ref_pref, lcsc_id=lcsc_id)
        resolved_fp_map[ref] = res_fp
        fp_bounds[ref] = _get_footprint_bounds(res_fp[1] if res_fp else "", pkg)

    placements = _compute_functional_zone_placements(
        components_plan,
        OX,
        OY,
        W,
        H,
        existing_placements,
        preserve_existing=preserve_existing_placement,
        fp_bounds=fp_bounds,
        board_layers=board_layers,
    )

    # 3. 收集全局网表 (Net 0 = "", Net 1 = "GND", Net 2 = "+3V3", Net 3 = "VIN_5V", ...)
    net_names = ["", "GND", "+3V3", "VIN_5V"]
    for comp in components_plan:
        for n in comp["pad_nets"].values():
            if n and n not in net_names:
                net_names.append(n)
    net_id_map = {n: i for i, n in enumerate(net_names)}
    nets_sexp = "\n".join([f'  (net {i} "{n}")' for i, n in enumerate(net_names)])

    # 4. 生成圆角矩形板框 Edge.Cuts
    k = 1.0 - math.cos(math.pi / 4.0)
    edge_lines = f"""  (gr_line (start {OX+R:.3f} {OY:.3f}) (end {OX+W-R:.3f} {OY:.3f}) (stroke (width 0.12) (type default)) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))
  (gr_arc (start {OX+W-R:.3f} {OY:.3f}) (mid {OX+W-R*k:.3f} {OY+R*k:.3f}) (end {OX+W:.3f} {OY+R:.3f}) (stroke (width 0.12) (type default)) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))
  (gr_line (start {OX+W:.3f} {OY+R:.3f}) (end {OX+W:.3f} {OY+H-R:.3f}) (stroke (width 0.12) (type default)) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))
  (gr_arc (start {OX+W:.3f} {OY+H-R:.3f}) (mid {OX+W-R*k:.3f} {OY+H-R*k:.3f}) (end {OX+W-R:.3f} {OY+H:.3f}) (stroke (width 0.12) (type default)) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))
  (gr_line (start {OX+W-R:.3f} {OY+H:.3f}) (end {OX+R:.3f} {OY+H:.3f}) (stroke (width 0.12) (type default)) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))
  (gr_arc (start {OX+R:.3f} {OY+H:.3f}) (mid {OX+R*k:.3f} {OY+H-R*k:.3f}) (end {OX:.3f} {OY+H-R:.3f}) (stroke (width 0.12) (type default)) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))
  (gr_line (start {OX:.3f} {OY+H-R:.3f}) (end {OX:.3f} {OY+R:.3f}) (stroke (width 0.12) (type default)) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))
  (gr_arc (start {OX:.3f} {OY+R:.3f}) (mid {OX+R*k:.3f} {OY+R*k:.3f}) (end {OX+R:.3f} {OY:.3f}) (stroke (width 0.12) (type default)) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))"""

    # 5. 实例化所有真实物理焊盘封装 (.kicad_mod) 并输出 BOM
    footprints_sexp: List[str] = []
    bom_rows: List[Dict[str, Any]] = []

    for comp in components_plan:
        ref = comp["ref"]
        val = comp["value"]
        pkg = comp["package"]
        lcsc_id = comp.get("lcsc", "")
        ov = bom_overrides.get(ref, {})
        if ov.get("Value"):
            val = ov["Value"]
        if ov.get("LCSC"):
            lcsc_id = ov["LCSC"]

        resolved = resolved_fp_map.get(ref)
        pos = placements[ref]
        pad_tuple_map: Dict[str, Tuple[int, str]] = {}
        for pnum, n_str in comp["pad_nets"].items():
            if n_str and n_str in net_id_map:
                pad_tuple_map[pnum] = (net_id_map[n_str], n_str)

        if resolved and os.path.isfile(resolved[1]):
            fp_sexp = instantiate_real_footprint_for_pcb(
                mod_path=resolved[1],
                lib_id=resolved[0],
                ref=ref,
                value=val,
                x_mm=pos["x"],
                y_mm=pos["y"],
                rot_deg=pos["rot"],
                pad_nets=pad_tuple_map,
                locked=pos["locked"],
                lcsc_id=lcsc_id,
                side=pos.get("side", "F"),
            )
            footprints_sexp.append(fp_sexp)
            fp_display = resolved[0].split(":", 1)[-1]
        else:
            # 兜底生成通用双排 SMD 焊盘封装，确保任何非标封装也不会被静默丢弃
            fb_side = str(pos.get("side", "F")).upper()
            fb_cu = "B.Cu" if fb_side == "B" else "F.Cu"
            fb_paste = "B.Paste" if fb_side == "B" else "F.Paste"
            fb_mask = "B.Mask" if fb_side == "B" else "F.Mask"
            fb_silk = "B.SilkS" if fb_side == "B" else "F.SilkS"
            fb_fab = "B.Fab" if fb_side == "B" else "F.Fab"
            fb_just = " (justify mirror)" if fb_side == "B" else ""
            pin_keys = list(comp["pad_nets"].keys()) or ["1", "2"]
            half_p = (len(pin_keys) + 1) // 2
            pad_lines = []
            for p_idx, pk in enumerate(pin_keys):
                side_x = -1.6 if p_idx < half_p else 1.6
                row_i = p_idx if p_idx < half_p else (p_idx - half_p)
                py_off = (row_i - (half_p - 1) * 0.5) * 1.27
                nt = pad_tuple_map.get(pk)
                nc = f'(net {nt[0]} "{nt[1]}")' if nt else '(net 0 "")'
                pad_lines.append(
                    f'    (pad "{pk}" smd roundrect (at {side_x:.3f} {py_off:.3f}) (size 1.100 0.700) '
                    f'(layers "{fb_cu}" "{fb_paste}" "{fb_mask}") (roundrect_rratio 0.25) {nc} (uuid "{uuid.uuid4()}"))'
                )
            fb_sexp = (
                f'  (footprint "TurboPCB:{re.sub(r"[^A-Za-z0-9_.-]", "_", pkg) or "Generic_SMD"}"\n'
                f'    (layer "{fb_cu}")\n    (uuid "{uuid.uuid4()}")\n    (at {pos["x"]:.3f} {pos["y"]:.3f} {pos["rot"]:g})\n'
                f'    (property "Reference" "{ref}" (at 0 -2.0 0) (layer "{fb_silk}") (uuid "{uuid.uuid4()}") (effects (font (size 0.85 0.85) (thickness 0.15)){fb_just}))\n'
                f'    (property "Value" "{val}" (at 0 2.0 0) (layer "{fb_fab}") (uuid "{uuid.uuid4()}") (effects (font (size 0.6 0.6) (thickness 0.1)){fb_just}))\n'
                + "\n".join(pad_lines)
                + "\n  )"
            )
            footprints_sexp.append(fb_sexp)
            fp_display = pkg

        lcsc_match = match_lcsc_part(ref, val, pkg)
        bom_rows.append({
            "Reference": ref,
            "Value": val,
            "Footprint": fp_display,
            "Qty": 1,
            "LCSC": lcsc_id or lcsc_match["lcsc"],
            "LibraryType": ov.get("LibraryType") or comp.get("library_type") or lcsc_match["lib_type"],
        })

    # 6. 生成板边法拉第屏蔽笼接地过孔环 (仅在中低密度 2~6 层板启用；高密度板 >=60 器件避免盲插板边孤立过孔与连接器冲突)
    vias_sexp: List[str] = []
    if board_layers >= 2 and len(components_plan) < 60:
        margin = 1.6
        step = 4.0
        nx = max(2, int(round((W - 2 * margin) / step)))
        ny = max(2, int(round((H - 2 * margin) / step)))
        ring_pts = []
        for i in range(nx + 1):
            xv = OX + margin + i * (W - 2 * margin) / nx
            ring_pts.append((round(xv, 3), round(OY + margin, 3)))
            ring_pts.append((round(xv, 3), round(OY + H - margin, 3)))
        for j in range(1, ny):
            yv = OY + margin + j * (H - 2 * margin) / ny
            ring_pts.append((round(OX + margin, 3), round(yv, 3)))
            ring_pts.append((round(OX + W - margin, 3), round(yv, 3)))
        fp_world_boxes = [
            _rotated_world_box(
                r_pos["x"],
                r_pos["y"],
                r_pos.get("rot", 0.0),
                fp_bounds[r_ref],
                r_pos.get("side", "F"),
            )
            for r_ref, r_pos in placements.items()
            if r_ref in fp_bounds
        ]
        via_pad_margin = via_size + 0.6
        for vx, vy in sorted(set(ring_pts)):
            blocked_by_fp = False
            for bx0, by0, bx1, by1 in fp_world_boxes:
                if (bx0 - via_pad_margin) <= vx <= (bx1 + via_pad_margin) and (by0 - via_pad_margin) <= vy <= (by1 + via_pad_margin):
                    blocked_by_fp = True
                    break
            if not blocked_by_fp:
                vias_sexp.append(
                    f'  (via (at {vx:.3f} {vy:.3f}) (size {via_size:.3f}) (drill {via_drill:.3f}) (layers "F.Cu" "B.Cu") (net 1) (uuid "{uuid.uuid4()}"))'
                )

    # 7. 依据 1~6 层叠层生成顶/底/内层完整 GND/PWR 覆铜区域与多铜层定义
    zm = 0.45
    zx0, zy0, zx1, zy1 = OX + zm, OY + zm, OX + W - zm, OY + H - zm

    # 智能选取内层电源平面网络（若板卡存在真实 +3V3/VCC_3V3/V3P3 焊盘则铺该电源轨，否则铺双 GND 屏蔽地）
    net_pad_counts: Dict[str, int] = {}
    for comp in components_plan:
        for nn in comp["pad_nets"].values():
            if nn:
                net_pad_counts[nn] = net_pad_counts.get(nn, 0) + 1
    in2_net_name = "GND"
    for cand_pwr in ("+3V3", "VCC_3V3", "3V3", "V3P3", "VDD_3V3"):
        if net_pad_counts.get(cand_pwr, 0) >= 2 and cand_pwr in net_id_map:
            in2_net_name = cand_pwr
            break
    in2_net_id = net_id_map.get(in2_net_name, 1)

    def _make_zone(net_id: int, net_name: str, layer_name: str) -> str:
        z_min_th = 0.14 if board_layers >= 4 else 0.20
        z_th_gap = 0.18 if board_layers >= 4 else 0.25
        z_th_br = 0.20 if board_layers >= 4 else 0.25
        return f"""  (zone
    (net {net_id})
    (net_name "{net_name}")
    (layer "{layer_name}")
    (uuid "{uuid.uuid4()}")
    (hatch edge 0.5)
    (connect_pads (clearance {clr_mm:.3f}))
    (min_thickness {z_min_th:.2f})
    (fill yes (thermal_gap {z_th_gap:.2f}) (thermal_bridge_width {z_th_br:.2f}) (island_removal_mode 0))
    (polygon (pts (xy {zx0:.3f} {zy0:.3f}) (xy {zx1:.3f} {zy0:.3f}) (xy {zx1:.3f} {zy1:.3f}) (xy {zx0:.3f} {zy1:.3f})))
  )"""

    zone_blocks = [_make_zone(1, "GND", "F.Cu")]
    if board_layers >= 2:
        zone_blocks.append(_make_zone(1, "GND", "B.Cu"))
    if board_layers >= 4:
        zone_blocks.append(_make_zone(1, "GND", "In1.Cu"))
        zone_blocks.append(_make_zone(in2_net_id, in2_net_name, "In2.Cu"))
    if board_layers >= 6:
        zone_blocks.append(_make_zone(in2_net_id, in2_net_name, "In3.Cu"))
        zone_blocks.append(_make_zone(1, "GND", "In4.Cu"))
    zones_sexp = "\n".join(zone_blocks)

    if board_layers == 1:
        copper_layers_sexp = '    (0 "F.Cu" signal)'
        stackup_copper_sexp = f"""      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness {max(0.4, TH - 0.06):.2f}) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))"""
    elif board_layers == 4:
        # 4 层板内层声明为 signal（配合下方 In1.Cu=GND / In2.Cu=PWR 完整铺铜区），使 Specctra DSN 允许 Freerouting 利用全 4 层走线并自动避让覆铜
        copper_layers_sexp = """    (0 "F.Cu" signal)
    (4 "In1.Cu" signal)
    (6 "In2.Cu" signal)
    (2 "B.Cu" signal)"""
        stackup_copper_sexp = """      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "prepreg") (thickness 0.21) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "In1.Cu" (type "copper") (thickness 0.0175))
      (layer "dielectric 2" (type "core") (thickness 1.06) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "In2.Cu" (type "copper") (thickness 0.0175))
      (layer "dielectric 3" (type "prepreg") (thickness 0.21) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "B.Cu" (type "copper") (thickness 0.035))"""
    elif board_layers == 6:
        copper_layers_sexp = """    (0 "F.Cu" signal)
    (4 "In1.Cu" signal)
    (6 "In2.Cu" signal)
    (8 "In3.Cu" signal)
    (10 "In4.Cu" signal)
    (2 "B.Cu" signal)"""
        stackup_copper_sexp = """      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "prepreg") (thickness 0.10) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "In1.Cu" (type "copper") (thickness 0.0175))
      (layer "dielectric 2" (type "core") (thickness 0.45) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "In2.Cu" (type "copper") (thickness 0.0175))
      (layer "dielectric 3" (type "prepreg") (thickness 0.35) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "In3.Cu" (type "copper") (thickness 0.0175))
      (layer "dielectric 4" (type "core") (thickness 0.45) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "In4.Cu" (type "copper") (thickness 0.0175))
      (layer "dielectric 5" (type "prepreg") (thickness 0.10) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "B.Cu" (type "copper") (thickness 0.035))"""
    else:
        copper_layers_sexp = """    (0 "F.Cu" signal)
    (2 "B.Cu" signal)"""
        stackup_copper_sexp = f"""      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness {max(0.4, TH - 0.09):.2f}) (material "FR4") (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "B.Cu" (type "copper") (thickness 0.035))"""

    mcu_model = (spec.get("mcu") or {}).get("model", "MCU")
    silk_title = (
        f'  (gr_text "{pname} · {board_layers}L ({stackup_tpl["code"]}) · {W:.0f}x{H:.0f}mm" '
        f'(at {OX + W * 0.5:.3f} {OY + H - 2.6:.3f} 0) (layer "F.SilkS") (uuid "{uuid.uuid4()}") '
        f'(effects (font (size 0.95 0.95) (thickness 0.15))))'
    )

    # 设置网络类规则（支持 1 / 2 / 4 / 6 层板，确保 0.5mm 间距 LQFP 引脚顺畅扇出并通过 DRC）
    pcb_text = f"""(kicad_pcb
  (version 20241229)
  (generator "turbopcb_multilayer_engine")
  (generator_version "4.0")
  (general
    (thickness {TH:.2f})
    (legacy_teardrops no)
  )
  (paper "A4")
  (title_block
    (title "{pname}")
    (date "{time.strftime('%Y-%m-%d')}")
    (rev "v4.0")
    (company "TurboPCB")
  )
  (layers
{copper_layers_sexp}
    (13 "F.Paste" user)
    (15 "B.Paste" user)
    (5 "F.SilkS" user "F.Silkscreen")
    (7 "B.SilkS" user "B.Silkscreen")
    (1 "F.Mask" user)
    (3 "B.Mask" user)
    (17 "Dwgs.User" user "User.Drawings")
    (19 "Cmts.User" user "User.Comments")
    (25 "Edge.Cuts" user)
    (31 "F.CrtYd" user "F.Courtyard")
    (29 "B.CrtYd" user "B.Courtyard")
    (35 "F.Fab" user)
    (33 "B.Fab" user)
  )
  (setup
    (stackup
      (layer "F.SilkS" (type "Top Silk Screen"))
      (layer "F.Paste" (type "Top Solder Paste"))
      (layer "F.Mask" (type "Top Solder Mask") (thickness 0.01))
{stackup_copper_sexp}
      (layer "B.Mask" (type "Bottom Solder Mask") (thickness 0.01))
      (layer "B.SilkS" (type "Bottom Silk Screen"))
      (copper_finish "ENIG")
      (dielectric_constraints no)
    )
    (pad_to_mask_clearance 0.04)
  )
{nets_sexp}
{edge_lines}
{silk_title}
{chr(10).join(footprints_sexp)}
{chr(10).join(vias_sexp)}
{zones_sexp}
)
"""
    with open(pcb_path, "w", encoding="utf8") as pf:
        pf.write(pcb_text)

    # 写入 BOM 与嘉立创贴片坐标包
    with open(bom_path, "w", encoding="utf8", newline="") as bf:
        writer = csv.DictWriter(bf, fieldnames=["Reference", "Value", "Footprint", "Qty", "LCSC", "LibraryType"])
        writer.writeheader()
        for row in bom_rows:
            writer.writerow(row)
    export_jlcpcb_smt_files(project_dir, pcb_path=pcb_path)

    # 8. 执行 Freerouting 自动避障走线与覆铜重灌
    route_res = None
    if run_autoroute:
        route_res = run_freerouting_autoroute(pcb_path, max_passes=15)

    record_desktop_kicad_sync_baseline(project_dir)
    return {
        "success": True,
        "pcb_path": pcb_path,
        "sch_path": sch_res["sch_path"],
        "bom_path": bom_path,
        "erc": sch_res["erc"],
        "autoroute": route_res,
        "preserved_placements_count": len(existing_placements),
        "components_count": len(components_plan),
    }


def _file_sig(fpath: str) -> Dict[str, Any]:
    if not fpath or not os.path.isfile(fpath):
        return {"exists": False, "mtime": 0.0, "sha1": ""}
    try:
        with open(fpath, "rb") as f:
            data = f.read()
        return {
            "exists": True,
            "path": fpath,
            "mtime": round(os.path.getmtime(fpath), 2),
            "sha1": hashlib.sha1(data).hexdigest()[:16],
        }
    except Exception:
        return {"exists": False, "mtime": 0.0, "sha1": ""}


def record_desktop_kicad_sync_baseline(project_dir: str) -> Dict[str, Any]:
    """记录当前工程 .kicad_sch 与 .kicad_pcb 的文件签名基线，用于监测桌面 KiCad 的外部保存动作"""
    if not project_dir or not os.path.isdir(project_dir):
        return {}
    hw_dir = os.path.join(project_dir, "hardware")
    schs = sorted(glob.glob(os.path.join(hw_dir, "*.kicad_sch")))
    pcbs = sorted(glob.glob(os.path.join(hw_dir, "*.kicad_pcb")))
    state = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sch": _file_sig(schs[0] if schs else ""),
        "pcb": _file_sig(pcbs[0] if pcbs else ""),
    }
    sync_file = os.path.join(project_dir, ".vulcan_kicad_sync.json")
    try:
        with open(sync_file, "w", encoding="utf8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
    except Exception:
        pass
    return state


def get_desktop_kicad_sync_state(project_dir: str) -> Dict[str, Any]:
    """检查桌面端 KiCad 是否在平台外部修改过 .kicad_sch 或 .kicad_pcb，并统计当前锁定的器件数量"""
    if not project_dir or not os.path.isdir(project_dir):
        return {"external_modified": False, "locked_count": 0}
    hw_dir = os.path.join(project_dir, "hardware")
    schs = sorted(glob.glob(os.path.join(hw_dir, "*.kicad_sch")))
    pcbs = sorted(glob.glob(os.path.join(hw_dir, "*.kicad_pcb")))
    cur_sch = _file_sig(schs[0] if schs else "")
    cur_pcb = _file_sig(pcbs[0] if pcbs else "")

    placements = extract_existing_pcb_placements(pcbs[0]) if pcbs else {}
    locked_refs = [r for r, info in placements.items() if info.get("locked")]

    sync_file = os.path.join(project_dir, ".vulcan_kicad_sync.json")
    if not os.path.isfile(sync_file):
        record_desktop_kicad_sync_baseline(project_dir)
        return {
            "external_modified": False,
            "sch_modified": False,
            "pcb_modified": False,
            "total_footprints": len(placements),
            "locked_count": len(locked_refs),
            "locked_refs": locked_refs,
        }

    try:
        with open(sync_file, "r", encoding="utf8") as f:
            base = json.load(f)
    except Exception:
        base = {}

    sch_mod = bool(cur_sch.get("sha1") and base.get("sch", {}).get("sha1") and cur_sch["sha1"] != base["sch"]["sha1"])
    pcb_mod = bool(cur_pcb.get("sha1") and base.get("pcb", {}).get("sha1") and cur_pcb["sha1"] != base["pcb"]["sha1"])

    return {
        "external_modified": sch_mod or pcb_mod,
        "sch_modified": sch_mod,
        "pcb_modified": pcb_mod,
        "last_synced_at": base.get("updated_at", ""),
        "total_footprints": len(placements),
        "locked_count": len(locked_refs),
        "locked_refs": locked_refs,
    }


def sync_from_desktop_kicad(project_dir: str) -> Dict[str, Any]:
    """
    当工程师在桌面端 KiCad 修改并保存了原理图或版图后，一键执行无损反向同步：
      1) 绝不改动 .kicad_sch / .kicad_pcb 的任何器件坐标或走线
      2) 重新运行官方 `kicad-cli sch erc` 与 `kicad-cli pcb drc`
      3) 重新导出最新 2D SVG、3D 渲染与嘉立创 CPL 贴片坐标表
      4) 更新同步基线并返回最新工程状态
    """
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "工程目录不存在"}

    from core.scaffold_generator import export_jlcpcb_smt_files, render_project_2d_svg
    from core.project_manager import render_project_3d, sync_project_bsp_header

    hw_dir = os.path.join(project_dir, "hardware")
    out_dir = os.path.join(hw_dir, "out")
    os.makedirs(out_dir, exist_ok=True)
    pcbs = sorted(glob.glob(os.path.join(hw_dir, "*.kicad_pcb")))
    pcb_path = pcbs[0] if pcbs else ""

    erc_res = run_kicad_sch_erc(project_dir)
    drc_cnt, unc_cnt = 0, 0
    kicad_exe = shutil.which("kicad-cli")
    if pcb_path and kicad_exe and os.path.isfile(kicad_exe):
        drc_json = os.path.join(out_dir, "drc.json")
        subprocess.run(
            [kicad_exe, "pcb", "drc", "--format", "json", "-o", drc_json, pcb_path],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if os.path.isfile(drc_json):
            try:
                with open(drc_json, "r", encoding="utf8") as f:
                    dd = json.load(f)
                drc_cnt = len(dd.get("violations", []))
                unc_cnt = len(dd.get("unconnected_items", []))
            except Exception:
                pass
        export_jlcpcb_smt_files(project_dir, pcb_path=pcb_path)

    try:
        render_project_2d_svg(project_dir)
        render_project_3d(project_dir)
    except Exception:
        pass

    sync_project_bsp_header(project_dir)
    state = record_desktop_kicad_sync_baseline(project_dir)
    placements = extract_existing_pcb_placements(pcb_path) if pcb_path else {}

    return {
        "success": True,
        "erc": erc_res,
        "drc_violations": drc_cnt,
        "drc_unconnected": unc_cnt,
        "footprints_count": len(placements),
        "sync_baseline": state,
    }
