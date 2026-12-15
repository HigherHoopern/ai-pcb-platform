"""Net-specific limits from the compiled design manual and evidence from routed copper."""

import collections
import itertools
import math
import re

from core.design_spec_engine import load_parametric_rules
from core.pcb_review_geometry import MIL

TYPE_C = re.compile(
    r"type[\s_-]*c\b|usb[\s_-]*c(?:onnector)?\b|type[\s_-]*c(?=[_-])|usb[\s_-]*c(?=[_-])",
    re.IGNORECASE,
)
USB_PINS = (
    ("A6", "A7"),
    ("B6", "B7"),
    ("A2", "A3"),
    ("B2", "B3"),
    ("A11", "A10"),
    ("B11", "B10"),
)


def type_c_port(c):
    pins = set(c.get("pads", {}))
    if {"A6", "A7", "B6", "B7"} <= pins:
        return True
    ref = c.get("designator", "")
    is_connector = re.match(
        r"^(J|P|CN|CONN?|USB[ -]?C?|TYPE[ -]?C)\d", ref, re.IGNORECASE
    )
    return bool(
        is_connector
        and (
            TYPE_C.search(
                " ".join(
                    str(c.get(k, "")).replace("_", "-")
                    for k in ("name", "footprint_name", "footprint", "designator")
                )
            )
            or re.fullmatch(r"(?:USB|TYPE)[-_]?C\d+", ref, re.IGNORECASE)
        )
    )


def type_c_prompt():
    v = load_parametric_rules()["length_match_mil"]["type_c_intra"]
    return f"《设计规范》第64页 · Type-C 接口差分对同对铜线长度差必须 < {v:g} mil（{v * MIL:.4f} mm）；等于上限即偏离。按各接口的焊盘和网络选章：Type-C 对使用第13章专条，其余 USB 对使用第12章通则。"


def mate(name):
    n = name.upper()
    for pattern, replacement in (
        (r"D(P)(\d*)$", r"DM\2"),
        (r"(D|TX\d*|RX\d*)\+$", r"\1-"),
        (r"((?:TX|RX)\d*_?)P(\d*)$", r"\1N\2"),
        (r"_P$", "_N"),
    ):
        if re.search(pattern, n):
            return re.sub(pattern, replacement, n)
    return None


def routes(g):
    by_net = collections.defaultdict(list)
    for t in g.get("tracks", []):
        if t.get("net"):
            by_net[t["net"]].append(t)
    return by_net


def vertex(xy):
    return tuple(round(x, 6) for x in xy)


def endpoints(t):
    return vertex((t["x1_mm"], t["y1_mm"])), vertex((t["x2_mm"], t["y2_mm"]))


def route_graph(tracks):
    graph = collections.defaultdict(set)
    for t in tracks:
        a, b = endpoints(t)
        graph[a].add(b)
        graph[b].add(a)
    return graph


def planar_graph(tracks, anchors):
    """Split on straight-track crossings, T junctions and pads touching the centreline."""
    if len(tracks) > 500 or any(t.get("path") for t in tracks):
        return None
    lines = [endpoints(t) for t in tracks]
    nodes = [{a, b} for a, b in lines]

    def cross(u, v):
        return u[0] * v[1] - u[1] * v[0]

    def sub(a, b):
        return a[0] - b[0], a[1] - b[1]

    def on(p, a, b):
        return (
            min(a[0], b[0]) - 1e-7 <= p[0] <= max(a[0], b[0]) + 1e-7
            and min(a[1], b[1]) - 1e-7 <= p[1] <= max(a[1], b[1]) + 1e-7
            and abs(cross(sub(p, a), sub(b, a))) <= 1e-7 * math.dist(a, b)
        )

    for i, (a, b) in enumerate(lines):
        if a == b:
            return None
        nodes[i].update(p for p in anchors if on(p, a, b))
        ab = sub(b, a)
        for j in range(i):
            c, d = lines[j]
            cd = sub(d, c)
            denom = cross(ab, cd)
            if abs(denom) < 1e-12:
                if len({p for p in (a, b, c, d) if on(p, a, b) and on(p, c, d)}) > 1:
                    return None  # Overlapping copper has ambiguous summed length.
                continue
            ac = sub(c, a)
            t, u = cross(ac, cd) / denom, cross(ac, ab) / denom
            if 0 <= t <= 1 and 0 <= u <= 1:
                p = vertex((a[0] + t * ab[0], a[1] + t * ab[1]))
                nodes[i].add(p)
                nodes[j].add(p)
    graph = collections.defaultdict(set)
    for (a, b), points in zip(lines, nodes):
        points = sorted(points, key=lambda p: math.dist(a, p))
        for start, end in itertools.pairwise(points):
            graph[start].add(end)
            graph[end].add(start)
    return graph


def connected(graph, start, omit=None):
    visited = set()
    todo = [start]
    while todo:
        p = todo.pop()
        if p == omit or p in visited:
            continue
        visited.add(p)
        todo.extend(graph[p] - visited)
    return visited


def length_check(g, spec_rules=None):
    """Use port pin identities before net-name conventions. Only score unambiguous planar paths."""
    spec_rules = spec_rules if isinstance(spec_rules, dict) else {}
    by_net = routes(g)
    ports = [c for c in g.get("components", []) if type_c_port(c)]
    port_nets = {n for c in ports for n in c.get("nets", [])}
    names = {n.upper(): n for n in sorted(by_net.keys() | port_nets)}
    pairs = {}
    for c in ports:
        pads = c.get("pads", {})
        for p, m in USB_PINS:
            if pads.get(p) and pads.get(m):
                pairs[pads[p], pads[m]] = "type_c"
    for n, original in names.items():
        other = names.get(mate(n))
        if not other or (original, other) in pairs:
            continue
        if original in port_nets and other in port_nets:
            if any({original, other} <= set(c.get("nets", [])) for c in ports):
                pairs[original, other] = "type_c"
        elif re.search(r"TYPE.?C|USB.?C\d*[_/-]", n):
            pairs[original, other] = "type_c"
        elif re.search(r"USB|OTG", n):
            pairs[original, other] = "usb"
    limits = load_parametric_rules()["length_match_mil"]
    uncertain = (
        set(g.get("unmeasured_nets", []))
        | set(g.get("pour_nets", []))
        | {v["net"] for v in g.get("vias", [])}
    )
    results = []
    for (p, n), kind in pairs.items():
        limit = limits[kind + "_intra"]
        strict = kind == "type_c"
        lengths = []
        reason = ""
        for net in (p, n):
            tracks = by_net.get(net, [])
            layers = {t["layer"] for t in tracks}
            anchors = {
                vertex(p["xy"])
                for c in g.get("components", [])
                for p in c.get("pad_points", [])
                if p["net"] == net
            }
            native = g.get("format") in ("kicad_pcb", "epcb2")
            available_pads = {
                (c["designator"], p["pad"])
                for c in g.get("components", [])
                for p in c.get("pad_points", [])
                if p["net"] == net and p.get("layer") in layers and p.get("pad")
            }
            expected_pads = {
                (c["designator"], number)
                for c in g.get("components", [])
                for number, n in c.get("pads", {}).items()
                if n == net
            }
            has_arcs = any(t.get("path") for t in tracks)
            graph = route_graph(tracks) if has_arcs else planar_graph(tracks, anchors)
            if (
                net in uncertain
                or not graph
                or len(layers) != 1
                or not anchors <= graph.keys()
                or (
                    native
                    and (
                        len(anchors) < 2
                        or expected_pads != available_pads
                        or not {p for p, edges in graph.items() if len(edges) == 1}
                        <= anchors
                    )
                )
                or len(connected(graph, next(iter(graph)))) != len(graph)
                or sum(len(v) == 1 for v in graph.values()) != 2
                or any(len(v) > 2 for v in graph.values())
                or (has_arcs and len(tracks) != len(graph) - 1)
            ):
                reason = f"{net} 存在缺线、分支、换层或未解析铜形，需按端点复核"
                break
            lengths.append(
                sum(
                    t["length_mm"] if "length_mm" in t else math.dist(*endpoints(t))
                    for t in tracks
                )
            )
        if p == n:
            reason = "差分正负端映射到同一网络"
        if not reason:
            p_widths = {round(float(t.get("width_mm") or 0.0), 4) for t in by_net.get(p, []) if t.get("width_mm")}
            n_widths = {round(float(t.get("width_mm") or 0.0), 4) for t in by_net.get(n, []) if t.get("width_mm")}
            if p_widths and n_widths and p_widths != n_widths:
                reason = f"差分对内正负端线宽不一致 ({sorted(p_widths)} vs {sorted(n_widths)} mm)，影响特征阻抗连续性"
            diff_pair_rule = spec_rules.get("diff_90_pair_mm")
            if not reason and isinstance(diff_pair_rule, list) and len(diff_pair_rule) == 2:
                target_w = float(diff_pair_rule[0])
                all_w = p_widths | n_widths
                if all_w and any(abs(w - target_w) > 0.025 for w in all_w):
                    reason = f"差分走线线宽 {sorted(all_w)} mm 偏离已确认的 90Ω 阻抗线宽 {target_w:.3f} mm"
        delta = abs(lengths[0] - lengths[1]) if len(lengths) == 2 else None
        # Compare integer nanometres to remove binary rounding at the strict boundary.
        outside = delta is not None and (
            round(delta * 1e6) >= round(limit * MIL * 1e6)
            if strict
            else round(delta * 1e6) > round(limit * MIL * 1e6)
        )
        results.append(
            {
                "nets": [p, n],
                "kind": kind,
                "limit_mil": limit,
                "strict": strict,
                "delta_mm": delta,
                "lengths_mm": lengths,
                "status": "待复核" if reason else "偏离" if outside else "符合",
                "reason": reason,
                "source": "第64页" if strict else "第12章",
            }
        )
    return results


def length_summary(r):
    lim = f"{'<' if r['strict'] else '≤'} {r['limit_mil']:g} mil"
    measured = r["reason"] or f"实测铜线长度差 {r['delta_mm']:.4f} mm"
    return f"{'/'.join(r['nets'])} · {r['source']} · {r['status']}。{measured}，要求 {lim}。"
