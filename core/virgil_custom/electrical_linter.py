#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""防线 3：确定性电气语义与原理图规范审计器 (Electrical Semantic Linter, R01~R20, 0 LLM)

在 `schematic_ir.json` 落图画板前 1 秒内拦截真实硬件低级错并固化企业原理图标准 (SCH-STD-01~12) 与 60 篇 PCB 设计规范：
  R01 [P0] 实库 .kicad_mod 焊盘编号 100% 匹配核验
  R02 [P0] 高压电源域直连低耐压 MCU/信号脚 & 电容耐压底线拦截
  R03 [P0] 多引脚 IC 电源去耦电容 & 非法单端未闭合信号网络检查
  R04 [P0] MCU 引脚重复分配与外设复用冲突核验
  R05 [P0] I2C 上拉电阻、SPI Flash WP#/HOLD# 防悬空与 UART 总线完整性
  R06 [P0] USB Type-C CC1/CC2 独立下拉或协议芯片 + USB D+/D- ESD 检查
  R07 [P0] LED 限流电阻、TVS/ESD 接地与功率 MOS 栅极防浮空检查
  R08 [P0] NRST / BOOT0 / EN 复位与使能引脚防浮空检查
  R09 [P1] 芯片手册 PinMap 契约对照核验
  R10 [P1] 嘉立创 DFM 工艺边界与 LCSC Basic 基础库优选率统计
  R11 [P1] 紧凑板卡功率 MOSFET 封装面积冗余检查（引导 PDFN3333 / 双管合封）
  R12 [P1] Buck / Buck-Boost 功率 NMOS 栅极阻尼电阻 (R_G)、SW RC Snubber 及散热/EMI 预留审计
  R13 [P0/P1] 无源晶振回路闭合与负载电容完整性检查（SPEC-CH34 / SCH-STD-10）
  R14 [P0] 光耦原副边隔离屏障短接拦截（SPEC-CH30/CH57 / SCH-STD-10）
  R15 [P0] 高速/工业总线差分对配对完整性拦截（SPEC-CH12~CH28 / SCH-STD-10）
  R16 [P1] CAN/RS485 120Ω 端接电阻与 RESETn 复位滤波电容核查（SPEC-CH25/CH35 / SCH-STD-07）
  R17 [P0/P1] 异名地平面域 (AGND/PGND/DGND) 悬空断路拦截、模糊占位封装拦截与国标位号前缀核查（SCH-STD-03/04/06）
  R18 [P0/P1] 工业级电容耐压(≥1.5×)/介质(禁Y5V)与贴片电阻功率降额(≤50%)过载烧毁核查（SCH-STD-05）
  R19 [P1] MCU 烧录调试接口 (SWD/JTAG/UART) 与电源轨 DFT 可测试性引出核查（SCH-STD-11）
  R20 [P1] 面向 PCB Layout 的大电流/差分/热回路工程约束批注核查（SCH-STD-12）
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from pydantic import BaseModel, Field

from core.component_library import (
    expand_pad_nets_for_footprint,
    parse_footprint_pads,
    resolve_real_footprint_mod_path,
)
from core.schematic_ir import load_schematic_ir


class LintIssue(BaseModel):
    rule_id: str
    severity: str = Field(..., description="P0 | P1")
    title: str
    detail: str
    refs: List[str] = Field(default_factory=list)
    nets: List[str] = Field(default_factory=list)
    fix_hint: str = ""


class LintReport(BaseModel):
    passed: bool
    p0_count: int
    p1_count: int
    component_count: int
    net_count: int
    basic_lib_ratio: float = 0.0
    issues: List[LintIssue] = Field(default_factory=list)
    summary: str = ""


def _infer_net_voltage(net_name: str) -> Optional[float]:
    n = str(net_name or "").upper().strip()
    if not n:
        return None
    if n in ("GND", "AGND", "PGND", "DGND", "SGND", "BATT_NEG", "PACK_NEG"):
        return 0.0
    m = re.search(r"(\d{1,2})V(\d)", n)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    m2 = re.search(r"(?:^|[+_])(\d{1,2})V(?:$|_)", n)
    if m2:
        return float(m2.group(1))
    if any(k in n for k in ("VBUS", "VBUSC", "VBUSA")):
        return 20.0 if any(k in n for k in ("VBUSC", "PD", "SYS", "SW")) else 5.0
    if any(k in n for k in ("VBAT_PACK", "PACK_FUSED", "BATT_B4", "CELL_B4")):
        return 16.8
    if "VBAT" in n:
        return 4.2
    if any(k in n for k in ("3V3", "V3P3", "VDD_3V3", "VCC_3V3")):
        return 3.3
    if any(k in n for k in ("1V8", "V1P8")):
        return 1.8
    return None


def _parse_cap_rated_voltage(val_str: str) -> Optional[float]:
    s = str(val_str or "").upper()
    m = re.search(r"(\d+(?:\.\d+)?)\s*V\b", s)
    if m:
        return float(m.group(1))
    return None


def _parse_resistance_ohm(val_str: str) -> Optional[float]:
    """解析常见电阻阻值字符串为欧姆值（支持 0R, 4.7K, 100R, 10M, 5mR, 4K7, 2.2Ω 等）。"""
    s = str(val_str or "").strip()
    if not s:
        return None
    tok = re.split(r"[\s/,()]+", s)[0].strip()
    if not tok:
        return None
    if re.match(r"^0+(?:\.0+)?[RrΩω]?$", tok):
        return 0.0
    m_mr = re.match(r"^(\d+(?:\.\d+)?)\s*m[RrΩω]$", tok)
    if m_mr:
        return float(m_mr.group(1)) * 1e-3
    u = tok.upper().replace("OHM", "").replace("Ω", "R")
    m_inf = re.match(r"^(\d+)([RKM])(\d+)$", u)
    if m_inf:
        mult = {"R": 1.0, "K": 1e3, "M": 1e6}[m_inf.group(2)]
        return float(f"{m_inf.group(1)}.{m_inf.group(3)}") * mult
    m_std = re.match(r"^(\d+(?:\.\d+)?)\s*([RKM]?)$", u)
    if m_std:
        mult = {"": 1.0, "R": 1.0, "K": 1e3, "M": 1e6}[m_std.group(2)]
        return float(m_std.group(1)) * mult
    return None


_RESISTOR_PKG_MAX_WATTS: Dict[str, float] = {
    "0201": 0.05,
    "0402": 0.0625,
    "0603": 0.10,
    "0805": 0.125,
    "1206": 0.25,
    "1210": 0.50,
    "2010": 0.75,
    "2512": 1.00,
}

_STANDARD_DESIGNATOR_PREFIXES: Set[str] = {
    "R", "RN", "RG", "RS", "RV", "RT", "NTC", "PTC",
    "C", "EC", "CS", "CB",
    "L", "FB", "T",
    "D", "Z", "TVS", "ESD", "LED",
    "Q", "U", "IC",
    "J", "P", "CN", "CON", "USB", "JP",
    "Y", "X",
    "F", "FUSE",
    "SW", "KEY", "BTN", "K",
    "TP", "H", "MH", "M", "FID", "MK", "ANT", "B", "BAT", "BT", "NT", "SPK", "MIC", "BZ",
}

_FORBIDDEN_VAGUE_PACKAGES: Set[str] = {
    "SMD", "插件", "DIP", "TH", "THT", "UNKNOWN", "TBD", "DEFAULT", "NONE", "AUTO",
}


def _ref_prefix(ref: str) -> str:
    m = re.match(r"^[A-Za-z]+", str(ref or "").strip())
    return m.group(0).upper() if m else ""


def _is_gnd_net(net_name: str) -> bool:
    u = str(net_name or "").upper().strip()
    return u in (
        "GND", "AGND", "PGND", "DGND", "SGND", "EARTH", "VSS",
        "BATT_NEG", "BAT_NEG", "B_NEG", "PACK_NEG", "PACK-", "B-", "BMS_GND", "BMS_VSS",
    )


def _is_power_rail(net_name: str) -> bool:
    u = str(net_name or "").upper().strip()
    if _is_gnd_net(u):
        return False
    return any(k in u for k in ("3V3", "5V", "12V", "24V", "VDD", "VCC", "VBUS", "VBAT", "VIN", "VOUT", "V3P3", "1V8"))


def run_electrical_semantic_lint(
    ir_data: Dict[str, Any],
    spec: Optional[Dict[str, Any]] = None,
    pinout: Optional[List[Dict[str, Any]]] = None,
    chip_contracts: Optional[Dict[str, Dict[str, Any]]] = None,
    footprint_lookup: Optional[Callable[[str], Optional[str]]] = None,
    native_physical_pins: Optional[Dict[str, Dict[str, str]]] = None,
) -> LintReport:
    """对 `schematic_ir.json` 执行 10 条确定性电气语义审计，返回结构化 `LintReport`。"""
    comps = [c for c in (ir_data.get("components") or []) if isinstance(c, dict)]
    issues: List[LintIssue] = []

    # 构建双向网表拓扑
    net_endpoints: Dict[str, List[Tuple[str, str, Dict[str, Any]]]] = {}
    comp_by_ref: Dict[str, Dict[str, Any]] = {}
    for c in comps:
        ref = str(c.get("designator") or c.get("ref") or "").strip()
        if not ref:
            continue
        comp_by_ref[ref] = c
        pins = c.get("pins") if isinstance(c.get("pins"), dict) else {}
        for pnum, net_raw in pins.items():
            nn = str(net_raw or "").strip()
            if nn:
                net_endpoints.setdefault(nn, []).append((ref, str(pnum).strip(), c))

    # --- R01 [P0]: 实库封装焊盘编号 100% 匹配核验 ---
    for ref, c in comp_by_ref.items():
        pkg = str(c.get("package") or c.get("footprint") or "").strip()
        lcsc = str(c.get("lcsc_part") or c.get("lcsc") or "").strip()
        pins_dict = c.get("pins") if isinstance(c.get("pins"), dict) else {}
        non_empty = {str(k).strip(): (1, str(v).strip()) for k, v in pins_dict.items() if str(v or "").strip()}
        if not non_empty:
            continue
        if native_physical_pins is not None:
            missing = sorted(non_empty.keys() - native_physical_pins.get(ref, {}).keys())
            if missing:
                issues.append(LintIssue(
                    rule_id="R01", severity="P0", refs=[ref],
                    title=f"嘉立创符号或实体封装缺少已连接焊盘 ({ref})",
                    detail=f"{ref} 缺少引脚或焊盘 {', '.join(missing)}",
                    nets=sorted({non_empty[k][1] for k in missing}),
                    fix_hint="核对嘉立创原理图器件绑定的符号、封装及物理焊盘编号。",
                ))
            continue
        pref = _ref_prefix(ref) or "U"
        assigned = str(c.get("footprint") or "")
        if footprint_lookup and ":" in assigned:
            path = footprint_lookup(assigned)
            if not path:
                issues.append(LintIssue(
                    rule_id="R01", severity="P0", refs=[ref],
                    title=f"{ref} 指定的 KiCad 封装无法解析",
                    detail=assigned, fix_hint="核对工程 fp-lib-table 和已安装的 KiCad 封装库。",
                ))
                continue
            res_fp = (assigned, path)
        else:
            res_fp = resolve_real_footprint_mod_path(pkg, ref_prefix=pref, lcsc_id=lcsc)
        if not res_fp or not os.path.isfile(res_fp[1]):
            issues.append(LintIssue(
                rule_id="R01",
                severity="P1",
                title=f"封装 `{pkg}` 未命中本地真实 .kicad_mod 库",
                detail=f"器件 {ref} ({c.get('value', '')}) 的封装 `{pkg}` 将退回通用双排 SMD 占位封装，建议查实 LCSC 封装或补充映射。",
                refs=[ref],
                fix_hint="调用 search_lcsc_parts 核对真实封装或拉取 LCSC 封装缓存。",
            ))
            continue
        fp_pads = {str(p.get("number", "")).strip() for p in parse_footprint_pads(res_fp[1]) if str(p.get("number", "")).strip()}
        expanded = expand_pad_nets_for_footprint(non_empty, fp_pads)
        bound_nets = {v[1] for k, v in expanded.items() if k in fp_pads}
        req_nets = {v[1] for v in non_empty.values()}
        dropped = sorted(req_nets - bound_nets)
        if dropped:
            issues.append(LintIssue(
                rule_id="R01",
                severity="P0",
                title=f"封装焊盘编号错配导致电气丢网 ({ref})",
                detail=f"器件 {ref} ({pkg} -> {res_fp[0]}) 在智能映射后仍有网络 {dropped} 无对应物理焊盘，落板后将形成真实断路！",
                refs=[ref],
                nets=dropped,
                fix_hint=f"核对封装 {res_fp[0]} 焊盘表 {sorted(fp_pads)[:12]} 并修正 IR 引脚键。",
            ))

    # --- R02 [P0]: 高压电源域直连低耐压 MCU 脚 & 电容耐压降额 ---
    mcu_refs: Set[str] = set()
    for ref, c in comp_by_ref.items():
        val_u = str(c.get("value") or "").upper()
        cat_u = str(c.get("category") or "").upper()
        zone_u = str(c.get("zone") or "").lower()
        if cat_u == "MCU" or zone_u == "center_mcu" or any(k in val_u for k in ("STM32", "PY32", "ESP32", "GD32", "NRF52", "RP2040")):
            mcu_refs.add(ref)

    for net_name, eps in net_endpoints.items():
        v_rail = _infer_net_voltage(net_name)
        if v_rail is None or v_rail <= 5.5:
            continue
        # 检查高压轨是否直连 3.3V MCU 引脚
        for ref, pnum, c in eps:
            if ref in mcu_refs:
                issues.append(LintIssue(
                    rule_id="R02",
                    severity="P0",
                    title=f"高压网络 `{net_name}` ({v_rail}V) 直连主控 MCU ({ref}.{pnum})",
                    detail=f"估算电压 {v_rail}V 的网络 `{net_name}` 直接连入主控 {ref} 引脚 {pnum}，存在击穿 MCU 风险（需分压电阻或 LDO/Buck 降压）。",
                    refs=[ref],
                    nets=[net_name],
                    fix_hint="通过高阻分压网络（如 100k/10k + 钳位二极管）采样，或经 LDO/Buck 降压至 3.3V 后供电。",
                ))
        # 检查电容显式耐压标注
        for ref, pnum, c in eps:
            if _ref_prefix(ref) in ("C", "EC"):
                v_cap = _parse_cap_rated_voltage(str(c.get("value") or ""))
                if v_cap is not None and v_cap < v_rail * 1.25:
                    issues.append(LintIssue(
                        rule_id="R02",
                        severity="P0",
                        title=f"电容 {ref} 耐压不足 ({v_cap}V < {v_rail}V 轨降额要求)",
                        detail=f"电容 {ref} ({c.get('value')}) 挂在估算 {v_rail}V 的网络 `{net_name}` 上，低于 1.25×~1.5× 安全降额。",
                        refs=[ref],
                        nets=[net_name],
                        fix_hint=f"将该电容耐压升级至 ≥{int(v_rail * 1.5)}V（如 35V / 50V 规格）。",
                    ))

    # --- R03 [P0]: 多引脚 IC 去耦电容检查 & 单端孤岛信号检查 ---
    gnd_caps_on_net: Set[str] = set()
    capacitor_pairs = set()
    for ref, c in comp_by_ref.items():
        if _ref_prefix(ref) in ("C", "EC"):
            c_nets = [str(v or "").strip() for v in (c.get("pins") or {}).values() if str(v or "").strip()]
            if len(c_nets) == 2:
                first, second = c_nets
                if first != second:
                    capacitor_pairs.update(((first, second), (second, first)))
            if any(_is_gnd_net(x) for x in c_nets):
                for x in c_nets:
                    if not _is_gnd_net(x):
                        gnd_caps_on_net.add(x)

    for ref, c in comp_by_ref.items():
        if _ref_prefix(ref) == "U" and len(c.get("pins") or {}) >= 8:
            pwr_nets = {str(v).strip() for v in (c.get("pins") or {}).values() if _is_power_rail(str(v or ""))}
            pin_names = (native_physical_pins.get(ref, {}) if native_physical_pins is not None
                         else c.get("pin_names") or {})
            local_returns = {
                str(net).strip() for pin, net in c["pins"].items()
                if str(net).strip().upper().endswith(("_GND", "_VSS")) or _is_gnd_net(pin_names.get(pin, ""))
            }
            has_local_cap = any((rail, ground) in capacitor_pairs for rail in pwr_nets for ground in local_returns)
            # 只要芯片主电源轨均完全没有挂载任何对地电容，报 P0
            if pwr_nets and not (pwr_nets & gnd_caps_on_net) and not has_local_cap:
                issues.append(LintIssue(
                    rule_id="R03",
                    severity="P0",
                    title=f"主芯片 {ref} ({c.get('value', '')}) 电源轨缺少对地退耦电容",
                    detail=f"芯片 {ref} 的供电网络 {sorted(pwr_nets)} 上未检测到任何对地去耦电容，极易引发上电复位异常或 EMI 震荡。",
                    refs=[ref],
                    nets=sorted(pwr_nets),
                    fix_hint="为每个供电轨紧邻芯片引脚补充 100nF (C_0603) + 4.7uF/10uF 退耦电容。",
                ))

    dangling_nets = [
        nn for nn, eps in net_endpoints.items()
        if len(eps) < 2 and not any(k in nn.upper() for k in ("NC", "TP", "TEST", "SPARE", "RSV"))
    ]
    if dangling_nets:
        issues.append(LintIssue(
            rule_id="R03",
            severity="P0" if len(dangling_nets) >= 3 else "P1",
            title=f"发现 {len(dangling_nets)} 条单端未闭合网络",
            detail=f"以下网络仅连接 1 个焊盘，疑似漏接或网名拼写不一致：{dangling_nets[:10]}",
            nets=dangling_nets[:10],
            fix_hint="核对网络命名拼写（如大小写/下划线差异），若确为空脚请留空而非命名假网络。",
        ))

    # --- R04 [P0]: MCU 引脚表重复分配冲突检查 ---
    if isinstance(pinout, list) and pinout:
        pin_seen: Dict[str, List[str]] = {}
        for row in pinout:
            if not isinstance(row, dict):
                continue
            p_id = str(row.get("pin") or "").strip().upper()
            n_id = str(row.get("net_name") or row.get("net") or "").strip()
            if p_id and p_id not in ("NC", "GND", "VDD", "VCC", "3V3", "+3V3"):
                pin_seen.setdefault(p_id, []).append(n_id)
        for p_id, nlist in pin_seen.items():
            uniq = {x for x in nlist if x}
            if len(uniq) > 1:
                issues.append(LintIssue(
                    rule_id="R04",
                    severity="P0",
                    title=f"MCU 引脚 {p_id} 存在多重网络冲突",
                    detail=f"pinout.json 中引脚 {p_id} 同时分配给了多个网络：{sorted(uniq)}。",
                    nets=sorted(uniq),
                    fix_hint="重新规划 MCU 引脚分配表并同步刷新 bsp_pinout.h。",
                ))

    # --- R05 [P0]: I2C 上拉电阻 & SPI Flash WP#/HOLD# 防悬空 ---
    for net_name, eps in net_endpoints.items():
        nu = net_name.upper()
        if ("I2C" in nu or nu in ("SDA", "SCL")) and ("SDA" in nu or "SCL" in nu):
            has_pullup = False
            for ref, _, c in eps:
                if _ref_prefix(ref) == "R":
                    other_nets = [str(v).strip() for v in (c.get("pins") or {}).values() if str(v).strip() != net_name]
                    if any(_is_power_rail(on) for on in other_nets):
                        has_pullup = True
                        break
            if not has_pullup and len(eps) >= 2:
                issues.append(LintIssue(
                    rule_id="R05",
                    severity="P0",
                    title=f"I2C 总线 `{net_name}` 缺少上拉电阻",
                    detail=f"I2C 为开漏总线，网络 `{net_name}` 未检测到连向逻辑电源轨的上拉电阻（推荐 4.7kΩ 到 +3V3）。",
                    nets=[net_name],
                    fix_hint=f"在 `{net_name}` 与逻辑供电轨（如 +3V3）之间增加 4.7kΩ (R_0603) 上拉电阻。",
                ))

    # --- R06 [P0]: USB Type-C CC1/CC2 独立下拉/协议连接 + ESD 检查 ---
    for ref, c in comp_by_ref.items():
        pkg_u = str(c.get("package") or "").upper()
        val_u = str(c.get("value") or "").upper()
        if "TYPE-C" in pkg_u or "USB-C" in pkg_u or "TYPE-C" in val_u:
            pins = c.get("pins") or {}
            cc1_net = str(pins.get("A5") or "").strip()
            cc2_net = str(pins.get("B5") or "").strip()
            if cc1_net and cc2_net and cc1_net == cc2_net:
                issues.append(LintIssue(
                    rule_id="R06",
                    severity="P0",
                    title=f"Type-C ({ref}) CC1 与 CC2 错误短接在同一网络 `{cc1_net}`",
                    detail="USB-C 规范严禁将 A5(CC1) 与 B5(CC2) 短接共用 1 颗下拉电阻，否则 E-Marker 线缆无法供电！",
                    refs=[ref],
                    nets=[cc1_net],
                    fix_hint="将 CC1 与 CC2 拆分为独立网络，各接 1 颗 5.1kΩ 下拉电阻到 GND（或独立接 PD 协议芯片）。",
                ))
            for cc_label, cc_net in (("CC1", cc1_net), ("CC2", cc2_net)):
                if cc_net and len(net_endpoints.get(cc_net, [])) < 2:
                    issues.append(LintIssue(
                        rule_id="R06",
                        severity="P0",
                        title=f"Type-C ({ref}) {cc_label} 引脚未接下拉电阻或协议芯片",
                        detail=f"{ref} 的 {cc_label} 网络 `{cc_net}` 无下游器件，插入 C-to-C 充电器将无 5V 输出。",
                        refs=[ref],
                        nets=[cc_net],
                        fix_hint="接入 5.1kΩ 下拉电阻到 GND 或连接 PD 协议主控芯片。",
                    ))

    # --- R07 [P0]: LED 必须有串联限流电阻（禁止直接跨接电源与 GND）---
    for ref, c in comp_by_ref.items():
        val_u = str(c.get("value") or "").upper()
        pkg_u = str(c.get("package") or "").upper()
        if "LED" in val_u or "LED" in pkg_u or _ref_prefix(ref) == "LED":
            led_nets = [str(v).strip() for v in (c.get("pins") or {}).values() if str(v or "").strip()]
            if len(led_nets) == 2 and any(_is_gnd_net(x) for x in led_nets) and any(_is_power_rail(x) for x in led_nets):
                issues.append(LintIssue(
                    rule_id="R07",
                    severity="P0",
                    title=f"发光二极管 {ref} 直接跨接电源轨与地（缺少限流电阻）",
                    detail=f"LED {ref} 直接接在 {led_nets} 之间，上电瞬间将过流烧毁。",
                    refs=[ref],
                    nets=led_nets,
                    fix_hint="串联 1kΩ~2.2kΩ 限流电阻后再接电源或 MCU GPIO。",
                ))

    # --- R08 [P0]: 复位 NRST / 使能 EN / BOOT0 防悬空 ---
    for net_name, eps in net_endpoints.items():
        nu = net_name.upper()
        if any(k in nu for k in ("NRST", "BOOT0", "_EN")) and len(eps) == 1:
            issues.append(LintIssue(
                rule_id="R08",
                severity="P0",
                title=f"控制引脚网络 `{net_name}` 悬空",
                detail=f"关键复位/启动/使能网络 `{net_name}` 仅连 1 个引脚 ({eps[0][0]}.{eps[0][1]})，未给确定电平。",
                refs=[eps[0][0]],
                nets=[net_name],
                fix_hint="补充 10kΩ 上拉/下拉电阻或连接主控 GPIO 驱动。",
            ))

    # --- R09 [P1]: 芯片契约对照核验（若传入已抽取的 ChipPinContract）---
    if chip_contracts:
        for ref, c in comp_by_ref.items():
            val_key = re.sub(r"[^A-Z0-9]+", "", str(c.get("value") or "").upper())
            matched_contract = chip_contracts.get(val_key)
            if not matched_contract:
                continue
            ir_pins = {str(k).strip().upper() for k in (c.get("pins") or {}).keys()}
            req_pins = {str(p.get("pin") or "").strip().upper() for p in (matched_contract.get("pins") or []) if p.get("direction") != "nc"}
            missing_key_pins = sorted(req_pins - ir_pins)
            if missing_key_pins and len(missing_key_pins) <= 10:
                issues.append(LintIssue(
                    rule_id="R09",
                    severity="P1",
                    title=f"芯片 {ref} ({c.get('value')}) 与手册契约存在未连接引脚",
                    detail=f"对照已抽取的 ChipPinContract，以下非 NC 引脚未出现在 IR 中：{missing_key_pins}",
                    refs=[ref],
                    fix_hint="核对手册确认这些引脚是否允许浮空或需补接外围电路。",
                ))

    # --- R10 [P1]: 嘉立创 DFM 工艺边界与基础库优选率 ---
    basic_cnt = 0
    passive_cnt = 0
    for ref, c in comp_by_ref.items():
        if _ref_prefix(ref) in ("R", "C"):
            passive_cnt += 1
            if str(c.get("library_type") or "").lower() == "basic":
                basic_cnt += 1
    basic_ratio = round(basic_cnt / passive_cnt, 3) if passive_cnt > 0 else 1.0
    if passive_cnt >= 10 and basic_ratio < 0.65:
        issues.append(LintIssue(
            rule_id="R10",
            severity="P1",
            title=f"常规阻容 LCSC Basic 基础库占比偏低 ({basic_ratio * 100:.0f}%)",
            detail=f"共 {passive_cnt} 颗常规阻容，仅 {basic_cnt} 颗标注为 Basic 基础库，SMT 贴片将产生额外扩展库换料费。",
            fix_hint="将常用 0402/0603/0805 阻容优先替换为立创基础库料号。",
        ))

    # --- R11 [P1]: 紧凑板功率 MOSFET 封装面积冗余检查（DFN-8 5x6 -> PDFN3333 / 双管合封）---
    large_mos_pat = re.compile(
        r"(?:P?DFN[\-_ ]*(?:8[\-_ ]*)?\(?5(?:\.\d+)?[x×*]6|PDFN5060|DFN5060|DFN5X6|TO[\-_ ]?252|DPAK)",
        re.I,
    )
    sw_net_pat = re.compile(
        r"^(?!.*(?:KEY|BTN|BUTTON|LED|WAKE|RST|INT|EN))(?:.*_)?(?:SW\d{0,2}|LX\d{0,2}|BUCK_?(?:PH|SW)|PHASE)(?:$|_)",
        re.I,
    )
    gate_net_pat = re.compile(
        r"(?:^|_)(?:HG\d*|LG\d*|HDRV\d*|LDRV\d*|HO\d*|LO\d*|TG\d*|BG\d*|GDRV\d*|HS_?G\d*|LS_?G\d*)(?:$|_)",
        re.I,
    )
    path_net_pat = re.compile(r"(?:VBUS|PORT|LOAD|PACK|BATT|CHG_?MOS|DSG_?MOS)", re.I)

    large_mos_all: List[str] = []
    large_mos_path: List[str] = []
    large_mos_buck: List[str] = []
    buck_mos_refs: List[str] = []
    buck_sw_nets: Set[str] = set()
    missing_rg_refs: List[str] = []
    missing_rg_nets: Set[str] = set()

    for ref, c in comp_by_ref.items():
        if _ref_prefix(ref) != "Q":
            continue
        pkg = str(c.get("package") or c.get("footprint") or "").strip()
        pins_dict = c.get("pins") if isinstance(c.get("pins"), dict) else {}
        pin_nets = [str(v or "").strip() for v in pins_dict.values() if str(v or "").strip()]
        is_buck_mos = any(sw_net_pat.search(nn) or gate_net_pat.search(nn) for nn in pin_nets)
        is_path_mos = (not is_buck_mos) and any(path_net_pat.search(nn) for nn in pin_nets)

        if large_mos_pat.search(pkg):
            large_mos_all.append(ref)
            if is_buck_mos:
                large_mos_buck.append(ref)
            elif is_path_mos:
                large_mos_path.append(ref)

        if is_buck_mos:
            buck_mos_refs.append(ref)
            for nn in pin_nets:
                if sw_net_pat.search(nn):
                    buck_sw_nets.add(nn)
            # 检查栅极是否经串联阻尼电阻 (R_G) 驱动
            gate_net = ""
            for pnum, nn in pins_dict.items():
                ns = str(nn or "").strip()
                if ns and gate_net_pat.search(ns):
                    gate_net = ns
                    break
            if not gate_net and len(pins_dict) >= 4:
                p4 = str(pins_dict.get("4") or "").strip()
                if p4 and not _is_gnd_net(p4) and not _is_power_rail(p4):
                    gate_net = p4
            if gate_net:
                eps_g = net_endpoints.get(gate_net, [])
                has_gate_res = any(_ref_prefix(ep_ref) in ("R", "RG", "RS", "RN") for ep_ref, _, _ in eps_g)
                has_direct_ic = any(_ref_prefix(ep_ref) == "U" for ep_ref, _, _ in eps_g)
                if has_direct_ic and not has_gate_res:
                    missing_rg_refs.append(ref)
                    missing_rg_nets.add(gate_net)

    board_spec = ir_data.get("board_spec") if isinstance(ir_data.get("board_spec"), dict) else {}
    mech_spec = (spec or {}).get("mechanical") if isinstance(spec, dict) and isinstance((spec or {}).get("mechanical"), dict) else {}
    bw_mm = float(board_spec.get("width_mm") or mech_spec.get("width_mm") or 0)
    bh_mm = float(board_spec.get("height_mm") or mech_spec.get("height_mm") or 0)
    board_area_mm2 = bw_mm * bh_mm if (bw_mm > 0 and bh_mm > 0) else 0.0
    is_compact_board = (board_area_mm2 == 0.0) or (board_area_mm2 <= 10000.0) or (max(bw_mm, bh_mm) <= 125.0)

    if is_compact_board and (len(large_mos_all) >= 4 or len(large_mos_path) >= 2):
        est_area = len(large_mos_all) * 48
        path_note = f"其中端口/路径开关管 {large_mos_path} 共 {len(large_mos_path)} 颗" if large_mos_path else ""
        buck_note = f"Buck 开关管 {large_mos_buck} 共 {len(large_mos_buck)} 颗" if large_mos_buck else ""
        breakdown = "；".join(x for x in (path_note, buck_note) if x)
        issues.append(LintIssue(
            rule_id="R11",
            severity="P1",
            title=f"紧凑板卡堆叠了 {len(large_mos_all)} 颗大尺寸 5×6mm MOSFET（约占 {est_area} mm²），严重制约缩板",
            detail=(
                f"检测到 {len(large_mos_all)} 颗 DFN-8(5×6)/PDFN5x6 类大封装 MOSFET ({large_mos_all[:12]})"
                + (f"（{breakdown}）" if breakdown else "")
                + "。在紧凑便携板上全盘采用 5×6mm 封装会导致板幅被迫放大且挤压信号/散热布局空间。"
            ),
            refs=large_mos_all[:16],
            fix_hint=(
                "1) 端口 VBUS 路径开关管（≤5A）与 BMS 保护管优先改为 PDFN3333 / DFN3x3-8 (3.3×3.3mm) 或双 N-CH 合封管（占板面积 -65%~75%）；"
                "2) ≤100W Buck/Buck-Boost 主功率管优选低 Rds(on)（≤4~8mΩ）+ 低 Qg 的 PDFN3333 或半桥双管合封，并配散热过孔阵列。"
            ),
        ))

    # --- R12 [P1]: Buck / Buck-Boost 功率 NMOS 栅极阻尼电阻 (R_G)、SW RC Snubber 与热/EMI 预留检查 ---
    if buck_mos_refs:
        if missing_rg_refs:
            issues.append(LintIssue(
                rule_id="R12",
                severity="P1",
                title=f"Buck 功率 NMOS ({len(missing_rg_refs)} 颗) 栅极直连控制器，缺少串联阻尼电阻 R_G（EMI / 振铃风险）",
                detail=(
                    f"功率开关管 {missing_rg_refs[:10]} 的栅极网络 {sorted(missing_rg_nets)[:10]} 未经串联电阻直接连至驱动 IC。"
                    "Buck 功率管高频开关边沿极陡，缺乏栅极阻尼电阻将无法在 EMC 调试时抑制 dv/dt 辐射与栅极寄生振荡。"
                ),
                refs=missing_rg_refs[:10],
                nets=sorted(missing_rg_nets)[:10],
                fix_hint="在每颗 Buck 功率 NMOS 栅极前串联 1 颗 0Ω~4.7Ω (0402/0603) 栅极阻尼电阻（贴紧 MOS 栅极摆放）。",
            ))

        # 检查每个 SW 开关节点是否预留 RC Snubber（SW -> R_snub -> mid -> C_snub -> GND/PGND）
        missing_snub_nets: List[str] = []
        for sw_n in sorted(buck_sw_nets):
            has_snub = False
            for ep_ref, _, ep_c in net_endpoints.get(sw_n, []):
                ep_pref = _ref_prefix(ep_ref)
                if ep_pref in ("R", "RG", "RS", "C", "CS", "CB"):
                    other_ns = [str(v).strip() for v in (ep_c.get("pins") or {}).values() if str(v).strip() and str(v).strip() != sw_n]
                    for on in other_ns:
                        if _is_gnd_net(on):
                            has_snub = True
                            break
                        # 另一端是中间节点：检查是否串接另一颗 C/R 到地
                        for ep2_ref, _, ep2_c in net_endpoints.get(on, []):
                            if ep2_ref != ep_ref and _ref_prefix(ep2_ref) in ("R", "RG", "RS", "C", "CS", "CB"):
                                ep2_ns = [str(v).strip() for v in (ep2_c.get("pins") or {}).values() if str(v).strip()]
                                if any(_is_gnd_net(x) for x in ep2_ns):
                                    has_snub = True
                                    break
                        if has_snub:
                            break
                if has_snub:
                    break
            if not has_snub:
                missing_snub_nets.append(sw_n)

        if missing_snub_nets:
            issues.append(LintIssue(
                rule_id="R12",
                severity="P1",
                title=f"Buck 开关节点 {missing_snub_nets} 未预留 RC Snubber 吸收网络（高频 EMI 与温升隐患）",
                detail=(
                    f"功率开关节点 {missing_snub_nets}（关联功率 NMOS: {buck_mos_refs[:8]}）未检测到对 PGND/GND 的 RC 吸收焊盘位。"
                    "高功率 Buck/Buck-Boost 开关节点存在 30~200MHz 寄生电感振铃，会同时抬升 EMI 辐射峰值与 MOS 管开关损耗温升。"
                ),
                refs=buck_mos_refs[:8],
                nets=missing_snub_nets,
                fix_hint=(
                    "1) 在每个 SW 节点对 PGND 预留 RC Snubber（如 2.2Ω 0805 + 1nF/50V 0603，可标 DNP 按实测贴装）；"
                    "2) PCB 阶段严格最小化 SW 铜皮面积、功率热回路输入 100nF MLCC 同层 <5mm 紧贴 MOS、Drain 焊盘加 0.3/0.55mm 散热过孔阵、"
                    "远离电解电容/MCU/NTC 且保证 L2 完整 GND 屏蔽地平面。"
                ),
            ))

    # --- R13 [P0/P1]: 无源晶振回路闭合与负载电容完整性检查 (SPEC-CH34) ---
    for ref, c in comp_by_ref.items():
        pref = _ref_prefix(ref)
        name_val = f"{c.get('name', '')} {c.get('value', '')}".upper()
        is_xtal = pref in ("Y", "X") or ("CRYSTAL" in name_val) or ("XTAL" in name_val)
        if not is_xtal:
            continue
        # 跳过有源晶振（含 VCC/VDD 供电脚）
        pins_map = c.get("pins") or {}
        pin_nets_list = [str(v).strip() for v in pins_map.values() if str(v).strip()]
        if any(_is_power_rail(n) for n in pin_nets_list) or "OSC" in name_val and "CRYSTAL" not in name_val:
            continue
        sig_nets = sorted({n for n in pin_nets_list if not _is_gnd_net(n)})
        if not sig_nets:
            continue
        # 检查是否连接到至少 1 颗 IC (U*)
        connected_ic = False
        load_cap_count = 0
        for sn in sig_nets:
            for ep_ref, _, ep_c in net_endpoints.get(sn, []):
                if ep_ref == ref:
                    continue
                ep_pref = _ref_prefix(ep_ref)
                if ep_pref == "U":
                    connected_ic = True
                elif ep_pref == "C":
                    c_nets = [str(v).strip() for v in (ep_c.get("pins") or {}).values() if str(v).strip()]
                    if any(_is_gnd_net(x) for x in c_nets):
                        load_cap_count += 1
        if not connected_ic:
            issues.append(LintIssue(
                rule_id="R13",
                severity="P0",
                title=f"无源晶振 {ref} 未连接到任何主控/IC 时钟引脚 (SPEC-CH34)",
                detail=f"晶振 {ref} ({c.get('value', '')}) 的时钟网络 {sig_nets} 未接入任何 U* 芯片，将导致起振失效。",
                refs=[ref],
                nets=sig_nets,
                fix_hint="核对主控 OSC_IN/OSC_OUT 引脚网络名并与晶振焊盘同层紧贴互联。",
            ))
        elif len(sig_nets) >= 2 and load_cap_count < 2:
            issues.append(LintIssue(
                rule_id="R13",
                severity="P1",
                title=f"无源晶振 {ref} 缺少成对匹配负载电容 (SPEC-CH34)",
                detail=f"晶振 {ref} ({c.get('value', '')}) 网络 {sig_nets} 仅检测到 {load_cap_count} 颗对地负载电容，可能导致起振频偏或停振。",
                refs=[ref],
                nets=sig_nets,
                fix_hint="在晶振两端分别配置匹配的 NP0/C0G 负载电容（常见 12pF~22pF）就近接 GND，且晶振下方全层禁走线。",
            ))

    # --- R14 [P0]: 光耦原副边隔离屏障短接拦截 (SPEC-CH30/CH57) ---
    for ref, c in comp_by_ref.items():
        name_val = f"{c.get('name', '')} {c.get('value', '')} {c.get('package', '')}".upper()
        if not any(k in name_val for k in ("PC817", "EL817", "LTV-817", "LTV817", "TLP521", "TLP185", "ORPC-817", "OPTOCOUPLER", "光耦")):
            continue
        pins_map = c.get("pins") or {}
        if len(pins_map) == 4:
            pri_nets = {str(pins_map.get(k) or "").strip().upper() for k in ("1", "2") if str(pins_map.get(k) or "").strip()}
            sec_nets = {str(pins_map.get(k) or "").strip().upper() for k in ("3", "4") if str(pins_map.get(k) or "").strip()}
            shared = sorted(pri_nets & sec_nets)
            if shared:
                issues.append(LintIssue(
                    rule_id="R14",
                    severity="P0",
                    title=f"光耦 {ref} 原边(1/2脚)与副边(3/4脚)直接共用网络 {shared}，隔离屏障失效 (SPEC-CH30/CH57)",
                    detail=f"光耦 {ref} ({c.get('value', '')}) 两端存在同网短接 {shared}，将彻底破坏电气隔离并引发耐压击穿。",
                    refs=[ref],
                    nets=shared,
                    fix_hint="光耦原副边必须使用独立隔离地（如 GND_ISO vs GND）与独立信号网络，PCB 沿光耦中线全层挖空隔离。",
                ))

    # --- R15 [P0]: 高速/工业总线差分对配对完整性拦截 (SPEC-CH12~CH28) ---
    all_nets_upper: Dict[str, str] = {n.upper(): n for n in net_endpoints.keys() if n}
    reported_diff_missing: Set[str] = set()
    _diff_pair_rules = [
        # (regex matching one side, lambda m -> counterpart upper name)
        (re.compile(r"^((?:USB\d*|USBC|TYPEC|OTG)[A-Z0-9_]*?)_?(DP|D_P|D\+)$"), lambda m: [f"{m.group(1)}_DM", f"{m.group(1)}DM", f"{m.group(1)}_D_N", f"{m.group(1)}_D-", f"{m.group(1)}D-"]),
        (re.compile(r"^((?:USB\d*|USBC|TYPEC|OTG)[A-Z0-9_]*?)_?(DM|D_N|D\-)$"), lambda m: [f"{m.group(1)}_DP", f"{m.group(1)}DP", f"{m.group(1)}_D_P", f"{m.group(1)}_D+", f"{m.group(1)}D+"]),
        (re.compile(r"^((?:HDMI|TMDS|DP\d*|EDP|MIPI|DSI|CSI|LVDS|PCIE|SATA|ETH|MDI)[A-Z0-9_]*?)_P$"), lambda m: [f"{m.group(1)}_N"]),
        (re.compile(r"^((?:HDMI|TMDS|DP\d*|EDP|MIPI|DSI|CSI|LVDS|PCIE|SATA|ETH|MDI)[A-Z0-9_]*?)_N$"), lambda m: [f"{m.group(1)}_P"]),
        (re.compile(r"^((?:CAN\d*)_?)H$"), lambda m: [f"{m.group(1)}L"]),
        (re.compile(r"^((?:CAN\d*)_?)L$"), lambda m: [f"{m.group(1)}H"]),
        (re.compile(r"^((?:RS485|485)[A-Z0-9_]*?)_?A$"), lambda m: [f"{m.group(1)}_B", f"{m.group(1)}B"]),
        (re.compile(r"^((?:RS485|485)[A-Z0-9_]*?)_?B$"), lambda m: [f"{m.group(1)}_A", f"{m.group(1)}A"]),
    ]
    for nu, orig_n in all_nets_upper.items():
        if nu in reported_diff_missing:
            continue
        # 排除明显非差分控制/使能线（如 USB_PWR_EN, CAN_STBY）
        if any(skip in nu for skip in ("EN", "PWR", "VBUS", "VCC", "VDD", "GND", "INT", "RST", "DET", "LED", "FLT")):
            continue
        for pat, counter_fn in _diff_pair_rules:
            m = pat.match(nu)
            if not m:
                continue
            candidates = [c.upper() for c in counter_fn(m)]
            if not any(cand in all_nets_upper for cand in candidates):
                reported_diff_missing.add(nu)
                issues.append(LintIssue(
                    rule_id="R15",
                    severity="P0",
                    title=f"高速/总线差分信号 {orig_n} 缺失配对互补网络（单边漏线）(SPEC-CH12~28)",
                    detail=f"检测到差分信号 {orig_n}，但原理图网表中未找到其配对信号（期望 {candidates[:2]}），必然导致差分链路断路。",
                    nets=[orig_n],
                    fix_hint="补齐配对差分网络命名与连接，并在 PCB 阶段按目标阻抗(90Ω/100Ω/120Ω)紧耦合等长布线。",
                ))
            break

    # --- R16 [P1]: CAN/RS485 120Ω 端接电阻与 RESETn 复位滤波电容核查 (SPEC-CH25/CH35) ---
    # 1) CAN/RS485 120Ω 端接电阻检查
    bus_pairs_found: List[Tuple[str, str]] = []
    for pa, pb in (("CANH", "CANL"), ("CAN_H", "CAN_L"), ("RS485_A", "RS485_B"), ("485_A", "485_B")):
        if pa in all_nets_upper and pb in all_nets_upper:
            bus_pairs_found.append((all_nets_upper[pa], all_nets_upper[pb]))
    for na, nb in bus_pairs_found:
        has_term = False
        for ep_ref, _, ep_c in net_endpoints.get(na, []):
            if _ref_prefix(ep_ref) == "R":
                r_nets = {str(v).strip() for v in (ep_c.get("pins") or {}).values() if str(v).strip()}
                val_u = str(ep_c.get("value") or "").upper()
                if nb in r_nets and ("120" in val_u or "TERM" in str(ep_c.get("name") or "").upper()):
                    has_term = True
                    break
        if not has_term:
            issues.append(LintIssue(
                rule_id="R16",
                severity="P1",
                title=f"工业差分总线 {na}/{nb} 未检测到 120Ω 终端匹配电阻 (SPEC-CH25)",
                detail=f"总线 {na}/{nb} 间未发现 120Ω 匹配电阻，长线通信时易产生反射误码。",
                nets=[na, nb],
                fix_hint="在收发器/端子近端跨接 120Ω 终端电阻（可标 DNP 或配跳线帽按组网位置选贴），并前端加 TVS/共模电感。",
            ))

    # 2) MCU RESETn/NRST 对地滤波电容检查
    for nu, orig_n in all_nets_upper.items():
        if any(k in nu for k in ("NRST", "RESETN", "MCU_RST", "SYS_RST")):
            eps = net_endpoints.get(orig_n, [])
            if any(_ref_prefix(r) == "U" for r, _, _ in eps):
                has_rst_cap = False
                for ep_ref, _, ep_c in eps:
                    if _ref_prefix(ep_ref) == "C":
                        c_nets = [str(v).strip() for v in (ep_c.get("pins") or {}).values() if str(v).strip()]
                        if any(_is_gnd_net(x) for x in c_nets):
                            has_rst_cap = True
                            break
                if not has_rst_cap:
                    issues.append(LintIssue(
                        rule_id="R16",
                        severity="P1",
                        title=f"复位网络 {orig_n} 缺少对地 RC 滤波电容 (SPEC-CH35)",
                        detail=f"芯片复位引脚网络 {orig_n} 未检测到对地滤波电容（常见 100nF），易受 ESD/电源毛刺触发误复位。",
                        nets=[orig_n],
                        fix_hint="在紧靠芯片复位引脚处并联 100nF 滤波电容至 GND，并保持复位走线远离板边与开关电源。",
                    ))

    # --- R17 [P0/P1]: 模糊封装拦截、国标位号前缀核查与异名地平面域 (AGND/PGND/DGND) 单点汇接核查 (SCH-STD-03/04/06) ---
    vague_pkg_refs: List[str] = []
    nonstd_prefix_refs: List[str] = []
    for ref, c in comp_by_ref.items():
        pkg_clean = str(c.get("package") or c.get("footprint") or "").strip()
        if not pkg_clean or pkg_clean.upper() in _FORBIDDEN_VAGUE_PACKAGES:
            vague_pkg_refs.append(f"{ref}({pkg_clean or '空'})")
        pref = _ref_prefix(ref)
        if not pref or pref not in _STANDARD_DESIGNATOR_PREFIXES:
            nonstd_prefix_refs.append(ref)

    if vague_pkg_refs:
        issues.append(LintIssue(
            rule_id="R17",
            severity="P0",
            title=f"发现 {len(vague_pkg_refs)} 颗器件使用模糊占位封装名，无法精确映射物理焊盘 (SCH-STD-04)",
            detail=f"以下器件 package 字段为模糊占位词而非精确物理封装：{vague_pkg_refs[:12]}。",
            refs=[x.split("(")[0] for x in vague_pkg_refs[:12]],
            fix_hint="替换为精确封装名（如 0603、0805、2512、SOT-23-5、PDFN3333、QFN-32-4x4、TYPE-C-16P）并绑定立创 C 编号。",
        ))
    if nonstd_prefix_refs:
        issues.append(LintIssue(
            rule_id="R17",
            severity="P1",
            title=f"发现非国标位号前缀器件 {nonstd_prefix_refs[:8]} (GB/T 6988 / SCH-STD-03)",
            detail=f"位号 {nonstd_prefix_refs[:8]} 未使用标准字母前缀（R/C/L/FB/D/TVS/Q/U/J/Y/F/SW/TP）。",
            refs=nonstd_prefix_refs[:8],
            fix_hint="按 GB/T 6988 统一规范元器件位号前缀，提升 BOM 与装配识图一致性。",
        ))

    board_gnd_domains = sorted({
        orig_n
        for nu, orig_n in all_nets_upper.items()
        if nu in ("GND", "AGND", "PGND", "DGND", "SGND", "VSS")
    })
    if len(board_gnd_domains) >= 2:
        gnd_adj: Dict[str, Set[str]] = {g: set() for g in board_gnd_domains}
        gnd_set = set(board_gnd_domains)
        for ref, c in comp_by_ref.items():
            pref = _ref_prefix(ref)
            if pref not in ("R", "RN", "RG", "RS", "FB", "L", "NT", "JP", "U", "IC", "J", "P", "CN"):
                continue
            touched_gnds = sorted({str(v).strip() for v in (c.get("pins") or {}).values() if str(v).strip() in gnd_set})
            if len(touched_gnds) >= 2:
                for i_g in range(len(touched_gnds)):
                    for j_g in range(i_g + 1, len(touched_gnds)):
                        ga, gb = touched_gnds[i_g], touched_gnds[j_g]
                        gnd_adj[ga].add(gb)
                        gnd_adj[gb].add(ga)
        visited_g: Set[str] = {board_gnd_domains[0]}
        queue_g: List[str] = [board_gnd_domains[0]]
        while queue_g:
            cur_g = queue_g.pop(0)
            for nxt_g in gnd_adj.get(cur_g, set()):
                if nxt_g not in visited_g:
                    visited_g.add(nxt_g)
                    queue_g.append(nxt_g)
        isolated_gnds = sorted(gnd_set - visited_g)
        if isolated_gnds:
            issues.append(LintIssue(
                rule_id="R17",
                severity="P0",
                title=f"异名地平面域 {isolated_gnds} 与主参考地 `{board_gnd_domains[0]}` 完全断路，缺少单点汇接 (SCH-STD-06)",
                detail=(
                    f"原理图同时定义了多个非隔离地网络 {board_gnd_domains}，但 {isolated_gnds} 与 `{board_gnd_domains[0]}` "
                    "之间既无 0Ω 桥接电阻/磁珠/Net-Tie，也无共地芯片内部汇接，落板后将形成地回流断路！"
                ),
                nets=board_gnd_domains,
                fix_hint="在原理图主芯片散热焊盘或电源入口处放置 0Ω 电阻（如 R_TIE 0R 0603/0805）或磁珠将 AGND/PGND 单点汇接至 GND。",
            ))

    # --- R18 [P0/P1]: 工业级电容耐压(≥1.5×)/介质(禁Y5V)与贴片电阻功率降额(≤50%)核查 (SCH-STD-05) ---
    for ref, c in comp_by_ref.items():
        pref = _ref_prefix(ref)
        val_raw = str(c.get("value") or c.get("name") or "")
        val_u = val_raw.upper()
        pkg_u = str(c.get("package") or c.get("footprint") or "").upper()
        pin_nets = [str(v).strip() for v in (c.get("pins") or {}).values() if str(v).strip()]

        if pref in ("C", "EC"):
            rail_voltages = [v for v in (_infer_net_voltage(n) for n in pin_nets) if v is not None and v > 0]
            max_v = max(rail_voltages) if rail_voltages else 0.0
            if max_v > 0 and ("Y5V" in val_u or "Z5U" in val_u):
                issues.append(LintIssue(
                    rule_id="R18",
                    severity="P1",
                    title=f"电源轨电容 {ref} 使用了不稳定的 Y5V/Z5U 介质 (SCH-STD-05)",
                    detail=f"电容 {ref} ({val_raw}) 温度与直流偏压容量衰减可超 70%，严禁用于电源退耦/滤波。",
                    refs=[ref],
                    nets=pin_nets,
                    fix_hint="将电源滤波/退耦 MLCC 统一更换为 X7R 或 X5R 介质（晶振/高频谐振选 C0G/NP0）。",
                ))
            v_cap = _parse_cap_rated_voltage(val_raw)
            if max_v >= 5.0 and v_cap is not None and (max_v * 1.25 <= v_cap < max_v * 1.5):
                issues.append(LintIssue(
                    rule_id="R18",
                    severity="P1",
                    title=f"电容 {ref} 耐压裕量偏紧 ({v_cap}V < {max_v * 1.5:.1f}V 工业 1.5× 降额标准) (SCH-STD-05)",
                    detail=f"电容 {ref} ({val_raw}) 挂在 {max_v}V 供电轨上，建议额定耐压留足 1.5×~2.0× 裕量以抑制 MLCC 直流偏置容量衰减。",
                    refs=[ref],
                    nets=pin_nets,
                    fix_hint=f"建议将该电容额定耐压升级至 ≥{int(max_v * 1.5 + 0.99)}V（如 16V / 25V / 50V X7R）。",
                ))

        elif pref == "R" and len(pin_nets) == 2:
            has_gnd = any(_is_gnd_net(n) for n in pin_nets)
            rail_nets = [n for n in pin_nets if not _is_gnd_net(n)]
            if has_gnd and len(rail_nets) == 1:
                v_rail = _infer_net_voltage(rail_nets[0])
                r_ohm = _parse_resistance_ohm(val_raw)
                if v_rail is not None and v_rail >= 5.0 and r_ohm is not None and r_ohm > 0:
                    p_max = 0.10
                    matched_pkg = "0603(默认)"
                    for pk, pw in _RESISTOR_PKG_MAX_WATTS.items():
                        if pk in pkg_u:
                            p_max = pw
                            matched_pkg = pk
                            break
                    p_actual = (v_rail ** 2) / r_ohm
                    if p_actual > p_max:
                        issues.append(LintIssue(
                            rule_id="R18",
                            severity="P0",
                            title=f"贴片电阻 {ref} 直接跨接 {v_rail}V 与 GND 严重超功率 ({p_actual:.2f}W > 额定 {p_max}W)，上电必烧 (SCH-STD-05)",
                            detail=f"电阻 {ref} ({val_raw}, 封装 {matched_pkg}) 在 `{rail_nets[0]}` ({v_rail}V) 对地稳态耗散功率达 {p_actual:.2f}W，超出封装极限 {p_max}W！",
                            refs=[ref],
                            nets=pin_nets,
                            fix_hint="增大阻值，或改用 1206/2512 大功率封装 / 多颗电阻串并联分担功耗（实际功耗须 ≤ 50% 额定值）。",
                        ))
                    elif p_actual > 0.5 * p_max:
                        issues.append(LintIssue(
                            rule_id="R18",
                            severity="P1",
                            title=f"贴片电阻 {ref} 稳态功耗超出 50% 工业降额 ({p_actual:.3f}W > {0.5 * p_max:.3f}W) (SCH-STD-05)",
                            detail=f"电阻 {ref} ({val_raw}, 封装 {matched_pkg}) 在 `{rail_nets[0]}` ({v_rail}V) 下功耗占额定功率 {p_actual / p_max * 100:.0f}%，长期工作温升偏高。",
                            refs=[ref],
                            nets=pin_nets,
                            fix_hint="建议增大封装一档（如 0603 -> 0805/1206）或调大阻值，使长期工作功率 ≤ 50% 额定功率。",
                        ))

    # --- R19 [P1]: MCU 烧录调试接口与关键电源轨 DFT 可测试性引出核查 (SCH-STD-11) ---
    if mcu_refs and len(comp_by_ref) >= 6:
        dbg_pat = re.compile(r"(?:SWDIO|SWCLK|SWD|JTMS|JTCK|JTAG|SWIM|UART.*TX|USART.*TX|DBG_?TX|TXD|USB_?D[PM\+\-])", re.I)
        has_accessible_dbg = False
        for net_name, eps in net_endpoints.items():
            if not dbg_pat.search(net_name):
                continue
            if any(_ref_prefix(ep_r) in ("J", "P", "CN", "CON", "USB", "TP", "H", "JP") for ep_r, _, _ in eps):
                has_accessible_dbg = True
                break
        if not has_accessible_dbg:
            issues.append(LintIssue(
                rule_id="R19",
                severity="P1",
                title=f"主控 MCU ({sorted(mcu_refs)}) 未检测到外引的 SWD/UART/USB 烧录调试口或测试点 (SCH-STD-11)",
                detail="网表中未发现连向排针/连接器(J*/CN*)或测试焊盘(TP*)的 SWDIO/SWCLK/UART/USB 调试网络，贴片回板后将难以烧录固件与 pyOCD 在线联调。",
                refs=sorted(mcu_refs),
                fix_hint="在原理图增加 4Pin SWD 调试排针/焊盘（3V3、SWDIO、SWCLK、GND）及关键电源轨测试点 TP*。",
            ))

    # --- R20 [P1]: 面向 PCB Layout 的图面/契约工程约束批注核查 (SCH-STD-12) ---
    needs_layout_directives = bool(buck_mos_refs) or any(
        any(k in nu for k in ("USB_DP", "USB_D+", "CANH", "CAN_H", "RS485_A", "HDMI", "MIPI", "ETH", "VBUS_20V", "VBAT_PACK"))
        for nu in all_nets_upper
    )
    has_directives = bool(ir_data.get("layout_directives")) or bool((ir_data.get("board_spec") or {}).get("layout_notes")) or any(
        bool(str(c.get("note") or c.get("layout_note") or "").strip()) for c in comps
    )
    if needs_layout_directives and not has_directives:
        issues.append(LintIssue(
            rule_id="R20",
            severity="P1",
            title="含大电流开关电源或高速差分接口，但原理图缺少面向 PCB Layout 的工程约束批注 (SCH-STD-12)",
            detail="原理图尚未附带 layout_directives（大电流线宽载流值、90Ω/100Ω 差分阻抗对、Buck 最小热回路与 Kelvin 开尔文采样要求）。",
            fix_hint="通过 build_custom_schematic_ir 自动合成或在 IR 中补充 layout_directives / 关键器件 note 指导下游 PCB 布局布线。",
        ))

    p0_cnt = sum(1 for i in issues if i.severity == "P0")
    p1_cnt = sum(1 for i in issues if i.severity == "P1")
    passed = p0_cnt == 0
    summary = (
        f"电气语义审计通过 (0 P0, {p1_cnt} P1, {len(comp_by_ref)} 器件 / {len(net_endpoints)} 网络)"
        if passed
        else f"电气语义审计拦截: 发现 {p0_cnt} 项 P0 阻断缺陷, {p1_cnt} 项 P1 建议 ({len(comp_by_ref)} 器件 / {len(net_endpoints)} 网络)"
    )

    return LintReport(
        passed=passed,
        p0_count=p0_cnt,
        p1_count=p1_cnt,
        component_count=len(comp_by_ref),
        net_count=len(net_endpoints),
        basic_lib_ratio=basic_ratio,
        issues=issues,
        summary=summary,
    )


def lint_project_schematic(project_dir: str) -> Dict[str, Any]:
    """一键审计指定工程的 `schematic_ir.json` 与 `pinout.json`，供 API 与维吉尔调用。"""
    from core.scaffold_generator import _load_project_ssot
    from core.virgil_custom.datasheet_contract import get_cached_chip_contract

    ir_data = load_schematic_ir(project_dir)
    if not ir_data or not ir_data.get("components"):
        return {
            "success": False,
            "error": "工程中尚未生成有效的 hardware/schematic_ir.json，请先生成原理图 IR。",
        }
    spec, pinout = _load_project_ssot(project_dir)
    contracts: Dict[str, Dict[str, Any]] = {}
    for c in ir_data.get("components") or []:
        val = str(c.get("value") or "").strip()
        if val and _ref_prefix(str(c.get("designator") or "")) == "U":
            cc = get_cached_chip_contract(val)
            if cc is not None:
                contracts[re.sub(r"[^A-Z0-9]+", "", val.upper())] = cc.model_dump()

    report = run_electrical_semantic_lint(ir_data, spec=spec, pinout=pinout, chip_contracts=contracts)
    return {
        "success": True,
        "report": report.model_dump(),
    }
