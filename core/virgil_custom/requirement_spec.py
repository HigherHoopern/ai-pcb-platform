#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""防线 0：五段式需求澄清与规格冻结门禁 (Enhanced 01~05 Requirement Specification Gate)

核心目标：彻底杜绝因用户初始需求模糊导致的“电气 0 报错但产品装不进壳/待机跑电/贴片贵/固件引脚不匹配”返工。
严格按硬件与固件协同立项五大维度结构化梳理：
  ● 01 定位与供电指标：用途、输入电压/电池串数、峰值/连续电流、逻辑电源树（Buck vs LDO）、待机功耗与唤醒方式
  ● 02 核心芯片选型：主控与功率/驱动/保护芯片（自动从 docs/requirements 识别）、封装/SMT 基础库偏好、资料冲突裁决基准
  ● 03 外设接口与保护：对外接口、总线独立/电平隔离、硬件保护（熔断/TVS/ESD/防倒灌/过流关断）、SWD 调试与 NTC 测温口
  ● 04 布局布线与工艺结构：层数、板框尺寸与接口朝向/限高、单双面贴片与铜厚/沉金工艺、原理图分块、PCB 分区与关键走线/GND 铺铜
  ● 05 交付与固件边界：目标 EDA 引擎（KiCad 10 / 嘉立创专业版）、BOM/CPL/Gerber 生产包验收口径、同步 C 固件驱动范围

工作流：
  1. 用户照常提自然语言需求 + 上传参考资料（无需强迫用户按模板重写）；
  2. 维吉尔自动读取目录参考资料并生成五段式《硬件规格确认单》（✅ 已确认项 + ❓ 缺口与工程推荐值），落盘为 draft；
  3. 只要存在未确认的 ❓ 阻断缺口，先向用户展示确认单并暂停开画；
  4. 用户回复“确认/按推荐开画”或微调某几项后，冻结写入 `hardware/requirement_spec.json` (status="confirmed") 作为全链路 SSOT，
     后续防线 4（独立 Critic）会拿着这份冻结规格单逐条执行【01~05 需求覆盖率对抗审校】！
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from core.virgil_custom.config import resolve_custom_role_llm_config


SPEC_REL_PATH = os.path.join("hardware", "requirement_spec.json")


class ClarificationQuestion(BaseModel):
    id: str = Field(..., description="问题编号，如 Q01")
    section: Literal["01", "02", "03", "04", "05"] = Field(..., description="所属五段式章节 (01~05)")
    question: str = Field(..., description="需向用户确认的核心工程问题")
    recommended: str = Field(..., description="维吉尔给出的工程推荐默认值")
    options: List[str] = Field(default_factory=list, description="2~4 个典型可选方案")
    impact: str = Field(default="", description="该决策影响的硬件器件、工艺、耐压或固件边界")
    resolved: bool = Field(default=False)
    answer: str = Field(default="")


class PositioningPowerSpec(BaseModel):
    application: str = Field(default="", description="用途与产品定位")
    input_power: str = Field(default="", description="输入电源类型、电池串数与电压范围")
    max_power_or_current: str = Field(default="", description="连续电流与峰值/浪涌功率")
    logic_rails: str = Field(default="", description="逻辑/辅助电源树方案（如高压 Buck 转 3.3V）")
    standby_and_wakeup: str = Field(default="", description="待机低功耗指标与唤醒/软开关策略")
    confirmed_items: List[str] = Field(default_factory=list)


class CoreChipsSpec(BaseModel):
    mcu: str = Field(default="", description="主控 MCU 型号与封装")
    power_or_driver_ics: List[str] = Field(default_factory=list, description="电源/快充/驱动/BMS 主芯片")
    memory_and_display: List[str] = Field(default_factory=list, description="存储/显示屏/通信模组")
    package_and_sourcing_policy: str = Field(default="", description="封装与可制造性/立创 SMT 基础库偏好")
    doc_conflict_policy: str = Field(default="", description="口述需求与参考目录 PDF/EVB 冲突时的裁决基准")
    confirmed_items: List[str] = Field(default_factory=list)


class PeripheralsProtectionSpec(BaseModel):
    external_interfaces: List[str] = Field(default_factory=list, description="对外连接器与通信接口")
    user_io: List[str] = Field(default_factory=list, description="按键/LED/传感器/显示屏交互")
    bus_and_level_isolation: str = Field(default="", description="总线划分（独立/复用）与高低压电平隔离防倒灌策略")
    debug_and_sensing_ports: str = Field(default="", description="烧录调试口（SWD/UART/BOOT）与 NTC 测温路数")
    hardware_protections: List[str] = Field(default_factory=list, description="过流/过压/短路/熔断/TVS/ESD/防倒灌等硬件保护")
    confirmed_items: List[str] = Field(default_factory=list)


class LayoutRoutingSpec(BaseModel):
    layers: int = Field(default=4, description="建议或确认的 PCB 层数 (1/2/4/6)")
    board_size_mm: str = Field(default="", description="目标板框长×宽×厚，如 98×58×1.6mm")
    mechanical_constraints: str = Field(default="", description="接口出边朝向、安装孔、外壳与器件限高约束")
    copper_and_finish: str = Field(default="", description="铜厚（1oz/2oz）与表面工艺（喷锡 HASL / 沉金 ENIG）")
    assembly_sides: str = Field(default="", description="单面贴片还是双面贴片及背面限高")
    schematic_blocks: List[str] = Field(default_factory=list, description="原理图功能分块")
    pcb_zones_and_critical_nets: List[str] = Field(default_factory=list, description="PCB 分区、大电流热回路、采样/敏感线与 GND 铺铜要点")
    confirmed_items: List[str] = Field(default_factory=list)


class DeliveryFirmwareSpec(BaseModel):
    eda_engine: str = Field(default="KiCad 10 原生工程", description="目标 EDA 输出格式（KiCad 10 / 嘉立创专业版）")
    fab_outputs: str = Field(default="ERC=0 / DRC=0 / 未连=0，直出 BOM + CPL + Gerber 生产包", description="硬件验收口径与生产交付包")
    firmware_scope: str = Field(default="", description="是否同步生成可编译嵌入式 C 固件及覆盖的驱动模块")
    confirmed_items: List[str] = Field(default_factory=list)


class FourPartRequirementSpec(BaseModel):
    """兼容原类名，内部完整承载增强五段式（01~05）硬件与固件规格书。"""

    project_name: str = Field(default="未命名工程")
    status: Literal["draft", "confirmed"] = Field(default="draft")
    version: int = Field(default=1)
    frozen_at: str = Field(default="")
    raw_user_prompt: str = Field(default="")
    referenced_docs: List[str] = Field(default_factory=list)
    sec01_positioning_power: PositioningPowerSpec = Field(default_factory=PositioningPowerSpec)
    sec02_core_chips: CoreChipsSpec = Field(default_factory=CoreChipsSpec)
    sec03_peripherals_protection: PeripheralsProtectionSpec = Field(default_factory=PeripheralsProtectionSpec)
    sec04_layout_routing: LayoutRoutingSpec = Field(default_factory=LayoutRoutingSpec)
    sec05_delivery_firmware: DeliveryFirmwareSpec = Field(default_factory=DeliveryFirmwareSpec)
    open_questions: List[ClarificationQuestion] = Field(default_factory=list)
    user_confirmation_note: str = Field(default="")


def get_requirement_spec_path(project_dir: str) -> str:
    return os.path.join(project_dir, SPEC_REL_PATH)


def load_requirement_spec(project_dir: str) -> Optional[FourPartRequirementSpec]:
    path = get_requirement_spec_path(project_dir)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return FourPartRequirementSpec.model_validate(data)
    except Exception:
        return None


def save_requirement_spec(project_dir: str, spec: FourPartRequirementSpec) -> str:
    path = get_requirement_spec_path(project_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(spec.model_dump(), f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)
    return path


def discover_project_reference_hints(project_dir: str) -> Dict[str, Any]:
    """扫描工程 docs/requirements/ 目录，提取所有 PDF/原理图/图纸文件名及可识别芯片/屏型号。"""
    req_root = os.path.join(project_dir, "docs", "requirements")
    files: List[str] = []
    if os.path.isdir(req_root):
        for r, _, fns in os.walk(req_root):
            for fn in sorted(fns):
                if fn.startswith("."):
                    continue
                rel = os.path.relpath(os.path.join(r, fn), project_dir)
                files.append(rel)

    detected_tokens: List[str] = []
    seen = set()
    # 先按下划线/空格/加号/中文字符切分文件名，再识别典型 IC / 屏 / EVB 型号 token（如 SW6306V / PY32F032K18U7TR / TK0128F25K / SH366005）
    token_re = re.compile(r"^[A-Z]{2,6}[0-9]{2,6}[A-Z0-9-]{0,12}$")
    skip_words = {"PDF", "SCH", "BOM", "PCB", "V0", "V1", "V2", "CV2", "NOR", "FLASH", "MCU", "MPU", "SOC", "EVB", "ADAPTER"}
    for rel in files:
        base = os.path.splitext(os.path.basename(rel))[0].upper()
        for seg in re.split(r"[^A-Z0-9-]+", base):
            seg = seg.strip("-")
            if not seg or seg in skip_words:
                continue
            if re.match(r"^C\d{5,}$", seg):  # 纯 LCSC 编号（C414065 等）不混入芯片型号
                continue
            if token_re.match(seg) and seg not in seen:
                seen.add(seg)
                detected_tokens.append(seg)

    return {
        "files": files,
        "detected_part_hints": detected_tokens[:20],
        "has_evb_or_sch": any(re.search(r"evb|sch|schematic|原理图|参考", f, re.I) for f in files),
    }


def _extract_chip_tokens_from_text(text: str) -> List[str]:
    found: List[str] = []
    seen = set()
    for m in re.findall(r"\b([A-Z]{2,6}\d{2,6}[A-Z0-9]{0,10})\b", (text or "").upper()):
        if m in ("PD3", "QC3", "USB2", "USB3", "SPI1", "SPI2", "I2C1", "I2C2", "LDO3", "LED1"):
            continue
        if re.match(r"^\d+S\d+P$", m):
            continue
        if m not in seen:
            seen.add(m)
            found.append(m)
    return found


def audit_requirement_completeness(
    project_dir: str,
    raw_prompt: str,
    project_name: str = "",
    eda_mode: str = "kicad",
) -> FourPartRequirementSpec:
    """
    0-LLM 确定性五段式需求审计器（01~05）：
    根据用户原始需求 + 工程 docs/requirements/ 目录内容，自动识别已明确项与 P0 缺失/歧义项，
    并补全电源树/待机功耗、封装与资料裁决、总线与电平隔离/调试口、结构工艺与铜厚、EDA/固件交付边界。
    """
    eff_name = (project_name or os.path.basename(project_dir.rstrip(os.sep)) or "未命名工程").strip()
    text = (raw_prompt or "").strip()
    text_u = text.upper()
    ref_hints = discover_project_reference_hints(project_dir)
    ref_files = ref_hints["files"]
    ref_parts = ref_hints["detected_part_hints"]
    prompt_parts = _extract_chip_tokens_from_text(text)
    all_parts = list(dict.fromkeys(prompt_parts + ref_parts))

    is_power_bank_or_fastcharge = bool(
        re.search(r"快充|移动电源|充电宝|BUCK-BOOST|升降压|SW6306|PD3\.0|PD3\.1|2A2C|TYPE-C", text_u)
    )
    is_motor_board = bool(re.search(r"无刷|BLDC|FOC|电机|霍尔|HALL|三相|六步换相", text_u))
    has_display = bool(re.search(r"屏|LCD|OLED|TFT|UI|TK0128", text_u)) or any("TK0" in p or "LCD" in p or "OLED" in p for p in all_parts)
    has_flash = bool(re.search(r"FLASH|P25Q|W25Q|GD25Q", text_u)) or any(p.startswith(("P25Q", "W25Q", "GD25Q")) for p in all_parts)
    has_battery = bool(re.search(r"电池|锂电|\dS\d?P|BMS|SH366|SH367|BQ\d+", text_u))

    questions: List[ClarificationQuestion] = []
    q_idx = 0

    def _add_q(section: Literal["01", "02", "03", "04", "05"], question: str, recommended: str, options: List[str], impact: str) -> None:
        nonlocal q_idx
        q_idx += 1
        questions.append(
            ClarificationQuestion(
                id=f"Q{q_idx:02d}",
                section=section,
                question=question,
                recommended=recommended,
                options=options,
                impact=impact,
            )
        )

    # ---------------- 01 定位与供电指标 ----------------
    sec01_confirmed: List[str] = []
    first_line = (text.splitlines()[0] if text else "").strip()[:120]
    app_desc = first_line or f"{eff_name} 定制硬件电路板"
    if first_line:
        sec01_confirmed.append(f"产品定位：{first_line}")

    multi_series_ambiguous = bool(re.search(r"\dS\d*P?\s*[/或~-]\s*\dS\d*P?", text_u))
    voltage_match = re.search(r"(\d+(?:\.\d+)?\s*V(?:~\d+(?:\.\d+)?\s*V)?|\dS\d*P?)", text_u)
    power_or_curr_match = re.search(r"(\d+(?:\.\d+)?\s*(?:W|KW|A|MA))\b", text_u)

    if multi_series_ambiguous:
        raw_series = re.search(r"\dS\d*P?\s*[/或~-]\s*\dS\d*P?", text_u).group(0)
        input_power_str = f"待确认默认串数（原文提及 {raw_series}）"
        _add_q(
            "01",
            f"电池默认串联数与整机峰值功率需锁定（原文写了 {raw_series}，未明确最大输出功率）",
            "默认 4S1P (12.0~16.8V，兼容 3S 贴片配置) + 单口最高 100W (20V/5A)，VBAT 连续/峰值 10A"
            if is_power_bank_or_fastcharge
            else "明确默认电池串数（如 4S1P）与最大连续/峰值电流",
            [
                "4S1P + 100W (20V/5A) [推荐]",
                "3S1P + 65W (20V/3.25A)",
                "4S1P + 65W (20V/3.25A)" if any("SW6306" in p for p in all_parts) else "4S1P + 140W (28V/5A PD3.1)",
            ]
            if is_power_bank_or_fastcharge
            else ["4S1P (16.8V)", "3S1P (12.6V)", "2S1P (8.4V)"],
            "直接决定 BMS 采样接线、MOS/电容耐压等级（30V vs 40V/50V）、功率电感饱和电流与铜箔载流宽度。",
        )
    elif not voltage_match:
        input_power_str = "待确认输入电源与电压范围"
        _add_q(
            "01",
            "输入供电类型与电压范围未明确",
            "USB-C 5V 输入（若为电池/工业板请改为实际输入电压，如 12V / 24V / 4S 锂电）",
            ["USB-C 5V 供电 [推荐]", "DC 12V 供电", "DC 24V 工业供电", "锂电池供电（请注明串数）"],
            "决定输入防反接、TVS 钳位电压、DC-DC 降压芯片选型及电容耐压裕量。",
        )
    else:
        input_power_str = voltage_match.group(1)
        sec01_confirmed.append(f"输入电压/电池构型：{input_power_str}")

    if power_or_curr_match:
        max_pwr_str = power_or_curr_match.group(1)
        sec01_confirmed.append(f"功率/电流指标：{max_pwr_str}")
    else:
        max_pwr_str = "100W (20V/5A) / VBAT 10A（待确认）" if is_power_bank_or_fastcharge else "待确认连续工作电流与峰值/浪涌电流"
        if not multi_series_ambiguous:
            _add_q(
                "01",
                "最大功率或连续/峰值工作电流未明确",
                "单口 100W (5A)" if is_power_bank_or_fastcharge else "连续电流 1A（峰值浪涌 2A）",
                ["100W / 5A [推荐]", "65W / 3.25A", "连续 1A~2A 低功耗板", "连续 5A~10A 功率板"]
                if is_power_bank_or_fastcharge
                else ["连续 1A (峰值 2A) [推荐]", "连续 3A (峰值 5A)", "连续 5A~10A 大电流"],
                "直接决定功率走线线宽、过孔阵列数量、电感饱和电流与保险丝/采样电阻规格。",
            )

    has_logic_rail_specified = bool(re.search(r"TPS54|SY8|MP15|MP23|AMS1117|ME6211|HT7333|3\.3V\s*BUCK|3\.3V\s*LDO|高压降压", text_u))
    needs_hv_to_3v3 = has_battery or is_power_bank_or_fastcharge or is_motor_board or bool(re.search(r"(12|24|36|48)\s*V", text_u))
    if needs_hv_to_3v3 and not has_logic_rail_specified:
        logic_rails_str = "待确认 3.3V 逻辑电源树（推荐独立高压 Buck，如 TPS5430DDAR 5.5~36V→3.3V）"
        _add_q(
            "01",
            "高压输入转 3.3V 逻辑电源树与待机唤醒策略未明确",
            "独立高压 Buck（如 TPS5430DDAR 5.5~36V→3.3V + 2N7002 开漏使能防冷启动死锁，待机整机 <200µA 按键/插入唤醒）"
            if (is_power_bank_or_fastcharge or has_display)
            else "独立宽压 Buck（如 MP1584 / TPS5430 转 3.3V，常供电或拨动开关控制）",
            [
                "独立高压 Buck 3.3V + 低功耗待机/协同唤醒（带电池/彩屏必选）[推荐]",
                "高压 LDO 3.3V（仅适合无彩屏 <50mA 极低功耗）",
                "直接常电供电（仅桌面测试板，不考核待机电流）",
            ],
            "12V~20V 压差下用 LDO 带彩屏极易过热烧毁；电池设备若无待机断电/软开关唤醒逻辑，静置一晚即会放空电芯。",
        )
    else:
        logic_rails_str = "已明确或常规 3.3V 逻辑供电轨"
        if has_logic_rail_specified:
            sec01_confirmed.append("已指定逻辑电源降压芯片/供电轨")

    if has_battery or is_power_bank_or_fastcharge:
        standby_str = "电池供电低功耗待机（快充/BMS 休眠 <200µA，按键或端口插拔唤醒 + 逻辑轨防倒灌隔离）"
    else:
        standby_str = "外接电源常供电（预留电源开关与上电指示 LED）"

    # ---------------- 02 核心芯片选型 ----------------
    sec02_confirmed: List[str] = []
    mcu_candidates = [p for p in all_parts if re.match(r"^(STM32|PY32|ESP32|GD32|CH32|ATMEGA|NRF52|RP2040|MM32|CW32)", p)]
    pwr_candidates = [p for p in all_parts if re.match(r"^(SW6\d+|IP5\d+|SC8\d+|BQ\d+|SH36\d+|DRV\d+|EG2\d+|IR2\d+|FD6\d+|TPS\d+|MP\d+)", p)]
    mem_disp_candidates = [p for p in all_parts if re.match(r"^(P25Q|W25Q|GD25Q|AT24C|TK0\d+|ST77\d+|ILI9\d+|SSD13)", p)]

    mcu_str = " / ".join(mcu_candidates[:2]) if mcu_candidates else ""
    if mcu_str:
        sec02_confirmed.append(f"主控 MCU：{mcu_str}")
    if pwr_candidates:
        sec02_confirmed.append(f"电源/驱动/保护主芯片：{', '.join(pwr_candidates[:6])}")
    if mem_disp_candidates:
        sec02_confirmed.append(f"存储/显示屏（含目录识别）：{', '.join(mem_disp_candidates[:4])}")
    if ref_files:
        sec02_confirmed.append(f"已检测到 {len(ref_files)} 份工程参考资料（含手册/参考图），开画前将自动抽取 PinMap 契约")

    pkg_policy = (
        "阻容优先嘉立创 SMT 基础库（0603/0402/0805），规避手焊困难的 BGA/0201；紧凑功率板端口开关管及 ≤100W Buck 功率管优先选用低 Rds(on)+低 Qg 的 PDFN3333 (3.3×3.3mm) 或双管合封（避免全盘堆叠大体积 DFN-8 5×6mm 阻碍缩板），主芯片严格采用实库封装"
        if (is_power_bank_or_fastcharge or has_battery or is_motor_board)
        else "阻容优先嘉立创 SMT 基础库（0603/0402/0805），规避手焊困难的 BGA/0201，主芯片严格采用实库封装"
    )
    conflict_policy = (
        "以 docs/requirements/ 目录中的官方芯片数据手册与 EVB 参考原理图为最高裁决基准（口述简写冲突时自动对齐手册并提示）"
        if ref_files
        else "以立创官方数据手册实测 PinMap 契约为最高基准，绝不盲猜引脚"
    )

    if not mcu_candidates and not pwr_candidates:
        mcu_str = "待确认主控芯片与核心驱动 IC"
        _add_q(
            "02",
            "核心主控 MCU 与主驱动/电源芯片型号尚未定死",
            "STM32G031K8T6 / STM32G030F6P6（低成本 ARM Cortex-M0+，QFP/TSSOP 好焊且立创有货）"
            if not is_power_bank_or_fastcharge
            else "SW6306V + PY32F032K18U7TR",
            ["STM32G031K8T6 / STM32G030 [推荐]", "PY32F032K18U7TR", "ESP32-S3 (需 Wi-Fi/BLE)", "由我补充指定型号/上传手册"],
            "定死主控与驱动芯片封装，可彻底杜绝 AI 猜错引脚或换用买不到/换料费高昂的扩展库芯片。",
        )

    # ---------------- 03 外设接口与保护 ----------------
    sec03_confirmed: List[str] = []
    ext_if: List[str] = []
    user_io: List[str] = []
    prot_list: List[str] = []

    for pat, label in [
        (r"2A2C|双\s*TYPE-?C|双\s*USB-?A", "2A2C 四口快充母座组（双 Type-C 16P + 双 USB-A 5P）"),
        (r"TYPE-?C|USB-?C", "USB Type-C 接口"),
        (r"RS485", "RS485 工业通信接口"),
        (r"\bCAN\b", "CAN 总线接口"),
        (r"I2C", "I2C 通信总线"),
        (r"SPI", "SPI 高速总线"),
        (r"HALL|霍尔", "Hall A/B/C 霍尔传感器接口"),
    ]:
        if re.search(pat, text_u) and label not in ext_if:
            if label == "USB Type-C 接口" and any("2A2C" in x for x in ext_if):
                continue
            ext_if.append(label)

    if has_display:
        disp_name = next((p for p in mem_disp_candidates if p.startswith(("TK0", "ST77", "ILI", "SSD"))), "彩色显示屏")
        user_io.append(f"显示屏：{disp_name}")
    if re.search(r"按键|启停|KEY|BUTTON", text_u):
        user_io.append("交互按键")
    if re.search(r"电位器|旋钮", text_u):
        user_io.append("调速电位器")
    if re.search(r"NTC|过温|温度", text_u):
        user_io.append("NTC 温度检测")

    for pat, label in [
        (r"过充|过放|SH366", "一级锂电池过充/过放/过流/短路保护"),
        (r"SH367|二级|过压|SCP|保险丝", "二级硬件过压保护（SH367215）"),
        (r"TVS|浪涌|ESD", "端口浪涌 TVS 与低容值 ESD 防护"),
        (r"过流关断|硬件过流", "硬件级过流比较器关断保护"),
    ]:
        if re.search(pat, text_u) and label not in prot_list:
            prot_list.append(label)

    if is_power_bank_or_fastcharge and has_display and has_flash:
        bus_iso_str = "彩屏 (SPI1) 与 NOR Flash (SPI2) 双独立硬件 SPI；I2C1 挂 SW6306V + SMBus 挂 SH366005（均配 4.7k 上拉）；SW6306V KEY 经 2N7002 隔离防 5V 倒灌至 3.3V MCU"
    elif is_motor_board:
        bus_iso_str = "3.3V 逻辑与 12V/24V 驱动母线严格分域，Hall 信号上拉至 3.3V 并加 RC 滤波，电流采样运放/比较器防高压串入"
    else:
        bus_iso_str = "I2C/SPI 总线按地址与片选清晰隔离（I2C 标配 4.7k 上拉），跨电压域信号加 NMOS 电平转换或限流钳位防倒灌"

    if is_power_bank_or_fastcharge:
        debug_sense_str = "标准 4-Pin SWD 烧录口（SWDIO/SWCLK/3V3/GND）+ 2~3 路 10k B=3435K NTC（电芯 + SW6306V 功率区测温）+ 独立电源唤醒/功能按键"
    else:
        debug_sense_str = "标准 4-Pin SWD 烧录口 + 复位/BOOT 配置电阻 + 电源与状态指示 LED"

    if ext_if:
        sec03_confirmed.append(f"对外接口：{', '.join(ext_if)}")
    if user_io:
        sec03_confirmed.append(f"人机与传感交互：{', '.join(user_io)}")
    if prot_list:
        sec03_confirmed.append(f"已提及保护：{', '.join(prot_list)}")

    missing_port_prot = is_power_bank_or_fastcharge and not re.search(
        r"SCP\s*(?:保险丝|熔断)|三端.*保险丝|自控熔断|SMBJ|TVS|ESD|PWM", text_u
    )
    missing_general_prot = (not is_power_bank_or_fastcharge) and (not prot_list)
    if missing_port_prot:
        _add_q(
            "03",
            "二级保护执行器件、USB 端口浪涌/ESD 防护及屏幕总线细节未明确",
            "SH367215 驱动 SCP 三端自控熔断保险丝 F1 + 四口 SMBJ24CA 24V 双向 TVS + 2.9pF 低容值 ESD + 彩屏 SPI1 与 Flash SPI2 独立总线 + PWM 背光 + SWD 调试口 + 3 路 NTC",
            [
                "完整量产级保护（SCP 熔断保险丝 + 四口 TVS/低容 ESD + 双独立 SPI + PWM 背光 + SWD）[推荐]",
                "精简评估板（省略 SCP 保险丝，仅保留基础 ESD 与共用 SPI）",
                "需增加触摸/额外按键或蜂鸣器（请补充说明）",
            ],
            "20V PD 快充口若误用普通 5V ESD 会直接击穿；二级保护无 SCP 熔断或独立 MOS 则无法物理切断过压故障。",
        )
    elif missing_general_prot:
        _add_q(
            "03",
            "硬件保护、总线电平隔离与调试/交互清单尚未补全",
            "标准保护套组（输入防反接 + 过流保险丝/采样 + 接口 TVS/ESD + 跨压域防倒灌 + SWD 调试口 + 状态 LED）",
            [
                "标准硬件保护 + SWD 调试口 + 状态 LED [推荐]",
                "工业增强级保护（加隔离电源 + 浪涌 TVS + 硬件过流关断）",
                "极简测试板（仅基本功能，不加冗余保护）",
            ],
            "提前明确保护边界与调试口可防止首版板卡反接/静电烧毁，也避免出板后无法烧录固件。",
        )

    # ---------------- 04 布局布线与工艺结构要点 ----------------
    sec04_confirmed: List[str] = []
    size_match = re.search(r"(\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?(?:\s*mm)?)", text, re.I)
    layer_match = re.search(r"([1246])\s*层", text)
    has_routing_notes = bool(re.search(r"分区|分块|铺铜|热回路|KELVIN|差分|走线|地平面|GND", text_u))

    rec_layers = 4 if (is_power_bank_or_fastcharge or has_battery or is_motor_board) else 2
    layers_val = int(layer_match.group(1)) if layer_match else rec_layers
    size_str = size_match.group(1) if size_match else ("98×58×1.6mm（推荐）" if is_power_bank_or_fastcharge else "待确认板框长×宽")

    copper_finish_str = (
        "外层 2oz / 内层 1oz（或 4L-JLC7628 1oz+大面积开窗加锡）· ENIG 沉金工艺（利于 QFN-60 细间距焊接与大电流散热）"
        if is_power_bank_or_fastcharge
        else ("外层 2oz · HASL 无铅喷锡（满足三相功率大电流温升）" if is_motor_board else "标准 1oz 铜厚 · HASL 无铅喷锡（高性价比免费打板档）")
    )
    assembly_sides_str = (
        "双面混贴：正面放功率电感/固态电容/四口母座（限高 10.5mm），背面仅放低矮 SMD 阻容与小 IC（限高 2.5mm）"
        if is_power_bank_or_fastcharge
        else "优先单面贴片（降低 SMT 加工费与返工难度），仅空间受限时背面补放阻容"
    )

    if layer_match:
        sec04_confirmed.append(f"PCB 层数：{layers_val} 层板")
    if size_match:
        sec04_confirmed.append(f"板框尺寸：{size_str}")
    if has_routing_notes:
        sec04_confirmed.append("已包含布局分区/关键走线要求")

    if is_power_bank_or_fastcharge:
        default_blocks = ["01 电池组一级/二级 BMS 保护", "02 SW6306V 四管双向升降压功率级", "03 2A2C 四口通路与浪涌/ESD 防护", "04 3.3V 逻辑电源", "05 PY32F032 主控 + SPI Flash + 彩屏"]
        default_zones = [
            "功率 H 桥/电感/输入输出 100nF+10uF 电容同层紧凑热回路（<5mm，零过孔主回路）",
            "Buck 功率 NMOS 栅极串 0~4.7Ω 阻尼电阻 R_G + SW1/SW2 预留 RC Snubber，SW 铜皮最小化防 EMI 天线效应",
            "功率 MOS Drain 焊盘配 0.3/0.55mm 散热过孔阵直连背层扩展铜皮，并与电解电容/MCU/非测温 NTC 保持 ≥5~8mm 热隔离",
            "双 5mΩ 检流电阻严格 Kelvin 差分采样走线（远离 SW1/SW2 开关节点与磁屏蔽电感下方）",
            "BMS 保护与电池大电流焊盘独立分区；MCU / I2C / SPI / 24P 彩屏 FPC 放置在安静数字区",
            "L2 (In1.Cu) 完整无割裂 GND 屏蔽参考地平面 + PGND/AGND 单点星形汇接 + 板边 3mm 法拉第笼缝合地孔",
        ]
    elif is_motor_board:
        default_blocks = ["01 电源输入与 3.3V/5V 降压", "02 主控 MCU 与调试/人机交互", "03 三相功率驱动桥与电流采样", "04 Hall 霍尔信号调理与硬件过流关断"]
        default_zones = [
            "三相功率桥（U/V/W）大电流短直铺铜走线",
            "低侧采样电阻 Kelvin 差分回主控/比较器",
            "霍尔 Hall A/B/C 信号加 RC 滤波并远离三相 PWM 强干扰区",
            "功率地 PGND 与信号地 AGND/DGND 单点星形汇接 + 完整 GND 铺铜",
        ]
    else:
        default_blocks = ["01 电源输入与稳压供电", "02 主控核心与复位/时钟/调试", "03 传感器与对外通信接口", "04 保护电路与人机交互"]
        default_zones = [
            "电源区、数字主控区、模拟/接口区模块化分区布局",
            "高速/时钟/差分线短直包地，去耦电容紧贴芯片电源引脚",
            "完整 GND 铺铜与过孔缝合，接口器件靠板边整齐出线",
        ]

    if not size_match or not layer_match:
        _add_q(
            "04",
            "PCB 层数、板框尺寸、铜厚工艺与接口朝向/外壳约束尚未指定",
            f"{rec_layers} 层板（4L-JLC7628 沉金 ENIG）· 98×58×1.6mm · 四口同侧出边 + 四角 M2.5 孔，正面限高 10.5mm / 背面低矮 SMD"
            if is_power_bank_or_fastcharge
            else f"{rec_layers} 层板（1oz 喷锡 · 优先单面贴片）· 80×50×1.6mm · 接口靠板边出线 + 四角 M3 定位孔",
            [
                f"{rec_layers} 层板 + 推荐尺寸（{'98×58mm ENIG 双面混贴' if is_power_bank_or_fastcharge else '80×50mm 单面贴'}）+ 四角定位孔 [推荐]",
                "我有固定外壳尺寸/安装孔/限高要求（请直接回复长×宽 mm）",
                "压成本改 2 层板（大功率板可能增加温升与 EMI 风险）",
            ],
            "板框、层数、单双面贴片与铜厚工艺直接决定立创打板/SMT 费用、能否装入外壳及大电流温升。",
        )

    # ---------------- 05 交付与固件边界（软硬件流程解耦：先确认硬件，后在「固件设计」独立写 C 程序） ----------------
    eff_eda_label = "KiCad 10 原生工程（同步可导出嘉立创 BOM/CPL/Gerber）" if str(eda_mode).lower() == "kicad" else "嘉立创 EDA 专业版工程（.eprj3 + BOM/CPL/Gerber）"
    fab_out_str = "强制验收 ERC=0 / DRC=0 / 未连接=0，自动生成 2D/3D 预览 + 嘉立创 BOM / CPL / Gerber 完整生产包"
    if mcu_candidates or has_display:
        fw_scope_str = (
            "本阶段仅交付硬件原理图 + PCB + BOM/CPL/Gerber（自动同步导出 bsp_pinout.h 硬件引脚头文件；"
            "嵌入式 C 语言程序待硬件确认后在左侧边栏「固件设计」中独立开发与调试）"
        )
    else:
        fw_scope_str = "纯硬件/模拟电源板（无需 MCU 固件），仅交付硬件生产包"

    sec05_confirmed = [
        f"EDA 输出引擎：{eff_eda_label}",
        f"验收口径：{fab_out_str}",
        f"固件边界：{fw_scope_str}",
    ]

    return FourPartRequirementSpec(
        project_name=eff_name,
        status="draft",
        version=1,
        raw_user_prompt=text,
        referenced_docs=ref_files,
        sec01_positioning_power=PositioningPowerSpec(
            application=app_desc,
            input_power=input_power_str,
            max_power_or_current=max_pwr_str,
            logic_rails=logic_rails_str,
            standby_and_wakeup=standby_str,
            confirmed_items=sec01_confirmed,
        ),
        sec02_core_chips=CoreChipsSpec(
            mcu=mcu_str,
            power_or_driver_ics=pwr_candidates[:8],
            memory_and_display=mem_disp_candidates[:6],
            package_and_sourcing_policy=pkg_policy,
            doc_conflict_policy=conflict_policy,
            confirmed_items=sec02_confirmed,
        ),
        sec03_peripherals_protection=PeripheralsProtectionSpec(
            external_interfaces=ext_if,
            user_io=user_io,
            bus_and_level_isolation=bus_iso_str,
            debug_and_sensing_ports=debug_sense_str,
            hardware_protections=prot_list,
            confirmed_items=sec03_confirmed,
        ),
        sec04_layout_routing=LayoutRoutingSpec(
            layers=layers_val,
            board_size_mm=size_str,
            mechanical_constraints="四角定位孔 + 接口整齐靠边（待确认具体外壳/限高约束）",
            copper_and_finish=copper_finish_str,
            assembly_sides=assembly_sides_str,
            schematic_blocks=default_blocks,
            pcb_zones_and_critical_nets=default_zones,
            confirmed_items=sec04_confirmed,
        ),
        sec05_delivery_firmware=DeliveryFirmwareSpec(
            eda_engine=eff_eda_label,
            fab_outputs=fab_out_str,
            firmware_scope=fw_scope_str,
            confirmed_items=sec05_confirmed,
        ),
        open_questions=questions,
    )


def render_requirement_spec_markdown(spec: FourPartRequirementSpec) -> str:
    """将增强五段式规格书（01~05）渲染为简洁、高可读的中文 Markdown《硬件规格确认单》。"""
    q_by_sec: Dict[str, List[ClarificationQuestion]] = {"01": [], "02": [], "03": [], "04": [], "05": []}
    for q in spec.open_questions:
        if not q.resolved:
            q_by_sec.setdefault(q.section, []).append(q)

    unresolved_cnt = sum(len(v) for v in q_by_sec.values())
    status_badge = "✅ 已冻结生效" if spec.status == "confirmed" else f"⏳ 待确认（共 {unresolved_cnt} 项关键待确认）"

    lines: List[str] = [
        f"### 《{spec.project_name} 硬件规格确认单》 · {status_badge}",
        "",
        "#### ● 01 定位与供电指标",
        f"- **用途定位**：{spec.sec01_positioning_power.application or '待补充'}",
        f"- **输入供电 / 电池构型**：{spec.sec01_positioning_power.input_power or '待确认'}",
        f"- **功率 / 连续与峰值电流**：{spec.sec01_positioning_power.max_power_or_current or '待确认'}",
        f"- **逻辑电源树**：{spec.sec01_positioning_power.logic_rails or '待确认'}",
        f"- **待机功耗与唤醒**：{spec.sec01_positioning_power.standby_and_wakeup or '常规常电'}",
    ]
    for q in q_by_sec["01"]:
        lines.append(f"- ❓ **[{q.id}] {q.question}** → 推荐：`{q.recommended}`")

    lines.extend([
        "",
        "#### ● 02 核心芯片选型与约束",
        f"- **主控 MCU**：{spec.sec02_core_chips.mcu or '待确认'}",
        f"- **电源 / 驱动 / 保护主芯片**：{', '.join(spec.sec02_core_chips.power_or_driver_ics) or '待确认'}",
        f"- **存储 / 显示 / 模组**：{', '.join(spec.sec02_core_chips.memory_and_display) or '无 / 待补充'}",
        f"- **封装与采购偏好**：{spec.sec02_core_chips.package_and_sourcing_policy or '优先嘉立创 SMT 基础库'}",
        f"- **资料冲突裁决**：{spec.sec02_core_chips.doc_conflict_policy or '以官方手册 PinMap 为准'}",
    ])
    if spec.referenced_docs:
        lines.append(f"- ✅ **参考目录资料**：已关联 `{len(spec.referenced_docs)}` 份参考文件")
    for q in q_by_sec["02"]:
        lines.append(f"- ❓ **[{q.id}] {q.question}** → 推荐：`{q.recommended}`")

    lines.extend([
        "",
        "#### ● 03 外设接口、总线隔离与保护",
        f"- **对外接口**：{', '.join(spec.sec03_peripherals_protection.external_interfaces) or '待确认'}",
        f"- **交互与传感**：{', '.join(spec.sec03_peripherals_protection.user_io) or '待补充'}",
        f"- **总线划分与电平隔离**：{spec.sec03_peripherals_protection.bus_and_level_isolation or '常规上拉与防倒灌'}",
        f"- **烧录调试与测温口**：{spec.sec03_peripherals_protection.debug_and_sensing_ports or '标准 SWD 调试口'}",
        f"- **硬件保护**：{', '.join(spec.sec03_peripherals_protection.hardware_protections) or '待补充（见下项推荐）'}",
    ])
    for q in q_by_sec["03"]:
        lines.append(f"- ❓ **[{q.id}] {q.question}** → 推荐：`{q.recommended}`")

    lines.extend([
        "",
        "#### ● 04 布局布线与工艺结构要点",
        f"- **层数与板框**：`{spec.sec04_layout_routing.layers} 层板` · `{spec.sec04_layout_routing.board_size_mm or '待确认尺寸'}`",
        f"- **机械结构与限高**：{spec.sec04_layout_routing.mechanical_constraints or '待补充'}",
        f"- **铜厚与表面工艺**：{spec.sec04_layout_routing.copper_and_finish or '1oz 喷锡'}",
        f"- **贴片面与装配**：{spec.sec04_layout_routing.assembly_sides or '优先单面贴片'}",
        f"- **原理图分块**：{' / '.join(spec.sec04_layout_routing.schematic_blocks) or '按功能模块分块'}",
        f"- **PCB 分区与关键走线**：{'；'.join(spec.sec04_layout_routing.pcb_zones_and_critical_nets) or '功率/数字分区与完整 GND 铺铜'}",
    ])
    for q in q_by_sec["04"]:
        lines.append(f"- ❓ **[{q.id}] {q.question}** → 推荐：`{q.recommended}`")

    lines.extend([
        "",
        "#### ● 05 交付与固件边界",
        f"- **目标 EDA 引擎**：{spec.sec05_delivery_firmware.eda_engine}",
        f"- **生产包与验收口径**：{spec.sec05_delivery_firmware.fab_outputs}",
        f"- **嵌入式 C 固件范围**：{spec.sec05_delivery_firmware.firmware_scope or '待确认'}",
    ])
    for q in q_by_sec["05"]:
        lines.append(f"- ❓ **[{q.id}] {q.question}** → 推荐：`{q.recommended}`")

    if spec.status != "confirmed" and unresolved_cnt > 0:
        lines.extend([
            "",
            "> 请核对以上 **❓ 待确认项**：直接回复 **「确认，按推荐开画」**（或点击下方按钮），也可以只修改其中几项（例如：`Q01 改成 3S 65W，Q04 尺寸改成 85×50，其余确认`），确认后我立刻冻结规格并进入设计！",
        ])
    return "\n".join(lines)


def draft_four_part_requirement_spec(
    project_dir: str,
    raw_prompt: str,
    project_name: str = "",
    use_llm: bool = False,
    eda_mode: str = "kicad",
) -> Dict[str, Any]:
    """
    生成并保存五段式需求规格草案 (`hardware/requirement_spec.json`)：
      - 默认使用 0-LLM 确定性引擎秒级生成结构化 01~05 确认单并自动关联参考目录文档；
      - 可选启用 `use_llm=True` 由当前配置的模型 对字段描述进一步精炼（绝不静默删掉确定性检出的硬缺口）。
    """
    spec = audit_requirement_completeness(
        project_dir,
        raw_prompt=raw_prompt,
        project_name=project_name,
        eda_mode=eda_mode,
    )
    prev = load_requirement_spec(project_dir)
    if prev is not None:
        spec.version = int(prev.version) + 1

    if use_llm:
        cfg = resolve_custom_role_llm_config("assembler")
        if cfg.get("api_key"):
            try:
                schema_txt = json.dumps(FourPartRequirementSpec.model_json_schema(), ensure_ascii=False)
                prompt = (
                    "你是资深硬件系统架构师，请基于用户原始需求与工程参考资料清单，精炼以下五段式硬件与固件规格确认单（01~05）。\n"
                    "要求：保留所有尚未明确的 P0 关键待确认项在 open_questions 中（绝不替用户静默拍板未写的电压/功率/尺寸/层数/固件范围），"
                    "每条 open_question 必须给出专业工程推荐值 recommended 与 2~3 个 options；status 必须保持 'draft'。\n\n"
                    f"## 初始审计草案\n{spec.model_dump_json()}\n\n"
                    f"请仅输出符合以下 JSON Schema 的纯 JSON：\n{schema_txt}"
                )
                from core.virgil_custom.model_api import invoke_custom_json
                refined = FourPartRequirementSpec.model_validate(invoke_custom_json(prompt, project_dir=project_dir, role="assembler", timeout=120))
                refined.status = "draft"
                refined.version = spec.version
                refined.referenced_docs = spec.referenced_docs
                if not refined.open_questions and spec.open_questions:
                    refined.open_questions = spec.open_questions
                spec = refined
            except Exception:
                pass

    saved_path = save_requirement_spec(project_dir, spec)
    unresolved = [q for q in spec.open_questions if not q.resolved]
    return {
        "success": True,
        "status": spec.status,
        "needs_confirmation": len(unresolved) > 0,
        "open_questions_count": len(unresolved),
        "spec_path": saved_path,
        "spec": spec.model_dump(),
        "markdown": render_requirement_spec_markdown(spec),
    }


def freeze_requirement_spec(
    project_dir: str,
    updates: Optional[Dict[str, Any]] = None,
    accept_recommendations: bool = True,
    user_confirmation_note: str = "",
) -> Dict[str, Any]:
    """
    冻结用户确认后的五段式《硬件与固件规格书》并写入 `hardware/requirement_spec.json` (status="confirmed")。
    支持：
      - `accept_recommendations=True`：所有未手动覆盖的 open_questions 自动采用维吉尔推荐默认值并标记已确认；
      - `updates`：精确覆盖 `sec01_positioning_power` ~ `sec05_delivery_firmware` 或逐题 `answers: {"Q01": "..."}`。
    """
    spec = load_requirement_spec(project_dir)
    if spec is None:
        spec = audit_requirement_completeness(project_dir, raw_prompt=user_confirmation_note or "用户直接确认规格")

    upd = updates or {}
    ans_map = upd.get("answers") if isinstance(upd.get("answers"), dict) else {}
    for q in spec.open_questions:
        if q.id in ans_map and str(ans_map[q.id]).strip():
            q.answer = str(ans_map[q.id]).strip()
            q.resolved = True
        elif accept_recommendations and not q.resolved:
            q.answer = q.recommended
            q.resolved = True

        if q.resolved and q.answer:
            if q.section == "01":
                if "待确认" in spec.sec01_positioning_power.input_power and any(k in q.question for k in ("串联", "电池", "输入", "电压")):
                    spec.sec01_positioning_power.input_power = q.answer
                if "待确认" in spec.sec01_positioning_power.max_power_or_current and any(k in q.question for k in ("功率", "电流")):
                    spec.sec01_positioning_power.max_power_or_current = q.answer
                if "待确认" in spec.sec01_positioning_power.logic_rails and any(k in q.question for k in ("3.3V", "逻辑", "供电", "电源树")):
                    spec.sec01_positioning_power.logic_rails = q.answer
                if q.answer not in spec.sec01_positioning_power.confirmed_items:
                    spec.sec01_positioning_power.confirmed_items.append(f"[{q.id}] {q.answer}")
            elif q.section == "02":
                if "待确认" in spec.sec02_core_chips.mcu:
                    spec.sec02_core_chips.mcu = q.answer
                if q.answer not in spec.sec02_core_chips.confirmed_items:
                    spec.sec02_core_chips.confirmed_items.append(f"[{q.id}] {q.answer}")
            elif q.section == "03":
                if q.answer not in spec.sec03_peripherals_protection.hardware_protections:
                    spec.sec03_peripherals_protection.hardware_protections.append(q.answer)
                if q.answer not in spec.sec03_peripherals_protection.confirmed_items:
                    spec.sec03_peripherals_protection.confirmed_items.append(f"[{q.id}] {q.answer}")
            elif q.section == "04":
                m_l = re.search(r"([1246])\s*层", q.answer)
                if m_l:
                    spec.sec04_layout_routing.layers = int(m_l.group(1))
                m_sz = re.search(r"(\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?(?:\s*[x×*]\s*\d+(?:\.\d+)?)?\s*mm)", q.answer, re.I)
                if m_sz:
                    spec.sec04_layout_routing.board_size_mm = m_sz.group(1)
                elif "待确认" in spec.sec04_layout_routing.board_size_mm or "推荐" in spec.sec04_layout_routing.board_size_mm:
                    spec.sec04_layout_routing.board_size_mm = q.answer[:64]
                spec.sec04_layout_routing.mechanical_constraints = q.answer
                if q.answer not in spec.sec04_layout_routing.confirmed_items:
                    spec.sec04_layout_routing.confirmed_items.append(f"[{q.id}] {q.answer}")
            elif q.section == "05":
                spec.sec05_delivery_firmware.firmware_scope = q.answer
                if q.answer not in spec.sec05_delivery_firmware.confirmed_items:
                    spec.sec05_delivery_firmware.confirmed_items.append(f"[{q.id}] {q.answer}")

    # 显式分节覆盖（如用户手动指定 2 层 / 85x50mm / 仅交付硬件）后置合并，确保优先级高于推荐默认值
    for sec_key in (
        "sec01_positioning_power",
        "sec02_core_chips",
        "sec03_peripherals_protection",
        "sec04_layout_routing",
        "sec05_delivery_firmware",
    ):
        sec_patch = upd.get(sec_key)
        if isinstance(sec_patch, dict):
            cur_obj = getattr(spec, sec_key)
            merged = {**cur_obj.model_dump(), **{k: v for k, v in sec_patch.items() if v is not None}}
            setattr(spec, sec_key, type(cur_obj).model_validate(merged))

    spec.status = "confirmed"
    spec.frozen_at = time.strftime("%Y-%m-%d %H:%M:%S")
    spec.version = int(spec.version) + 1
    if user_confirmation_note:
        spec.user_confirmation_note = user_confirmation_note.strip()

    saved_path = save_requirement_spec(project_dir, spec)
    return {
        "success": True,
        "status": "confirmed",
        "version": spec.version,
        "frozen_at": spec.frozen_at,
        "spec_path": saved_path,
        "spec": spec.model_dump(),
        "markdown": render_requirement_spec_markdown(spec),
        "actions": [
            f"已冻结五段式硬件与固件规格书 hardware/requirement_spec.json (v{spec.version} · 01~05 全项确认，{spec.sec04_layout_routing.layers}层板)"
        ],
    }


def get_requirement_spec_gate_status(project_dir: str) -> Dict[str, Any]:
    """查询当前工程防线 0（01~05 五段式规格冻结门禁）状态。"""
    spec = load_requirement_spec(project_dir)
    if spec is None:
        return {
            "exists": False,
            "confirmed": False,
            "status": "missing",
            "open_questions_count": 0,
            "spec": None,
            "markdown": "",
        }
    unresolved = [q for q in spec.open_questions if not q.resolved]
    return {
        "exists": True,
        "confirmed": spec.status == "confirmed",
        "status": spec.status,
        "version": spec.version,
        "frozen_at": spec.frozen_at,
        "open_questions_count": len(unresolved),
        "spec": spec.model_dump(),
        "markdown": render_requirement_spec_markdown(spec),
    }


def project_has_existing_hardware(project_dir: str) -> bool:
    """检查工程是否已有落地原理图/PCB/IR（已有硬件时不重复弹首次需求确认单）。"""
    if not project_dir or not os.path.isdir(project_dir):
        return False
    hw_dir = os.path.join(project_dir, "hardware")
    if os.path.isfile(os.path.join(hw_dir, "schematic_ir.json")):
        return True
    if not os.path.isdir(hw_dir):
        return False
    for root, _, fns in os.walk(hw_dir):
        for fn in fns:
            low = fn.lower()
            if low.endswith((".eprj3", ".kicad_pcb", ".kicad_sch")):
                return True
    return False


def is_requirement_gate_bypass_or_readonly(msg: str) -> bool:
    """识别闲聊、纯只读查询/评估/检查、续聊短句或显式跳过确认指令。"""
    s = (msg or "").strip()
    if not s:
        return True
    if len(s) <= 14 and re.match(
        r"^(你好|您好|hi|hello|在吗|测试|收到|好的|谢谢|ok|继续|第一轮|第二轮|第三轮)[!！。？?]*$",
        s,
        re.I,
    ):
        return True
    if re.search(
        r"跳过确认|不用确认|不要确认单|跳过规格单|直接开画不要问|不要修改文件|不用改文件|先不用画图|只回答|仅回答|简短回复",
        s,
    ):
        return True
    # 纯评估/检查/查看/排查/分析类请求（未要求从零画板/生成方案）
    if re.search(r"^(请帮我|帮我|请)?(评估|检查|查看|分析|排查|解释|总结|对比|审查|用\s*\w+\s*CLI\s*检查)", s) and not re.search(
        r"(画一块|画一个|设计一块|设计一个|电路设计方案|系统架构|从零设计|开始画图|生成原理图|生成\s*PCB)",
        s,
        re.I,
    ):
        return True
    return False


def is_new_hardware_design_intent(msg: str) -> bool:
    """判断标准版/专业版用户消息是否为需要五段式规格澄清的新板卡/电路设计需求。"""
    s = (msg or "").strip()
    if not s or is_requirement_gate_bypass_or_readonly(s):
        return False
    # 局部改线/改阻值/微调指令不触发全新确认单
    if len(s) <= 40 and re.search(r"^(把|将).*(改成|改为|加粗|调大|调小|移动|删除|替换)", s):
        return False
    return bool(
        re.search(
            r"(设计|画板|画一块|画一个|做一块|做一个|电路方案|电路设计|原理图设计|PCB\s*设计|系统架构|开发板|驱动板|测试板|电源板|控制板|核心板|主板|移动电源|快充|硬件方案|从零设计|重新设计|看下这个需求|帮我做.*板|帮我画)",
            s,
            re.I,
        )
    )


def is_draft_confirmation_message(msg: str) -> bool:
    """判断用户回复是否在确认或局部修改当前待确认的五段式《硬件规格确认单》。"""
    s = (msg or "").strip()
    if not s:
        return False
    return bool(
        re.search(
            r"确认|同意|按推荐|冻结|开画|可以|没问题|就这样|开始设计|Q0[1-5]|其余确认|仅交付硬件|不写固件",
            s,
            re.I,
        )
    )


def parse_deterministic_spec_tweaks(project_dir: str, user_msg: str) -> Dict[str, Any]:
    """零 LLM 确定性解析用户在确认规格单时附带的局部修改项（如 `Q01 改 3S1P 65W`、`2 层 85x50mm`、`仅交付硬件`）。"""
    s = (user_msg or "").strip()
    if not s:
        return {}
    spec = load_requirement_spec(project_dir)
    updates: Dict[str, Any] = {}
    answers: Dict[str, str] = {}

    # 1. 解析显式题号修改：Q01 改为 xxx / Q03: xxx / - Q04 改为：xxx
    for m in re.finditer(
        r"(Q0[1-5])\s*(?:改为|改成|改|修改为|为|:|：)\s*([^\n，,。；;]+)",
        s,
        re.I,
    ):
        qid = m.group(1).upper()
        val = m.group(2).strip(" ：:，,。；;")
        if val and val not in ("推荐", "按推荐", "默认", "不变"):
            answers[qid] = val

    # 2. 解析常见结构化覆盖项（层数、板框尺寸、仅硬件不写固件）
    sec04: Dict[str, Any] = {}
    m_layer = re.search(r"([1246])\s*层板?", s)
    if m_layer:
        sec04["layers"] = int(m_layer.group(1))
    m_sz = re.search(r"(\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?(?:\s*[x×*]\s*\d+(?:\.\d+)?)?\s*mm)", s, re.I)
    if not m_sz:
        m_sz_bare = re.search(r"(?:尺寸|板框|大小)[^0-9]{0,6}(\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?)", s)
        if m_sz_bare:
            sec04["board_size_mm"] = m_sz_bare.group(1).replace(" ", "") + "mm"
    else:
        sec04["board_size_mm"] = m_sz.group(1).replace(" ", "")
    if sec04:
        updates["sec04_layout_routing"] = sec04
        if spec is not None:
            parts_04 = []
            if "layers" in sec04:
                parts_04.append(f"{sec04['layers']} 层板")
            if "board_size_mm" in sec04:
                parts_04.append(str(sec04["board_size_mm"]))
            summary_04 = " · ".join(parts_04)
            for q in spec.open_questions:
                if q.section == "04" and q.id not in answers and summary_04:
                    answers[q.id] = summary_04

    if re.search(r"仅交付硬件|不用写固件|不写固件|暂不写固件|不需要固件", s):
        updates["sec05_delivery_firmware"] = {"firmware_scope": "仅交付硬件原理图/PCB/生产包（暂不生成固件）"}
        if spec is not None:
            for q in spec.open_questions:
                if q.section == "05" and q.id not in answers:
                    answers[q.id] = "仅交付硬件原理图/PCB/生产包（暂不生成固件）"

    if answers:
        updates["answers"] = answers
    return updates


def format_frozen_spec_injection_block(project_dir: str) -> str:
    """若工程已冻结五段式规格书 (`hardware/requirement_spec.json` status=confirmed)，返回可直接注入提示词的约束块。"""
    spec = load_requirement_spec(project_dir)
    if spec is None or spec.status != "confirmed":
        return ""
    md = render_requirement_spec_markdown(spec)
    return (
        "\n\n## 已冻结五段式《硬件与固件规格书》（`hardware/requirement_spec.json` · 必须 100% 严格遵守）\n"
        f"{md}\n"
    )

