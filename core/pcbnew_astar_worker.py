#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KiCad 10 `pcbnew` 原生 C++ 对象模型双层避障自动布线工作器 (2-Layer A* Obstacle-Avoiding Router)

由本机 `/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3` 执行：
  1. 直接调用 `pcbnew.LoadBoard()` 读取真实 `.kicad_mod` 焊盘的世界坐标与精确 `GetBoundingBox()`
  2. 严格保留所有元器件位置、`(locked yes)` 锁定走线与板边法拉第屏蔽过孔环
  3. 同时导出标准 Specctra `.dsn` 文件供外部EDA/Freerouting协同
  4. 在 `0.20mm` 高精度双层网格 (`F.Cu` 水平优先 + `B.Cu` 垂直优先) 上执行带过孔换层的 A* 寻路，
     自动完成 0.5mm 密脚 LQFP-48 / USB-C 扇出、电源加粗走线与孤立 GND 焊盘就近打孔下地！
"""

import os
import sys
import math
import json
import time
import heapq
from typing import Dict, List, Tuple, Set, Optional

import pcbnew


def _mm_to_iu(mm_val: float) -> int:
    return pcbnew.FromMM(float(mm_val))


def _iu_to_mm(iu_val: int) -> float:
    return pcbnew.ToMM(int(iu_val))


def route_board_with_pcbnew(
    pcb_path: str,
    dsn_out_path: str = "",
    grid_mm: float = 0.25,
    sig_width_mm: float = 0.18,
    pwr_width_mm: float = 0.32,
    clearance_mm: float = 0.16,
    via_size_mm: float = 0.55,
    via_drill_mm: float = 0.30,
) -> Dict[str, object]:
    t0 = time.time()
    board = pcbnew.LoadBoard(pcb_path)

    if dsn_out_path:
        try:
            pcbnew.ExportSpecctraDSN(board, dsn_out_path)
        except Exception:
            pass

    # 1. 清理先前未锁定的信号/电源走线与非板边自动换层过孔（严禁触碰 locked 走线与 GND 屏蔽过孔）
    bbox_iu = board.GetBoardEdgesBoundingBox()
    bx0 = _iu_to_mm(bbox_iu.GetLeft())
    by0 = _iu_to_mm(bbox_iu.GetTop())
    bx1 = _iu_to_mm(bbox_iu.GetRight())
    by1 = _iu_to_mm(bbox_iu.GetBottom())
    if bx1 - bx0 < 10.0 or by1 - by0 < 10.0:
        bx0, by0, bx1, by1 = 50.0, 30.0, 110.0, 72.0

    to_remove = []
    for trk in list(board.GetTracks()):
        if trk.IsLocked():
            continue
        net_name = trk.GetNetname()
        if isinstance(trk, pcbnew.PCB_VIA):
            # 保留板边 2.4mm 内的法拉第笼 GND 过孔环，移除内部旧自动换层过孔以便重布
            pos = trk.GetPosition()
            vx, vy = _iu_to_mm(pos.x), _iu_to_mm(pos.y)
            near_edge = (vx - bx0 < 2.5) or (bx1 - vx < 2.5) or (vy - by0 < 2.5) or (by1 - vy < 2.5)
            if net_name == "GND" and near_edge:
                continue
        to_remove.append(trk)

    for item in to_remove:
        board.Remove(item)

    # 2. 建立双层网格 (Layer 0 = F.Cu, Layer 1 = B.Cu)
    margin = 1.0
    gx0 = bx0 + margin
    gy0 = by0 + margin
    gx1 = bx1 - margin
    gy1 = by1 - margin
    nx = max(20, int(math.floor((gx1 - gx0) / grid_mm)) + 1)
    ny = max(20, int(math.floor((gy1 - gy0) / grid_mm)) + 1)

    def world_to_grid(wx: float, wy: float) -> Tuple[int, int]:
        ix = max(0, min(nx - 1, int(round((wx - gx0) / grid_mm))))
        iy = max(0, min(ny - 1, int(round((wy - gy0) / grid_mm))))
        return ix, iy

    def grid_to_world(ix: int, iy: int) -> Tuple[float, float]:
        return gx0 + ix * grid_mm, gy0 + iy * grid_mm

    # occ[layer][ix * ny + iy] = 占用该格的 net_code (-1 表示绝对障碍，0 表示空闲，>0 表示归属某 net)
    total_cells = nx * ny
    occ = [[0] * total_cells, [0] * total_cells]
    # via_forbidden[ix * ny + iy] = True 表示此处位于 SMD 焊盘安全区内，禁止打过孔造成焊盘短路
    via_forbidden = [False] * total_cells

    def mark_box(layer_idx: int, x_min: float, y_min: float, x_max: float, y_max: float, net_code: int, forbid_via: bool = False):
        ix0 = max(0, int(math.ceil((x_min - gx0 - 1e-6) / grid_mm)))
        ix1 = min(nx - 1, int(math.floor((x_max - gx0 + 1e-6) / grid_mm)))
        iy0 = max(0, int(math.ceil((y_min - gy0 - 1e-6) / grid_mm)))
        iy1 = min(ny - 1, int(math.floor((y_max - gy0 + 1e-6) / grid_mm)))
        layer_arr = occ[layer_idx]
        for ix in range(ix0, ix1 + 1):
            base = ix * ny
            for iy in range(iy0, iy1 + 1):
                idx = base + iy
                cur = layer_arr[idx]
                if cur == 0:
                    layer_arr[idx] = net_code
                elif cur != net_code:
                    layer_arr[idx] = -1  # 不同网络禁区重叠处标记为绝对不可通行
                if forbid_via:
                    via_forbidden[idx] = True

    # 标记保留的板边过孔与锁定走线（精确匹配 JLCPCB 5mil=0.127mm 安全间距并为 0.5mm 密脚留出充裕扇出走廊）
    pad_inflate = clearance_mm + max(sig_width_mm, pwr_width_mm) * 0.5 + 0.018
    via_radius = via_size_mm * 0.5 + clearance_mm + sig_width_mm * 0.5

    for trk in board.GetTracks():
        nc = trk.GetNetCode() or -1
        pos_bb = trk.GetBoundingBox()
        x0 = _iu_to_mm(pos_bb.GetLeft()) - clearance_mm
        y0 = _iu_to_mm(pos_bb.GetTop()) - clearance_mm
        x1 = _iu_to_mm(pos_bb.GetRight()) + clearance_mm
        y1 = _iu_to_mm(pos_bb.GetBottom()) + clearance_mm
        if trk.IsOnLayer(pcbnew.F_Cu):
            mark_box(0, x0, y0, x1, y1, nc, forbid_via=True)
        if trk.IsOnLayer(pcbnew.B_Cu):
            mark_box(1, x0, y0, x1, y1, nc, forbid_via=True)

    # 3. 提取所有真实封装焊盘并标记精确障碍区
    nets_pads: Dict[int, List[Dict[str, object]]] = {}
    net_names: Dict[int, str] = {}
    gnd_net_code = 0

    for fp in board.GetFootprints():
        ref = fp.GetReference()
        for pad in fp.Pads():
            nc = pad.GetNetCode()
            nname = pad.GetNetname()
            if nname == "GND":
                gnd_net_code = nc
            pos = pad.GetPosition()
            px, py = _iu_to_mm(pos.x), _iu_to_mm(pos.y)
            pbb = pad.GetBoundingBox()
            x0 = _iu_to_mm(pbb.GetLeft()) - pad_inflate
            y0 = _iu_to_mm(pbb.GetTop()) - pad_inflate
            x1 = _iu_to_mm(pbb.GetRight()) + pad_inflate
            y1 = _iu_to_mm(pbb.GetBottom()) + pad_inflate

            on_f = pad.IsOnLayer(pcbnew.F_Cu)
            on_b = pad.IsOnLayer(pcbnew.B_Cu)
            mark_nc = nc if nc > 0 else -1
            # 稍微扩大禁止打孔半径，防止过孔外环擦碰相邻 SMD 焊盘
            vf_margin = via_size_mm * 0.5 + clearance_mm - pad_inflate + 0.04
            if on_f:
                mark_box(0, x0, y0, x1, y1, mark_nc, forbid_via=True)
                if vf_margin > 0:
                    ix0 = max(0, int(math.floor((x0 - vf_margin - gx0) / grid_mm)))
                    ix1 = min(nx - 1, int(math.ceil((x1 + vf_margin - gx0) / grid_mm)))
                    iy0 = max(0, int(math.floor((y0 - vf_margin - gy0) / grid_mm)))
                    iy1 = min(ny - 1, int(math.ceil((y1 + vf_margin - gy0) / grid_mm)))
                    for ix in range(ix0, ix1 + 1):
                        base = ix * ny
                        for iy in range(iy0, iy1 + 1):
                            via_forbidden[base + iy] = True
            if on_b:
                mark_box(1, x0, y0, x1, y1, mark_nc, forbid_via=True)
            # NPTH 机械安装孔在双面均不可穿过
            if not on_f and not on_b and pad.GetDrillSize().x > 0:
                mark_box(0, x0, y0, x1, y1, -1, forbid_via=True)
                mark_box(1, x0, y0, x1, y1, -1, forbid_via=True)

            if nc > 0 and nname and nname != "GND":
                net_names[nc] = nname
                nets_pads.setdefault(nc, []).append({
                    "ref": ref,
                    "pad_num": pad.GetNumber(),
                    "x": px,
                    "y": py,
                    "bx0": _iu_to_mm(pbb.GetLeft()),
                    "by0": _iu_to_mm(pbb.GetTop()),
                    "bx1": _iu_to_mm(pbb.GetRight()),
                    "by1": _iu_to_mm(pbb.GetBottom()),
                    "on_f": on_f,
                    "on_b": on_b,
                })
            elif nname == "GND" and on_f and not on_b:
                nets_pads.setdefault(-999, []).append({
                    "ref": ref,
                    "pad_num": pad.GetNumber(),
                    "x": px,
                    "y": py,
                    "bx0": _iu_to_mm(pbb.GetLeft()),
                    "by0": _iu_to_mm(pbb.GetTop()),
                    "bx1": _iu_to_mm(pbb.GetRight()),
                    "by1": _iu_to_mm(pbb.GetBottom()),
                    "on_f": True,
                    "on_b": False,
                    "nc": nc,
                })

    # 4. 为每个待布线网络构建最小生成树 (Prim's MST) 点对，并按距离从短到长排序（短线先行避免长线封堵密脚）
    route_tasks: List[Tuple[float, int, Dict[str, object], Dict[str, object]]] = []
    for nc, plist in nets_pads.items():
        if nc < 0 or len(plist) < 2:
            continue
        # 去重完全重合的同网络焊盘（例如 USB-C 对称并联的 A4/B9 VBUS 极近焊盘仍需连通）
        connected = [0]
        remaining = set(range(1, len(plist)))
        while remaining:
            best_d = 1e9
            best_u, best_v = 0, 0
            for u in connected:
                pu = plist[u]
                for v in remaining:
                    pv = plist[v]
                    d = abs(pu["x"] - pv["x"]) + abs(pu["y"] - pv["y"])
                    if d < best_d:
                        best_d = d
                        best_u, best_v = u, v
            connected.append(best_v)
            remaining.remove(best_v)
            route_tasks.append((best_d, nc, plist[best_u], plist[best_v]))

    route_tasks.sort(key=lambda item: item[0])

    def find_escape_cells(pad_info: Dict[str, object], nc: int) -> List[Tuple[int, int, int]]:
        """收集焊盘铜皮包络内及长轴端头全部合法出发网格点 (layer, ix, iy)，支持长条密脚双向扇出"""
        ix0, iy0 = world_to_grid(float(pad_info["x"]), float(pad_info["y"]))
        layers = []
        if pad_info["on_f"]:
            layers.append(0)
        if pad_info["on_b"]:
            layers.append(1)
        if not layers:
            layers = [0]

        candidates = []
        seen = set()
        bx0 = float(pad_info.get("bx0", pad_info["x"])) - grid_mm * 0.65
        by0 = float(pad_info.get("by0", pad_info["y"])) - grid_mm * 0.65
        bx1 = float(pad_info.get("bx1", pad_info["x"])) + grid_mm * 0.65
        by1 = float(pad_info.get("by1", pad_info["y"])) + grid_mm * 0.65
        c_ix0 = max(0, int(math.floor((bx0 - gx0) / grid_mm)))
        c_ix1 = min(nx - 1, int(math.ceil((bx1 - gx0) / grid_mm)))
        c_iy0 = max(0, int(math.floor((by0 - gy0) / grid_mm)))
        c_iy1 = min(ny - 1, int(math.ceil((by1 - gy0) / grid_mm)))

        for ix in range(c_ix0, c_ix1 + 1):
            for iy in range(c_iy0, c_iy1 + 1):
                cidx = ix * ny + iy
                for lyr in layers:
                    val = occ[lyr][cidx]
                    if val == 0 or val == nc:
                        key = (lyr, ix, iy)
                        if key not in seen:
                            seen.add(key)
                            candidates.append(key)

        if not candidates:
            for r in range(0, 6):
                for dx in range(-r, r + 1):
                    for dy in range(-r, r + 1):
                        if max(abs(dx), abs(dy)) != r:
                            continue
                        ix, iy = ix0 + dx, iy0 + dy
                        if 0 <= ix < nx and 0 <= iy < ny:
                            cidx = ix * ny + iy
                            for lyr in layers:
                                val = occ[lyr][cidx]
                                if val == 0 or val == nc:
                                    candidates.append((lyr, ix, iy))
                if candidates:
                    break
        if not candidates:
            candidates.append((layers[0], ix0, iy0))
        return candidates

    def astar_search(
        starts: List[Tuple[int, int, int]],
        goals_set: Set[Tuple[int, int, int]],
        goal_xy: Tuple[int, int],
        nc: int,
    ) -> Optional[List[Tuple[int, int, int]]]:
        gx_t, gy_t = goal_xy
        open_heap = []
        g_score: Dict[Tuple[int, int, int], float] = {}
        came_from: Dict[Tuple[int, int, int], Tuple[int, int, int]] = {}

        for st in starts:
            g_score[st] = 0.0
            h = abs(st[1] - gx_t) + abs(st[2] - gy_t)
            heapq.heappush(open_heap, (h, 0.0, st))

        # 4 正交方向 + 换层过孔
        dirs = ((1, 0), (-1, 0), (0, 1), (0, -1))
        max_expansions = 220000
        expansions = 0

        while open_heap and expansions < max_expansions:
            _, cur_g, cur = heapq.heappop(open_heap)
            if cur in goals_set:
                path = [cur]
                while cur in came_from:
                    cur = came_from[cur]
                    path.append(cur)
                path.reverse()
                return path

            if cur_g > g_score.get(cur, 1e18) + 1e-6:
                continue
            expansions += 1

            lyr, ix, iy = cur
            occ_lyr = occ[lyr]

            # 平面四邻域扩展 (F.Cu 偏好水平 dx!=0, B.Cu 偏好垂直 dy!=0，极大减少同层交叉死锁)
            for dx, dy in dirs:
                nix, niy = ix + dx, iy + dy
                if not (0 <= nix < nx and 0 <= niy < ny):
                    continue
                cidx = nix * ny + niy
                cell_v = occ_lyr[cidx]
                if cell_v != 0 and cell_v != nc and (lyr, nix, niy) not in goals_set:
                    continue
                dir_penalty = 0.0
                if lyr == 0 and dy != 0:
                    dir_penalty = 0.28
                elif lyr == 1 and dx != 0:
                    dir_penalty = 0.28
                # 拐弯惩罚使走线笔直整洁
                prev = came_from.get(cur)
                turn_penalty = 0.0
                if prev and prev[0] == lyr:
                    pdx, pdy = ix - prev[1], iy - prev[2]
                    if (pdx, pdy) != (dx, dy):
                        turn_penalty = 0.45
                step_cost = (0.35 if cell_v == nc else 1.0) + dir_penalty + turn_penalty
                ng = cur_g + step_cost
                nxt = (lyr, nix, niy)
                if ng + 1e-6 < g_score.get(nxt, 1e18):
                    g_score[nxt] = ng
                    came_from[nxt] = cur
                    h = abs(nix - gx_t) + abs(niy - gy_t)
                    heapq.heappush(open_heap, (ng + h * 1.05, ng, nxt))

            # 过孔换层扩展 (F.Cu <-> B.Cu)
            cur_cidx = ix * ny + iy
            if not via_forbidden[cur_cidx]:
                other_lyr = 1 - lyr
                # 检查过孔周围 1 格半径在两层是否均不触碰异网障碍
                via_ok = True
                r_cells = max(1, int(math.ceil((via_size_mm * 0.5 + clearance_mm) / grid_mm)))
                for vdx in range(-r_cells, r_cells + 1):
                    if not via_ok:
                        break
                    for vdy in range(-r_cells, r_cells + 1):
                        vix, viy = ix + vdx, iy + vdy
                        if not (0 <= vix < nx and 0 <= viy < ny):
                            via_ok = False
                            break
                        vc = vix * ny + viy
                        v0, v1 = occ[0][vc], occ[1][vc]
                        if (v0 != 0 and v0 != nc) or (v1 != 0 and v1 != nc):
                            via_ok = False
                            break
                if via_ok:
                    ng = cur_g + 9.5
                    nxt = (other_lyr, ix, iy)
                    if ng + 1e-6 < g_score.get(nxt, 1e18):
                        g_score[nxt] = ng
                        came_from[nxt] = cur
                        h = abs(ix - gx_t) + abs(iy - gy_t)
                        heapq.heappush(open_heap, (ng + h * 1.05, ng, nxt))

        return None

    def emit_pcb_track(lyr_idx: int, x0: float, y0: float, x1: float, y1: float, width_mm: float, nc: int):
        if abs(x0 - x1) < 1e-4 and abs(y0 - y1) < 1e-4:
            return
        trk = pcbnew.PCB_TRACK(board)
        trk.SetStart(pcbnew.VECTOR2I(_mm_to_iu(x0), _mm_to_iu(y0)))
        trk.SetEnd(pcbnew.VECTOR2I(_mm_to_iu(x1), _mm_to_iu(y1)))
        trk.SetWidth(_mm_to_iu(width_mm))
        trk.SetLayer(pcbnew.F_Cu if lyr_idx == 0 else pcbnew.B_Cu)
        trk.SetNetCode(nc)
        board.Add(trk)

    def emit_pcb_via(x: float, y: float, nc: int):
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(pcbnew.VECTOR2I(_mm_to_iu(x), _mm_to_iu(y)))
        via.SetWidth(_mm_to_iu(via_size_mm))
        via.SetDrill(_mm_to_iu(via_drill_mm))
        via.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        via.SetNetCode(nc)
        board.Add(via)

    def mark_track_env(lyr_idx: int, x0: float, y0: float, x1: float, y1: float, width_mm: float, nc: int):
        if abs(x0 - x1) < 1e-4 and abs(y0 - y1) < 1e-4:
            return
        half_env = width_mm * 0.5 + clearance_mm + max(sig_width_mm, pwr_width_mm) * 0.5 + 0.018
        mark_box(
            lyr_idx,
            min(x0, x1) - half_env,
            min(y0, y1) - half_env,
            max(x0, x1) + half_env,
            max(y0, y1) + half_env,
            nc,
            forbid_via=True,
        )

    def mark_via_env(x: float, y: float, nc: int):
        vr = via_size_mm * 0.5 + clearance_mm + sig_width_mm * 0.5 + 0.02
        mark_box(0, x - vr, y - vr, x + vr, y + vr, nc, forbid_via=True)
        mark_box(1, x - vr, y - vr, x + vr, y + vr, nc, forbid_via=True)

    def add_track_segment(lyr_idx: int, x0: float, y0: float, x1: float, y1: float, width_mm: float, nc: int):
        emit_pcb_track(lyr_idx, x0, y0, x1, y1, width_mm, nc)
        mark_track_env(lyr_idx, x0, y0, x1, y1, width_mm, nc)

    def add_via(x: float, y: float, nc: int):
        emit_pcb_via(x, y, nc)
        mark_via_env(x, y, nc)

    # 先为全部顶层 SMD GND 焊盘就近补打伴随接地过孔（正交方向优先，直连底层完整 GND 平面，防止后续密脚信号线围死 GND 焊盘）
    gnd_vias_added = 0
    if gnd_net_code > 0:
        r_v = max(1, int(math.ceil((via_size_mm * 0.5 + clearance_mm) / grid_mm)))
        for gp in nets_pads.get(-999, []):
            esc_cells = find_escape_cells(gp, gnd_net_code)[:5]
            placed_gnd_via = False
            for rad in range(3, 13):
                if placed_gnd_via:
                    break
                cand_offsets = []
                for dx in range(-rad, rad + 1):
                    for dy in range(-rad, rad + 1):
                        if max(abs(dx), abs(dy)) == rad:
                            cand_offsets.append((0 if (dx == 0 or dy == 0) else 1, abs(dx) + abs(dy), dx, dy))
                cand_offsets.sort()
                for _, e_ix, e_iy in esc_cells:
                    if placed_gnd_via:
                        break
                    for _, _, dx, dy in cand_offsets:
                        tix, tiy = e_ix + dx, e_iy + dy
                        if not (r_v <= tix < nx - r_v and r_v <= tiy < ny - r_v):
                            continue
                        tc = tix * ny + tiy
                        if via_forbidden[tc]:
                            continue
                        ok_v = True
                        for vdx in range(-r_v, r_v + 1):
                            if not ok_v:
                                break
                            for vdy in range(-r_v, r_v + 1):
                                vc = (tix + vdx) * ny + (tiy + vdy)
                                if occ[0][vc] not in (0, gnd_net_code) or occ[1][vc] not in (0, gnd_net_code):
                                    ok_v = False
                                    break
                        if not ok_v:
                            continue
                        steps = max(abs(dx), abs(dy))
                        for s in range(1, steps + 1):
                            six = e_ix + int(round(dx * s / steps))
                            siy = e_iy + int(round(dy * s / steps))
                            sc = six * ny + siy
                            if occ[0][sc] not in (0, gnd_net_code):
                                ok_v = False
                                break
                        if ok_v:
                            ewx, ewy = grid_to_world(e_ix, e_iy)
                            vwx, vwy = grid_to_world(tix, tiy)
                            add_via(vwx, vwy, gnd_net_code)
                            add_track_segment(0, float(gp["x"]), float(gp["y"]), ewx, ewy, sig_width_mm, gnd_net_code)
                            add_track_segment(0, ewx, ewy, vwx, vwy, sig_width_mm, gnd_net_code)
                            placed_gnd_via = True
                            gnd_vias_added += 1
                            break

    # 保存焊盘、伴随地孔与板框基础障碍快照，执行最多 4 轮多优先级拆线重布 (Rip-up & Priority Re-order)
    base_occ0 = occ[0][:]
    base_occ1 = occ[1][:]
    base_via_forb = via_forbidden[:]

    order = list(range(len(route_tasks)))
    best_result = None

    for _pass in range(4):
        occ[0][:] = base_occ0
        occ[1][:] = base_occ1
        via_forbidden[:] = base_via_forb

        cur_tracks = []
        cur_vias = []
        cur_failed_indices = []
        cur_failed_names = []
        cur_routed = 0

        def _rec_seg(lyr_idx: int, x0: float, y0: float, x1: float, y1: float, width_mm: float, nc: int):
            if abs(x0 - x1) < 1e-4 and abs(y0 - y1) < 1e-4:
                return
            cur_tracks.append((lyr_idx, x0, y0, x1, y1, width_mm, nc))
            mark_track_env(lyr_idx, x0, y0, x1, y1, width_mm, nc)

        def _rec_via(x: float, y: float, nc: int):
            cur_vias.append((x, y, nc))
            mark_via_env(x, y, nc)

        for tidx in order:
            _, nc, pad_u, pad_v = route_tasks[tidx]
            nname = net_names.get(nc, "")
            is_pwr = nname in ("+3V3", "VIN_5V", "VCC", "+5V", "VBAT")
            w_mm = pwr_width_mm if is_pwr else sig_width_mm

            starts = find_escape_cells(pad_u, nc)
            goals = find_escape_cells(pad_v, nc)
            goals_set = set(goals)
            goal_xy = (goals[0][1], goals[0][2])

            path = astar_search(starts, goals_set, goal_xy, nc)
            if not path:
                cur_failed_indices.append(tidx)
                cur_failed_names.append(f"{nname}({pad_u['ref']}.{pad_u['pad_num']}->{pad_v['ref']}.{pad_v['pad_num']})")
                continue

            cur_routed += 1
            st_lyr, st_ix, st_iy = path[0]
            st_wx, st_wy = grid_to_world(st_ix, st_iy)
            _rec_seg(st_lyr, float(pad_u["x"]), float(pad_u["y"]), st_wx, st_wy, w_mm, nc)

            seg_start = path[0]
            for k in range(1, len(path)):
                prev_n = path[k - 1]
                cur_n = path[k]
                if cur_n[0] != prev_n[0]:
                    x_s, y_s = grid_to_world(seg_start[1], seg_start[2])
                    x_e, y_e = grid_to_world(prev_n[1], prev_n[2])
                    _rec_seg(seg_start[0], x_s, y_s, x_e, y_e, w_mm, nc)
                    _rec_via(x_e, y_e, nc)
                    seg_start = cur_n
                else:
                    dx1, dy1 = prev_n[1] - seg_start[1], prev_n[2] - seg_start[2]
                    dx2, dy2 = cur_n[1] - prev_n[1], cur_n[2] - prev_n[2]
                    if (dx1 != 0 or dy1 != 0) and (dx1 * dy2 != dy1 * dx2):
                        x_s, y_s = grid_to_world(seg_start[1], seg_start[2])
                        x_e, y_e = grid_to_world(prev_n[1], prev_n[2])
                        _rec_seg(seg_start[0], x_s, y_s, x_e, y_e, w_mm, nc)
                        seg_start = prev_n

            end_n = path[-1]
            x_s, y_s = grid_to_world(seg_start[1], seg_start[2])
            x_e, y_e = grid_to_world(end_n[1], end_n[2])
            _rec_seg(end_n[0], x_s, y_s, x_e, y_e, w_mm, nc)
            _rec_seg(end_n[0], x_e, y_e, float(pad_v["x"]), float(pad_v["y"]), w_mm, nc)

        if best_result is None or len(cur_failed_names) < len(best_result["failed_pairs"]):
            best_result = {
                "routed_pairs": cur_routed,
                "failed_pairs": cur_failed_names,
                "tracks": cur_tracks,
                "vias": cur_vias,
                "occ0": occ[0][:],
                "occ1": occ[1][:],
                "via_forb": via_forbidden[:],
            }

        if not cur_failed_indices:
            break
        # 将被封堵的网络提升至队列最前端优先扇出
        failed_set = set(cur_failed_indices)
        order = cur_failed_indices + [i for i in order if i not in failed_set]

    routed_pairs = best_result["routed_pairs"] if best_result else 0
    failed_pairs = best_result["failed_pairs"] if best_result else []
    if best_result:
        occ[0][:] = best_result["occ0"]
        occ[1][:] = best_result["occ1"]
        via_forbidden[:] = best_result["via_forb"]
        for t_args in best_result["tracks"]:
            emit_pcb_track(*t_args)
        for v_args in best_result["vias"]:
            emit_pcb_via(*v_args)

    pcbnew.SaveBoard(pcb_path, board)
    return {
        "success": True,
        "total_pairs": len(route_tasks),
        "routed_pairs": routed_pairs,
        "failed_pairs": failed_pairs,
        "gnd_stitch_vias": gnd_vias_added,
        "elapsed_sec": round(time.time() - t0, 2),
    }


if __name__ == "__main__":
    cfg = json.loads(sys.argv[1])
    out = route_board_with_pcbnew(**cfg)
    print("ROUTER_JSON=" + json.dumps(out, ensure_ascii=False))
