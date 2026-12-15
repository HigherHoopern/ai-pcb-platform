#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio 确定性原理图规范与图面可读性审计器 (Schematic Spec Auditor, 0 LLM)

同时支持 **嘉立创 EasyEDA Pro (`.esch2` / `.eprj3`)** 与 **KiCad 10 (`.kicad_sch`)**，
在原理图落盘后、用户审阅锁图 (Gate 2) 前执行 0 Token 确定性图面与工程规范核查：

核心 P0 一票否决红线（命中即阻断锁图与硬件打样签核）：
  - SCH-P0-01 [SCH-STD-12] 原生 EDA 电气规则检查 (ERC) 存在 Error 级错误
  - SCH-P0-02 [SCH-STD-01 / GB/T 6988] 元器件/图元越出图框边界或压占右下角标题栏
  - SCH-P0-03 [SCH-STD-02 / GB/T 4728 / IEC 60617] 导线四线十字交叉电气连通（必须错开为双 T 型节点）

重要 P1 工程规范核查项（输出明细与整改建议）：
  - SCH-P1-01 [SCH-STD-01] 单张原理图器件过密 (>45 颗/页)，建议按功能模块分页
  - SCH-P1-02 [SCH-STD-03] 跨芯片核心信号使用未命名的自动流水网名 (如 Net-(...) / N$xx)
  - SCH-P1-03 [SCH-STD-12] 缺少面向 PCB Layout 的工程约束批注 (layout_directives)
"""

from __future__ import annotations

import glob
import json
import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from core.schematic_ir import load_schematic_ir


def _collect_schematic_files(project_dir: str) -> Tuple[List[str], List[str]]:
    hw_dir = os.path.join(project_dir, "hardware")
    esch2_files = sorted(
        p
        for p in glob.glob(os.path.join(hw_dir, "jlc_eda", "**", "*.esch2"), recursive=True)
        if os.path.isfile(p) and "__tmp" not in p
    )
    kicad_sch_files = sorted(
        p
        for p in glob.glob(os.path.join(hw_dir, "*.kicad_sch"))
        if os.path.isfile(p)
    )
    return esch2_files, kicad_sch_files


def _detect_4way_cross_junctions_on_segments(
    horiz_segs: List[Tuple[float, float, float, str]],
    vert_segs: List[Tuple[float, float, float, str]],
    junction_pts: Set[Tuple[float, float]],
    eps: float = 0.05,
) -> List[Dict[str, Any]]:
    """检测正交导线「四线十字交叉连通」违规：
    若水平线段 (y, x1..x2) 在内部严格穿过 x_v (x1 + eps < x_v < x2 - eps)，
    且垂直线段 (x_v, y1..y2) 在内部严格穿过 y (y1 + eps < y < y2 - eps)，
    并且交点 (x_v, y) 处存在连接圆点 Junction Dot（或两线属同一有效网络名），则构成四线十字交叉连接违规！
    """
    hits: List[Dict[str, Any]] = []
    seen_xy: Set[Tuple[int, int]] = set()

    def _has_junction(ix: float, iy: float) -> bool:
        for jx, jy in junction_pts:
            if abs(jx - ix) <= eps and abs(jy - iy) <= eps:
                return True
        return False

    for hy, hx1, hx2, hnet in horiz_segs:
        x_lo, x_hi = (hx1, hx2) if hx1 <= hx2 else (hx2, hx1)
        if x_hi - x_lo <= 2 * eps:
            continue
        for vx, vy1, vy2, vnet in vert_segs:
            if not (x_lo + eps < vx < x_hi - eps):
                continue
            y_lo, y_hi = (vy1, vy2) if vy1 <= vy2 else (vy2, vy1)
            if y_hi - y_lo <= 2 * eps:
                continue
            if not (y_lo + eps < hy < y_hi - eps):
                continue
            same_named_net = bool(hnet and vnet and hnet == vnet)
            if _has_junction(vx, hy) or same_named_net:
                key = (int(round(vx * 10)), int(round(hy * 10)))
                if key not in seen_xy:
                    seen_xy.add(key)
                    hits.append({"x": round(vx, 2), "y": round(hy, 2), "net": hnet or vnet or ""})
    return hits


def _inspect_kicad_sch_file(sch_path: str) -> Dict[str, Any]:
    """解析 KiCad `.kicad_sch` 中的导线、连接点与单页器件数量。"""
    try:
        with open(sch_path, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
    except Exception:
        return {"component_count": 0, "cross_junctions": []}

    horiz: List[Tuple[float, float, float, str]] = []
    vert: List[Tuple[float, float, float, str]] = []
    junctions: Set[Tuple[float, float]] = set()

    for m in re.finditer(
        r"\(wire\s+\(pts\s+\(xy\s+([-\d.]+)\s+([-\d.]+)\)\s+\(xy\s+([-\d.]+)\s+([-\d.]+)\)\)",
        txt,
    ):
        x1, y1, x2, y2 = float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4))
        if abs(y1 - y2) <= 0.02 and abs(x1 - x2) > 0.1:
            horiz.append((y1, x1, x2, ""))
        elif abs(x1 - x2) <= 0.02 and abs(y1 - y2) > 0.1:
            vert.append((x1, y1, y2, ""))

    for jm in re.finditer(r"\(junction\s+\(at\s+([-\d.]+)\s+([-\d.]+)\)", txt):
        junctions.add((float(jm.group(1)), float(jm.group(2))))

    # 统计放置的符号实例（排除 lib_symbols 定义区内的模板）
    comp_refs = set(
        m.group(1)
        for m in re.finditer(r'\(property\s+"Reference"\s+"([A-Za-z]+\d+)"', txt)
        if not m.group(1).startswith("#")
    )
    crosses = _detect_4way_cross_junctions_on_segments(horiz, vert, junctions, eps=0.05)
    return {
        "sheet": os.path.basename(sch_path),
        "component_count": len(comp_refs),
        "cross_junctions": crosses,
    }


def _inspect_esch2_file(esch_path: str) -> Dict[str, Any]:
    """解析嘉立创 EasyEDA Pro `.esch2` (JSON-lines 数组格式) 中的导线、节点与单页器件数量。"""
    horiz: List[Tuple[float, float, float, str]] = []
    vert: List[Tuple[float, float, float, str]] = []
    junctions: Set[Tuple[float, float]] = set()
    comp_cnt = 0

    try:
        with open(esch_path, "r", encoding="utf-8", errors="ignore") as f:
            for raw_ln in f:
                ln = raw_ln.strip()
                if not ln.startswith("["):
                    continue
                try:
                    arr = json.loads(ln)
                except Exception:
                    continue
                if not isinstance(arr, list) or not arr:
                    continue
                kind = str(arr[0] or "").upper()
                if kind == "COMPONENT":
                    comp_cnt += 1
                elif kind in ("JUNCTION", "JUNC", "BUSENTRY"):
                    # ["JUNCTION", id, x, y, ...]
                    nums = [float(x) for x in arr[1:6] if isinstance(x, (int, float))]
                    if len(nums) >= 2:
                        junctions.add((nums[0], nums[1]))
                elif kind == "WIRE":
                    # 嘉立创 .esch2 WIRE 记录含折线坐标段 [[x1,y1,x2,y2], ...] 或平面坐标数组及可选属性字典
                    net_name = ""
                    coords_lists: List[List[float]] = []
                    for elem in arr[1:]:
                        if isinstance(elem, dict):
                            net_name = str(elem.get("net") or elem.get("netName") or net_name).strip()
                        elif isinstance(elem, list) and elem:
                            if all(isinstance(v, (int, float)) for v in elem) and len(elem) >= 4:
                                coords_lists.append([float(v) for v in elem])
                            else:
                                for sub in elem:
                                    if isinstance(sub, list) and len(sub) >= 4 and all(isinstance(v, (int, float)) for v in sub):
                                        coords_lists.append([float(v) for v in sub])
                    for pts in coords_lists:
                        for i in range(0, len(pts) - 3, 2):
                            x1, y1, x2, y2 = pts[i], pts[i + 1], pts[i + 2], pts[i + 3]
                            if abs(y1 - y2) <= 0.5 and abs(x1 - x2) > 1.0:
                                horiz.append((y1, x1, x2, net_name))
                            elif abs(x1 - x2) <= 0.5 and abs(y1 - y2) > 1.0:
                                vert.append((x1, y1, y2, net_name))
    except Exception:
        pass

    crosses = _detect_4way_cross_junctions_on_segments(horiz, vert, junctions, eps=0.5)
    return {
        "sheet": os.path.basename(esch_path),
        "component_count": comp_cnt,
        "cross_junctions": crosses,
    }


def audit_project_schematic_spec(project_dir: str, save_report: bool = True) -> Dict[str, Any]:
    """对工程的原理图产物（`.esch2` / `.kicad_sch` / `erc.json` / `schematic_ir.json`）执行确定性规范审计。"""
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "工程目录不存在", "p0_count": 0, "p1_count": 0, "issues": []}

    hw_dir = os.path.join(project_dir, "hardware")
    out_dir = os.path.join(hw_dir, "out")
    esch2_files, kicad_sch_files = _collect_schematic_files(project_dir)
    ir_data = load_schematic_ir(project_dir) or {}

    if not esch2_files and not kicad_sch_files and not ir_data.get("components"):
        return {
            "success": False,
            "available": False,
            "error": "工程尚未生成原理图文件或 schematic_ir.json",
            "p0_count": 0,
            "p1_count": 0,
            "issues": [],
        }

    issues: List[Dict[str, Any]] = []

    # 1. SCH-P0-01 & SCH-P0-02: 检查原生 ERC 与图框/标题栏越界
    erc_path = os.path.join(out_dir, "erc.json")
    erc_errors = 0
    outside_sheet_cnt = 0
    if os.path.isfile(erc_path):
        try:
            with open(erc_path, "r", encoding="utf-8") as ef:
                erc_obj = json.load(ef)
            if isinstance(erc_obj, dict):
                erc_errors = int(erc_obj.get("error_count") or 0)
                for v in erc_obj.get("violations") or []:
                    if isinstance(v, dict) and "outsidesheet" in f"{v.get('type', '')} {v.get('description', '')}".lower():
                        outside_sheet_cnt += 1
        except Exception:
            pass

    if erc_errors > 0:
        issues.append({
            "rule_id": "SCH-P0-01",
            "spec_ref": "SCH-STD-12",
            "severity": "P0",
            "title": f"原生原理图 ERC 检查存在 {erc_errors} 项电气错误",
            "detail": f"hardware/out/erc.json 报告 {erc_errors} 项 Error，违反锁图零错误红线。",
            "fix_hint": "检查电源短路、推挽输出互顶或未连接悬空引脚，修复后重新运行原理图阶段验真。",
        })

    wf_path = os.path.join(hw_dir, "turbopcb_workflow.json")
    title_overlaps = 0
    border_overflows = 0
    if os.path.isfile(wf_path):
        try:
            with open(wf_path, "r", encoding="utf-8") as wf_f:
                wf_obj = json.load(wf_f)
            ba = wf_obj.get("bounds_audit") if isinstance(wf_obj, dict) else None
            if isinstance(ba, dict):
                title_overlaps = int(ba.get("title_block_overlaps") or 0)
                border_overflows = int(ba.get("border_overflows") or 0)
        except Exception:
            pass

    if outside_sheet_cnt > 0 or title_overlaps > 0 or border_overflows > 0:
        issues.append({
            "rule_id": "SCH-P0-02",
            "spec_ref": "SCH-STD-01 / GB/T 6988",
            "severity": "P0",
            "title": f"原理图图元越出图框或侵入右下角标题栏 (越界={border_overflows + outside_sheet_cnt}, 标题栏重叠={title_overlaps})",
            "detail": "存在元器件符号或网络标签超出 A4 图框内框或与右下角标题栏重叠。",
            "fix_hint": "调用 realign_lceda_schematic_above_title_block 或按模块化分页重新排布图面坐标。",
        })

    # 2. SCH-P0-03 & SCH-P1-01: 扫描全部原理图页，核查四线十字交叉连接点与单页密度
    sheet_metrics: List[Dict[str, Any]] = []
    for ep in esch2_files:
        sheet_metrics.append(_inspect_esch2_file(ep))
    if not sheet_metrics:
        for kp in kicad_sch_files:
            sheet_metrics.append(_inspect_kicad_sch_file(kp))

    all_crosses: List[str] = []
    overcrowded_sheets: List[str] = []
    for sm in sheet_metrics:
        sname = sm.get("sheet", "sheet")
        ccnt = int(sm.get("component_count") or 0)
        if ccnt > 45:
            overcrowded_sheets.append(f"{sname}({ccnt}颗)")
        for cj in sm.get("cross_junctions") or []:
            all_crosses.append(f"{sname}@({cj['x']},{cj['y']})" + (f"[{cj['net']}]" if cj.get("net") else ""))

    if all_crosses:
        issues.append({
            "rule_id": "SCH-P0-03",
            "spec_ref": "SCH-STD-02 / GB/T 4728 / IEC 60617",
            "severity": "P0",
            "title": f"检测到 {len(all_crosses)} 处导线「四线十字交叉电气连通」违规",
            "detail": f"违反国标 GB/T 4728 禁十字交叉节点铁律，位置：{all_crosses[:8]}。",
            "fix_hint": "将十字交叉连通导线错开重绘为两个带连接圆点的「T 型」三线分支节点。",
        })

    if overcrowded_sheets:
        issues.append({
            "rule_id": "SCH-P1-01",
            "spec_ref": "SCH-STD-01",
            "severity": "P1",
            "title": f"原理图单页器件过密：{', '.join(overcrowded_sheets)}",
            "detail": "单张 A4 图幅超过 45 颗元器件会降低审图可读性并增加标签拥挤风险。",
            "fix_hint": "建议按电源树、主控核心、功能外设拆分至多张逻辑图页（每页 15~42 颗）。",
        })

    # 3. SCH-P1-02 & SCH-P1-03: 网络自解释命名与图面 Layout 工程批注核查
    comps = [c for c in (ir_data.get("components") or []) if isinstance(c, dict)]
    nets = [n for n in (ir_data.get("nets") or []) if isinstance(n, dict)]
    opaque_nets: List[str] = []
    for n in nets:
        nn = str(n.get("name") or "").strip()
        conns = n.get("connections") or []
        if not nn:
            continue
        if re.match(r"^(?:Net-\(|N\$\d+|NET_?\d+|\$\$)", nn, re.I):
            ic_refs = [str(c.get("ref") or "") for c in conns if str(c.get("ref") or "").upper().startswith("U")]
            if len(set(ic_refs)) >= 2:
                opaque_nets.append(nn)
    if opaque_nets:
        issues.append({
            "rule_id": "SCH-P1-02",
            "spec_ref": "SCH-STD-03",
            "severity": "P1",
            "title": f"发现 {len(opaque_nets)} 条跨芯片核心信号使用无语义自动流水网名",
            "detail": f"跨 U* 芯片互联信号 {opaque_nets[:8]} 未赋予自解释功能网名。",
            "fix_hint": "改为自解释业务网络名（如 SPI1_MOSI、MCU_RST_N、BUCK_SW1、VCC_3V3_MCU）。",
        })

    directives = ir_data.get("layout_directives") if isinstance(ir_data.get("layout_directives"), list) else []
    has_complex_nets = any(
        str(n.get("net_class") or "") in ("power_high_current", "diff_pair_90", "diff_pair_100")
        for n in nets
    )
    if has_complex_nets and not directives:
        issues.append({
            "rule_id": "SCH-P1-03",
            "spec_ref": "SCH-STD-12",
            "severity": "P1",
            "title": "原理图缺少面向下游 PCB Layout 的关键约束批注 (layout_directives)",
            "detail": "工程含大电流功率路径或受控阻抗差分对，但未附带 Layout 走线/载流/热回路批注。",
            "fix_hint": "通过 build_custom_schematic_ir 自动生成或补充 layout_directives 批注。",
        })

    p0_cnt = sum(1 for x in issues if x.get("severity") == "P0")
    p1_cnt = sum(1 for x in issues if x.get("severity") == "P1")
    passed = p0_cnt == 0
    sheets_cnt = len(sheet_metrics) or (1 if comps else 0)
    summary = (
        f"原理图规范审计通过 (0 P0, {p1_cnt} P1 · {sheets_cnt} 页原理图 / {len(directives)} 条 Layout 批注)"
        if passed
        else f"原理图规范审计拦截: 发现 {p0_cnt} 项 P0 红线违规, {p1_cnt} 项 P1 建议 ({sheets_cnt} 页)"
    )

    report = {
        "success": True,
        "available": True,
        "passed": passed,
        "p0_count": p0_cnt,
        "p1_count": p1_cnt,
        "sheets_checked": sheets_cnt,
        "component_count": len(comps),
        "net_count": len(nets),
        "layout_directives_count": len(directives),
        "issues": issues,
        "summary": summary,
    }
    if save_report and os.path.isdir(hw_dir):
        os.makedirs(out_dir, exist_ok=True)
        try:
            with open(os.path.join(out_dir, "schematic_spec_audit.json"), "w", encoding="utf-8") as rf:
                json.dump(report, rf, ensure_ascii=False, indent=2)
        except Exception:
            pass
    return report
