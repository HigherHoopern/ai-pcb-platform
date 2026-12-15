"""Millimetre geometry for local review. Curves are tessellated to a bounded chord error."""

import itertools
import math
from collections import Counter

SAG = 0.002  # mm per curved contour
MIL = 0.0254


def rot(p, degrees):
    a = math.radians(degrees)
    return (
        p[0] * math.cos(a) - p[1] * math.sin(a),
        p[0] * math.sin(a) + p[1] * math.cos(a),
    )


def circular(center, radius, angle, sweep):
    if not radius or not sweep:
        return []
    step = 2 * math.acos(max(-1, min(1, 1 - SAG / radius)))
    count = max(2, math.ceil(abs(sweep) / max(step, 1e-8)))
    if count > 4096:
        return []
    return [
        (
            center[0] + radius * math.cos(angle + sweep * i / count),
            center[1] + radius * math.sin(angle + sweep * i / count),
        )
        for i in range(count + 1)
    ]


def three_point_arc(a, m, b):
    x, y = m[0] - a[0], m[1] - a[1]
    u, v = b[0] - a[0], b[1] - a[1]
    d = 2 * (x * v - y * u)
    if abs(d) < 1e-12:
        return [], None
    cx = ((x * x + y * y) * v - (u * u + v * v) * y) / d
    cy = (x * (u * u + v * v) - u * (x * x + y * y)) / d
    start = math.atan2(-cy, -cx)
    sweep = (math.atan2(v - cy, u - cx) - start) % math.tau
    if (math.atan2(y - cy, x - cx) - start) % math.tau > sweep:
        sweep -= math.tau
    radius = math.hypot(cx, cy)
    points = circular((a[0] + cx, a[1] + cy), radius, start, sweep)
    if points:
        points[0], points[-1] = a, b
    return points, abs(sweep) * radius


def rectangle(a, b):
    return [a, (b[0], a[1]), b, (a[0], b[1]), a]


def kicad_path(kind, fields):
    pts = {key: (float(x), float(y)) for key, x, y in fields}
    if kind.endswith("rect"):
        return rectangle(pts["start"], pts["end"]), False
    if kind.endswith("line"):
        return [pts["start"], pts["end"]], False
    if kind.endswith("poly") and fields:
        xy = [(float(x), float(y)) for _, x, y in fields]
        return xy + xy[:1], False
    if kind.endswith("arc") and "mid" in pts:
        return three_point_arc(pts["start"], pts["mid"], pts["end"])[0], True
    if kind.endswith("circle"):
        c = pts["center"]
        return circular(c, math.dist(c, pts["end"]), 0, math.tau), True
    return [], False


def epcb_path(path):
    """Native paths are Y-up mils. Unknown tokens invalidate the entire primitive."""
    if not path:
        return [], False
    if path[0] == "R" and len(path) >= 5:
        x, y, w, h = [float(v) * MIL for v in path[1:5]]
        angle = float(path[5]) if len(path) > 5 else 0
        r = float(path[6]) * MIL if len(path) > 6 else 0
        if not 0 <= r <= min(w, h) / 2 or angle:
            return [], False
        if not r:
            return rectangle((x, y), (x + w, y - h)), False
        pts = []
        for cx, cy, alpha in (
            (x + w - r, y - r, 0),
            (x + r, y - r, 90),
            (x + r, y - h + r, 180),
            (x + w - r, y - h + r, 270),
        ):
            pts.extend(circular((cx, cy), r, math.radians(alpha), math.pi / 2))
        return pts + pts[:1], True
    if path[0] == "CIRCLE" and len(path) == 4:
        return circular(
            (path[1] * MIL, path[2] * MIL), path[3] * MIL, 0, math.tau
        ), True
    if not isinstance(path[0], (int, float)) or len(path) < 4:
        return [], False
    pts = [(path[0] * MIL, path[1] * MIL)]
    i, op, curved = 2, "L", False
    while i < len(path):
        if isinstance(path[i], str):
            op = path[i].upper()
            i += 1
        if op == "L" and i + 2 <= len(path):
            pts.append((path[i] * MIL, path[i + 1] * MIL))
            i += 2
        elif op == "ARC" and i + 3 <= len(path):
            sweep = math.radians(path[i])
            end = (path[i + 1] * MIL, path[i + 2] * MIL)
            a = pts[-1]
            dx, dy = end[0] - a[0], end[1] - a[1]
            if abs(sweep) < 1e-9 or abs(sweep) >= math.tau or end == a:
                return [], False
            k = 0.5 / math.tan(sweep / 2)
            center = ((end[0] + a[0]) / 2 - dy * k, (end[1] + a[1]) / 2 + dx * k)
            arc = circular(
                center,
                math.dist(center, a),
                math.atan2(a[1] - center[1], a[0] - center[0]),
                sweep,
            )
            if not arc:
                return [], False
            pts.extend(arc[1:])
            pts[-1] = end
            curved = True
            i += 3
        else:
            return [], False
    return pts, curved


def closed(paths):
    if not paths or any(len(p) < 2 for p in paths):
        return False
    degree = Counter()
    seen = set()
    for path in paths:
        for p, q in itertools.pairwise(path):
            a, b = (tuple(round(v, 5) for v in xy) for xy in (p, q))
            if a == b:
                continue
            edge = tuple(sorted((a, b)))
            if edge in seen:
                return False
            seen.add(edge)
            degree.update((a, b))
    return len(degree) >= 3 and all(n == 2 for n in degree.values())


def segments(paths):
    return [(a, b) for p in paths for a, b in itertools.pairwise(p) if a != b]


def inside(p, edges):
    x, y = p
    return (
        sum(
            (a[1] > y) != (b[1] > y)
            and x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]
            for a, b in edges
        )
        % 2
        == 1
    )


def projection(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(
        0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy))
    )
    return (a[0] + t * dx, a[1] + t * dy)


def nearest(body, outline):
    """Closest endpoints on two sets of boundary segments, including true intersections."""
    best = (math.inf, None, None)
    for a, b in segments(body):
        ax, ay = b[0] - a[0], b[1] - a[1]
        for c, d in outline:
            bx, by = d[0] - c[0], d[1] - c[1]
            cross = ax * by - ay * bx
            if cross:
                dx, dy = c[0] - a[0], c[1] - a[1]
                u, v = (dx * by - dy * bx) / cross, (dx * ay - dy * ax) / cross
                if 0 <= u <= 1 and 0 <= v <= 1:
                    p = (a[0] + u * ax, a[1] + u * ay)
                    return 0, p, p
            for p, q in (
                (a, projection(a, c, d)),
                (b, projection(b, c, d)),
                (projection(c, a, b), c),
                (projection(d, a, b), d),
            ):
                dist = math.dist(p, q)
                if dist < best[0]:
                    best = (dist, p, q)
    return best


def body_clearance(g, component, limit):
    edges, body = g.get("edge_paths", []), component.get("body", [])
    if not closed(edges) or not closed(body):
        return None
    outline, shape = segments(edges), segments(body)
    distance, a, b = nearest(body, outline)
    if a is None:
        return None
    error = SAG * (
        int(bool(component.get("body_curved"))) + int(bool(g.get("edge_curved")))
    )
    outside = not inside(a, outline) or any(inside(p[0], shape) for p in edges)
    status = (
        "偏离"
        if outside or distance + error < limit
        else "符合"
        if distance - error >= limit
        else "待复核"
    )
    return {
        "distance": distance,
        "endpoints": [a, b],
        "error": error,
        "outside": outside,
        "status": status,
    }
