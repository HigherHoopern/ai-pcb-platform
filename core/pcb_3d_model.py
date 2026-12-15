"""PCB 3D 模型转换与导出工具模块。

将嘉立创 EDA 专业版导出的 OBJ+MTL 压缩包无损转换为轻量、高性能的二进制 glTF 2.0 (`.glb`)，
与 KiCad 10 原生 `kicad-cli pcb export glb` 统一输出格式，供前端 Three.js 360° 交互式 3D 查看器直接渲染。
"""
from __future__ import annotations

import io
import json
import math
import os
import struct
import time
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


def _srgb_to_linear(c: float) -> float:
    c = max(0.0, min(1.0, float(c)))
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def _parse_mtl(mtl_text: str) -> Dict[str, Dict[str, Any]]:
    """解析 EasyEDA Pro 导出的 MTL 材质表并推导 PBR 金属度/粗糙度参数。"""
    materials: Dict[str, Dict[str, Any]] = {}
    cur_name: Optional[str] = None
    cur: Dict[str, Any] = {}

    def _flush() -> None:
        if not cur_name:
            return
        kd = cur.get("kd", [0.72, 0.72, 0.72])
        ks = cur.get("ks", [0.25, 0.25, 0.25])
        alpha = float(cur.get("d", 1.0))

        kd_lum = 0.2126 * kd[0] + 0.7152 * kd[1] + 0.0722 * kd[2]
        ks_lum = 0.2126 * ks[0] + 0.7152 * ks[1] + 0.0722 * ks[2]
        max_c = max(kd)
        min_c = min(kd)
        sat = (max_c - min_c) / max(max_c, 1e-5)

        # 区分金属焊盘/镀金/镀锡引脚 vs 阻焊层 vs 丝印/IC塑封
        is_gold_or_copper = (
            kd[0] > 0.45 and kd[1] > 0.30 and kd[2] < 0.25 and ks_lum > 0.18
        )
        # 纯白 (min(kd) > 0.92) 为白色丝印或白色连接器塑壳，不当作金属银处理
        is_pure_white = min(kd) > 0.92
        is_silver_metal = (
            not is_pure_white and sat < 0.14 and kd_lum > 0.45 and ks_lum > 0.30
        )
        if is_gold_or_copper:
            metallic = 0.78
            roughness = 0.28
        elif is_silver_metal:
            metallic = 0.72
            roughness = 0.30
        elif is_pure_white:
            metallic = 0.04
            roughness = 0.55
        elif kd_lum < 0.12:
            # 黑色 IC 塑封 / 深色连接器本体：略提亮暗部避免全黑死块
            kd = [max(0.06, c) for c in kd]
            metallic = 0.06
            roughness = 0.58
        elif sat > 0.25 and ks_lum > 0.12:
            # 蓝/绿/红阻焊油墨：缎面微反光
            metallic = 0.08
            roughness = 0.40
        else:
            # 白色丝印 / 陶瓷电容本体 / 绝缘壳体
            metallic = 0.04
            roughness = 0.52

        pbr: Dict[str, Any] = {
            "baseColorFactor": [
                round(_srgb_to_linear(kd[0]), 5),
                round(_srgb_to_linear(kd[1]), 5),
                round(_srgb_to_linear(kd[2]), 5),
                round(max(0.05, min(1.0, alpha)), 4),
            ],
            "metallicFactor": metallic,
            "roughnessFactor": roughness,
        }
        mat_def: Dict[str, Any] = {
            "name": cur_name,
            "pbrMetallicRoughness": pbr,
            "doubleSided": True,
        }
        if alpha < 0.99:
            mat_def["alphaMode"] = "BLEND"
        materials[cur_name] = mat_def

    for raw_line in mtl_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        cmd = parts[0].lower()
        if cmd == "newmtl" and len(parts) >= 2:
            _flush()
            cur_name = parts[1]
            cur = {}
        elif cmd == "endmtl":
            _flush()
            cur_name = None
            cur = {}
        elif cmd == "kd" and len(parts) >= 4:
            try:
                cur["kd"] = [float(parts[1]), float(parts[2]), float(parts[3])]
            except ValueError:
                pass
        elif cmd == "ks" and len(parts) >= 4:
            try:
                cur["ks"] = [float(parts[1]), float(parts[2]), float(parts[3])]
            except ValueError:
                pass
        elif cmd == "d" and len(parts) >= 2:
            try:
                cur["d"] = float(parts[1])
            except ValueError:
                pass
        elif cmd == "tr" and len(parts) >= 2:
            try:
                cur["d"] = 1.0 - float(parts[1])
            except ValueError:
                pass
    _flush()
    return materials


def _pad4(data: bytes, pad_byte: bytes = b"\x00") -> bytes:
    rem = len(data) % 4
    return data if rem == 0 else data + pad_byte * (4 - rem)


def convert_obj_mtl_to_glb(
    obj_text: str,
    mtl_text: str,
    glb_out_path: str,
    convert_z_up_to_y_up: bool = True,
) -> Dict[str, Any]:
    """将 OBJ + MTL 文本按材质合并图元并转换为标准 glTF 2.0 Binary (`.glb`)。

    特点：
    - 相同材质的三角形自动合并为单一 Primitive，大幅降低 WebGL Draw Call（30~40 次以内）。
    - 自动归一化 EasyEDA 非单位法线 `vn`，对退化法线回退至三角形面法线，避免光照发黑或过曝。
    - 自动居中至原点并旋转为 glTF 标准 Y-up 坐标系（PCB 顶面朝 +Y、底面朝 -Y），
      与 KiCad 10 `export glb` 视角方向保持一致。
    """
    t0 = time.time()
    mat_map = _parse_mtl(mtl_text or "")

    verts: List[Tuple[float, float, float]] = []
    norms: List[Tuple[float, float, float]] = []
    # mat_name -> list of (v0, vn0, v1, vn1, v2, vn2) 0-based indices (-1 if missing normal)
    mat_tris: Dict[str, List[Tuple[int, int, int, int, int, int]]] = {}
    cur_mat = "__default__"
    cur_bucket = mat_tris.setdefault(cur_mat, [])

    def _parse_vert_tok(tok: str, v_count: int, vn_count: int) -> Tuple[int, int]:
        if "/" not in tok:
            vi = int(tok)
            vi = vi - 1 if vi > 0 else v_count + vi
            return vi, -1
        parts = tok.split("/")
        vi = int(parts[0])
        vi = vi - 1 if vi > 0 else v_count + vi
        vni = -1
        if len(parts) >= 3 and parts[2]:
            ni = int(parts[2])
            vni = ni - 1 if ni > 0 else vn_count + ni
        return vi, vni

    for line in obj_text.splitlines():
        if not line:
            continue
        c0 = line[0]
        if c0 == "v":
            if line.startswith("v "):
                parts = line.split()
                if len(parts) >= 4:
                    verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            elif line.startswith("vn "):
                parts = line.split()
                if len(parts) >= 4:
                    norms.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif c0 == "f" and line.startswith("f "):
            parts = line.split()
            n_pts = len(parts) - 1
            if n_pts < 3:
                continue
            vc = len(verts)
            vnc = len(norms)
            if n_pts == 3:
                v0, n0 = _parse_vert_tok(parts[1], vc, vnc)
                v1, n1 = _parse_vert_tok(parts[2], vc, vnc)
                v2, n2 = _parse_vert_tok(parts[3], vc, vnc)
                cur_bucket.append((v0, n0, v1, n1, v2, n2))
            else:
                # 扇形三角化（兼容多边形面）
                v0, n0 = _parse_vert_tok(parts[1], vc, vnc)
                prev_v, prev_n = _parse_vert_tok(parts[2], vc, vnc)
                for k in range(3, n_pts + 1):
                    vk, nk = _parse_vert_tok(parts[k], vc, vnc)
                    cur_bucket.append((v0, n0, prev_v, prev_n, vk, nk))
                    prev_v, prev_n = vk, nk
        elif c0 == "u" and line.startswith("usemtl "):
            mname = line[7:].strip() or "__default__"
            if mname != cur_mat:
                cur_mat = mname
                cur_bucket = mat_tris.setdefault(cur_mat, [])

    if not verts:
        return {"success": False, "error": "OBJ 模型中未解析到有效顶点"}

    v_arr = np.asarray(verts, dtype=np.float32)
    # 居中到原点（以包围盒中心为准，避免 PCB 偏离旋转中心）
    v_min = v_arr.min(axis=0)
    v_max = v_arr.max(axis=0)
    v_center = (v_min + v_max) * np.float32(0.5)
    v_arr = v_arr - v_center

    if convert_z_up_to_y_up:
        # 右手系 -90° 绕 X 轴旋转: (x, y, z) -> (x, z, -y)
        # 使 PCB 顶面 (+Z) 朝上 (+Y)、底面 (-Z) 朝下 (-Y)、水平方向保持 +X 向右
        v_rot = np.empty_like(v_arr)
        v_rot[:, 0] = v_arr[:, 0]
        v_rot[:, 1] = v_arr[:, 2]
        v_rot[:, 2] = -v_arr[:, 1]
        v_arr = v_rot

    if norms:
        n_arr = np.asarray(norms, dtype=np.float32)
        if convert_z_up_to_y_up:
            n_rot = np.empty_like(n_arr)
            n_rot[:, 0] = n_arr[:, 0]
            n_rot[:, 1] = n_arr[:, 2]
            n_rot[:, 2] = -n_arr[:, 1]
            n_arr = n_rot
        lens = np.linalg.norm(n_arr, axis=1, keepdims=True)
        valid_n = lens[:, 0] > 1e-8
        n_arr[valid_n] /= lens[valid_n]
        n_arr[~valid_n] = np.array([0.0, 1.0, 0.0], dtype=np.float32)
    else:
        n_arr = np.zeros((0, 3), dtype=np.float32)

    gltf_materials: List[Dict[str, Any]] = []
    primitives: List[Dict[str, Any]] = []
    buffer_views: List[Dict[str, Any]] = []
    accessors: List[Dict[str, Any]] = []
    bin_chunks: List[bytes] = []
    bin_offset = 0

    def _append_bin(raw: bytes, target: int) -> int:
        nonlocal bin_offset
        padded = _pad4(raw, b"\x00")
        bv_idx = len(buffer_views)
        buffer_views.append({
            "buffer": 0,
            "byteOffset": bin_offset,
            "byteLength": len(raw),
            "target": target,
        })
        bin_chunks.append(padded)
        bin_offset += len(padded)
        return bv_idx

    total_tris = 0
    total_unique_verts = 0
    v_total = len(v_arr)
    n_total = len(n_arr)

    for mname, tris in mat_tris.items():
        if not tris:
            continue
        tri_np = np.asarray(tris, dtype=np.int64)  # (T, 6): v0,n0,v1,n1,v2,n2
        # 过滤越界索引
        v_cols = tri_np[:, [0, 2, 4]]
        ok_mask = (v_cols >= 0).all(axis=1) & (v_cols < v_total).all(axis=1)
        tri_np = tri_np[ok_mask]
        if len(tri_np) == 0:
            continue

        t_count = len(tri_np)
        total_tris += t_count

        vi_flat = tri_np[:, [0, 2, 4]].reshape(-1)
        ni_flat = tri_np[:, [1, 3, 5]].reshape(-1)

        has_valid_normals = (
            n_total > 0
            and bool((ni_flat >= 0).all())
            and bool((ni_flat < n_total).all())
        )

        if has_valid_normals:
            # 用 64-bit 组合键对 (v_idx, vn_idx) 去重生成索引几何
            keys = (vi_flat.astype(np.int64) << 32) | (ni_flat.astype(np.int64) & 0xFFFFFFFF)
            uniq_keys, inv_idx = np.unique(keys, return_inverse=True)
            u_vi = (uniq_keys >> 32).astype(np.int64)
            u_ni = (uniq_keys & 0xFFFFFFFF).astype(np.int64)
            pos_out = np.ascontiguousarray(v_arr[u_vi], dtype=np.float32)
            nrm_out = np.ascontiguousarray(n_arr[u_ni], dtype=np.float32)
            idx_out = np.ascontiguousarray(inv_idx, dtype=np.uint32)
        else:
            # 回退：直接按面法线展开
            p0 = v_arr[tri_np[:, 0]]
            p1 = v_arr[tri_np[:, 2]]
            p2 = v_arr[tri_np[:, 4]]
            fn = np.cross(p1 - p0, p2 - p0)
            fl = np.linalg.norm(fn, axis=1, keepdims=True)
            ok_f = fl[:, 0] > 1e-8
            fn[ok_f] /= fl[ok_f]
            fn[~ok_f] = np.array([0.0, 1.0, 0.0], dtype=np.float32)
            pos_out = np.ascontiguousarray(v_arr[vi_flat], dtype=np.float32)
            nrm_out = np.ascontiguousarray(np.repeat(fn, 3, axis=0), dtype=np.float32)
            idx_out = np.arange(len(pos_out), dtype=np.uint32)

        n_verts_m = len(pos_out)
        total_unique_verts += n_verts_m

        # 若顶点数 < 65535，使用 uint16 索引体积减半
        if n_verts_m < 65535:
            idx_arr = idx_out.astype(np.uint16)
            idx_comp_type = 5123  # UNSIGNED_SHORT
        else:
            idx_arr = idx_out.astype(np.uint32)
            idx_comp_type = 5125  # UNSIGNED_INT

        pos_bv = _append_bin(pos_out.tobytes(), 34962)  # ARRAY_BUFFER
        nrm_bv = _append_bin(nrm_out.tobytes(), 34962)
        idx_bv = _append_bin(idx_arr.tobytes(), 34963)  # ELEMENT_ARRAY_BUFFER

        p_min = [float(x) for x in pos_out.min(axis=0)]
        p_max = [float(x) for x in pos_out.max(axis=0)]

        pos_acc = len(accessors)
        accessors.append({
            "bufferView": pos_bv,
            "componentType": 5126,  # FLOAT
            "count": n_verts_m,
            "type": "VEC3",
            "min": p_min,
            "max": p_max,
        })
        nrm_acc = len(accessors)
        accessors.append({
            "bufferView": nrm_bv,
            "componentType": 5126,
            "count": n_verts_m,
            "type": "VEC3",
        })
        idx_acc = len(accessors)
        accessors.append({
            "bufferView": idx_bv,
            "componentType": idx_comp_type,
            "count": int(len(idx_arr)),
            "type": "SCALAR",
        })

        mat_idx = len(gltf_materials)
        mat_def = mat_map.get(mname) or {
            "name": mname,
            "pbrMetallicRoughness": {
                "baseColorFactor": [0.55, 0.58, 0.62, 1.0],
                "metallicFactor": 0.12,
                "roughnessFactor": 0.48,
            },
            "doubleSided": True,
        }
        gltf_materials.append(mat_def)

        primitives.append({
            "attributes": {
                "POSITION": pos_acc,
                "NORMAL": nrm_acc,
            },
            "indices": idx_acc,
            "material": mat_idx,
            "mode": 4,  # TRIANGLES
        })

    if not primitives:
        return {"success": False, "error": "OBJ 模型中没有可转换的三角形面片"}

    bin_body = b"".join(bin_chunks)
    gltf_json: Dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "TurboPCB OBJ2GLB Converter"},
        "scene": 0,
        "scenes": [{"name": "PCB_3D", "nodes": [0]}],
        "nodes": [{"name": "PCB_Assembly", "mesh": 0}],
        "meshes": [{"name": "PCB_Mesh", "primitives": primitives}],
        "materials": gltf_materials,
        "bufferViews": buffer_views,
        "accessors": accessors,
        "buffers": [{"byteLength": len(bin_body)}],
    }

    json_bytes = _pad4(
        json.dumps(gltf_json, separators=(",", ":"), ensure_ascii=True).encode("utf-8"),
        b" ",
    )
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_body)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    json_hdr = struct.pack("<I4s", len(json_bytes), b"JSON")
    bin_hdr = struct.pack("<I4s", len(bin_body), b"BIN\x00")

    os.makedirs(os.path.dirname(os.path.abspath(glb_out_path)), exist_ok=True)
    tmp_path = glb_out_path + ".tmp"
    with open(tmp_path, "wb") as f:
        f.write(header)
        f.write(json_hdr)
        f.write(json_bytes)
        f.write(bin_hdr)
        f.write(bin_body)
    os.replace(tmp_path, glb_out_path)

    bbox_size = (v_arr.max(axis=0) - v_arr.min(axis=0)).tolist()
    return {
        "success": True,
        "glb_path": glb_out_path,
        "size_bytes": total_len,
        "triangles": total_tris,
        "unique_vertices": total_unique_verts,
        "material_groups": len(primitives),
        "bbox_mm": [round(float(x), 2) for x in bbox_size],
        "elapsed_sec": round(time.time() - t0, 2),
    }


def convert_obj_zip_to_glb(zip_bytes: bytes, glb_out_path: str) -> Dict[str, Any]:
    """解压 EasyEDA Pro 导出的 3D OBJ ZIP 包（含 `.obj` + `.mtl`）并转换为 `.glb`。"""
    if not zip_bytes or len(zip_bytes) < 64:
        return {"success": False, "error": "OBJ 3D 数据为空"}

    obj_text = ""
    mtl_text = ""
    if zip_bytes[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                for name in zf.namelist():
                    low = name.lower()
                    if low.endswith(".obj") and not obj_text:
                        obj_text = zf.read(name).decode("utf-8", errors="ignore")
                    elif low.endswith(".mtl") and not mtl_text:
                        mtl_text = zf.read(name).decode("utf-8", errors="ignore")
        except Exception as e:
            return {"success": False, "error": f"解压 OBJ ZIP 失败: {e}"}
    else:
        obj_text = zip_bytes.decode("utf-8", errors="ignore")

    if not obj_text.strip():
        return {"success": False, "error": "ZIP 包中未找到 .obj 模型文件"}

    return convert_obj_mtl_to_glb(obj_text, mtl_text, glb_out_path, convert_z_up_to_y_up=True)
