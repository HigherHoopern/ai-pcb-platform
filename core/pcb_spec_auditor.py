#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 确定性 PCB 规范几何审计器 (PCB Design Spec Auditor, 0 LLM)

将《设计规范.pdf》（60 篇企业级规范）中的可量化硬件红线固化为 0 Token 确定性几何机检，
同时原生支持 **嘉立创 EasyEDA Pro (`.epcb2`)** 与 **KiCad (`.kicad_pcb`)** 两大 EDA 工程：

核心 P0 一票否决红线（命中即阻断质检放行打样）：
  - PCB-P0-01 [SPEC-CH03/CH59] 铜层走线宽度突破板厂极限 (< 3.0 mil / 0.076 mm)
  - PCB-P0-02 [SPEC-CH06/CH59] 过孔钻孔 (< 0.15 mm) 或孔环 (< 0.075 mm) 突破制造底线
  - PCB-P0-03 [SPEC-CH05/CH59] 铜层走线锐角“酸角” (< 80° 折返拐角)
  - PCB-P0-04 [SPEC-CH01/CH02/CH60] 非接插件/机械件元器件中心越出板框轮廓 (> 0.5 mm)
  - PCB-P0-05 [SPEC-CH49/CH56] 4/6 层板缺失 GND 参考地平面（无任何 GND 铺铜）
  - PCB-P0-06 [SPEC-CH04/CH59] 铜层走线冲出板框边缘 (> 0.12 mm 越界铣边切铜风险)

重要 P1 工程规范核查项（输出明细与整改建议）：
  - PCB-P1-01 [SPEC-CH01/CH02/CH60] 非边沿器件过近板边 (< 1.2 mm)
  - PCB-P1-02 [SPEC-CH02/CH60] 贴片/常规器件非 0°/90° 正交摆向
  - PCB-P1-03 [SPEC-CH03/CH09] 功率主干网络既无铺铜又全程细线 (< 10 mil 且总长 > 15 mm)
  - PCB-P1-04 [SPEC-CH06/CH59] 过孔钻孔偏小 (< 0.20 mm) 或同板过孔规格过多 (> 4 种)
  - PCB-P1-05 [SPEC-CH05/CH59] 铜层 90° 直角拐弯占比偏高（建议优先 135° 钝角走线）
  - PCB-P1-06 [SPEC-CH12/CH13/CH54] 接口 ESD/TVS 器件距对应接插件偏远 (> 20 mm)
  - PCB-P1-07 [SPEC-CH01/CH34/CH56] 晶振距板边过近 (建议 ≥ 10 mm) 或紧邻功率电感 (< 5 mm)
  - PCB-P1-08 [SPEC-CH07/CH12~CH28] 差分对内长度偏差（Type-C 第64页 < 6 mil，USB 第12章 ≤ 5 mil）
"""

from __future__ import annotations

import collections
import glob
import json
import math
import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from core import pcb_review_geometry as geo
from core.pcb_book_rules import length_check, length_summary
from core.design_spec_engine import detect_board_features, load_parametric_rules

MIL_TO_MM = 0.0254
MM_TO_MIL = 1.0 / MIL_TO_MM


def _ref_prefix(ref: str) -> str:
    m = re.match(r"^[A-Za-z]+", str(ref or "").strip())
    return m.group(0).upper() if m else ""


def _is_gnd_net(net_name: str) -> bool:
    u = str(net_name or "").upper().strip()
    return u in (
        "GND", "AGND", "PGND", "DGND", "SGND", "VSS", "EARTH",
        "BATT_NEG", "BAT_NEG", "PACK_NEG", "B-", "BMS_GND", "BMS_VSS",
    ) or u.endswith("_GND") or u.startswith("GND_")


def _is_edge_allowed_component(des: str, name: str = "", fp: str = "") -> bool:
    """接插件、按键、开关、螺丝孔、Mark点、天线、焊盘端子等允许贴边或微探出板框。"""
    pref = _ref_prefix(des)
    if pref in ("J", "P", "CN", "CON", "USB", "SW", "KEY", "BTN", "H", "MH", "M", "FID", "MK", "ANT", "TP", "B", "BAT", "JP", "X_CONN"):
        return True
    blob = f"{des} {name} {fp}".upper()
    return any(
        k in blob
        for k in (
            "USB", "TYPE-C", "TYPEC", "RJ45", "HDMI", "CONN", "HEADER", "PINHDR",
            "TERMINAL", "SOCKET", "JACK", "SWITCH", "BUTTON", "TACT", "KEY",
            "MOUNT", "HOLE", "FIDUCIAL", "MARK", "ANTENNA", "PAD_10A", "BATT_", "XH-", "PH-", "SH-", "FPC", "FFC", "SD_CARD", "TF_CARD", "SIM",
        )
    )


def _is_esd_tvs_component(des: str, name: str = "", fp: str = "") -> bool:
    pref = _ref_prefix(des)
    blob = f"{des} {name} {fp}".upper()
    if pref in ("ESD", "TVS", "RV", "MOV", "Z"):
        return True
    return any(k in blob for k in ("ESD", "TVS", "SMBJ", "SMAJ", "PESD", "USBLC", "SRV05", "PRTR5V", "TPD2E", "TPD4E", "SP050", "LESD", "ESD5", "ESD3", "AZ5", "BZT52"))


def _is_power_trunk_net(net_name: str) -> bool:
    u = str(net_name or "").upper().strip()
    if not u or _is_gnd_net(u):
        return False
    # 排除采样、控制、使能、指示灯等弱电流分支线
    if any(skip in u for skip in ("EN", "DET", "SNS", "SENSE", "FB", "CSN", "CSP", "NTC", "LED", "CTRL", "MON", "DIV", "ADC", "PWM", "HOLD", "PG", "GOOD", "INT", "IRQ", "STAT", "KEY", "SW_BTN", "GATE", "DRV", "BOOT", "BST", "HG", "LG", "CC1", "CC2", "DP", "DM", "SCL", "SDA", "TX", "RX")):
        return False
    return any(k in u for k in ("VBUS", "VBAT", "PACK", "VIN", "20V", "12V", "24V", "15V", "9V", "SYS_PWR", "MAIN_PWR", "V_IN", "PWR_IN", "BAT_POS", "BATT_B"))


def _extract_epcb2_geometry(epcb2_path: str) -> Dict[str, Any]:
    """解析嘉立创 `.epcb2` 为统一毫米制几何模型。"""
    from core.epcb_2d_renderer import _parse_epcb2_documents, _xf_pt

    pcb, _fps = _parse_epcb2_documents(epcb2_path)
    if not pcb:
        return {}
    recs = pcb["recs"]

    edge_paths, raw_outline = [], []
    edge_curved = False
    for kind, records in recs.items():
        for item in records.values():
            if item.get("layerId") != 11 or kind in ("LAYER", "LAYER_PHYS"):
                continue
            raw = item.get("path") or []
            if kind == "LINE":
                raw = [item["startX"], item["startY"], "L", item["endX"], item["endY"]]
            raw_outline.append(raw)
            path, curved = (
                geo.epcb_path(raw) if kind in ("LINE", "POLY") else ([], False)
            )
            edge_paths.append(path)
            edge_curved |= curved
    coords = [p for path in edge_paths for p in path]
    board_bbox = (
        (
            min(x for x, y in coords),
            min(y for x, y in coords),
            max(x for x, y in coords),
            max(y for x, y in coords),
        )
        if coords
        else None
    )

    # 2. 铜层数检测
    copper_layer_ids: Set[int] = set()
    for lp in recs.get("LAYER_PHYS", {}).values():
        t = str(lp.get("type") or "").upper()
        if "COPPER" in t or "SIGNAL" in t or "PLANE" in t:
            lid = int(lp.get("layerId") or 0)
            if lid > 0:
                copper_layer_ids.add(lid)
    # 亦扫描实际出现的信号/铜层 ID (1=Top, 2=Bottom, 15..20=Inner)
    active_copper_layers: Set[int] = set()
    for ln in recs["LINE"].values():
        lid = int(ln.get("layerId") or 0)
        if lid in (1, 2, 15, 16, 17, 18, 19, 20):
            active_copper_layers.add(lid)
    for pr in recs["POUR"].values():
        lid = int(pr.get("layerId") or 0)
        if lid in (1, 2, 15, 16, 17, 18, 19, 20):
            active_copper_layers.add(lid)
    layer_count = max(len(copper_layer_ids), len(active_copper_layers), 2)
    if layer_count == 3:
        layer_count = 4
    elif layer_count == 5:
        layer_count = 6
    # Native folder projects declare the stack before the first trace or pour exists.
    enabled_copper = {
        layer["layerId"]
        for layer in recs.get("LAYER", {}).values()
        if layer.get("use") is True
        and layer.get("layerType") in {"TOP", "BOTTOM", "SIGNAL", "PLANE", "POWER"}
        and isinstance(layer.get("layerId"), int)
    }
    if {1, 2}.issubset(enabled_copper):
        layer_count = len(enabled_copper)

    # 3. 器件与属性
    comp_des: Dict[str, str] = {}
    comp_fp: Dict[str, str] = {}
    comp_name: Dict[str, str] = {}
    for a in recs["ATTR"].values():
        pid = str(a.get("parentId") or "")
        if not pid:
            continue
        k = a.get("key")
        if k == "Designator":
            comp_des[pid] = str(a.get("value") or "")
        elif k == "Footprint":
            comp_fp[pid] = str(a.get("value") or "")
        elif k in ("Name", "Value"):
            comp_name[pid] = str(a.get("value") or "")

    pads_by_component = collections.defaultdict(dict)
    comp_nets: Dict[str, Set[str]] = collections.defaultdict(set)
    for rid, b in recs["PAD_NET"].items():
        try:
            arr = json.loads(rid)
            if isinstance(arr, list) and len(arr) >= 2:
                cid = str(arr[1])
                pn = str(b.get("padNet") or "").strip()
                if pn:
                    comp_nets[cid].add(pn)
                    if len(arr) >= 3:
                        pads_by_component[cid][str(arr[2])] = pn
        except Exception:
            pass

    components: List[Dict[str, Any]] = []
    for cid, c in recs["COMPONENT"].items():
        des = comp_des.get(cid) or str((c.get("attrs") or {}).get("Designator") or cid)
        name = comp_name.get(cid) or str((c.get("attrs") or {}).get("Name") or "")
        fp = comp_fp.get(cid) or ""
        components.append(
            {
                "id": cid,
                "designator": des,
                "name": name,
                "footprint": fp,
                "x_mm": float(c.get("x") or 0.0) * MIL_TO_MM,
                "y_mm": float(c.get("y") or 0.0) * MIL_TO_MM,
                "angle_deg": float(c.get("angle") or 0.0),
                "layer": str(c.get("layerId") or 1),
                "nets": sorted(comp_nets.get(cid, set())),
                "pads": pads_by_component[cid],
            }
        )

        native = _fps.get(fp, {}).get("recs", {})
        comp = components[-1]
        comp["footprint_name"] = next(
            (m.get("title", "") for m in native.get("META", {}).values()), ""
        )

        def world(x, y):
            pt = _xf_pt(
                x,
                y,
                float(c.get("x") or 0),
                float(c.get("y") or 0),
                comp["angle_deg"],
                comp["layer"] == "2",
            )
            return [v * MIL_TO_MM for v in pt]

        comp["pad_points"] = []
        for pad in native.get("PAD", {}).values():
            number = str(pad.get("num") or "")
            if number in comp["pads"]:
                pl = int(pad.get("layerId") or 1)
                if pl in (1, 2) and comp["layer"] == "2":
                    pl = 3 - pl
                comp["pad_points"].append(
                    {
                        "net": comp["pads"][number],
                        "pad": number,
                        "xy": world(pad["centerX"], pad["centerY"]),
                        "layer": str(pl),
                    }
                )
        body, curved = [], False
        for kind in ("POLY", "FILL", "LINE", "ARC"):
            for shape in native.get(kind, {}).values():
                if shape.get("layerId") != 48:  # Component Shape Layer
                    continue
                paths = shape.get("path") or []
                if kind == "LINE":
                    paths = [
                        shape["startX"],
                        shape["startY"],
                        "L",
                        shape["endX"],
                        shape["endY"],
                    ]
                for raw in paths if paths and isinstance(paths[0], list) else [paths]:
                    pts, bend = geo.epcb_path(raw)
                    body.append([world(x / MIL_TO_MM, y / MIL_TO_MM) for x, y in pts])
                    curved |= bend
        comp.update(body=body, body_curved=curved)

    # 4. 走线
    tracks: List[Dict[str, Any]] = []
    for ln in recs["LINE"].values():
        lid = int(ln.get("layerId") or 0)
        if lid not in (1, 2, 15, 16, 17, 18, 19, 20):
            continue
        tracks.append(
            {
                "net": str(ln.get("netName") or "").strip(),
                "layer": str(lid),
                "x1_mm": float(ln.get("startX") or 0.0) * MIL_TO_MM,
                "y1_mm": float(ln.get("startY") or 0.0) * MIL_TO_MM,
                "x2_mm": float(ln.get("endX") or 0.0) * MIL_TO_MM,
                "y2_mm": float(ln.get("endY") or 0.0) * MIL_TO_MM,
                "width_mm": float(ln.get("width") or 0.0) * MIL_TO_MM,
            }
        )

    # 5. 过孔
    vias: List[Dict[str, Any]] = []
    for v in recs["VIA"].values():
        vias.append(
            {
                "net": str(v.get("netName") or "").strip(),
                "x_mm": float(v.get("centerX") or 0.0) * MIL_TO_MM,
                "y_mm": float(v.get("centerY") or 0.0) * MIL_TO_MM,
                "drill_mm": float(v.get("holeDiameter") or 0.0) * MIL_TO_MM,
                "size_mm": float(v.get("viaDiameter") or 0.0) * MIL_TO_MM,
            }
        )

    # 6. 铺铜网络
    pour_nets: Set[str] = set()
    for pr in recs["POUR"].values():
        pn = str(pr.get("netName") or "").strip()
        if pn:
            pour_nets.add(pn)

    return {
        "format": "epcb2",
        "source_file": epcb2_path,
        "layer_count": layer_count,
        "board_bbox_mm": board_bbox,
        "outline": raw_outline,
        "edge_paths": edge_paths,
        "edge_curved": edge_curved,
        "unmeasured_nets": sorted(
            {
                v.get("netName", "")
                for k in ("ARC", "POLY")
                for v in recs[k].values()
                if v.get("layerId") in (1, 2, 15, 16, 17, 18, 19, 20)
            }
        ),
        "components": components,
        "tracks": tracks,
        "vias": vias,
        "pour_nets": sorted(pour_nets),
    }


def _extract_kicad_geometry(kicad_pcb_path: str) -> Dict[str, Any]:
    """Read only board-level primitives and pads inside their owning footprint."""
    from core.drc_engine import _parse_sexpr_tokens

    stack = [[]]
    with open(kicad_pcb_path, encoding="utf8") as source:
        for token in _parse_sexpr_tokens(source.read()):
            if token == "(":
                child = []
                stack[-1].append(child)
                stack.append(child)
            elif token == ")":
                if len(stack) <= 1:
                    return {}
                stack.pop()
            else:
                stack[-1].append(token.strip('"'))
    if len(stack) != 1 or len(stack[0]) != 1 or stack[0][0][:1] != ["kicad_pcb"]:
        return {}
    board = stack[0][0]

    def children(node, *keys):
        return [n for n in node if isinstance(n, list) and n and n[0] in keys]

    def field(node, key, default=()):
        return next((c[1:] for c in children(node, key)), default)

    nets = {n[1]: n[2] for n in children(board, "net") if len(n) >= 3}

    def net(node):
        data = field(node, "net")
        return (
            data[-1]
            if len(data) > 1
            else nets.get(data[0], "" if data[0].isdigit() else data[0])
            if data
            else ""
        )

    components, tracks, vias, outline, xs, ys = [], [], [], [], [], []
    edge_paths, edge_curved = [], False
    unmeasured = set()

    def shape_path(node):
        xy = children(node, "start", "mid", "end", "center") + children(
            field(node, "pts"), "xy"
        )
        return geo.kicad_path(node[0], xy)

    for fp in children(board, "footprint", "module"):
        props = {
            p[1].lower(): p[2]
            for p in children(fp, "property", "fp_text")
            if len(p) >= 3
        }
        at = field(fp, "at")
        if len(at) < 2:
            continue
        pads = {str(p[1]): net(p) for p in children(fp, "pad") if p[1] and net(p)}
        ref = props.get("reference", "")
        components.append(
            dict(
                id=ref,
                designator=ref,
                name=props.get("value", ""),
                footprint=fp[1],
                x_mm=float(at[0]),
                y_mm=float(at[1]),
                angle_deg=float(at[2]) if len(at) > 2 else 0.0,
                layer=field(fp, "layer", [""])[0],
                nets=sorted(set(pads.values())),
                pads=pads,
            )
        )
        c = components[-1]

        def world(xy):
            dx, dy = geo.rot(tuple(map(float, xy[:2])), -c["angle_deg"])
            return (c["x_mm"] + dx, c["y_mm"] + dy)

        shapes = [
            n
            for n in fp
            if isinstance(n, list)
            and n
            and n[0]
            in ("fp_rect", "fp_poly", "fp_line", "fp_arc", "fp_curve", "fp_circle")
            and field(n, "layer") in (["F.Fab"], ["B.Fab"])
        ]
        body_paths = [shape_path(n) for n in shapes]
        c["body"] = [[world(xy) for xy in pts] for pts, _ in body_paths]
        c["body_curved"] = any(arc for _, arc in body_paths)
        c["pad_points"] = [
            {
                "pad": p[1],
                "net": net(p),
                "xy": world(field(p, "at")),
                "layer": next((l for l in field(p, "layers") if l.endswith(".Cu")), ""),
            }
            for p in children(fp, "pad")
            if net(p) and field(p, "at")
        ]
        for edge in (
            n
            for n in fp
            if isinstance(n, list)
            and n
            and n[0].startswith("fp_")
            and field(n, "layer") == ["Edge.Cuts"]
        ):
            pts, bend = shape_path(edge)
            board_pts = [world(xy) for xy in pts]
            outline.append([c["designator"], edge])
            edge_paths.append(board_pts)
            edge_curved |= bend
            for x, y in board_pts:
                xs.append(x)
                ys.append(y)
    for edge in children(
        board, "gr_line", "gr_rect", "gr_arc", "gr_circle", "gr_poly", "gr_curve"
    ):
        if field(edge, "layer") != ["Edge.Cuts"]:
            continue
        points = children(edge, "start", "mid", "end", "center") + children(
            field(edge, "pts"), "xy"
        )
        outline.append([edge[0], points])
        pts, bend = shape_path(edge)
        edge_paths.append(pts)
        edge_curved |= bend
        for x, y in pts:
            xs.append(x)
            ys.append(y)
    for s in children(board, "segment", "arc"):
        a, b = field(s, "start"), field(s, "end")
        tracks.append(
            dict(
                net=net(s),
                layer=field(s, "layer")[0],
                width_mm=float(field(s, "width")[0]),
                x1_mm=float(a[0]),
                y1_mm=float(a[1]),
                x2_mm=float(b[0]),
                y2_mm=float(b[1]),
            )
        )
        if s[0] == "arc":
            mid = field(s, "mid")
            pts, length = (
                geo.three_point_arc(
                    tuple(map(float, a)), tuple(map(float, mid)), tuple(map(float, b))
                )
                if mid
                else ([], None)
            )
            if length is None or not pts:
                unmeasured.add(net(s))
            else:
                tracks[-1].update(length_mm=length, path=pts)
    for v in children(board, "via"):
        at = field(v, "at")
        vias.append(
            dict(
                net=net(v),
                x_mm=float(at[0]),
                y_mm=float(at[1]),
                drill_mm=float(field(v, "drill")[0]),
                size_mm=float(field(v, "size")[0]),
            )
        )
    layers = [
        n
        for n in field(board, "layers")
        if isinstance(n, list) and len(n) > 1 and n[1].endswith(".Cu")
    ]
    return dict(
        format="kicad_pcb",
        source_file=kicad_pcb_path,
        layer_count=len(layers),
        board_bbox_mm=(min(xs), min(ys), max(xs), max(ys)) if xs else None,
        outline=outline,
        components=components,
        tracks=tracks,
        vias=vias,
        edge_paths=edge_paths,
        edge_curved=edge_curved,
        unmeasured_nets=sorted(unmeasured),
        pour_nets=sorted(
            {net(z) or field(z, "net_name", [""])[0] for z in children(board, "zone")}
        ),
    )


def _find_project_pcb_source(project_dir: str) -> Tuple[str, str]:
    """在工程目录定位主 PCB 源码（优先原生 `.epcb2`，其次 `.kicad_pcb`）。"""
    from core.epcb_2d_renderer import _find_primary_epcb2

    epcb2 = _find_primary_epcb2(project_dir)
    if epcb2 and os.path.isfile(epcb2):
        return "epcb2", epcb2

    hw_dir = os.path.join(project_dir, "hardware")
    cands = glob.glob(os.path.join(hw_dir, "*.kicad_pcb")) + glob.glob(os.path.join(hw_dir, "*", "*.kicad_pcb"))
    cands = [p for p in cands if os.path.isfile(p) and os.path.getsize(p) > 256]
    if cands:
        cands.sort(key=lambda p: (-os.path.getsize(p), -os.path.getmtime(p)))
        return "kicad_pcb", cands[0]
    return "", ""


def run_pcb_spec_audit_on_geometry(
    geom: Dict[str, Any],
    *,
    expected_layers: Optional[int] = None,
    features: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """对统一毫米制 PCB 几何模型执行 6 项 P0 红线 + 8 项 P1 规范审计（0 LLM）。"""
    rules = load_parametric_rules()
    tw_rules = rules.get("trace_width_mil") or {}
    via_rules = rules.get("via_rules") or {}
    place_rules = rules.get("placement_keepout_mm") or {}

    p0_min_w_mm = float(tw_rules.get("p0_fab_hard_min", 3.0)) * MIL_TO_MM
    p0_min_drill_mm = float(via_rules.get("p0_min_drill_mm", 0.15))
    p1_min_drill_mm = float(via_rules.get("p1_recommended_min_drill_mm", 0.20))
    p0_min_ring_mm = float(via_rules.get("p0_min_annular_ring_mm", 0.075))
    max_via_types_rec = int(via_rules.get("max_via_types_recommended", 3))
    off_board_tol_mm = float(place_rules.get("comp_off_board_p0_tol", 0.5))
    comp_edge_warn_mm = float(place_rules.get("comp_to_edge_p1_warn", 1.5))
    esd_max_dist_mm = float(place_rules.get("esd_to_connector_p1_max", 20.0))
    xtal_edge_warn_mm = float(place_rules.get("crystal_to_edge_recommended", 10.0))
    xtal_ind_warn_mm = float(place_rules.get("crystal_to_power_inductor_p1_warn", 5.0))

    issues: List[Dict[str, Any]] = []
    tracks: List[Dict[str, Any]] = geom.get("tracks") or []
    vias: List[Dict[str, Any]] = geom.get("vias") or []
    components: List[Dict[str, Any]] = geom.get("components") or []
    pour_nets: List[str] = geom.get("pour_nets") or []
    board_bbox = geom.get("board_bbox_mm")
    layer_count = int(expected_layers or geom.get("layer_count") or 2)

    # ------------------------------------------------------------------
    # PCB-P0-01: 走线宽度突破板厂极限 (< 3.0 mil / 0.076 mm)
    # ------------------------------------------------------------------
    thin_tracks = [t for t in tracks if 0.001 < float(t["width_mm"]) < p0_min_w_mm - 1e-4]
    if thin_tracks:
        min_w_mm = min(float(t["width_mm"]) for t in thin_tracks)
        bad_nets = sorted({t["net"] for t in thin_tracks if t["net"]})[:10]
        issues.append({
            "rule_id": "PCB-P0-01",
            "spec_ref": "SPEC-CH03 / SPEC-CH59",
            "severity": "P0",
            "title": f"发现 {len(thin_tracks)} 段走线宽度低于工厂极限 3.0mil（最细 {min_w_mm * MM_TO_MIL:.2f}mil / {min_w_mm:.3f}mm）",
            "detail": f"涉及网络 {bad_nets or ['未命名']} 存在低于 3.0mil 的超细铜线，突破常规 PCB 板厂蚀刻工艺底线，极易断线报废。",
            "nets": bad_nets,
            "refs": [],
            "fix_hint": "将所有铜层走线线宽提升至 ≥ 4mil（1oz 推荐 ≥ 4~5mil，2oz ≥ 6mil，2 层非阻抗板 ≥ 8mil）。",
        })

    # ------------------------------------------------------------------
    # PCB-P0-02 & PCB-P1-04: 过孔钻孔/孔环底线与规格收敛检查
    # ------------------------------------------------------------------
    bad_drill_p0: List[Dict[str, Any]] = []
    bad_ring_p0: List[Dict[str, Any]] = []
    small_drill_p1: List[Dict[str, Any]] = []
    via_types: Set[Tuple[float, float]] = set()
    for v in vias:
        d = float(v["drill_mm"])
        s = float(v["size_mm"])
        ring = (s - d) * 0.5
        via_types.add((round(d, 2), round(s, 2)))
        if d > 0.001 and d < p0_min_drill_mm - 1e-4:
            bad_drill_p0.append(v)
        elif d > 0.001 and d < p1_min_drill_mm - 1e-4:
            small_drill_p1.append(v)
        if s > 0.001 and ring < p0_min_ring_mm - 1e-4:
            bad_ring_p0.append(v)

    if bad_drill_p0 or bad_ring_p0:
        min_d = min((float(v["drill_mm"]) for v in bad_drill_p0), default=min((float(v["drill_mm"]) for v in vias), default=0.0))
        min_r = min(((float(v["size_mm"]) - float(v["drill_mm"])) * 0.5 for v in bad_ring_p0), default=0.0)
        issues.append({
            "rule_id": "PCB-P0-02",
            "spec_ref": "SPEC-CH06 / SPEC-CH59",
            "severity": "P0",
            "title": f"过孔钻孔或孔环突破制版红线（钻孔<0.15mm: {len(bad_drill_p0)} 个，孔环<0.075mm: {len(bad_ring_p0)} 个）",
            "detail": f"最小过孔钻孔 {min_d:.3f}mm、最小孔环 {min_r:.3f}mm，低于机械钻孔/孔壁铜环底线，存在断钻咀与破孔开路风险。",
            "nets": sorted({v["net"] for v in (bad_drill_p0 + bad_ring_p0) if v["net"]})[:10],
            "refs": [],
            "fix_hint": "将过孔规范为常规尺寸（如 0.25/0.50mm 或 0.30/0.60mm，保证钻孔 ≥ 0.20mm、孔环 ≥ 0.125mm）。",
        })
    elif small_drill_p1 or len(via_types) > max_via_types_rec + 1:
        issues.append({
            "rule_id": "PCB-P1-04",
            "spec_ref": "SPEC-CH06 / SPEC-CH59",
            "severity": "P1",
            "title": f"过孔工艺待优化（钻孔<0.20mm: {len(small_drill_p1)} 个，全板过孔种类 {len(via_types)} 种）",
            "detail": f"规范建议常规过孔钻孔 ≥ 0.20mm（0.30mm 最佳），且同一单板过孔规格尽量收敛在 ≤ 3 种以提升良率并降低加工费。",
            "nets": [],
            "refs": [],
            "fix_hint": "优先收敛为 0.30/0.60mm 或 0.25/0.50mm 等 1~3 种标准过孔规格。",
        })

    # ------------------------------------------------------------------
    # PCB-P0-03 & PCB-P1-05: 铜层走线锐角“酸角”拦截 (< 80°) & 直角占比提示
    # ------------------------------------------------------------------
    endpoints: Dict[Tuple[str, str, int, int], List[Tuple[float, float]]] = collections.defaultdict(list)
    for t in tracks:
        dx = float(t["x2_mm"]) - float(t["x1_mm"])
        dy = float(t["y2_mm"]) - float(t["y1_mm"])
        seg_len = math.hypot(dx, dy)
        if seg_len < 0.15:  # 跳过焊盘内微短修补段 (<6mil)
            continue
        k1 = (t["layer"], t["net"], round(float(t["x1_mm"]) * 50), round(float(t["y1_mm"]) * 50))
        k2 = (t["layer"], t["net"], round(float(t["x2_mm"]) * 50), round(float(t["y2_mm"]) * 50))
        endpoints[k1].append((dx, dy))
        endpoints[k2].append((-dx, -dy))

    acute_cnt = 0
    acute_nets: Set[str] = set()
    right_cnt = 0
    total_corners = 0
    for (_layer, net, _qx, _qy), vecs in endpoints.items():
        if len(vecs) != 2:  # 仅检测 2 线拐点（排除 T 型/十字焊盘分叉）
            continue
        (ax, ay), (bx, by) = vecs
        la = math.hypot(ax, ay)
        lb = math.hypot(bx, by)
        if la < 1e-6 or lb < 1e-6:
            continue
        cos_t = max(-1.0, min(1.0, (ax * bx + ay * by) / (la * lb)))
        ang = math.degrees(math.acos(cos_t))
        if ang > 175.0:  # 共线直行不计入拐角
            continue
        total_corners += 1
        if ang < 80.0:
            acute_cnt += 1
            if net:
                acute_nets.add(net)
        elif 85.0 <= ang <= 95.0:
            right_cnt += 1

    if acute_cnt > 0:
        issues.append({
            "rule_id": "PCB-P0-03",
            "spec_ref": "SPEC-CH05 / SPEC-CH59",
            "severity": "P0",
            "title": f"铜层走线存在 {acute_cnt} 处锐角“酸角”折返 (< 80°)",
            "detail": f"网络 {sorted(acute_nets)[:10]} 存在锐角走线，PCB 蚀刻时易积酸腐蚀断线且造成严重高频信号反射。",
            "nets": sorted(acute_nets)[:10],
            "refs": [],
            "fix_hint": "将所有锐角走线改为 135° 钝角拐弯并重新运行 DRC 复检。",
        })
    if right_cnt >= 20 and total_corners > 0 and (right_cnt / total_corners) > 0.35:
        issues.append({
            "rule_id": "PCB-P1-05",
            "spec_ref": "SPEC-CH05 / SPEC-CH59",
            "severity": "P1",
            "title": f"铜层 90° 直角拐弯较多（{right_cnt} 处 / 占拐角 {right_cnt * 100.0 / total_corners:.1f}%）",
            "detail": "规范建议优先采用 135° 钝角出线与拐弯，减少转角线宽突变与高频阻抗不连续。",
            "nets": [],
            "refs": [],
            "fix_hint": "可在后续布线精修阶段对高速/时钟及主要信号线开启 45°/135° 倒角优化。",
        })

    # ------------------------------------------------------------------
    # PCB-P0-04, PCB-P0-06, PCB-P1-01, PCB-P1-02: 板框越界、板边安全距、器件正交摆向
    # ------------------------------------------------------------------
    off_board_refs: List[str] = []
    near_edge_refs: List[str] = []
    non_ortho_refs: List[str] = []
    for c in components:
        des = c["designator"]
        ang = float(c["angle_deg"]) % 90.0
        if min(ang, 90.0 - ang) > 1.5 and not _is_edge_allowed_component(des, c["name"], c["footprint"]):
            non_ortho_refs.append(f"{des}({c['angle_deg']:.0f}°)")

        if board_bbox:
            xmin, ymin, xmax, ymax = board_bbox
            x, y = float(c["x_mm"]), float(c["y_mm"])
            d_edge = min(x - xmin, xmax - x, y - ymin, ymax - y)
            edge_ok = _is_edge_allowed_component(des, c["name"], c["footprint"])
            if not edge_ok:
                if d_edge < -off_board_tol_mm:
                    off_board_refs.append(f"{des}(越界{-d_edge:.1f}mm)")
                elif 0.0 <= d_edge < min(comp_edge_warn_mm, 1.2):
                    near_edge_refs.append(f"{des}({d_edge:.1f}mm)")

    if off_board_refs:
        issues.append({
            "rule_id": "PCB-P0-04",
            "spec_ref": "SPEC-CH01 / SPEC-CH02 / SPEC-CH60",
            "severity": "P0",
            "title": f"发现 {len(off_board_refs)} 颗非接插件元器件越出板框轮廓（布局越界）",
            "detail": f"器件 {off_board_refs[:10]} 中心坐标落在板框轮廓外侧 >{off_board_tol_mm}mm，无法正常贴装成型。",
            "refs": off_board_refs[:12],
            "nets": [],
            "fix_hint": "将越界元器件移回板框内侧并保持 ≥ 1.5~5mm 工艺安全距离（紧凑板建议加 5mm 工艺边）。",
        })

    if near_edge_refs:
        issues.append({
            "rule_id": "PCB-P1-01",
            "spec_ref": "SPEC-CH01 / SPEC-CH02 / SPEC-CH60",
            "severity": "P1",
            "title": f"{len(near_edge_refs)} 颗非边沿器件距板边过近 (< 1.2mm)",
            "detail": f"器件 {near_edge_refs[:10]} 中心过于贴近板边，SMT 导轨夹持或铣边成型时存在撞件/裂瓷风险。",
            "refs": near_edge_refs[:12],
            "nets": [],
            "fix_hint": "若非机械结构强制要求，将器件内缩至距板边 ≥ 2~5mm 或在拼板制板说明中增加 5mm 工艺边。",
        })

    if non_ortho_refs:
        issues.append({
            "rule_id": "PCB-P1-02",
            "spec_ref": "SPEC-CH02 / SPEC-CH60",
            "severity": "P1",
            "title": f"{len(non_ortho_refs)} 颗元器件采用非 0°/90° 斜角摆放",
            "detail": f"器件 {non_ortho_refs[:10]} 未按正交角度摆放，影响 SMT 贴片精度、极性核对与回流焊良率。",
            "refs": non_ortho_refs[:12],
            "nets": [],
            "fix_hint": "将贴片阻容与 IC 统一规范为 0°/90°/180°/270° 正交摆向，并尽量保持极性方向一致（≤ 2 种）。",
        })

    # PCB-P0-06: 铜层走线冲出板框边缘 (> 0.12mm)
    if board_bbox:
        xmin, ymin, xmax, ymax = board_bbox
        out_tracks: List[str] = []
        for t in tracks:
            for tx, ty in ((float(t["x1_mm"]), float(t["y1_mm"])), (float(t["x2_mm"]), float(t["y2_mm"]))):
                if tx < xmin - 0.12 or tx > xmax + 0.12 or ty < ymin - 0.12 or ty > ymax + 0.12:
                    out_tracks.append(t["net"] or "UNNAMED")
                    break
        if out_tracks:
            bad_out_nets = sorted(set(out_tracks))[:10]
            issues.append({
                "rule_id": "PCB-P0-06",
                "spec_ref": "SPEC-CH04 / SPEC-CH59",
                "severity": "P0",
                "title": f"发现 {len(out_tracks)} 段铜层走线越出板框边缘（铣边切铜短路红线）",
                "detail": f"网络 {bad_out_nets} 走线超出板框轮廓 >0.12mm，CNC 铣边/V-CUT 时将直接切断走线并造成侧边露铜短路。",
                "nets": bad_out_nets,
                "refs": [],
                "fix_hint": "将越界走线全部收回板框内侧，常规信号走线建议距板边 ≥ 40mil (1.0mm)。",
            })

    # ------------------------------------------------------------------
    # PCB-P0-05: 4/6 层板缺失 GND 参考地平面拦截
    # ------------------------------------------------------------------
    has_gnd_pour = any(_is_gnd_net(n) for n in pour_nets)
    if layer_count >= 4 and not has_gnd_pour and len(tracks) > 0:
        issues.append({
            "rule_id": "PCB-P0-05",
            "spec_ref": "SPEC-CH49 / SPEC-CH56",
            "severity": "P0",
            "title": f"{layer_count} 层板缺失 GND 参考地平面（全板未检测到任何 GND 铺铜）",
            "detail": "多层板必须至少具备 1 个连续完整的 GND 参考地平面（推荐 L2 全层铺地），缺失地平面将导致阻抗失控与严重 EMI 超标。",
            "nets": ["GND"],
            "refs": [],
            "fix_hint": "在 L2 内层（及底层空闲区）完整铺设 GND 铜皮并补齐缝合地过孔，切勿在高速/开关电源下方割裂 L2 地平面。",
        })

    # ------------------------------------------------------------------
    # PCB-P1-03: 功率主干网络载流宽度检查
    # ------------------------------------------------------------------
    pour_upper = {n.upper() for n in pour_nets}
    net_max_w_mm: Dict[str, float] = {}
    net_total_len_mm: Dict[str, float] = collections.defaultdict(float)
    for t in tracks:
        nn = t["net"]
        if not nn:
            continue
        w = float(t["width_mm"])
        net_max_w_mm[nn] = max(net_max_w_mm.get(nn, 0.0), w)
        net_total_len_mm[nn] += math.hypot(float(t["x2_mm"]) - float(t["x1_mm"]), float(t["y2_mm"]) - float(t["y1_mm"]))

    narrow_pwr_nets: List[str] = []
    for nn, max_w in net_max_w_mm.items():
        if not _is_power_trunk_net(nn):
            continue
        if nn.upper() in pour_upper:
            continue
        # 既无铺铜，最宽走线也 < 10mil (0.254mm)，且该功率网络总走线长度 > 15mm
        if max_w < 10.0 * MIL_TO_MM and net_total_len_mm.get(nn, 0.0) > 15.0:
            narrow_pwr_nets.append(f"{nn}(最宽{max_w * MM_TO_MIL:.1f}mil/总长{net_total_len_mm[nn]:.0f}mm)")
    if narrow_pwr_nets:
        issues.append({
            "rule_id": "PCB-P1-03",
            "spec_ref": "SPEC-CH03 / SPEC-CH09",
            "severity": "P1",
            "title": f"{len(narrow_pwr_nets)} 条功率主干网络无铺铜且仅用细线布线（载流温升风险）",
            "detail": f"功率网络 {narrow_pwr_nets[:8]} 未铺铜且最大走线 <10mil。按规范 1oz 铜厚 10°C 温升每 1A 需 ≥ 20mil 线宽。",
            "nets": [s.split("(")[0] for s in narrow_pwr_nets[:8]],
            "refs": [],
            "fix_hint": "对大电流 VBUS/VBAT/主电源主干路径改用局部铜皮(Pour)或 ≥ 20~60mil 宽走线，并配多过孔并联换层。",
        })

    # ------------------------------------------------------------------
    # PCB-P1-06: 接口 ESD/TVS 器件距对应连接器物理距离检查
    # ------------------------------------------------------------------
    connectors = [c for c in components if _ref_prefix(c["designator"]) in ("J", "CN", "CON", "USB") or any(k in f"{c['name']} {c['footprint']}".upper() for k in ("USB", "TYPE-C", "RJ45", "HDMI"))]
    esds = [c for c in components if _is_esd_tvs_component(c["designator"], c["name"], c["footprint"])]
    far_esds: List[str] = []
    for esd in esds:
        esd_sig_nets = {n for n in esd["nets"] if n and not _is_gnd_net(n)}
        if not esd_sig_nets:
            continue
        best_conn_dist: Optional[float] = None
        best_conn_ref = ""
        for conn in connectors:
            conn_sig_nets = {n for n in conn["nets"] if n and not _is_gnd_net(n)}
            if esd_sig_nets & conn_sig_nets:
                d = math.hypot(esd["x_mm"] - conn["x_mm"], esd["y_mm"] - conn["y_mm"])
                if best_conn_dist is None or d < best_conn_dist:
                    best_conn_dist = d
                    best_conn_ref = conn["designator"]
        if best_conn_dist is not None and best_conn_dist > esd_max_dist_mm:
            far_esds.append(f"{esd['designator']}↔{best_conn_ref}({best_conn_dist:.1f}mm)")
    if far_esds:
        issues.append({
            "rule_id": "PCB-P1-06",
            "spec_ref": "SPEC-CH12 / SPEC-CH13 / SPEC-CH54",
            "severity": "P1",
            "title": f"{len(far_esds)} 颗接口 ESD/TVS 器件距接口座超过 {esd_max_dist_mm:.0f}mm",
            "detail": f"防护器件 {far_esds[:8]} 远离对应外露接口，静电浪涌能量将在抵达 ESD 前耦合进内部敏感电路。",
            "refs": [s.split("↔")[0] for s in far_esds[:8]],
            "nets": [],
            "fix_hint": "严格遵循「接口 → ESD/TVS → 共模电感/滤波 → 主芯片」顺序，将 ESD 紧贴接口焊盘摆放并就近多地孔接地。",
        })

    # ------------------------------------------------------------------
    # PCB-P1-07: 晶振距板边与大功率电感隔离检查
    # ------------------------------------------------------------------
    crystals = [c for c in components if _ref_prefix(c["designator"]) in ("Y", "X") or "CRYSTAL" in c["name"].upper() or "XTAL" in c["name"].upper()]
    inductors = [c for c in components if _ref_prefix(c["designator"]) == "L"]
    xtal_warns: List[str] = []
    for xt in crystals:
        clearance = geo.body_clearance(geom, xt, xtal_edge_warn_mm)
        if clearance is None or clearance["status"] == "待复核":
            xtal_warns.append(f"{xt['designator']} 封装至板边或槽边净距待复核")
        elif clearance["status"] == "偏离":
            xtal_warns.append(f"{xt['designator']} 封装至板边或槽边偏离建议（实测 {clearance['distance']:.3f} mm）")
        for ind in inductors:
            d_ind = math.hypot(xt["x_mm"] - ind["x_mm"], xt["y_mm"] - ind["y_mm"])
            if d_ind < xtal_ind_warn_mm:
                xtal_warns.append(f"{xt['designator']}距电感{ind['designator']}仅{d_ind:.1f}mm")
                break
    if xtal_warns:
        issues.append({
            "rule_id": "PCB-P1-07",
            "spec_ref": "SPEC-CH01 / SPEC-CH34 / SPEC-CH56",
            "severity": "P1",
            "title": f"晶振隔离审查：{', '.join(xtal_warns[:4])}",
            "detail": "规范建议晶振远离板边（≥ 10mm）及开关电源功率电感，且同层紧贴主芯片、全程包地、正下方所有层禁走线。",
            "refs": [c["designator"] for c in crystals[:6]],
            "nets": [],
            "fix_hint": "将晶振向板内部核心芯片侧移位，远离板边与功率电感并做好包地屏蔽。",
        })

    # ------------------------------------------------------------------
    # PCB-P1-08: 差分对内长度检查，按接口与网络应用对应规范
    # ------------------------------------------------------------------
    net_map_upper = {n.upper(): n for n in net_total_len_mm.keys()}
    book_pairs = length_check(geom)
    checked_pairs = {tuple(sorted(r["nets"])) for r in book_pairs}
    for r in book_pairs:
        if r["status"] != "符合":
            issues.append(
                {
                    "rule_id": "PCB-P1-08",
                    "spec_ref": r["source"],
                    "severity": "P1",
                    "title": length_summary(r),
                    "detail": r["reason"] or "对内铜线长度超出当前接口的规范",
                    "nets": r["nets"],
                    "refs": [],
                    "fix_hint": "按该接口的长度预算调整同对走线并重新检查。",
                }
            )
    diff_skew_warns: List[str] = []
    for nu, orig in net_map_upper.items():
        if any(skip in nu for skip in ("EN", "PWR", "VBUS", "VCC", "GND", "INT", "RST", "LED")):
            continue
        pair_cand: Optional[str] = None
        if re.search(r"(?:USB|USBC|TYPEC|OTG).*_?DP$", nu):
            pair_cand = re.sub(r"DP$", "DM", nu)
        elif re.search(r"^(?:HDMI|TMDS|DP\d*|EDP|MIPI|DSI|CSI|LVDS|PCIE|SATA|ETH|MDI).*_P$", nu):
            pair_cand = re.sub(r"_P$", "_N", nu)
        elif nu in ("CANH", "CAN_H"):
            pair_cand = nu[:-1] + "L"
        elif nu in ("RS485_A", "485_A"):
            pair_cand = nu[:-1] + "B"
        if pair_cand and pair_cand in net_map_upper:
            other = net_map_upper[pair_cand]
            key = tuple(sorted((orig, other)))
            if key in checked_pairs:
                continue
            checked_pairs.add(key)
            len_a = net_total_len_mm.get(orig, 0.0)
            len_b = net_total_len_mm.get(other, 0.0)
            diff_mm = abs(len_a - len_b)
            if max(len_a, len_b) > 5.0 and diff_mm > 2.5:
                diff_skew_warns.append(f"{orig}/{other}(差{diff_mm:.2f}mm/{diff_mm * MM_TO_MIL:.0f}mil)")
    if diff_skew_warns:
        issues.append({
            "rule_id": "PCB-P1-08",
            "spec_ref": "SPEC-CH07 / SPEC-CH12~CH28",
            "severity": "P1",
            "title": f"{len(diff_skew_warns)} 对差分信号走线长度失配（偏差 > 2.5mm）",
            "detail": f"差分对 {diff_skew_warns[:6]} 正负线长差偏大，高速通信时易引发共模辐射与眼图偏移。",
            "nets": [s.split("(")[0] for s in diff_skew_warns[:6]],
            "refs": [],
            "fix_hint": "按对应接口和芯片规定的长度预算复核走线，必要时做等长调节。",
        })

    p0_issues = [i for i in issues if i["severity"] == "P0"]
    p1_issues = [i for i in issues if i["severity"] == "P1"]
    passed = len(p0_issues) == 0
    summary = (
        f"PCB 规范几何审计通过 (0 P0, {len(p1_issues)} P1 | {len(components)}器件 / {len(tracks)}走线 / {len(vias)}过孔 / {layer_count}层)"
        if passed
        else f"PCB 规范几何审计拦截: {len(p0_issues)} 项 P0 红线, {len(p1_issues)} 项 P1 建议"
    )

    return {
        "ran": True,
        "passed": passed,
        "format": geom.get("format", ""),
        "source_file": geom.get("source_file", ""),
        "layer_count": layer_count,
        "p0_count": len(p0_issues),
        "p1_count": len(p1_issues),
        "p0_blockers": [f"[{i['rule_id']}] {i['title']}" for i in p0_issues],
        "p1_warnings": [f"[{i['rule_id']}] {i['title']}" for i in p1_issues],
        "issues": issues,
        "pair_checks":book_pairs,
        "metrics": {
            "component_count": len(components),
            "track_count": len(tracks),
            "via_count": len(vias),
            "via_type_count": len(via_types),
            "pour_net_count": len(pour_nets),
            "has_gnd_pour": has_gnd_pour,
            "acute_corner_count": acute_cnt,
            "right_corner_count": right_cnt,
            "board_bbox_mm": list(board_bbox) if board_bbox else None,
        },
        "features": features or [],
        "summary": summary,
    }


def audit_project_pcb_spec(project_dir: str, expected_layers: Optional[int] = None) -> Dict[str, Any]:
    """一键对指定 TurboPCB 工程执行确定性 PCB 企业规范几何审计（支持 .epcb2 与 .kicad_pcb）。"""
    fmt, src_path = _find_project_pcb_source(project_dir)
    if not fmt or not src_path:
        return {
            "ran": False,
            "passed": False,
            "p0_count": 0,
            "p1_count": 0,
            "p0_blockers": [],
            "p1_warnings": [],
            "issues": [],
            "summary": "未找到可解析的 .epcb2 或 .kicad_pcb 源码文件，跳过 PCB 规范几何审计。",
        }

    # 探测板层预期与电路特征
    det = detect_board_features(project_dir=project_dir)
    eff_layers = expected_layers
    if eff_layers is None:
        for cand in (
            os.path.join(project_dir, "hardware", "requirement_spec.json"),
            os.path.join(project_dir, "spec.json"),
        ):
            if os.path.isfile(cand):
                try:
                    with open(cand, "r", encoding="utf-8") as f:
                        sp = json.load(f)
                    lv = sp.get("layers") or (sp.get("mechanical") or {}).get("layers") or (sp.get("board") or {}).get("layers")
                    if lv:
                        eff_layers = int(lv)
                        break
                except Exception:
                    pass

    try:
        geom = _extract_epcb2_geometry(src_path) if fmt == "epcb2" else _extract_kicad_geometry(src_path)
    except (ValueError, IndexError, OSError, KeyError, TypeError):
        geom = {}
    if not geom or not geom.get("components") or not geom.get("board_bbox_mm"):
        return {
            "ran": False,
            "passed": False,
            "p0_count": 0,
            "p1_count": 0,
            "p0_blockers": [],
            "p1_warnings": [],
            "issues": [],
            "summary": f"解析 PCB 文件失败: {src_path}",
        }
    return run_pcb_spec_audit_on_geometry(geom, expected_layers=eff_layers, features=det.get("features") or [])
