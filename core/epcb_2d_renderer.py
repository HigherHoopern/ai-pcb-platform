"""嘉立创原生 `.epcb2` 分层矢量 2D PCB SVG 渲染器。

直接解析 `.eprj3` 工程目录下的 `pcb/*.epcb2`（EasyEDA Pro 纯文本 JSON 行格式），
零等待生成无限缩放、带独立图层分组的矢量 2D PCB SVG（`render_2d_pcb.svg`）：
  - `<g id="edge_cuts">`   ：板框轮廓 + 暗色板体底衬（支持独立显隐）
  - `<g id="in_cu">`       ：4/6 层板内电层铜皮与走线（In1.Cu / In2.Cu）
  - `<g id="b_cu">`        ：B.Cu 底层铺铜、底层走线与底层 SMD 焊盘
  - `<g id="f_cu">`        ：F.Cu 顶层铺铜、顶层走线与顶层 SMD 焊盘
  - `<g id="multi_layer">` ：通孔焊盘、过孔铜环与钻孔（始终与对应铜层协同可见）
  - `<g id="silkscreen">`  ：顶/底层元件丝印外框 + 真实可点击 `<text>` 位号（支持跨端定位）
"""
from __future__ import annotations

import collections
import glob
import html
import json
import math
import os
import time
from typing import Any, Dict, List, Optional, Tuple


def _find_primary_epcb2(project_dir: str, eprj3_file: str = "") -> str:
    """在嘉立创原生工程目录内定位主 `.epcb2` 源码文件（优先文件体积最大/最新修改的非空板）。"""
    cands: List[str] = []
    if eprj3_file and os.path.isfile(eprj3_file):
        cands.extend(glob.glob(os.path.join(os.path.dirname(eprj3_file), "pcb", "*.epcb2")))
    if not cands:
        hw_dir = os.path.join(project_dir, "hardware")
        cands.extend(glob.glob(os.path.join(hw_dir, "jlc_eda", "*", "pcb", "*.epcb2")))
        cands.extend(glob.glob(os.path.join(hw_dir, "pcb", "*.epcb2")))
    cands = [p for p in cands if os.path.isfile(p) and os.path.getsize(p) > 256]
    if not cands:
        return ""
    cands.sort(key=lambda p: (-os.path.getsize(p), -os.path.getmtime(p)))
    return cands[0]


def read_jlc_documents(path: str) -> List[Dict[str, Any]]:
    """Read native EasyEDA Pro documents and apply deleted records."""
    docs: List[Dict[str, Any]] = []
    cur_doc: Optional[Dict[str, Any]] = None
    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        for raw_line in fh:
            s = raw_line.strip()
            if not s or "|" not in s:
                continue
            parts = s.split("|")
            if len(parts) < 3:
                continue
            try:
                hdr = json.loads(parts[0])
            except Exception:
                continue
            body_str = "|".join(parts[2:-1]) if len(parts) > 3 else parts[2]
            body: Any = None
            if body_str.strip():
                try:
                    body = json.loads(body_str)
                except Exception:
                    continue
            rtype = hdr.get("type")
            if rtype == "DOCHEAD":
                cur_doc = {
                    "docType": (body or {}).get("docType", "") if isinstance(body, dict) else "",
                    "uuid": (body or {}).get("uuid", "") if isinstance(body, dict) else "",
                    "recs": collections.defaultdict(dict),
                }
                docs.append(cur_doc)
            elif cur_doc is not None and rtype:
                rid = str(hdr.get("id", ""))
                if body is None:
                    cur_doc["recs"][rtype].pop(rid, None)
                else:
                    cur_doc["recs"][rtype][rid] = body

    return docs


def _parse_epcb2_documents(epcb2_path: str) -> Tuple[Optional[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    docs = read_jlc_documents(epcb2_path)
    pcb_docs = [d for d in docs if d.get("docType") == "PCB"]
    pcb = pcb_docs[-1] if pcb_docs else None
    fps = {d["uuid"]: d for d in docs if d.get("docType") == "FOOTPRINT" and d.get("uuid")}
    return pcb, fps


def _xf_pt(lx: float, ly: float, cx: float, cy: float, angle_deg: float, mirror_x: bool) -> Tuple[float, float]:
    """将封装局部坐标 (Y-up) 变换到 PCB 世界坐标 (Y-up)：底面先水平镜像 X，再绕原点逆时针旋转 angle。"""
    if mirror_x:
        lx = -lx
    if angle_deg:
        rad = math.radians(angle_deg)
        c = math.cos(rad)
        s = math.sin(rad)
        return (cx + lx * c - ly * s, cy + lx * s + ly * c)
    return (cx + lx, cy + ly)


def _poly_path_to_svg_d(
    path_tokens: List[Any],
    xf_fn=None,
    mirror_x: bool = False,
) -> Tuple[str, List[Tuple[float, float]]]:
    """将 EasyEDA Pro `POLY`/`FILL`/`POUR` 路径数组转为 SVG `d` 字符串（输出 SVG Y-down 坐标 `y_svg = -y_pcb`）。"""
    if not isinstance(path_tokens, list) or not path_tokens:
        return "", []

    def _map(x: float, y: float) -> Tuple[float, float]:
        if xf_fn is not None:
            wx, wy = xf_fn(x, y)
        else:
            wx, wy = x, y
        return wx, -wy

    pts_out: List[Tuple[float, float]] = []
    first = path_tokens[0]

    # 1. 圆角矩形: ['R', x, y, w, h, rot, radius] (Y-up: 左上角 (x, y)，宽 w 向 +X，高 h 向 -Y)
    if first == "R" and len(path_tokens) >= 5:
        rx0 = float(path_tokens[1])
        ry0 = float(path_tokens[2])
        rw = float(path_tokens[3])
        rh = float(path_tokens[4])
        rot = float(path_tokens[5]) if len(path_tokens) >= 6 else 0.0
        cr = float(path_tokens[6]) if len(path_tokens) >= 7 else 0.0
        cr = max(0.0, min(cr, abs(rw) * 0.5, abs(rh) * 0.5))

        # 若无额外旋转且无局部变换，用简洁的精确圆角矩形路径
        if abs(rot) < 1e-6 and xf_fn is None:
            x1, y1 = rx0, -ry0
            x2, y2 = rx0 + rw, -(ry0 - rh)
            xmin, xmax = min(x1, x2), max(x1, x2)
            ymin, ymax = min(y1, y2), max(y1, y2)
            pts_out.extend([(xmin, ymin), (xmax, ymax)])
            if cr <= 0.1:
                d = f"M{xmin:.2f},{ymin:.2f}H{xmax:.2f}V{ymax:.2f}H{xmin:.2f}Z"
            else:
                d = (
                    f"M{xmin + cr:.2f},{ymin:.2f} H{xmax - cr:.2f} "
                    f"A{cr:.2f},{cr:.2f} 0 0 1 {xmax:.2f},{ymin + cr:.2f} "
                    f"V{ymax - cr:.2f} "
                    f"A{cr:.2f},{cr:.2f} 0 0 1 {xmax - cr:.2f},{ymax:.2f} "
                    f"H{xmin + cr:.2f} "
                    f"A{cr:.2f},{cr:.2f} 0 0 1 {xmin:.2f},{ymax - cr:.2f} "
                    f"V{ymin + cr:.2f} "
                    f"A{cr:.2f},{cr:.2f} 0 0 1 {xmin + cr:.2f},{ymin:.2f} Z"
                )
            return d, pts_out

        # 通用 4 角点（含旋转/封装变换）
        corners = [(rx0, ry0), (rx0 + rw, ry0), (rx0 + rw, ry0 - rh), (rx0, ry0 - rh)]
        mapped = [_map(px, py) for px, py in corners]
        pts_out.extend(mapped)
        d = "M" + " L".join(f"{mx:.2f},{my:.2f}" for mx, my in mapped) + " Z"
        return d, pts_out

    # 2. 圆: ['CIRCLE', cx, cy, r]
    if first == "CIRCLE" and len(path_tokens) >= 4:
        ccx = float(path_tokens[1])
        ccy = float(path_tokens[2])
        r = abs(float(path_tokens[3]))
        mx, my = _map(ccx, ccy)
        pts_out.extend([(mx - r, my - r), (mx + r, my + r)])
        if r < 0.05:
            return "", pts_out
        d = (
            f"M{mx - r:.2f},{my:.2f} "
            f"A{r:.2f},{r:.2f} 0 1 0 {mx + r:.2f},{my:.2f} "
            f"A{r:.2f},{r:.2f} 0 1 0 {mx - r:.2f},{my:.2f} Z"
        )
        return d, pts_out

    # 3. 混合折线 / 圆弧: [x0, y0, 'L', x1, y1, ..., 'ARC', sweep_deg, ex, ey, ...]
    if len(path_tokens) < 2 or not isinstance(path_tokens[0], (int, float)):
        return "", []

    sx, sy = _map(float(path_tokens[0]), float(path_tokens[1]))
    pts_out.append((sx, sy))
    cmds: List[str] = [f"M{sx:.2f},{sy:.2f}"]
    cur_x, cur_y = sx, sy
    i = 2
    mode = "L"
    n = len(path_tokens)
    while i < n:
        tok = path_tokens[i]
        if isinstance(tok, str):
            mode = tok.upper()
            i += 1
            continue
        if mode == "L":
            if i + 1 >= n:
                break
            nx, ny = _map(float(path_tokens[i]), float(path_tokens[i + 1]))
            pts_out.append((nx, ny))
            cmds.append(f"L{nx:.2f},{ny:.2f}")
            cur_x, cur_y = nx, ny
            i += 2
        elif mode == "ARC":
            if i + 2 >= n:
                break
            sweep_deg = float(path_tokens[i])
            ex, ey = _map(float(path_tokens[i + 1]), float(path_tokens[i + 2]))
            pts_out.append((ex, ey))
            chord = math.hypot(ex - cur_x, ey - cur_y)
            abs_sw = abs(sweep_deg)
            if chord < 1e-4 or abs_sw < 1e-3 or abs_sw >= 359.9:
                cmds.append(f"L{ex:.2f},{ey:.2f}")
            else:
                half_rad = math.radians(abs_sw * 0.5)
                sin_h = max(1e-6, math.sin(half_rad))
                radius = chord / (2.0 * sin_h)
                large_arc = 1 if abs_sw > 180.0 else 0
                # Y-up 正扫角为 CCW；映射到 SVG Y-down 后 CCW 对应 sweep=0，若 X 镜像则再翻转
                eff_sweep = -sweep_deg if mirror_x else sweep_deg
                sweep_flag = 0 if eff_sweep > 0 else 1
                cmds.append(f"A{radius:.2f},{radius:.2f} 0 {large_arc} {sweep_flag} {ex:.2f},{ey:.2f}")
            cur_x, cur_y = ex, ey
            i += 3
        else:
            i += 1
    return " ".join(cmds), pts_out


def _render_pad_svg(
    pad: Dict[str, Any],
    cx: float,
    cy: float,
    comp_angle: float,
    comp_layer: int,
    fill_color: str,
    pad_net: str = "",
) -> Tuple[str, str, List[Tuple[float, float]]]:
    """渲染单个焊盘的铜皮图形与钻孔（若有），返回 (copper_svg, drill_svg, bbox_pts)。"""
    mirror_x = comp_layer == 2
    lx = float(pad.get("centerX") or 0.0)
    ly = float(pad.get("centerY") or 0.0)
    wx, wy = _xf_pt(lx, ly, cx, cy, comp_angle, mirror_x)
    sx, sy = wx, -wy

    pad_angle = float(pad.get("padAngle") or 0.0)
    total_ccw = (comp_angle - pad_angle) if mirror_x else (comp_angle + pad_angle)
    svg_rot = -total_ccw

    dpad = pad.get("defaultPad") or {}
    ptype = str(dpad.get("padType") or "RECT").upper()
    pw = float(dpad.get("width") or 0.0)
    ph = float(dpad.get("height") or 0.0)
    net_attr = f' data-net="{html.escape(pad_net)}"' if pad_net else ""
    pts: List[Tuple[float, float]] = []
    copper_svg = ""

    if ptype == "POLYGON" and isinstance(dpad.get("path"), list):
        xf_fn = lambda px, py: _xf_pt(px, py, cx, cy, comp_angle, mirror_x)
        d_str, ppts = _poly_path_to_svg_d(dpad["path"], xf_fn=xf_fn, mirror_x=mirror_x)
        pts.extend(ppts)
        if d_str:
            copper_svg = f'<path d="{d_str}" fill="{fill_color}" stroke="none"{net_attr}/>'
    elif pw > 0.1 and ph > 0.1:
        r_bound = 0.5 * math.hypot(pw, ph)
        pts.extend([(sx - r_bound, sy - r_bound), (sx + r_bound, sy + r_bound)])
        rot_attr = f' transform="rotate({svg_rot:.2f} {sx:.2f} {sy:.2f})"' if abs(svg_rot % 360.0) > 0.1 else ""
        if ptype == "ELLIPSE" and abs(pw - ph) < 0.2:
            copper_svg = f'<circle cx="{sx:.2f}" cy="{sy:.2f}" r="{pw * 0.5:.2f}" fill="{fill_color}"{net_attr}/>'
        elif ptype == "ELLIPSE":
            copper_svg = (
                f'<ellipse cx="{sx:.2f}" cy="{sy:.2f}" rx="{pw * 0.5:.2f}" ry="{ph * 0.5:.2f}" '
                f'fill="{fill_color}"{rot_attr}{net_attr}/>'
            )
        elif ptype == "OVAL":
            rx = min(pw, ph) * 0.5
            copper_svg = (
                f'<rect x="{sx - pw * 0.5:.2f}" y="{sy - ph * 0.5:.2f}" '
                f'width="{pw:.2f}" height="{ph:.2f}" rx="{rx:.2f}" ry="{rx:.2f}" '
                f'fill="{fill_color}"{rot_attr}{net_attr}/>'
            )
        else:
            rx = min(pw, ph) * 0.08
            copper_svg = (
                f'<rect x="{sx - pw * 0.5:.2f}" y="{sy - ph * 0.5:.2f}" '
                f'width="{pw:.2f}" height="{ph:.2f}" rx="{rx:.2f}" '
                f'fill="{fill_color}"{rot_attr}{net_attr}/>'
            )

    drill_svg = ""
    hole = pad.get("hole")
    if isinstance(hole, dict):
        hw = float(hole.get("width") or 0.0)
        hh = float(hole.get("height") or 0.0)
        htype = str(hole.get("holeType") or "ROUND").upper()
        if hw > 0.5:
            rot_attr = f' transform="rotate({svg_rot:.2f} {sx:.2f} {sy:.2f})"' if abs(svg_rot % 360.0) > 0.1 else ""
            if htype == "SLOT" and hh > 0.5:
                hr = min(hw, hh) * 0.5
                drill_svg = (
                    f'<rect x="{sx - hw * 0.5:.2f}" y="{sy - hh * 0.5:.2f}" '
                    f'width="{hw:.2f}" height="{hh:.2f}" rx="{hr:.2f}" ry="{hr:.2f}" '
                    f'fill="#090e1a" stroke="#475569" stroke-width="1.5"{rot_attr}/>'
                )
            else:
                drill_svg = (
                    f'<circle cx="{sx:.2f}" cy="{sy:.2f}" r="{hw * 0.5:.2f}" '
                    f'fill="#090e1a" stroke="#475569" stroke-width="1.5"/>'
                )
    return copper_svg, drill_svg, pts


def render_epcb2_layered_svg(
    project_dir: str,
    eprj3_file: str = "",
    out_svg_path: str = "",
    title: str = "",
) -> Dict[str, Any]:
    """直接从嘉立创原生 `.epcb2` 生成完整、可按层开关的矢量 2D PCB SVG。"""
    t0 = time.time()
    epcb2_path = _find_primary_epcb2(project_dir, eprj3_file=eprj3_file)
    if not epcb2_path:
        return {"success": False, "error": "未找到嘉立创原生 .epcb2 PCB 源码文件"}

    pcb, fps = _parse_epcb2_documents(epcb2_path)
    if not pcb:
        return {"success": False, "error": f"解析 PCB 文档失败: {epcb2_path}"}

    if not out_svg_path:
        out_dir = os.path.join(project_dir, "hardware", "out")
        os.makedirs(out_dir, exist_ok=True)
        out_svg_path = os.path.join(out_dir, "render_2d_pcb.svg")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(out_svg_path)), exist_ok=True)

    recs = pcb["recs"]
    comp_fp: Dict[str, str] = {}
    comp_des: Dict[str, str] = {}
    for a in recs["ATTR"].values():
        pid = str(a.get("parentId") or "")
        if not pid:
            continue
        k = a.get("key")
        if k == "Footprint":
            comp_fp[pid] = str(a.get("value") or "")
        elif k == "Designator":
            comp_des[pid] = str(a.get("value") or "")

    pad_nets: Dict[Tuple[str, str], str] = {}
    for rid, b in recs["PAD_NET"].items():
        try:
            arr = json.loads(rid)
            if isinstance(arr, list) and len(arr) >= 3:
                pad_nets[(str(arr[1]), str(arr[2]))] = str(b.get("padNet") or "")
        except Exception:
            pass

    all_pts: List[Tuple[float, float]] = []
    edge_shapes: List[str] = []
    board_fill_shapes: List[str] = []
    in_cu_shapes: List[str] = []
    b_cu_pours: List[str] = []
    b_cu_shapes: List[str] = []
    f_cu_pours: List[str] = []
    f_cu_shapes: List[str] = []
    multi_copper: List[str] = []
    multi_drills: List[str] = []
    silk_top_shapes: List[str] = []
    silk_bot_shapes: List[str] = []
    silk_texts: List[str] = []

    # 1. 板框轮廓 (layerId == 11)
    for poly in recs["POLY"].values():
        lid = int(poly.get("layerId") or 0)
        d_str, pts = _poly_path_to_svg_d(poly.get("path") or [])
        if not d_str:
            continue
        all_pts.extend(pts)
        w = max(4.0, float(poly.get("width") or 6.0))
        if lid == 11:
            board_fill_shapes.append(f'<path d="{d_str}" fill="#0c1b36" stroke="none"/>')
            edge_shapes.append(f'<path d="{d_str}" fill="none" stroke="#e879f9" stroke-width="{w:.1f}"/>')
        elif lid == 1:
            f_cu_shapes.append(f'<path d="{d_str}" fill="none" stroke="#ef4444" stroke-width="{w:.1f}"/>')
        elif lid == 2:
            b_cu_shapes.append(f'<path d="{d_str}" fill="none" stroke="#3b82f6" stroke-width="{w:.1f}"/>')
        elif lid == 3:
            silk_top_shapes.append(f'<path d="{d_str}" fill="none" stroke="#facc15" stroke-width="{w:.1f}"/>')
        elif lid == 4:
            silk_bot_shapes.append(f'<path d="{d_str}" fill="none" stroke="#38bdf8" stroke-width="{w:.1f}" opacity="0.72"/>')

    # 2. 铺铜区域 (POUR 外框柔和半透明渲染，凸显走线与焊盘层级)
    for pour in recs["POUR"].values():
        lid = int(pour.get("layerId") or 0)
        paths = pour.get("path") or []
        if paths and not isinstance(paths[0], list):
            paths = [paths]
        for p_item in paths:
            d_str, pts = _poly_path_to_svg_d(p_item)
            if not d_str:
                continue
            all_pts.extend(pts)
            if lid == 1:
                f_cu_pours.append(f'<path d="{d_str}" fill="#ef4444" fill-opacity="0.14" stroke="#ef4444" stroke-opacity="0.35" stroke-width="3"/>')
            elif lid == 2:
                b_cu_pours.append(f'<path d="{d_str}" fill="#2563eb" fill-opacity="0.22" stroke="#3b82f6" stroke-opacity="0.40" stroke-width="3"/>')
            elif lid in (15, 16, 17, 18):
                in_cu_shapes.append(f'<path d="{d_str}" fill="#10b981" fill-opacity="0.12" stroke="#10b981" stroke-opacity="0.32" stroke-width="3"/>')

    # 3. PCB 走线 (LINE)
    track_counts = collections.Counter()
    for ln in recs["LINE"].values():
        lid = int(ln.get("layerId") or 0)
        x1, y1 = float(ln.get("startX") or 0.0), -float(ln.get("startY") or 0.0)
        x2, y2 = float(ln.get("endX") or 0.0), -float(ln.get("endY") or 0.0)
        w = max(3.0, float(ln.get("width") or 6.0))
        all_pts.extend([(x1, y1), (x2, y2)])
        track_counts[lid] += 1
        seg = f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke-width="{w:.1f}"/>'
        if lid == 1:
            f_cu_shapes.append(seg)
        elif lid == 2:
            b_cu_shapes.append(seg)
        elif lid == 11:
            edge_shapes.append(f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="#e879f9" stroke-width="{w:.1f}"/>')
        elif lid == 3:
            silk_top_shapes.append(seg)
        elif lid == 4:
            silk_bot_shapes.append(seg)
        elif lid in (15, 16, 17, 18):
            color = "#10b981" if lid == 15 else "#f97316"
            in_cu_shapes.append(
                f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{color}" stroke-width="{w:.1f}"/>'
            )

    # 4. 器件封装（焊盘 + 丝印外框 + 位号）
    comp_count = 0
    for cid, comp in recs["COMPONENT"].items():
        comp_count += 1
        cx = float(comp.get("x") or 0.0)
        cy = float(comp.get("y") or 0.0)
        ang = float(comp.get("angle") or 0.0)
        clayer = int(comp.get("layerId") or 1)
        mirror_x = clayer == 2
        fp = fps.get(comp_fp.get(cid, ""))
        des = comp_des.get(cid, "")
        comp_pts: List[Tuple[float, float]] = [(cx, -cy)]

        if fp:
            fp_recs = fp["recs"]
            # 4a. 焊盘
            for pad in fp_recs["PAD"].values():
                plid = int(pad.get("layerId") or 1)
                pnum = str(pad.get("num") or "")
                pnet = pad_nets.get((cid, pnum), "")
                if plid == 12:
                    # 通孔多层焊盘
                    c_svg, d_svg, ppts = _render_pad_svg(pad, cx, cy, ang, clayer, "#eab308", pnet)
                    if c_svg:
                        multi_copper.append(c_svg)
                    if d_svg:
                        multi_drills.append(d_svg)
                    comp_pts.extend(ppts)
                else:
                    eff_layer = 2 if (clayer == 2 and plid == 1) else (1 if (clayer == 2 and plid == 2) else plid)
                    fill_col = "#ef4444" if eff_layer == 1 else "#3b82f6"
                    c_svg, d_svg, ppts = _render_pad_svg(pad, cx, cy, ang, clayer, fill_col, pnet)
                    if c_svg:
                        if eff_layer == 1:
                            f_cu_shapes.append(c_svg)
                        else:
                            b_cu_shapes.append(c_svg)
                    if d_svg:
                        multi_drills.append(d_svg)
                    comp_pts.extend(ppts)

            # 4b. 封装丝印（layerId 3/4；若器件在底层则 3 映射为底层丝印 4）
            xf_fn = lambda px, py, _cx=cx, _cy=cy, _a=ang, _m=mirror_x: _xf_pt(px, py, _cx, _cy, _a, _m)
            for poly in fp_recs["POLY"].values():
                plid = int(poly.get("layerId") or 0)
                if plid not in (3, 4):
                    continue
                eff_silk = 4 if (clayer == 2 and plid == 3) else (3 if (clayer == 2 and plid == 4) else plid)
                d_str, ppts = _poly_path_to_svg_d(poly.get("path") or [], xf_fn=xf_fn, mirror_x=mirror_x)
                if not d_str:
                    continue
                comp_pts.extend(ppts)
                sw = max(4.0, min(10.0, float(poly.get("width") or 6.0)))
                el = f'<path d="{d_str}" stroke-width="{sw:.1f}"/>'
                if eff_silk == 3:
                    silk_top_shapes.append(el)
                else:
                    silk_bot_shapes.append(el)

            for fl in fp_recs["FILL"].values():
                plid = int(fl.get("layerId") or 0)
                if plid not in (3, 4):
                    continue
                eff_silk = 4 if (clayer == 2 and plid == 3) else (3 if (clayer == 2 and plid == 4) else plid)
                paths = fl.get("path") or []
                if paths and not isinstance(paths[0], list):
                    paths = [paths]
                for p_item in paths:
                    d_str, ppts = _poly_path_to_svg_d(p_item, xf_fn=xf_fn, mirror_x=mirror_x)
                    if not d_str:
                        continue
                    comp_pts.extend(ppts)
                    col = "#facc15" if eff_silk == 3 else "#38bdf8"
                    fopa = "0.82" if eff_silk == 3 else "0.24"
                    el = f'<path d="{d_str}" fill="{col}" fill-opacity="{fopa}" stroke="{col}" stroke-opacity="0.65" stroke-width="2"/>'
                    if eff_silk == 3:
                        silk_top_shapes.append(el)
                    else:
                        silk_bot_shapes.append(el)

        all_pts.extend(comp_pts)

        # 4c. 器件位号丝印文字（可点击跨端定位，字号随封装尺度自适应）
        if des:
            xs = [p[0] for p in comp_pts]
            ys = [p[1] for p in comp_pts]
            bw = max(xs) - min(xs)
            bh = max(ys) - min(ys)
            tx = 0.5 * (min(xs) + max(xs))
            ty = min(ys) - 10.0
            fsize = max(22.0, min(52.0, 0.22 * max(bw, bh, 90.0)))
            tcol = "#fef08a" if clayer == 1 else "#7dd3fc"
            topa = "0.96" if clayer == 1 else "0.80"
            silk_texts.append(
                f'<text x="{tx:.1f}" y="{ty:.1f}" font-size="{fsize:.1f}" fill="{tcol}" '
                f'opacity="{topa}" text-anchor="middle" font-family="ui-monospace,SFMono-Regular,Menlo,monospace" '
                f'font-weight="600" style="cursor:pointer">{html.escape(des)}</text>'
            )

    # 5. 过孔 (VIA)
    via_count = 0
    for via in recs["VIA"].values():
        via_count += 1
        vx = float(via.get("centerX") or 0.0)
        vy = -float(via.get("centerY") or 0.0)
        vd = max(10.0, float(via.get("viaDiameter") or 18.0))
        hd = max(5.0, float(via.get("holeDiameter") or 10.0))
        all_pts.append((vx, vy))
        multi_copper.append(f'<circle cx="{vx:.2f}" cy="{vy:.2f}" r="{vd * 0.5:.2f}" fill="#cbd5e1"/>')
        multi_drills.append(f'<circle cx="{vx:.2f}" cy="{vy:.2f}" r="{hd * 0.5:.2f}" fill="#090e1a"/>')

    if not all_pts:
        return {"success": False, "error": "PCB 源码中无有效几何图元"}

    min_x = min(p[0] for p in all_pts)
    max_x = max(p[0] for p in all_pts)
    min_y = min(p[1] for p in all_pts)
    max_y = max(p[1] for p in all_pts)
    span_x = max(200.0, max_x - min_x)
    span_y = max(200.0, max_y - min_y)
    pad_margin = max(120.0, 0.065 * max(span_x, span_y))
    vb_x = min_x - pad_margin
    vb_y = min_y - pad_margin
    vb_w = span_x + 2.0 * pad_margin
    vb_h = span_y + 2.0 * pad_margin

    safe_title = html.escape(title or os.path.basename(project_dir.rstrip("/\\")) or "PCB 2D 矢量版图")
    svg_parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb_x:.2f} {vb_y:.2f} {vb_w:.2f} {vb_h:.2f}" '
        f'preserveAspectRatio="xMidYMid meet" data-turbopcb-vector="epcb2">',
        f"  <title>{safe_title} — 嘉立创原生分层矢量 2D 版图</title>",
        "  <style>line,path{stroke-linecap:round;stroke-linejoin:round;}</style>",
        f'  <g id="board_substrate">{"".join(board_fill_shapes)}</g>',
        f'  <g id="in_cu" fill="none" opacity="0.72">{"".join(in_cu_shapes)}</g>',
        f'  <g id="b_cu" stroke="#3b82f6" fill="none">{"".join(b_cu_pours)}{"".join(b_cu_shapes)}</g>',
        f'  <g id="f_cu" stroke="#ef4444" fill="none">{"".join(f_cu_pours)}{"".join(f_cu_shapes)}</g>',
        f'  <g id="multi_layer">{"".join(multi_copper)}{"".join(multi_drills)}</g>',
        '  <g id="silkscreen">',
        f'    <g id="b_silks" stroke="#38bdf8" fill="none" opacity="0.75">{"".join(silk_bot_shapes)}</g>',
        f'    <g id="f_silks" stroke="#facc15" fill="none">{"".join(silk_top_shapes)}</g>',
        f'    <g id="silk_labels">{"".join(silk_texts)}</g>',
        "  </g>",
        f'  <g id="edge_cuts">{"".join(edge_shapes)}</g>',
        "</svg>\n",
    ]
    svg_text = "\n".join(svg_parts)
    tmp_out = out_svg_path + ".tmp"
    with open(tmp_out, "w", encoding="utf-8") as sf:
        sf.write(svg_text)
    os.replace(tmp_out, out_svg_path)

    return {
        "success": True,
        "pcb_svg_path": out_svg_path,
        "epcb2_path": epcb2_path,
        "components": comp_count,
        "vias": via_count,
        "tracks_by_layer": dict(track_counts),
        "size_bytes": len(svg_text.encode("utf-8")),
        "elapsed_sec": round(time.time() - t0, 3),
    }
