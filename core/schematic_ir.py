#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 通用电路中间表示引擎 (Universal Schematic IR + LCSC 器件匹配 + ERC 预检)

核心设计（对齐决策 #1：分层 IR + 多轮 CLI 闭环）：
  - 不局限于固定 MCU 模板，支持任意通用电路（电源板 / 工控 RS485-CAN / 传感器 / 模拟音频 / ESP32 / STM32 / RP2040 / FPGA 等）
  - 统一输出 `hardware/schematic_ir.json`，作为「需求资料解析 → 用户原理图审校锁定 (Gate 2) → 嘉立创 CLI 落图 → 1~6层 AI 布局布线」的唯一事实源
  - 内置立创商城 (LCSC) 基础库优先映射与结构化网表 ERC 预检（悬空网络、重复位号、供电/地拓扑检查）
"""

import os
import re
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.stackup_engine import validate_layer_count, get_stackup_template, recommend_stackup

# 常用立创商城 LCSC 基础库与高频功率/接口器件对照表（零换料费 Basic 优先）
LCSC_BASIC_CATALOG: List[Tuple[str, Dict[str, str]]] = [
    ("usb-c-24p", {"lcsc": "C165948", "package": "USB-C-SMD-24P", "library_type": "Extended"}),
    ("usbc", {"lcsc": "C2765186", "package": "USB-C-SMD-16P", "library_type": "Basic"}),
    ("type-c", {"lcsc": "C2765186", "package": "USB-C-SMD-16P", "library_type": "Basic"}),
    ("usb-a", {"lcsc": "C2345", "package": "USB-A-SMD", "library_type": "Extended"}),
    ("xt30", {"lcsc": "C2913286", "package": "XT30PB-M", "library_type": "Extended"}),
    ("ph2.0", {"lcsc": "C131337", "package": "CONN-TH_2P-P2.00", "library_type": "Basic"}),
    ("ams1117", {"lcsc": "C6186", "package": "SOT-223", "library_type": "Basic"}),
    ("me6211", {"lcsc": "C82942", "package": "SOT-23-5", "library_type": "Basic"}),
    ("xc6206", {"lcsc": "C5446", "package": "SOT-23", "library_type": "Basic"}),
    ("ldo", {"lcsc": "C82942", "package": "SOT-23-5", "library_type": "Basic"}),
    ("tps5430", {"lcsc": "C9864", "package": "SOIC-8-EP", "library_type": "Basic"}),
    ("mp1584", {"lcsc": "C14259", "package": "SOIC-8-EP", "library_type": "Basic"}),
    ("buck", {"lcsc": "C9864", "package": "SOIC-8-EP", "library_type": "Basic"}),
    ("sw6306", {"lcsc": "C9900105803", "package": "QFN-60_L7.0-W7.0-P0.40-TL-EP4.7", "library_type": "Extended"}),
    ("ip5328", {"lcsc": "C265258", "package": "QFN-40-EP(6x6)", "library_type": "Extended"}),
    ("ao3400", {"lcsc": "C20917", "package": "SOT-23", "library_type": "Basic"}),
    ("ao3401", {"lcsc": "C15127", "package": "SOT-23", "library_type": "Basic"}),
    ("aon7410", {"lcsc": "C41007", "package": "DFN3x3-8L", "library_type": "Extended"}),
    ("mosfet", {"lcsc": "C20917", "package": "SOT-23", "library_type": "Basic"}),
    ("nmos", {"lcsc": "C20917", "package": "SOT-23", "library_type": "Basic"}),
    ("pmos", {"lcsc": "C15127", "package": "SOT-23", "library_type": "Basic"}),
    ("4.7uh", {"lcsc": "C167220", "package": "IND-SMD_L6.6-W6.6", "library_type": "Basic"}),
    ("10uh", {"lcsc": "C167222", "package": "IND-SMD_L6.6-W6.6", "library_type": "Basic"}),
    ("2.2uh", {"lcsc": "C167218", "package": "IND-SMD_L6.6-W6.6", "library_type": "Basic"}),
    ("inductor", {"lcsc": "C167220", "package": "IND-SMD_L6.6-W6.6", "library_type": "Basic"}),
    ("10mr", {"lcsc": "C114308", "package": "1206", "library_type": "Basic"}),
    ("5mr", {"lcsc": "C17609", "package": "2512", "library_type": "Basic"}),
    ("ntc", {"lcsc": "C13564", "package": "0603", "library_type": "Basic"}),
    ("ch340", {"lcsc": "C84681", "package": "SOP-16", "library_type": "Basic"}),
    ("max485", {"lcsc": "C19738", "package": "SOP-8", "library_type": "Basic"}),
    ("rs485", {"lcsc": "C19738", "package": "SOP-8", "library_type": "Basic"}),
    ("tja1050", {"lcsc": "C2653", "package": "SOP-8", "library_type": "Basic"}),
    ("can", {"lcsc": "C2653", "package": "SOP-8", "library_type": "Basic"}),
    ("usblc6", {"lcsc": "C7519", "package": "SOT-23-6", "library_type": "Basic"}),
    ("smbj", {"lcsc": "C113433", "package": "SMB", "library_type": "Basic"}),
    ("ss34", {"lcsc": "C8678", "package": "SMA", "library_type": "Basic"}),
    ("esd", {"lcsc": "C7519", "package": "SOD-323", "library_type": "Basic"}),
    ("tvs", {"lcsc": "C7519", "package": "SOD-323", "library_type": "Basic"}),
    ("8mhz", {"lcsc": "C115962", "package": "SMD-3225_4P", "library_type": "Basic"}),
    ("16mhz", {"lcsc": "C13738", "package": "SMD-3225_4P", "library_type": "Basic"}),
    ("24mhz", {"lcsc": "C70590", "package": "SMD-3225_4P", "library_type": "Basic"}),
    ("crystal", {"lcsc": "C13738", "package": "SMD-3225_4P", "library_type": "Basic"}),
    ("22uf", {"lcsc": "C45783", "package": "0805", "library_type": "Basic"}),
    ("47uf", {"lcsc": "C16780", "package": "1206", "library_type": "Basic"}),
    ("100nf", {"lcsc": "C14663", "package": "0603", "library_type": "Basic"}),
    ("10uf", {"lcsc": "C19702", "package": "0805", "library_type": "Basic"}),
    ("1uf", {"lcsc": "C15849", "package": "0603", "library_type": "Basic"}),
    ("100k", {"lcsc": "C25803", "package": "0603", "library_type": "Basic"}),
    ("10k", {"lcsc": "C25804", "package": "0603", "library_type": "Basic"}),
    ("5.1k", {"lcsc": "C23186", "package": "0603", "library_type": "Basic"}),
    ("1k", {"lcsc": "C21190", "package": "0603", "library_type": "Basic"}),
    ("4.7k", {"lcsc": "C23162", "package": "0603", "library_type": "Basic"}),
    ("2.2k", {"lcsc": "C4190", "package": "0603", "library_type": "Basic"}),
    ("led", {"lcsc": "C72043", "package": "0603", "library_type": "Basic"}),
    ("stm32g030", {"lcsc": "C529330", "package": "TSSOP-20", "library_type": "Extended"}),
    ("stm32f103", {"lcsc": "C8734", "package": "LQFP-48", "library_type": "Basic"}),
    ("stm32f401", {"lcsc": "C75890", "package": "LQFP-48", "library_type": "Extended"}),
    ("esp32-s3", {"lcsc": "C2913202", "package": "ESP32-S3-WROOM-1", "library_type": "Extended"}),
    ("esp32", {"lcsc": "C2913202", "package": "ESP32-WROOM", "library_type": "Extended"}),
    ("rp2040", {"lcsc": "C2040", "package": "QFN-56", "library_type": "Basic"}),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_lcsc_part_meta(
    designator: str,
    value: str,
    package: str = "",
    existing_lcsc: str = "",
    existing_library_type: str = "",
) -> Dict[str, str]:
    """根据器件位号、型号/容阻值与封装匹配立创商城 LCSC 编号（优先 Basic 基础库）"""
    if existing_lcsc and re.match(r"^C\d{4,9}$", existing_lcsc.strip().upper()):
        norm_lib = "Extended" if str(existing_library_type or "").strip().lower() == "extended" else "Basic"
        return {
            "lcsc_part": existing_lcsc.strip().upper(),
            "package": package or "0603",
            "library_type": norm_lib,
        }
    blob = f"{designator} {value} {package}".lower()
    for kw, info in LCSC_BASIC_CATALOG:
        if kw in blob:
            return {
                "lcsc_part": info["lcsc"],
                "package": package or info["package"],
                "library_type": info["library_type"],
            }
    pref = re.match(r"^([A-Za-z]+)", designator or "U")
    p = pref.group(1).upper() if pref else "U"
    if p == "R":
        return {"lcsc_part": "C25804", "package": package or "0603", "library_type": "Basic"}
    if p == "C":
        return {"lcsc_part": "C14663", "package": package or "0603", "library_type": "Basic"}
    if p == "L":
        return {"lcsc_part": "C167220", "package": package or "IND-SMD_L6.6-W6.6", "library_type": "Basic"}
    if p == "Q":
        return {"lcsc_part": "C20917", "package": package or "SOT-23", "library_type": "Basic"}
    if p == "Y":
        return {"lcsc_part": "C13738", "package": package or "SMD-3225_4P", "library_type": "Basic"}
    if p == "D":
        return {"lcsc_part": "C7519", "package": package or "SOD-323", "library_type": "Basic"}
    if p == "LED":
        return {"lcsc_part": "C72043", "package": package or "0603", "library_type": "Basic"}
    if p in ("J", "P", "CN"):
        return {"lcsc_part": "C124375", "package": package or "PinHeader_1x04_P2.54mm", "library_type": "Basic"}
    return {"lcsc_part": "C82942", "package": package or "SOT-23-5", "library_type": "Basic"}


def classify_net(net_name: str, stackup: Dict[str, Any]) -> Dict[str, Any]:
    """依据网络名自动归类网表类别与 1~6 层阻抗/大电流功率线宽约束"""
    n = (net_name or "").upper()
    if n in ("GND", "AGND", "DGND", "PGND", "VSS"):
        return {"net_class": "gnd", "trace_width_mm": 0.50, "impedance_ohm": None, "diff_pair": ""}
    if any(k in n for k in ("SW1", "SW2", "LX", "VBUS", "VBAT", "BAT+", "PVIN", "VOUT", "HDRV", "LDRV", "CSP", "CSN")) or n in ("SW", "PH"):
        return {"net_class": "power_high_current", "trace_width_mm": 0.80, "impedance_ohm": None, "diff_pair": ""}
    if any(k in n for k in ("3V3", "5V", "12V", "24V", "VCC", "VDD", "VIN", "PWR", "BST")):
        return {"net_class": "power", "trace_width_mm": 0.50, "impedance_ohm": None, "diff_pair": ""}
    if any(k in n for k in ("USB_DP", "USB_DM", "USB_D+", "USB_D-", "D_P", "D_N", "DP1", "DM1", "DP2", "DM2")):
        w, _gap = stackup.get("diff_90_pair_mm") or [0.16, 0.15]
        return {"net_class": "diff_pair_90", "trace_width_mm": w, "impedance_ohm": 90, "diff_pair": "USB_90R"}
    if any(k in n for k in ("ETH_", "RMII", "RGMII", "HDMI", "MIPI", "CANH", "CANL", "RS485_A", "RS485_B")):
        w, _gap = stackup.get("diff_100_pair_mm") or [0.14, 0.15]
        return {"net_class": "diff_pair_100", "trace_width_mm": w, "impedance_ohm": 100, "diff_pair": "DIFF_100R"}
    if any(k in n for k in ("RF", "ANT", "CLK", "SPI_", "SDIO")):
        return {"net_class": "high_speed_50", "trace_width_mm": float(stackup.get("se_50_width_mm") or 0.25), "impedance_ohm": 50, "diff_pair": ""}
    if any(k in n for k in ("ADC", "AIN", "VREF", "MIC", "AUD", "DAC", "NTC", "VSNS", "ISNS", "FB")):
        return {"net_class": "analog", "trace_width_mm": 0.20, "impedance_ohm": None, "diff_pair": ""}
    return {"net_class": "signal", "trace_width_mm": max(0.15, float(stackup.get("min_trace_mm") or 0.15)), "impedance_ohm": None, "diff_pair": ""}


def synthesize_layout_directives(
    ir_components: List[Dict[str, Any]],
    ir_nets: List[Dict[str, Any]],
    stackup: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """根据原理图网表类别与器件特征，自动生成面向下游 PCB Layout 的结构化图面工程约束批注 (SCH-STD-12)。"""
    directives: List[Dict[str, Any]] = []
    high_curr_nets = [
        str(n.get("name"))
        for n in (ir_nets or [])
        if str(n.get("net_class") or "") == "power_high_current" and n.get("name")
    ]
    if high_curr_nets:
        sw_nets = [x for x in high_curr_nets if re.search(r"(?:^|_)(?:SW\d*|LX\d*|PH)(?:$|_)", x, re.I)]
        kelvin_nets = [x for x in high_curr_nets if re.search(r"(?:CSP|CSN|ISNS|SRP|SRN)", x, re.I)]
        trunk_nets = [x for x in high_curr_nets if x not in sw_nets and x not in kelvin_nets]
        if trunk_nets:
            directives.append({
                "category": "high_current_power",
                "nets": trunk_nets[:10],
                "directive": f"大电流功率主干道 ({', '.join(trunk_nets[:6])}) 采用短直宽铜皮/≥0.8mm 走线铺设，换层处配置 ≥4~6 颗 0.3/0.6mm 并联过孔阵列。",
            })
        if sw_nets:
            directives.append({
                "category": "switching_hot_loop",
                "nets": sw_nets[:8],
                "directive": f"高频开关节点 ({', '.join(sw_nets[:6])}) 铜皮面积严格最小化以抑制 dv/dt 辐射，输入 100nF X7R MLCC 紧贴功率管 (<5mm) 构成最小热回路，L2 保持完整无割裂 GND 平面。",
            })
        if kelvin_nets:
            directives.append({
                "category": "kelvin_sense",
                "nets": kelvin_nets[:8],
                "directive": f"电流采样网络 ({', '.join(kelvin_nets[:6])}) 必须从检流电阻焊盘内侧中心独立引出开尔文 (Kelvin) 对称差分走线直连芯片，严禁与大电流主铜皮混接。",
            })

    diff90 = [str(n.get("name")) for n in (ir_nets or []) if n.get("net_class") == "diff_pair_90" and n.get("name")]
    if diff90:
        w90, g90 = stackup.get("diff_90_pair_mm") or [0.16, 0.15]
        directives.append({
            "category": "impedance_90_ohm",
            "nets": diff90[:8],
            "directive": f"USB 差分对 ({', '.join(diff90[:6])}) 按 90Ω 差分阻抗受控走线（推荐线宽/间距 {w90}/{g90}mm），同层紧耦合等长误差 ≤1.25mm，先经端口 ESD 管再进芯片。",
        })

    diff100 = [str(n.get("name")) for n in (ir_nets or []) if n.get("net_class") == "diff_pair_100" and n.get("name")]
    if diff100:
        w100, g100 = stackup.get("diff_100_pair_mm") or [0.14, 0.15]
        directives.append({
            "category": "impedance_100_ohm",
            "nets": diff100[:8],
            "directive": f"高速/总线差分对 ({', '.join(diff100[:6])}) 按 100Ω~120Ω 差分阻抗紧耦合对称布线（推荐线宽/间距 {w100}/{g100}mm），参考完整地平面禁跨分割。",
        })

    esd_refs = [
        str(c.get("designator"))
        for c in (ir_components or [])
        if any(k in f"{c.get('designator', '')} {c.get('value', '')} {c.get('name', '')}".upper() for k in ("ESD", "TVS", "SMBJ", "SMAJ", "USBLC"))
    ]
    if esd_refs:
        directives.append({
            "category": "emc_esd_placement",
            "refs": esd_refs[:10],
            "directive": f"接口防护器件 ({', '.join(esd_refs[:6])}) 必须紧贴对应外露连接器焊盘 (<3~5mm) 摆放，确保浪涌/静电电流遵循「连接器 → TVS/ESD → 内部芯片」直通路径。",
        })

    if not directives:
        directives.append({
            "category": "general_decoupling",
            "directive": "各芯片 100nF 高频去耦电容紧靠对应 VDD/VCC 引脚 (<2.5mm) 同层优先摆放，模拟信号线远离板边与高频时钟。",
        })
    return directives


def validate_schematic_ir(ir_data: Dict[str, Any]) -> Dict[str, Any]:
    """对通用电路 IR 执行结构化 ERC 预检（在调用嘉立创 CLI 之前拦截拓扑与工艺错误）"""
    errors: List[str] = []
    warnings: List[str] = []

    board = ir_data.get("board_spec") or {}
    ok_l, norm_l, msg_l = validate_layer_count(board.get("layers", 2))
    if not ok_l:
        errors.append(msg_l)

    comps = ir_data.get("components") or []
    nets = ir_data.get("nets") or []
    if not comps:
        errors.append("电路 IR 缺少元器件列表 (components 为空)")

    seen_refs: set[str] = set()
    missing_lcsc = 0
    for c in comps:
        ref = str(c.get("designator") or "").strip()
        if not ref:
            errors.append("存在未命名的元器件位号")
            continue
        if ref in seen_refs:
            errors.append(f"元器件位号重复：{ref}")
        seen_refs.add(ref)
        if not c.get("lcsc_part"):
            missing_lcsc += 1

    net_names = {str(n.get("name") or "").upper() for n in nets}
    if "GND" not in net_names and not any("GND" in nn for nn in net_names):
        warnings.append("网表中未检测到 GND 参考地网络，请确认电源回路")
    if not any(any(k in nn for k in ("3V3", "5V", "12V", "VIN", "VCC", "VDD")) for nn in net_names):
        warnings.append("网表中未检测到主供电轨 (+3V3 / +5V / VIN)")

    single_pin_nets = [n.get("name") for n in nets if len(n.get("connections") or n.get("pins") or []) < 2]
    if single_pin_nets:
        warnings.append(f"检测到 {len(single_pin_nets)} 个单端未闭合网络（如 {', '.join(str(x) for x in single_pin_nets[:4])}），请核对是否需接测试点或下拉电阻")
    if missing_lcsc > 0:
        warnings.append(f"有 {missing_lcsc} 个元器件尚未绑定立创 C 编号，已建议补充基础库物料")

    return {
        "valid": len(errors) == 0,
        "layers_normalized": norm_l,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "component_count": len(comps),
        "net_count": len(nets),
    }


def _build_ir_from_components_plan(
    spec: Dict[str, Any],
    pinout: List[Dict[str, Any]],
    components_plan: List[Dict[str, Any]],
    stackup: Dict[str, Any],
    user_requirements: str = "",
) -> Dict[str, Any]:
    """将工程 SSOT、子电路器件计划与用户通用需求综合为标准化 SchematicIR"""
    mech = spec.get("mechanical") or {}
    ir_components: List[Dict[str, Any]] = []
    nets_map: Dict[str, List[Dict[str, str]]] = {}

    for comp in components_plan:
        ref = str(comp.get("ref") or comp.get("designator") or "U1")
        val = str(comp.get("value") or "")
        pkg = str(comp.get("package") or "")
        meta = resolve_lcsc_part_meta(ref, val, pkg, str(comp.get("lcsc") or ""))
        pad_nets = comp.get("pad_nets") or {}
        ir_components.append({
            "designator": ref,
            "name": comp.get("name") or val or ref,
            "value": val,
            "package": meta["package"],
            "lcsc_part": meta["lcsc_part"],
            "library_type": meta["library_type"],
            "zone": comp.get("zone", "core"),
            "locked": bool(comp.get("locked_default") or comp.get("locked")),
            "pins": pad_nets,
        })
        for pnum, net_name in pad_nets.items():
            if net_name:
                nets_map.setdefault(str(net_name), []).append({"ref": ref, "pin": str(pnum)})

    # 补充来自通用需求的专用外设器件（如 RS485 / CAN / Buck 降压），体现不局限于固定模板的扩展能力
    req_low = (user_requirements or spec.get("project_summary") or "").lower()
    existing_refs = {c["designator"] for c in ir_components}
    if ("rs485" in req_low or "485" in req_low) and not any("485" in (c["value"] + c["name"]).lower() for c in ir_components):
        ref_485 = "U_RS485" if "U_RS485" not in existing_refs else "U91"
        ir_components.append({
            "designator": ref_485,
            "name": "RS485 Transceiver",
            "value": "MAX485ESA",
            "package": "SOP-8",
            "lcsc_part": "C19738",
            "library_type": "Basic",
            "zone": "edge_right",
            "locked": False,
            "pins": {"1": "RS485_RO", "2": "RS485_DE", "3": "RS485_DE", "4": "RS485_DI", "5": "GND", "6": "RS485_A", "7": "RS485_B", "8": "+3V3"},
        })
        for pnum, net_name in ir_components[-1]["pins"].items():
            nets_map.setdefault(net_name, []).append({"ref": ref_485, "pin": pnum})

    if ("can" in req_low and "can总线" in req_low or "can_tx" in req_low) and not any("tja1050" in c["value"].lower() for c in ir_components):
        ref_can = "U_CAN" if "U_CAN" not in existing_refs else "U92"
        ir_components.append({
            "designator": ref_can,
            "name": "CAN Transceiver",
            "value": "TJA1050T",
            "package": "SOP-8",
            "lcsc_part": "C2653",
            "library_type": "Basic",
            "zone": "edge_right",
            "locked": False,
            "pins": {"1": "CAN_TX", "2": "GND", "3": "VIN_5V", "4": "CAN_RX", "6": "CANL", "7": "CANH"},
        })
        for pnum, net_name in ir_components[-1]["pins"].items():
            nets_map.setdefault(net_name, []).append({"ref": ref_can, "pin": pnum})

    ir_nets: List[Dict[str, Any]] = []
    for net_name, conns in sorted(nets_map.items()):
        cls_info = classify_net(net_name, stackup)
        ir_nets.append({
            "name": net_name,
            **cls_info,
            "connections": conns,
        })

    ir_obj: Dict[str, Any] = {
        "ir_version": "1.0",
        "project_name": spec.get("project_name") or "TurboPCB_Board",
        "summary": user_requirements or spec.get("project_summary") or "TurboPCB 通用 PCB 电路板设计",
        "generated_at": _now_iso(),
        "board_spec": {
            "layers": stackup["layers"],
            "stackup_code": stackup["code"],
            "width_mm": float(mech.get("width_mm") or 60.0),
            "height_mm": float(mech.get("height_mm") or 40.0),
            "thickness_mm": float(mech.get("thickness_mm") or stackup["thickness_mm"]),
            "se_50_width_mm": stackup.get("se_50_width_mm", 0.25),
            "diff_90_pair_mm": stackup.get("diff_90_pair_mm", [0.16, 0.15]),
            "diff_100_pair_mm": stackup.get("diff_100_pair_mm", [0.14, 0.15]),
            "layer_map": stackup.get("layer_map", []),
        },
        "components": ir_components,
        "nets": ir_nets,
        "layout_directives": synthesize_layout_directives(ir_components, ir_nets, stackup),
        "pinout_ssot": pinout,
    }
    ir_obj["erc_self_check"] = validate_schematic_ir(ir_obj)
    return ir_obj


def ir_file_path(project_dir: str) -> str:
    hw_dir = os.path.join(project_dir, "hardware")
    os.makedirs(hw_dir, exist_ok=True)
    return os.path.join(hw_dir, "schematic_ir.json")


def load_schematic_ir(project_dir: str) -> Optional[Dict[str, Any]]:
    fp = ir_file_path(project_dir)
    if os.path.isfile(fp):
        try:
            with open(fp, "r", encoding="utf8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return None


def save_schematic_ir(project_dir: str, ir_data: Dict[str, Any]) -> Dict[str, Any]:
    ir_data["erc_self_check"] = validate_schematic_ir(ir_data)
    ir_data["updated_at"] = _now_iso()
    fp = ir_file_path(project_dir)
    with open(fp, "w", encoding="utf8") as f:
        json.dump(ir_data, f, indent=2, ensure_ascii=False)
    return ir_data


def synthesize_schematic_ir(
    project_dir: str,
    spec: Dict[str, Any],
    pinout: List[Dict[str, Any]],
    components_plan: List[Dict[str, Any]],
    user_requirements: str = "",
    model_id: str = "",
    username: str = "admin",
    role: str = "user",
    use_llm_enrichment: bool = False,
) -> Dict[str, Any]:
    """生成并落盘通用电路中间表示 `hardware/schematic_ir.json`，可选调用分级大模型补充器件与网表审查意见"""
    rec = recommend_stackup(spec, pinout)
    stackup = rec["selected_stackup"]
    ir_data = _build_ir_from_components_plan(spec, pinout, components_plan, stackup, user_requirements=user_requirements)

    if use_llm_enrichment and user_requirements.strip():
        try:
            from core.llm_client import call_llm_with_usage
            prompt = (
                "请基于以下硬件需求和当前初始电路 IR，返回 JSON 格式的补充器件建议 (`extra_components`) "
                "与电路架构审查建议 (`review_notes`)，严格遵守 ≤6 层板与立创基础库优先原则：\n"
                f"用户需求：{user_requirements[:1500]}\n"
                f"当前器件数：{len(ir_data['components'])}，层数：{stackup['layers']}层 ({stackup['code']})"
            )
            res = call_llm_with_usage(
                prompt=prompt,
                system_prompt="你是 TurboPCB 资深硬件架构师，仅输出合法 JSON，包含 review_notes (string[])。",
                json_mode=True,
                max_tokens=800,
                task_type="schematic_ir",
                model_id=model_id,
                project_dir=project_dir,
                username=username,
                role=role,
            )
            parsed = json.loads(res.get("text") or "{}")
            if isinstance(parsed.get("review_notes"), list):
                ir_data["ai_review_notes"] = [str(x) for x in parsed["review_notes"][:8]]
            ir_data["ai_model_used"] = res.get("model_name", model_id)
        except Exception:
            # 离线或未配置密钥时优雅保留确定性 IR，不阻断主流程
            pass

    return save_schematic_ir(project_dir, ir_data)


VALID_IR_ZONES = {
    "edge_left",
    "edge_left_near",
    "power_stage",
    "power_reg",
    "center_mcu",
    "mcu_decouple",
    "high_speed",
    "analog_sense",
    "edge_top",
    "periph_right",
    "edge_right",
    "periph_bottom",
    "core",
}


def _normalize_ir_zone(raw_zone: Any, designator: str = "", value: str = "") -> str:
    z = str(raw_zone or "").strip().lower().replace("-", "_").replace(" ", "_")
    alias_map = {
        "input": "edge_left",
        "input_conn": "edge_left",
        "usb_in": "edge_left",
        "power": "power_stage",
        "buck_boost": "power_stage",
        "dcdc": "power_stage",
        "switching": "power_stage",
        "ldo": "power_reg",
        "mcu": "center_mcu",
        "controller": "center_mcu",
        "main_ic": "center_mcu",
        "decouple": "mcu_decouple",
        "decoupling": "mcu_decouple",
        "crystal": "mcu_decouple",
        "esd": "high_speed",
        "diff": "high_speed",
        "analog": "analog_sense",
        "sense": "analog_sense",
        "ntc": "analog_sense",
        "debug": "edge_top",
        "swd": "edge_top",
        "output": "edge_right",
        "output_conn": "edge_right",
        "periph": "periph_right",
        "aux": "periph_bottom",
    }
    if z in VALID_IR_ZONES:
        return z
    if z in alias_map:
        return alias_map[z]
    blob = f"{designator} {value}".lower()
    if any(k in blob for k in ("usb-c", "usbc", "type-c", "j1", "xt30", "vin")):
        return "edge_left"
    if any(k in blob for k in ("ind", "uh", "mos", "ao34", "aon", "mr", "shunt", "sw6306", "ip5328")):
        return "power_stage"
    if any(k in blob for k in ("ldo", "1117", "6211", "6206")):
        return "power_reg"
    if any(k in blob for k in ("ntc", "adc", "vref")):
        return "analog_sense"
    if any(k in blob for k in ("swd", "jtag", "uart")):
        return "edge_top"
    if any(k in blob for k in ("esd", "tvs", "usblc", "smbj")):
        return "high_speed"
    if any(k in blob for k in ("485", "can", "usb-a", "out")):
        return "edge_right"
    if re.match(r"^u1\b", designator.lower()):
        return "center_mcu"
    return "periph_bottom"


def build_custom_schematic_ir(
    project_dir: str,
    spec: Dict[str, Any],
    pinout: List[Dict[str, Any]],
    components: List[Dict[str, Any]],
    summary: str = "",
    explicit_nets: Optional[List[Dict[str, Any]]] = None,
    source: str = "ai_engineered_ir",
    save: bool = True,
) -> Dict[str, Any]:
    """将 AI（Antigravity CLI 或 LangGraph Gemini）设计的完整真实器件与引脚级网表构建为标准 Schematic IR。
    带 `custom_ir=True` 标记，后续嘉立创原理图构建、KiCad PCB 布局与 `.eprj3` 导出均以此为唯一事实源，不再被简化模板覆盖。
    """
    mech = spec.get("mechanical") or {}
    ok_l, norm_l, _ = validate_layer_count(mech.get("layers", 4))
    eff_layers = norm_l if ok_l else 4
    stackup = get_stackup_template(eff_layers, str(mech.get("stackup_code") or ""))

    ir_components: List[Dict[str, Any]] = []
    nets_map: Dict[str, List[Dict[str, str]]] = {}
    used_refs: set[str] = set()

    for idx, comp in enumerate(components or [], start=1):
        if not isinstance(comp, dict):
            continue
        ref = str(comp.get("designator") or comp.get("ref") or f"U{idx}").strip().upper()
        if not ref:
            ref = f"U{idx}"
        if ref in used_refs:
            suffix = 2
            while f"{ref}_{suffix}" in used_refs:
                suffix += 1
            ref = f"{ref}_{suffix}"
        used_refs.add(ref)

        val = str(comp.get("value") or comp.get("name") or ref).strip()
        pkg = str(comp.get("package") or comp.get("footprint") or "").strip()
        lcsc_raw = str(comp.get("lcsc_part") or comp.get("lcsc") or "").strip().upper()
        lib_raw = str(comp.get("library_type") or "").strip()
        meta = resolve_lcsc_part_meta(ref, val, pkg, lcsc_raw, lib_raw)
        zone = _normalize_ir_zone(comp.get("zone"), ref, val)
        raw_pins = comp.get("pins") if isinstance(comp.get("pins"), dict) else (comp.get("pad_nets") if isinstance(comp.get("pad_nets"), dict) else {})
        pins_clean: Dict[str, str] = {}
        for pnum, net_name in raw_pins.items():
            pk = str(pnum).strip()
            nv = str(net_name or "").strip()
            if pk and nv:
                pins_clean[pk] = nv
                nets_map.setdefault(nv, []).append({"ref": ref, "pin": pk})

        ir_components.append(
            {
                "designator": ref,
                "name": str(comp.get("name") or val or ref).strip(),
                "value": val,
                "package": meta["package"],
                "lcsc_part": meta["lcsc_part"],
                "library_type": meta["library_type"],
                "zone": zone,
                "locked": bool(comp.get("locked") or comp.get("locked_default") or zone in ("edge_left",)),
                "note": str(comp.get("note") or "").strip(),
                "pins": pins_clean,
            }
        )

    # 合并可选的显式 nets 定义
    for en in explicit_nets or []:
        if not isinstance(en, dict):
            continue
        n_name = str(en.get("name") or "").strip()
        if not n_name:
            continue
        for c_item in en.get("connections") or []:
            if isinstance(c_item, dict) and c_item.get("ref") and c_item.get("pin"):
                entry = {"ref": str(c_item["ref"]).strip().upper(), "pin": str(c_item["pin"]).strip()}
                existing = nets_map.setdefault(n_name, [])
                if entry not in existing:
                    existing.append(entry)

    ir_nets: List[Dict[str, Any]] = []
    for net_name, conns in sorted(nets_map.items()):
        cls_info = classify_net(net_name, stackup)
        ir_nets.append(
            {
                "name": net_name,
                **cls_info,
                "connections": conns,
            }
        )

    ir_obj: Dict[str, Any] = {
        "ir_version": "2.0",
        "custom_ir": True,
        "source": source,
        "project_name": spec.get("project_name") or os.path.basename(project_dir.rstrip(os.sep)) or "TurboPCB_Board",
        "summary": summary or spec.get("project_summary") or "AI 完整架构工程电路 IR",
        "generated_at": _now_iso(),
        "board_spec": {
            "layers": stackup["layers"],
            "stackup_code": stackup["code"],
            "width_mm": float(mech.get("width_mm") or 80.0),
            "height_mm": float(mech.get("height_mm") or 50.0),
            "thickness_mm": float(mech.get("thickness_mm") or stackup["thickness_mm"]),
            "se_50_width_mm": stackup.get("se_50_width_mm", 0.25),
            "diff_90_pair_mm": stackup.get("diff_90_pair_mm", [0.16, 0.15]),
            "diff_100_pair_mm": stackup.get("diff_100_pair_mm", [0.14, 0.15]),
            "layer_map": stackup.get("layer_map", []),
        },
        "components": ir_components,
        "nets": ir_nets,
        "layout_directives": synthesize_layout_directives(ir_components, ir_nets, stackup),
        "pinout_ssot": pinout or [],
    }
    ir_obj["erc_self_check"] = validate_schematic_ir(ir_obj)
    if save and project_dir:
        return save_schematic_ir(project_dir, ir_obj)
    return ir_obj


def ir_to_components_plan(ir_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """将完整 `schematic_ir.json` 转换为 `autorouter.synthesize_or_update_real_pcb` 可直接落板的器件清单。"""
    plan: List[Dict[str, Any]] = []
    for c in (ir_data or {}).get("components") or []:
        if not isinstance(c, dict):
            continue
        ref = str(c.get("designator") or c.get("ref") or "").strip()
        if not ref:
            continue
        pins = c.get("pins") if isinstance(c.get("pins"), dict) else (c.get("pad_nets") if isinstance(c.get("pad_nets"), dict) else {})
        plan.append(
            {
                "ref": ref,
                "name": str(c.get("name") or c.get("value") or ref),
                "value": str(c.get("value") or ref),
                "package": str(c.get("package") or "0603"),
                "lcsc": str(c.get("lcsc_part") or c.get("lcsc") or ""),
                "library_type": str(c.get("library_type") or "Basic"),
                "zone": _normalize_ir_zone(c.get("zone"), ref, str(c.get("value") or "")),
                "locked_default": bool(c.get("locked") or c.get("locked_default")),
                "pad_nets": {str(k): str(v) for k, v in pins.items() if str(k).strip() and str(v or "").strip()},
            }
        )
    return plan

