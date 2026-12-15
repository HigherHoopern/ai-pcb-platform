#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 1~6 层板叠层规划、阻抗控制与硬上限校验引擎 (Stackup & Layer Constraint Engine)

核心约束：
  - TurboPCB 通用平台严格限定 6 层板及其以下（支持 1 / 2 / 4 / 6 层板）
  - 内置嘉立创 (JLCPCB) 与天博科技 (Tianbo) 标准 FR4 叠层参数与 50Ω 单端 / 90Ω USB / 100Ω 差分阻抗线宽线距
  - 根据板卡接口复杂度、高速信号与封装密度自动推荐层数与叠层代码
"""

from typing import Any, Dict, List, Tuple

MAX_SUPPORTED_LAYERS = 6
ALLOWED_LAYER_COUNTS = (1, 2, 4, 6)

STACKUP_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "1L-FR4-1.6": {
        "code": "1L-FR4-1.6",
        "layers": 1,
        "name": "单层标准 FR4 (1.6mm / 1oz)",
        "thickness_mm": 1.6,
        "outer_copper_oz": "1oz",
        "inner_copper_oz": "0oz",
        "material": "FR4-Standard TG135",
        "impedance_supported": False,
        "min_trace_mm": 0.15,
        "min_clearance_mm": 0.15,
        "min_via_drill_mm": 0.30,
        "min_via_size_mm": 0.60,
        "se_50_width_mm": 0.30,
        "diff_90_pair_mm": [0.20, 0.15],
        "diff_100_pair_mm": [0.20, 0.15],
        "layer_map": [
            {"index": 1, "name": "TopLayer", "kicad": "F.Cu", "role": "Signal + Power + GND", "thickness_mm": 0.035},
        ],
        "recommended_for": "LED 灯板、按键副板、低成本电源/接口转接板",
        "tianbo_free_eligible": True,
    },
    "2L-FR4-1.6": {
        "code": "2L-FR4-1.6",
        "layers": 2,
        "name": "双层标准 FR4 (1.6mm / 1oz)",
        "thickness_mm": 1.6,
        "outer_copper_oz": "1oz",
        "inner_copper_oz": "0oz",
        "material": "FR4-Standard TG135",
        "impedance_supported": False,
        "min_trace_mm": 0.127,
        "min_clearance_mm": 0.127,
        "min_via_drill_mm": 0.30,
        "min_via_size_mm": 0.60,
        "se_50_width_mm": 0.25,
        "diff_90_pair_mm": [0.20, 0.15],
        "diff_100_pair_mm": [0.18, 0.15],
        "layer_map": [
            {"index": 1, "name": "TopLayer", "kicad": "F.Cu", "role": "Signal + Components", "thickness_mm": 0.035},
            {"index": 2, "name": "BottomLayer", "kicad": "B.Cu", "role": "GND Pour + Secondary Routing", "thickness_mm": 0.035},
        ],
        "recommended_for": "通用 MCU 控制板、传感器采集板、工控 IO 板、IoT 模块底板",
        "tianbo_free_eligible": True,
    },
    "2L-FR4-1.0": {
        "code": "2L-FR4-1.0",
        "layers": 2,
        "name": "双层轻薄 FR4 (1.0mm / 1oz)",
        "thickness_mm": 1.0,
        "outer_copper_oz": "1oz",
        "inner_copper_oz": "0oz",
        "material": "FR4-Standard TG135",
        "impedance_supported": False,
        "min_trace_mm": 0.127,
        "min_clearance_mm": 0.127,
        "min_via_drill_mm": 0.30,
        "min_via_size_mm": 0.60,
        "se_50_width_mm": 0.25,
        "diff_90_pair_mm": [0.20, 0.15],
        "diff_100_pair_mm": [0.18, 0.15],
        "layer_map": [
            {"index": 1, "name": "TopLayer", "kicad": "F.Cu", "role": "Signal + Components", "thickness_mm": 0.035},
            {"index": 2, "name": "BottomLayer", "kicad": "B.Cu", "role": "GND Pour + Secondary Routing", "thickness_mm": 0.035},
        ],
        "recommended_for": "穿戴设备、手持仪器、紧凑型光电模块",
        "tianbo_free_eligible": True,
    },
    "4L-JLC7628": {
        "code": "4L-JLC7628",
        "layers": 4,
        "name": "四层嘉立创 JLC7628 标准阻抗叠层 (1.6mm)",
        "thickness_mm": 1.6,
        "outer_copper_oz": "1oz",
        "inner_copper_oz": "0.5oz",
        "material": "FR4-Standard TG155 (7628 Prepreg)",
        "impedance_supported": True,
        "min_trace_mm": 0.10,
        "min_clearance_mm": 0.10,
        "min_via_drill_mm": 0.25,
        "min_via_size_mm": 0.50,
        "se_50_width_mm": 0.30,
        "diff_90_pair_mm": [0.16, 0.15],
        "diff_100_pair_mm": [0.14, 0.15],
        "layer_map": [
            {"index": 1, "name": "TopLayer", "kicad": "F.Cu", "role": "Primary Signal + Components", "thickness_mm": 0.035},
            {"index": 2, "name": "Inner1", "kicad": "In1.Cu", "role": "Solid GND Plane", "thickness_mm": 0.0175},
            {"index": 3, "name": "Inner2", "kicad": "In2.Cu", "role": "Power Plane (+3V3 / +5V)", "thickness_mm": 0.0175},
            {"index": 4, "name": "BottomLayer", "kicad": "B.Cu", "role": "Secondary Signal + GND", "thickness_mm": 0.035},
        ],
        "recommended_for": "ESP32/Wi-Fi/BLE 射频板、STM32H7/F4 中高速板、USB-FS/CAN/RS485 工控主控",
        "tianbo_free_eligible": True,
    },
    "4L-JLC3313": {
        "code": "4L-JLC3313",
        "layers": 4,
        "name": "四层嘉立创 JLC3313 高速精细阻抗叠层 (1.6mm)",
        "thickness_mm": 1.6,
        "outer_copper_oz": "1oz",
        "inner_copper_oz": "0.5oz",
        "material": "FR4-High TG155 (3313 Prepreg)",
        "impedance_supported": True,
        "min_trace_mm": 0.09,
        "min_clearance_mm": 0.09,
        "min_via_drill_mm": 0.20,
        "min_via_size_mm": 0.45,
        "se_50_width_mm": 0.18,
        "diff_90_pair_mm": [0.11, 0.13],
        "diff_100_pair_mm": [0.10, 0.14],
        "layer_map": [
            {"index": 1, "name": "TopLayer", "kicad": "F.Cu", "role": "High-Speed Signal + RF", "thickness_mm": 0.035},
            {"index": 2, "name": "Inner1", "kicad": "In1.Cu", "role": "Solid GND Reference", "thickness_mm": 0.0175},
            {"index": 3, "name": "Inner2", "kicad": "In2.Cu", "role": "Split Power Plane", "thickness_mm": 0.0175},
            {"index": 4, "name": "BottomLayer", "kicad": "B.Cu", "role": "Low-Speed Signal + GND", "thickness_mm": 0.035},
        ],
        "recommended_for": "USB 2.0 HS (90Ω)、以太网 RMII/RGMII (100Ω)、2.4GHz/5GHz 射频天线板",
        "tianbo_free_eligible": True,
    },
    "6L-JLC06161H-3313": {
        "code": "6L-JLC06161H-3313",
        "layers": 6,
        "name": "六层嘉立创 JLC06161H-3313 沉金高速叠层 (1.6mm)",
        "thickness_mm": 1.6,
        "outer_copper_oz": "1oz",
        "inner_copper_oz": "0.5oz",
        "material": "FR4-High TG170 (3313 Prepreg)",
        "impedance_supported": True,
        "min_trace_mm": 0.09,
        "min_clearance_mm": 0.09,
        "min_via_drill_mm": 0.20,
        "min_via_size_mm": 0.45,
        "se_50_width_mm": 0.17,
        "diff_90_pair_mm": [0.11, 0.13],
        "diff_100_pair_mm": [0.10, 0.15],
        "layer_map": [
            {"index": 1, "name": "TopLayer", "kicad": "F.Cu", "role": "Top High-Speed Signal + Components", "thickness_mm": 0.035},
            {"index": 2, "name": "Inner1", "kicad": "In1.Cu", "role": "Solid GND Plane 1 (RF/HS Ref)", "thickness_mm": 0.0175},
            {"index": 3, "name": "Inner2", "kicad": "In2.Cu", "role": "Inner High-Speed Signal (Stripline)", "thickness_mm": 0.0175},
            {"index": 4, "name": "Inner3", "kicad": "In3.Cu", "role": "Multi-Rail Power Plane", "thickness_mm": 0.0175},
            {"index": 5, "name": "Inner4", "kicad": "In4.Cu", "role": "Solid GND Plane 2 (Return Ref)", "thickness_mm": 0.0175},
            {"index": 6, "name": "BottomLayer", "kicad": "B.Cu", "role": "Bottom Signal + Shielded GND", "thickness_mm": 0.035},
        ],
        "recommended_for": "高密度 BGA、Linux 核心板 (RK3566/i.MX6/Allwinner)、DDR3/DDR4、MIPI/HDMI、工业视觉相机板",
        "tianbo_free_eligible": True,
    },
    "6L-JLC06161H-1080": {
        "code": "6L-JLC06161H-1080",
        "layers": 6,
        "name": "六层嘉立创 JLC06161H-1080 精细 BGA 叠层 (1.6mm)",
        "thickness_mm": 1.6,
        "outer_copper_oz": "1oz",
        "inner_copper_oz": "0.5oz",
        "material": "FR4-High TG170 (1080 Prepreg)",
        "impedance_supported": True,
        "min_trace_mm": 0.09,
        "min_clearance_mm": 0.09,
        "min_via_drill_mm": 0.20,
        "min_via_size_mm": 0.40,
        "se_50_width_mm": 0.13,
        "diff_90_pair_mm": [0.09, 0.12],
        "diff_100_pair_mm": [0.09, 0.15],
        "layer_map": [
            {"index": 1, "name": "TopLayer", "kicad": "F.Cu", "role": "Top BGA Fanout + Signal", "thickness_mm": 0.035},
            {"index": 2, "name": "Inner1", "kicad": "In1.Cu", "role": "Solid GND Plane 1", "thickness_mm": 0.0175},
            {"index": 3, "name": "Inner2", "kicad": "In2.Cu", "role": "Inner Stripline Signal", "thickness_mm": 0.0175},
            {"index": 4, "name": "Inner3", "kicad": "In3.Cu", "role": "Split Power Plane", "thickness_mm": 0.0175},
            {"index": 5, "name": "Inner4", "kicad": "In4.Cu", "role": "Solid GND Plane 2", "thickness_mm": 0.0175},
            {"index": 6, "name": "BottomLayer", "kicad": "B.Cu", "role": "Bottom Signal + Decoupling", "thickness_mm": 0.035},
        ],
        "recommended_for": "0.5mm/0.65mm 间距 BGA、FPGA 采集卡、高速 ADC/DAC 混合信号板",
        "tianbo_free_eligible": True,
    },
}

DEFAULT_CODE_BY_LAYERS = {
    1: "1L-FR4-1.6",
    2: "2L-FR4-1.6",
    4: "4L-JLC7628",
    6: "6L-JLC06161H-3313",
}


def validate_layer_count(layers: Any) -> Tuple[bool, int, str]:
    """校验层数是否符合 TurboPCB「6 层板及其以下」硬约束"""
    try:
        n = int(layers)
    except Exception:
        return False, 2, f"无效的层数参数：{layers}（TurboPCB 仅支持 1 / 2 / 4 / 6 层板）"
    if n > MAX_SUPPORTED_LAYERS:
        return (
            False,
            MAX_SUPPORTED_LAYERS,
            f"超出平台层数上限：请求的 {n} 层板超过了 TurboPCB 支持的最高 {MAX_SUPPORTED_LAYERS} 层（仅支持 6 层板及其以下：1 / 2 / 4 / 6 层）。",
        )
    if n < 1:
        return False, 2, "板卡层数不能小于 1 层"
    if n not in ALLOWED_LAYER_COUNTS:
        snapped = 4 if n == 3 else 6
        return (
            False,
            snapped,
            f"PCB 制造不支持奇数多层 ({n} 层)，TurboPCB 标准工艺支持 1 / 2 / 4 / 6 层，建议采用 {snapped} 层标准叠层。",
        )
    return True, n, f"符合 TurboPCB {n} 层板制造规范（≤ 6 层）"


def list_stackup_templates() -> List[Dict[str, Any]]:
    return list(STACKUP_TEMPLATES.values())


def get_stackup_template(layers: int = 2, stackup_code: str = "") -> Dict[str, Any]:
    if stackup_code and stackup_code in STACKUP_TEMPLATES:
        tpl = STACKUP_TEMPLATES[stackup_code]
        if tpl["layers"] <= MAX_SUPPORTED_LAYERS:
            return dict(tpl)
    ok, norm_layers, _ = validate_layer_count(layers)
    target_layers = norm_layers if ok else min(MAX_SUPPORTED_LAYERS, norm_layers)
    code = DEFAULT_CODE_BY_LAYERS.get(target_layers, "2L-FR4-1.6")
    return dict(STACKUP_TEMPLATES[code])


def get_kicad_copper_layers_for_count(layers: int) -> List[str]:
    tpl = get_stackup_template(layers)
    return [item["kicad"] for item in tpl["layer_map"]]


def recommend_stackup(spec: Dict[str, Any], pinout: List[Dict[str, Any]]) -> Dict[str, Any]:
    """根据项目规格、外设接口与引脚规模智能推荐 1~6 层嘉立创标准叠层"""
    mech = spec.get("mechanical") or {}
    mcu = spec.get("mcu") or {}
    periphs = " ".join(str(p) for p in (spec.get("peripherals") or [])).lower()
    summary = str(spec.get("project_summary") or "").lower()
    pkg = str(mcu.get("package") or "").lower()
    model = str(mcu.get("model") or "").lower()
    pin_count = len(pinout or [])
    blob = f"{periphs} {summary} {pkg} {model}"

    req_layers = mech.get("layers")
    reasons: List[str] = []

    needs_6l = any(k in blob for k in ("ddr", "bga", "fpga", "rk35", "imx", "hdmi", "mipi", "pcie", "gigabit", "rgmii")) or pin_count >= 96
    needs_4l = any(k in blob for k in ("wifi", "wi-fi", "ble", "rf", "antenna", "esp32", "usb-hs", "usb2", "eth", "rmii", "ethernet", "can", "rs485", "stm32h7", "stm32f4", "high speed", "高速")) or pin_count >= 40

    if needs_6l:
        rec_code = "6L-JLC06161H-3313"
        reasons.append("检测到高速差分总线 / BGA / 高引脚密度需求，推荐使用 6 层双参考地叠层 (JLC06161H-3313) 确保完整回流与低串扰。")
    elif needs_4l:
        rec_code = "4L-JLC3313" if any(k in blob for k in ("usb-hs", "eth", "rf", "wifi", "5g")) else "4L-JLC7628"
        reasons.append("检测到射频 / 高速通信或中高密度信号，推荐使用 4 层标准阻抗叠层（独立内层完整地平面 + 电源平面）。")
    else:
        th = float(mech.get("thickness_mm") or 1.6)
        rec_code = "2L-FR4-1.0" if th <= 1.05 else "2L-FR4-1.6"
        reasons.append("当前为中低速控制/传感类通用电路，双层板性价比最高且完全满足完整地平面与 EMC 规范。")

    if req_layers is not None:
        ok, norm_l, msg = validate_layer_count(req_layers)
        if not ok:
            reasons.insert(0, f"⚠️ 原需求层数 ({req_layers}层) 已按平台规范校正：{msg}")
            chosen_tpl = get_stackup_template(norm_l)
        else:
            chosen_tpl = get_stackup_template(norm_l, str(mech.get("stackup_code") or ""))
    else:
        chosen_tpl = get_stackup_template(STACKUP_TEMPLATES[rec_code]["layers"], rec_code)

    recommended_tpl = dict(STACKUP_TEMPLATES[rec_code])
    spec_constraints: Dict[str, Any] = {}
    try:
        from core.design_spec_engine import detect_board_features, get_parametric_constraints

        det = detect_board_features(blob, spec=spec, pinout=pinout)
        spec_constraints = get_parametric_constraints(
            det.get("features") or [],
            layers=int(chosen_tpl.get("layers") or 4),
            copper_oz=str(chosen_tpl.get("outer_copper_oz") or "1oz"),
        )
    except Exception:
        spec_constraints = {}
    return {
        "max_supported_layers": MAX_SUPPORTED_LAYERS,
        "selected_stackup": chosen_tpl,
        "recommended_stackup": recommended_tpl,
        "reasons": reasons,
        "design_spec_constraints": spec_constraints,
    }
