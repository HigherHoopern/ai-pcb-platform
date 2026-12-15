"""Project-scoped interface contract and revisions shared by the two Pro workbenches."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from core.project_manager import generate_bsp_pinout_header, validate_pinout_matrix
from core.stackup_engine import STACKUP_TEMPLATES, validate_layer_count


def _parse_copper_oz(raw_val, *, allow_zero: bool = False) -> float:
    if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
        oz = float(raw_val)
    elif isinstance(raw_val, str):
        m = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*(?:oz)?\s*", raw_val, re.I)
        if not m:
            raise ValueError(f"铜厚格式无效：{raw_val}（示例：1oz、2oz）")
        oz = float(m.group(1))
    else:
        raise ValueError(f"铜厚参数类型无效：{raw_val}")
    if allow_zero and oz == 0.0:
        return 0.0
    if not (0.3 <= oz <= 6.0):
        raise ValueError(f"铜厚超出常规制造范围 (0.5oz~4oz)：{raw_val}")
    return oz


def _has_page_citation(text) -> bool:
    return bool(
        re.search(
            r"(?:p(?:age)?[. ]*\d+|第?\s*\d+\s*页)",
            str(text or ""),
            re.IGNORECASE,
        )
    )


def read_json(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        name = f.name
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            os.unlink(name)
            raise
    try:
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def json_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2).encode()


def digest(value):
    return hashlib.sha256(json_bytes(value)).hexdigest()


def file_hash(path):
    with path.open("rb") as f:
        return (
            hashlib.file_digest(f, "sha256").hexdigest()
            if hasattr(hashlib, "file_digest")
            else hashlib.sha256(f.read()).hexdigest()
        )


def contract(root):
    return {
        "spec": read_json(root / "spec.json", {}),
        "pinout": read_json(root / "pinout.json", []),
    }


def validate(value):
    s, rows = value["spec"], value["pinout"]
    if not isinstance(s, dict) or not isinstance(rows, list):
        raise TypeError("spec.json 应为对象，pinout.json 应为数组")
    required = ("peripherals", "power", "mechanical", "acceptance")
    missing = [k for k in required if not s.get(k)]
    if missing:
        raise ValueError("需求缺少 " + "、".join(missing))
    if s.get("open_questions"):
        raise ValueError("需要用户补充：" + str(s["open_questions"]))
    mech = s["mechanical"]
    rules = s.get("design_rules") or {}
    if any(
        not isinstance(rules.get(k), (int, float))
        or isinstance(rules.get(k), bool)
        or rules[k] <= 0
        for k in (
            "signal_trace_mm",
            "clearance_mm",
            "via_drill_mm",
            "via_size_mm",
            "power_trace_mm",
        )
    ):
        raise ValueError("请确认制造线宽、间距、过孔孔径与焊盘尺寸 design_rules")
    if not isinstance(mech, dict) or any(
        not isinstance(mech.get(k), (float, int))
        or isinstance(mech.get(k), bool)
        or mech[k] <= 0
        for k in ("width_mm", "height_mm", "layers")
    ):
        raise ValueError("需要明确板框宽、高和层数")
    raw_layers = mech["layers"]
    if not isinstance(raw_layers, int) or isinstance(raw_layers, bool):
        raise ValueError(f"板卡层数应为整数 1 / 2 / 4 / 6，当前为 {raw_layers}")
    layers_ok, _, layers_msg = validate_layer_count(raw_layers)
    if not layers_ok:
        raise ValueError(layers_msg)
    if mech.get("thickness_mm") is not None:
        th = mech["thickness_mm"]
        if (
            not isinstance(th, (int, float))
            or isinstance(th, bool)
            or not (0.4 <= float(th) <= 3.2)
        ):
            raise ValueError(f"板厚 thickness_mm 应在 0.4~3.2 mm 制造范围内，当前为 {th}")
    stackup_code = mech.get("stackup_code")
    if stackup_code:
        tpl = STACKUP_TEMPLATES.get(str(stackup_code).strip())
        if not tpl or tpl["layers"] != raw_layers:
            raise ValueError(
                f"叠层代码 {stackup_code} 与确认的 {raw_layers} 层板不匹配或不受支持"
            )
    if mech.get("outer_copper_oz") is not None:
        _parse_copper_oz(mech["outer_copper_oz"], allow_zero=False)
    if mech.get("inner_copper_oz") is not None:
        inner_oz = _parse_copper_oz(
            mech["inner_copper_oz"], allow_zero=(raw_layers <= 2)
        )
        if raw_layers >= 4 and inner_oz <= 0:
            raise ValueError("多层板 inner_copper_oz 内层铜厚必须大于 0（如 0.5oz、1oz）")

    min_trace_floor = 0.09 if raw_layers >= 4 else 0.127
    min_via_drill = 0.15 if raw_layers >= 4 else 0.20
    min_via_size = 0.30 if raw_layers >= 4 else 0.45
    if float(rules["signal_trace_mm"]) < min_trace_floor - 1e-4:
        raise ValueError(
            f"{raw_layers} 层板最小信号线宽 signal_trace_mm 不能低于 {min_trace_floor} mm"
        )
    if float(rules["power_trace_mm"]) < float(rules["signal_trace_mm"]) - 1e-5:
        raise ValueError("电源线宽 power_trace_mm 不能小于信号线宽 signal_trace_mm")
    if float(rules["clearance_mm"]) < min_trace_floor - 1e-4:
        raise ValueError(
            f"{raw_layers} 层板最小安全间距 clearance_mm 不能低于 {min_trace_floor} mm"
        )
    if float(rules["via_drill_mm"]) < min_via_drill - 1e-4 or float(
        rules["via_size_mm"]
    ) < max(min_via_size, float(rules["via_drill_mm"]) + 0.15) - 1e-4:
        raise ValueError(
            f"{raw_layers} 层板过孔规则需满足孔径 ≥ {min_via_drill} mm、外径 ≥ {min_via_size} mm 且单边孔环 ≥ 0.075 mm"
        )
    for diff_key in ("diff_90_pair_mm", "diff_100_pair_mm"):
        if rules.get(diff_key) is not None:
            pair = rules[diff_key]
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or any(
                    not isinstance(x, (int, float))
                    or isinstance(x, bool)
                    or float(x) < min_trace_floor - 1e-4
                    for x in pair
                )
            ):
                raise ValueError(
                    f"差分阻抗规则 {diff_key} 应为 [线宽_mm, 间距_mm] 且不低于 {min_trace_floor} mm"
                )

    if s.get("no_programmable_mcu") and (rows or s.get("mcu")):
        raise ValueError(
            "无可编程 MCU 的配置与 MCU/引脚表冲突；非 MCU 核心芯片与接插件请登记在 spec.board_interfaces"
        )
    if rows and (
        not isinstance(s.get("mcu"), dict)
        or not s["mcu"].get("model")
        or not s["mcu"].get("package")
    ):
        raise ValueError("需要确认 MCU 型号和封装")
    if not rows and (s.get("mcu") or not s.get("no_programmable_mcu")):
        raise ValueError("请填写 MCU 接口表，纯硬件项目需明确 no_programmable_mcu")
    for i, row in enumerate(rows, 1):
        required = (
            "pin",
            "net_name",
            "function",
            "mcu_ref",
            "pad",
            "datasheet",
            "bus_address",
            "interrupt_polarity",
            "active_level",
        )
        if not isinstance(row, dict) or any(
            not str(row.get(k) or "").strip() for k in required
        ):
            raise ValueError(
                f"接口表第 {i} 行缺少引脚映射、手册页码或接口电气属性；不适用的属性填写 N/A"
            )
        if not _has_page_citation(row["datasheet"]):
            raise ValueError(f"接口表第 {i} 行缺少可定位的手册页码")
    if len({(r["mcu_ref"], str(r["pad"])) for r in rows}) != len(rows):
        raise ValueError("接口表包含重复 MCU 焊盘")
    if rows:
        mcu = s.get("mcu") or {}
        errors = validate_pinout_matrix(rows, mcu.get("model", ""))["errors"]
        if errors:
            raise ValueError("；".join(errors))

    board_ifaces = s.get("board_interfaces")
    if board_ifaces is not None:
        if not isinstance(board_ifaces, list):
            raise TypeError("spec.board_interfaces 应为板级芯片/接插件接口数组")
        seen_iface_pads = set()
        for i, item in enumerate(board_ifaces, 1):
            if not isinstance(item, dict) or any(
                not str(item.get(k) or "").strip()
                for k in ("ref", "pad", "net_name", "function", "datasheet")
            ):
                raise ValueError(
                    f"板级接口 spec.board_interfaces 第 {i} 行缺少 ref、pad、net_name、function 或 datasheet"
                )
            if not _has_page_citation(item["datasheet"]):
                raise ValueError(
                    f"板级接口 spec.board_interfaces 第 {i} 行缺少可定位的手册页码"
                )
            for num_key, label in (
                ("rated_current_a", "额定电流"),
                ("rated_voltage_v", "额定电压"),
            ):
                rv = item.get(num_key)
                if rv is not None and str(rv).strip().upper() != "N/A":
                    if (
                        not isinstance(rv, (int, float))
                        or isinstance(rv, bool)
                        or float(rv) <= 0
                    ):
                        raise ValueError(
                            f"板级接口 spec.board_interfaces 第 {i} 行 {label} ({num_key}) 必须为正数"
                        )
            pad_key = (str(item["ref"]).strip(), str(item["pad"]).strip())
            if pad_key in seen_iface_pads:
                raise ValueError(
                    f"板级接口 spec.board_interfaces 包含重复器件焊盘 {pad_key[0]}.{pad_key[1]}"
                )
            seen_iface_pads.add(pad_key)


def install_contract(root, value):
    for key in ("spec", "pinout"):
        atomic_write(root / (key + ".json"), json_bytes(value[key]))
    if not value["spec"].get("no_programmable_mcu") or value["pinout"]:
        header = generate_bsp_pinout_header(value["spec"], value["pinout"])
        atomic_write(root / "firmware/Drivers/bsp_pinout.h", header.encode())


def impact(old, new, root=None):
    def by_signal(obj):
        return {(r.get("net_name"), r.get("mcu_ref")): r for r in obj.get("pinout", [])}

    def by_board_iface(obj):
        rows = (obj.get("spec") or {}).get("board_interfaces") or []
        return {
            (r.get("ref"), str(r.get("pad"))): r
            for r in rows
            if isinstance(r, dict)
        }

    before, after = by_signal(old), by_signal(new)
    changes = []
    ir = read_json(root / "hardware/schematic_ir.json", {}) if root else {}
    for net, ref in sorted(before.keys() | after.keys(), key=str):
        a, b = before.get((net, ref), {}), after.get((net, ref), {})
        if a != b:
            fields = [
                f"{key} {a.get(key, '—')} → {b.get(key, '—')}"
                for key in (
                    "function",
                    "bus_address",
                    "active_level",
                    "interrupt_polarity",
                )
                if a.get(key) != b.get(key)
            ]
            if root and a:
                pads = [
                    f"{c.get('designator')}.{p}"
                    for c in ir.get("components", [])
                    for p, n in c.get("pins", {}).items()
                    if n == net
                ]
                if pads:
                    fields.append("项目网表端点 " + "、".join(pads))
                matches = []
                if (root / "firmware").is_dir():
                    for src in (root / "firmware").rglob("*"):
                        if (
                            src.suffix not in (".c", ".h", ".json")
                            or src.is_symlink()
                            or not src.is_file()
                            or "build" in src.parts
                        ):
                            continue
                        if str(net) in src.read_text(errors="replace"):
                            matches.append(str(src.relative_to(root)))
                if matches:
                    fields.append(
                        "引用此网络的固件或测试文件 " + "、".join(sorted(matches))
                    )
            changes.append(
                f"{net}：{a.get('pin', '无')} → {b.get('pin', '无')}；原理图网络 {net}，"
                f"PCB {ref} 焊盘 {a.get('pad', '—')} → {b.get('pad', '—')}，"
                f"固件初始化 PIN_{net}、{net} 驱动正常/超时/故障测试。"
                + "，".join(fields)
            )

    ibefore, iafter = by_board_iface(old), by_board_iface(new)
    for key in sorted(ibefore.keys() | iafter.keys(), key=str):
        a, b = ibefore.get(key, {}), iafter.get(key, {})
        if a != b:
            ref, pad = key
            changes.append(
                f"板级接口 {ref}.{pad}：网络 {a.get('net_name', '无')} → {b.get('net_name', '无')}，"
                f"功能 {a.get('function', '—')} → {b.get('function', '—')}"
            )

    for key in sorted(set(old.get("spec", {})) | set(new["spec"])):
        if key == "board_interfaces":
            continue
        if old.get("spec", {}).get(key) != new["spec"].get(key):
            changes.append(f"设计要求更新 · {key}：{new['spec'].get(key, '已移除')}")
    return changes
