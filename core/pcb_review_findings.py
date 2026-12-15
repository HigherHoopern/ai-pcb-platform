"""Evidence tied to the board being reviewed; plots contain measured geometry in mm."""

import math
import re

from core import pcb_review_geometry as geo
from core.design_spec_engine import load_parametric_rules
from core.pcb_book_rules import (
    USB_PINS,
    connected,
    endpoints,
    length_check,
    length_summary,
    planar_graph,
    routes,
    type_c_port,
    vertex,
)
from core.pcb_spec_auditor import _is_esd_tvs_component, _is_gnd_net


def point(c):
    return c["x_mm"], c["y_mm"]


def finding(title, page, status, text, components, nets, g, extra=()):
    marks = [
        {"label": c["designator"], "xy": point(c), "layer": str(c.get("layer", ""))}
        for c in components
    ]
    paths = list(extra)
    for c in components:
        paths.extend({"kind": "封装", "xy": p} for p in c.get("body", []) if p)
    anchors = [m["xy"] for m in marks] + [p for row in paths for p in row["xy"]]
    anchors.extend(
        p["xy"] for c in components for p in c.get("pad_points", []) if p["net"] in nets
    )
    if not anchors:
        anchors = [
            p for t in g.get("tracks", []) if t.get("net") in nets for p in endpoints(t)
        ]
    diagram = None
    if anchors:
        xmin, ymin = map(min, zip(*anchors))
        xmax, ymax = map(max, zip(*anchors))
        margin = max(2, min(5, 0.1 * max(xmax - xmin, ymax - ymin)))
        bounds = [xmin - margin, ymin - margin, xmax + margin, ymax + margin]

        def nearby(xy):
            xs, ys = zip(*xy)
            return (
                min(xs) <= bounds[2]
                and max(xs) >= bounds[0]
                and min(ys) <= bounds[3]
                and max(ys) >= bounds[1]
            )

        for path in g.get("edge_paths", []):
            if path and nearby(path):
                paths.append({"kind": "板边", "xy": path})
        more = False
        for t in g.get("tracks", []):
            if t["net"] not in nets:
                continue
            xy = t.get("path") or endpoints(t)
            if not nearby(xy):
                continue
            if len(paths) >= 250:
                more = True
                break
            paths.append(
                {"kind": "铜线", "net": t["net"], "layer": t["layer"], "xy": xy}
            )
        for c in components:
            for p in c.get("pad_points", []):
                if p["net"] in nets:
                    marks.append(
                        {
                            "label": c["designator"] + "." + p["pad"],
                            "xy": p["xy"],
                            "layer": p["layer"],
                            "pad": True,
                        }
                    )
        for v in g.get("vias", []):
            xy = (v["x_mm"], v["y_mm"])
            if v["net"] in nets and nearby([xy]):
                marks.append({"label": "过孔 " + v["net"], "xy": xy, "pad": True})
        diagram = {
            "bounds": bounds,
            "paths": paths,
            "marks": marks,
            "y_up": g.get("format") == "epcb2",
            "truncated": more,
        }
    return {
        "title": title,
        "source": page,
        "status": status,
        "text": text,
        "nets": sorted(nets),
        "diagram": diagram,
    }


def crystal_review(g, c):
    limit = load_parametric_rules()["placement_keepout_mm"][
        "crystal_to_edge_recommended"
    ]
    ref = c["designator"]
    status = "待复核"
    measured = None
    extra = []
    check = geo.body_clearance(g, c, limit)
    if check:
        status, measured = check["status"], check["distance"]
        extra = [{"kind": "净距", "xy": check["endpoints"]}]
        text = (
            f"{ref} 封装外形至最近板边或槽边 {measured:.3f} mm，目标 ≥ {limit:g} mm。"
        )
        if check["error"]:
            text += f" 曲线离散误差上限 {check['error']:.3f} mm。"
        if check["outside"]:
            text += " 封装与板外区域相交或位于板外。"
    else:
        text = f"{ref} 缺少闭合的板框或封装实体轮廓，需核对外缘净距 ≥ {limit:g} mm。"
        if g.get("board_bbox_mm"):
            a, b, d, e = g["board_bbox_mm"]
            x, y = point(c)
            gap = min(x - a, d - x, y - b, e - y)
            text += f" 中心到板框外接矩形 {gap:.2f} mm。"
            if gap < limit:
                text += " 有偏离风险。"
    result = finding(
        "晶振板边净距 · " + ref, "第8页图15", status, text, [c], set(), g, extra
    )
    result["clearance_mm"] = measured
    return result


def esd_review(g, port, comps, by_net):
    out = []
    pname = port["designator"]
    esds = [
        c
        for c in comps
        if _is_esd_tvs_component(c["designator"], c["name"], c["footprint"])
    ]
    usb_pins = {pin for pair in USB_PINS for pin in pair} | {"A5", "B5", "A8", "B8"}
    signals = sorted(
        {n for pin, n in port.get("pads", {}).items() if pin.upper() in usb_pins}
        | {
            n
            for n in port["nets"]
            if re.search(r"CC\d|D[PM+\-]|[TR]X|SBU", n, re.IGNORECASE)
        }
    )
    if not signals:
        out.append(
            finding(
                "Type-C · " + pname,
                "第63、193页",
                "待复核",
                "未识别接口信号焊盘，需核对管脚表。",
                [port],
                set(),
                g,
            )
        )
    for net in signals:
        protect = [c for c in esds if net in c["nets"]]
        loads = [c for c in comps if c != port and c not in esds and net in c["nets"]]
        status = "待复核"
        text = "缺少可追踪的接口、保护或后级焊盘。"
        tracks = by_net.get(net, [])
        layers = {t["layer"] for t in tracks}

        if protect:
            c = min(protect, key=lambda c: math.dist(point(port), point(c)))
            prefix = f"{pname}→{c['designator']} 中心距 {math.dist(point(port), point(c)):.2f} mm。"
        else:
            prefix = "该信号未识别到同网保护器件。"
        if (
            tracks
            and len(layers) == 1
            and not any(v["net"] == net for v in g.get("vias", []))
            and net
            not in set(g.get("pour_nets", [])) | set(g.get("unmeasured_nets", []))
        ):
            participants = [port, *protect, *loads]
            by_ref = {}
            for comp in participants:
                net_pads = {
                    str(pin) for pin, n in comp.get("pads", {}).items() if n == net
                }
                points = [p for p in comp.get("pad_points", []) if p["net"] == net]
                if (
                    net_pads
                    and net_pads == {p["pad"] for p in points}
                    and all(p["layer"] in layers for p in points)
                ):
                    by_ref[comp["designator"]] = {vertex(p["xy"]) for p in points}
            starts = by_ref.get(pname, set())
            protected = set().union(
                *(by_ref.get(c["designator"], set()) for c in protect)
            )
            targets = set().union(*(by_ref.get(c["designator"], set()) for c in loads))
            anchors = starts | protected | targets
            graph = planar_graph(tracks, anchors)
            if (
                graph
                and len(by_ref) == len(participants)
                and starts
                and protected
                and targets
                and not (starts & protected or targets & protected)
                and anchors <= graph.keys()
                and all(anchors <= connected(graph, p) for p in starts)
            ):
                # Remove all protected pads. A remaining path reaches a load or branch before protection.
                branches = {p for p, v in graph.items() if len(v) > 2}
                rest = {
                    p: vs - protected for p, vs in graph.items() if p not in protected
                }
                bypass = any(connected(rest, p) & (targets | branches) for p in starts)
                status = "偏离" if bypass else "顺序已核对"
                text = (
                    "铜线在到达 ESD 前已分叉或可到达后级。"
                    if bypass
                    else "已解析的同层路径先经过 ESD 信号焊盘，再到后级。"
                )
        text = prefix + text + " 泄放回流和地铜连续性需看板确认。"
        ground = {n for c in protect for n in c["nets"] if _is_gnd_net(n)}
        out.append(
            finding(
                f"{pname} · {net} 防护",
                "第63、193页",
                status,
                text,
                [port, *protect, *loads],
                {net} | ground,
                g,
            )
        )
    return out


def book_findings(g, value, ir, *, routed=True):
    parts = {
        p.get("designator"): p for p in ir.get("components", []) if isinstance(p, dict)
    }
    comps = []
    for c in g["components"]:
        part = parts.get(c["designator"], {})
        label = " ".join(
            str(v)
            for v in (
                c.get("name"),
                part.get("value"),
                part.get("name"),
                part.get("mpn"),
                part.get("part_number"),
            )
            if v
        )
        comps.append({**c, "name": label})
    rows = []
    by_net = routes(g)
    design = str((value.get("spec"), ir)).lower()
    for c in comps:
        if re.match(r"^[XY]\d", c["designator"], re.IGNORECASE) or re.search(
            r"crystal|xtal|晶振", c["name"], re.IGNORECASE
        ):
            rows.append(crystal_review(g, c))
        if type_c_port(c):
            rows.extend(esd_review(g, c, comps, by_net))
    buck_seen = False
    for sw in comps:
        nets = set(sw["nets"])
        inputs = {
            n for n in nets if re.search(r"(VIN|VBUS|VBAT|PVIN|V_IN)", n, re.IGNORECASE)
        }
        switches = {
            n
            for n in nets
            if re.search(r"(?:^|[_/])(SW|LX|PH)(?:\d|_|$)", n, re.IGNORECASE)
        }
        grounds = {n for n in nets if _is_gnd_net(n)}
        if not (
            inputs
            and switches
            and grounds
            and re.match(r"^(U|IC|Q)\d", sw["designator"], re.IGNORECASE)
        ):
            continue
        buck_seen = True
        caps = [
            c
            for c in comps
            if re.match(r"^C\d", c["designator"], re.IGNORECASE)
            and inputs.intersection(c["nets"])
            and grounds.intersection(c["nets"])
        ]
        inductors = [
            c
            for c in comps
            if re.match(r"^L\d", c["designator"], re.IGNORECASE)
            and switches.intersection(c["nets"])
        ]
        caps.sort(key=lambda c: math.dist(point(sw), point(c)))
        c = caps[0] if caps else None
        dist = math.dist(point(sw), point(c)) if c else None
        text = (
            f"{sw['designator']} · 最近同输入电源、同地电容 {c['designator']}，中心距 {dist:.2f} mm。"
            if c
            else "未找到同输入电源和同地的输入电容。"
        )
        text += " 核对高频输入电容选型、开关管与 PGND 回流，铜皮中的实际电流路径需人工确认。"
        row = finding(
            "Buck 热回路 · " + sw["designator"],
            "第44–46页",
            "待复核",
            text,
            [sw, *caps[:3], *inductors],
            inputs | switches | grounds,
            g,
        )
        row["capacitor_distance_mm"] = dist
        rows.append(row)
    if not buck_seen and re.search(
        "buck|dc-?dc|降压|开关电源",
        design + " " + str([c["name"] for c in comps]).lower(),
    ):
        related = [
            c
            for c in comps
            if any(re.match(r"^(VIN|SW|PGND|LX)", n, re.IGNORECASE) for n in c["nets"])
        ]
        rows.append(
            finding(
                "Buck 热回路",
                "第44–46页",
                "待复核",
                "缺少完整的开关级引脚映射。关联器件 "
                + ("、".join(c["designator"] for c in related) or "待识别")
                + "。",
                related,
                set(),
                g,
            )
        )
    if routed:
        spec_rules = ((value or {}).get("spec") or {}).get("design_rules") or {}
        for r in length_check(g, spec_rules=spec_rules):
            nets = set(r["nets"])
            relevant = [c for c in comps if nets.intersection(c["nets"])]
            rows.append(
                finding(
                    "差分对 · " + "/".join(r["nets"]),
                    r["source"],
                    r["status"],
                    length_summary(r),
                    relevant,
                    nets,
                    g,
                )
            )
        rows.extend(gate_drive_review(g, comps, by_net))
    return rows


GATE_NET_RE = re.compile(
    r"(?:^|[_/-])(H[DG]\d*|L[DG]\d*|GH\d*|GL\d*|HO\d*|LO\d*|GATE\d*|DRV\d*|SW_H[DG]\d*|SW_L[DG]\d*)(?:$|[_/-])",
    re.IGNORECASE,
)


def gate_drive_review(g, comps, by_net):
    """Flag excessively long or multi-via power MOSFET gate-drive traces (e.g. >25mm or >4 vias)."""
    out = []
    vias_by_net = {}
    for v in g.get("vias", []):
        vn = v.get("net")
        if vn:
            vias_by_net[vn] = vias_by_net.get(vn, 0) + 1
    for net in sorted(by_net):
        if not GATE_NET_RE.search(net):
            continue
        relevant = [c for c in comps if net in c.get("nets", [])]
        if not relevant:
            continue
        has_power_endpoint = any(
            re.match(r"^(?:U|IC|Q|R)\d", c["designator"], re.IGNORECASE)
            for c in relevant
        )
        if not has_power_endpoint:
            continue
        tracks = by_net[net]
        total_mm = sum(
            t["length_mm"] if "length_mm" in t else math.dist(*endpoints(t))
            for t in tracks
        )
        via_cnt = vias_by_net.get(net, 0)
        too_long = total_mm > 25.0 or via_cnt > 4
        status = "偏离" if too_long else "符合"
        text = (
            f"功率栅极驱动 {net} 实测铜长 {total_mm:.2f} mm、过孔 {via_cnt} 个"
            + (
                "（超出建议 ≤ 25 mm / ≤ 4 过孔，存在寄生电感振铃风险，需缩短驱动路径并紧邻回流）。"
                if too_long
                else "（满足短直低感驱动回路建议 ≤ 25 mm / ≤ 4 过孔）。"
            )
        )
        row = finding(
            "栅极驱动回路 · " + net,
            "第44–46页",
            status,
            text,
            relevant,
            {net},
            g,
        )
        row["copper_length_mm"] = round(total_mm, 3)
        row["via_count"] = via_cnt
        out.append(row)
    return out
