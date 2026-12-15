#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定制版维吉尔 · 结构化硬件工程经验库 (Engineering Lessons Store & Dynamic Retriever)

设计原则（让硬件实战经验真正“可累加、按需注入、可机检、不膨胀上下文”）：
  1. 持久化存储于 `config/virgil_custom_lessons.json`，内置精选一线功率/热/EMI/紧凑布局军规；
  2. 支持通过 Python API 或后端接口随时追加/启停新的实战经验，无需改动智能体代码；
  3. 设计与审校时按当前工程的拓扑标签（如 buck / buck-boost / pd / power / compact / mosfet）
     动态筛选高相关经验注入到定制版 `agy_orchestrator`、`graph`、`pi_worker` 与防线 4 `schematic_critic`；
  4. 与防线 3 确定性审计规则（R11/R12）及 `skills/power-mosfet-thermal-emi-playbook/` 形成四层沉淀闭环。
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Optional

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LESSONS_STORE_PATH = os.path.join(PLATFORM_ROOT, "config", "virgil_custom_lessons.json")

DEFAULT_ENGINEERING_LESSONS: List[Dict[str, Any]] = [
    {
        "id": "EXP-PWR-001",
        "domain": "power_mosfet_packaging",
        "severity": "P1",
        "title": "紧凑板卡优先 PDFN3333 (3.3×3.3mm) 或双管合封，禁止无脑滥用 DFN-8 (5×6mm)",
        "applies_to": ["power", "buck", "buck-boost", "pd", "fastcharge", "bms", "compact", "mosfet", "sw6306", "charger", "powerbank"],
        "rule_summary": (
            "DFN-8 (5×6mm) 占板面积（含焊盘与安全间距约 45–60 mm²/颗）过大，若一板堆叠 8~12 颗将直接吃掉 600+ mm² 有效面积，严重阻碍整板小型化。"
            "必须按实际电流与开关损耗分级选型，而非全板统一 DFN-8 (5×6mm)。"
        ),
        "dos": [
            "USB VBUS 端口通断 / 负载开关管（持续电流 ≤ 5A、低频直流开关）：优先选用 PDFN3333 / DFN3x3-8 (3.3×3.3mm) 或双 N-CH 合封管（如双管 PDFN3333-8L），单路占板面积可缩减 65%~75%。",
            "≤ 100W 紧凑便携板（移动电源/快充模块）的 Buck / Buck-Boost 功率管（I_RMS ≤ 8~10A）：优先选用低 Rds(on)（≤ 4~8 mΩ）且低 Qg/Qgd 的 PDFN3333 (3.3×3.3mm) 或半桥合封双管，兼顾导通损耗、开关损耗与紧凑尺寸。",
            "BMS 充放电背靠背保护管（≤ 12~15A）：优先 PDFN3333 (3.3×3.3mm) 或共漏双管封装，减少功率路径寄生电感与占板空间。",
            "仅在持续单管 RMS 电流 > 12~15A（如 >100W–140W 持续满载）或用户明确指定大封装散热裕量时，才在核心主功率桥保留 DFN-8 (5×6mm)。",
        ],
        "donts": [
            "严禁在 100mm 以内紧凑板卡中把端口 VBUS 开关管、BMS 管与主功率管全部一刀切选成 DFN-8 (5×6mm)。",
            "选小封装 PDFN3333 时不可只看 Vds/Id 标称值而忽略 Qg/Qgd 开关损耗与结壳热阻 RθJC。",
        ],
        "verification_checklist": [
            "检查原理图 IR 中 DFN5x6 / PDFN5060 封装数量：紧凑板上端口通断管是否已替换为 PDFN3333 (3.3×3.3mm) 或双管合封。",
            "核对功率管 Rds(on)、Qg 与总功耗估算，确保缩小封装后满载温升可控（Tj < 110°C）。",
        ],
        "source": "user_engineering_review",
        "enabled": True,
        "created_at": "2026-12-08",
    },
    {
        "id": "EXP-PWR-002",
        "domain": "buck_mosfet_thermal",
        "severity": "P0",
        "title": "Buck / Buck-Boost 功率 NMOS 必须落实三维散热路径与热敏器件隔离",
        "applies_to": ["power", "buck", "buck-boost", "pd", "fastcharge", "motor", "mosfet", "sw6306", "dcdc"],
        "rule_summary": (
            "Buck / Buck-Boost 开关 NMOS（上管 HS-FET 与下管 LS-FET）同时承受导通损耗 (I²·Rds(on)) 与高频开关损耗，"
            "满载运行时为整板最高温热源。缩小封装后必须通过铜皮散热面、热过孔阵列与热源隔离来保证长期可靠性。"
        ),
        "dos": [
            "散热过孔阵列（Thermal Via Array）：在功率 NMOS 的漏极散热焊盘（Drain EP）内或紧邻区域布置 0.3mm 孔径 / 0.55mm 焊盘、间距 0.8~1.0mm 的散热过孔阵，将热量传导至内层大铜面与底层散热铺铜区。",
            "加厚铜皮或底层阻焊开窗：大功率板（≥ 60W）优先 2oz 铜厚或在功率管正背面铺设完整扩展铜岛（必要时底层阻焊开窗贴导热硅胶垫耦合至外壳）。",
            "热源物理隔离：Buck 功率 NMOS 与主功率电感必须与电解电容（温度每升 10°C 寿命减半）、MCU、晶振、检流基准电阻及非测温用 NTC 保持 ≥ 5~8mm 热隔离距离；若需监测功率级温度，专设 1 颗 NTC 贴近功率桥区域。",
        ],
        "donts": [
            "严禁仅用细走线连接功率 NMOS 漏极散热焊盘，或将散热焊盘孤立在单层小孤岛内无散热过孔。",
            "严禁把电解电容紧贴高热 Buck MOS 管正旁侧摆放。",
        ],
        "verification_checklist": [
            "核查功率级 Drain 焊盘是否规划了散热铺铜区与热过孔阵列。",
            "核查电解电容、MCU 与高精度采样电路是否与 Buck 功率 MOS/电感保持热隔离。",
        ],
        "source": "user_engineering_review",
        "enabled": True,
        "created_at": "2026-12-08",
    },
    {
        "id": "EXP-PWR-003",
        "domain": "buck_mosfet_emi",
        "severity": "P0",
        "title": "Buck / Buck-Boost 高频开关回路 EMI 抑制铁律（热回路 / SW 节点 / 栅极阻尼 / 吸收 / 地屏蔽）",
        "applies_to": ["power", "buck", "buck-boost", "pd", "fastcharge", "motor", "mosfet", "sw6306", "dcdc"],
        "rule_summary": (
            "Buck / Buck-Boost 功率 NMOS 的高频开关边沿（di/dt、dv/dt）是整板传导与辐射 EMI 的头号源头。"
            "必须在原理图阶段预留阻尼/吸收元件，并在 PCB 阶段严格控制热回路与 SW 铜皮面积。"
        ),
        "dos": [
            "原理图栅极串联阻尼电阻（R_G）：每颗 Buck 功率 NMOS 栅极（HG/LG）串联 0Ω~4.7Ω（0402/0603）栅极电阻，便于实测 EMC 时调节开关边沿 dv/dt 抑制振铃。",
            "原理图预留 SW RC Snubber 吸收网络：≥ 30W 的 Buck / Buck-Boost 功率级在每个开关节点（SW / SW1 / SW2）对 PGND 预留 RC 吸收位（如 2.2Ω 0805 + 1nF/50V 0603，可标 DNP/按需贴装），消除 30~200MHz 高频振铃。",
            "最小化高频热回路面积：输入去耦电容（100nF X7R 0402/0603 + 10uF MLCC）必须与上管 Drain / 下管 Source 同层紧贴摆放（< 3~5mm），主热回路禁止打过孔换层。",
            "最小化 SW 开关节点铜皮面积：SW 铜皮满足载流即可、严禁大面积铺铜充当天线；I2C、SPI、CC1/CC2、NTC、检流 Kelvin 差分线严禁从 SW 节点或主电感正下方/平行紧邻穿过。",
            "一体成型屏蔽电感 + 完整 L2 地平面：主功率电感必须选用磁屏蔽一体成型合金电感；4 层板第 2 层（In1.Cu）在功率开关区下方保持无割裂完整 GND 参考平面，PGND 与 AGND 在控制器 EP 处单点星形汇接。",
        ],
        "donts": [
            "严禁控制器驱动脚不经任何栅极电阻直接长距离走细线连到功率 NMOS 栅极（易诱发栅极寄生振荡与 EMI 超标）。",
            "严禁对 SW / SW1 / SW2 开关节点大面积铺铜，或在 SW 节点下方挖空 L2 GND 参考地平面。",
        ],
        "verification_checklist": [
            "核查原理图 IR 中每颗 Buck 功率 NMOS 栅极是否串联了阻尼电阻（R_G），SW 节点是否预留 RC Snubber 吸收位置。",
            "核查功率桥输入轨是否紧邻配置 100nF 高频 X7R MLCC 退耦，以及 4 层板第 2 层是否为完整 GND 屏蔽地平面。",
        ],
        "source": "user_engineering_review",
        "enabled": True,
        "created_at": "2026-12-08",
    },
]


def _ensure_store_initialized() -> List[Dict[str, Any]]:
    """确保 `config/virgil_custom_lessons.json` 存在并包含默认精选经验（不覆盖用户新增条目）。"""
    os.makedirs(os.path.dirname(LESSONS_STORE_PATH), exist_ok=True)
    if not os.path.isfile(LESSONS_STORE_PATH):
        payload = {
            "version": 1,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "lessons": DEFAULT_ENGINEERING_LESSONS,
        }
        with open(LESSONS_STORE_PATH, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return list(DEFAULT_ENGINEERING_LESSONS)

    try:
        with open(LESSONS_STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        lessons = data.get("lessons") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if not isinstance(lessons, list):
            lessons = []
        existing_ids = {str(x.get("id") or "") for x in lessons if isinstance(x, dict)}
        changed = False
        for d in DEFAULT_ENGINEERING_LESSONS:
            if d["id"] not in existing_ids:
                lessons.append(dict(d))
                changed = True
        if changed:
            save_engineering_lessons(lessons)
        return [x for x in lessons if isinstance(x, dict)]
    except Exception:
        return list(DEFAULT_ENGINEERING_LESSONS)


def load_engineering_lessons(only_enabled: bool = True) -> List[Dict[str, Any]]:
    lessons = _ensure_store_initialized()
    if only_enabled:
        return [x for x in lessons if x.get("enabled", True)]
    return lessons


def save_engineering_lessons(lessons: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(LESSONS_STORE_PATH), exist_ok=True)
    payload = {
        "version": 1,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "lessons": lessons,
    }
    tmp = LESSONS_STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, LESSONS_STORE_PATH)


def record_engineering_lesson(
    *,
    title: str,
    rule_summary: str,
    domain: str = "general_hardware",
    severity: str = "P1",
    applies_to: Optional[List[str]] = None,
    dos: Optional[List[str]] = None,
    donts: Optional[List[str]] = None,
    verification_checklist: Optional[List[str]] = None,
    source: str = "user_feedback",
    lesson_id: str = "",
) -> Dict[str, Any]:
    """向经验库新增或按 ID 更新一条实战硬件经验，立即持久生效于后续所有定制版设计。"""
    lessons = _ensure_store_initialized()
    eff_id = (lesson_id or "").strip()
    if not eff_id:
        prefix = re.sub(r"[^A-Z0-9]+", "", domain.upper())[:4] or "GEN"
        eff_id = f"EXP-{prefix}-{len(lessons) + 1:03d}"
        used = {str(x.get("id") or "") for x in lessons}
        idx = len(lessons) + 1
        while eff_id in used:
            idx += 1
            eff_id = f"EXP-{prefix}-{idx:03d}"

    entry: Dict[str, Any] = {
        "id": eff_id,
        "domain": str(domain or "general_hardware").strip(),
        "severity": "P0" if str(severity).upper() == "P0" else "P1",
        "title": str(title or "").strip(),
        "applies_to": [str(t).strip().lower() for t in (applies_to or ["general"]) if str(t).strip()],
        "rule_summary": str(rule_summary or "").strip(),
        "dos": [str(x).strip() for x in (dos or []) if str(x).strip()],
        "donts": [str(x).strip() for x in (donts or []) if str(x).strip()],
        "verification_checklist": [str(x).strip() for x in (verification_checklist or []) if str(x).strip()],
        "source": str(source or "user_feedback").strip(),
        "enabled": True,
        "created_at": time.strftime("%Y-%m-%d"),
    }

    updated = False
    for i, item in enumerate(lessons):
        if str(item.get("id") or "") == eff_id:
            lessons[i] = entry
            updated = True
            break
    if not updated:
        lessons.append(entry)
    save_engineering_lessons(lessons)
    return entry


def select_relevant_lessons(context_text: str = "", max_items: int = 8) -> List[Dict[str, Any]]:
    """根据当前项目需求/规格书上下文动态筛选匹配的硬件工程经验（避免无关经验污染上下文）。"""
    lessons = load_engineering_lessons(only_enabled=True)
    ctx_low = (context_text or "").lower()
    if not ctx_low.strip():
        return lessons[:max_items]

    # 扩展中文语义触发关键词到英文标签
    zh_alias_map = {
        "power": ("电源", "快充", "移动电源", "充电宝", "大电流", "功率", "pd"),
        "buck": ("降压", "升降压", "buck", "bulck", "dcdc", "dc-dc", "开关电源", "sw6306", "tps54", "mp2", "xl4", "lm25"),
        "buck-boost": ("升降压", "双向", "sw6306", "sc88", "bq257", "buck-boost"),
        "mosfet": ("mos", "nmos", "pmos", "dfn", "pdfn", "功率管", "场效应管", "h桥", "半桥"),
        "compact": ("小尺寸", "紧凑", "缩小", "便携", "迷你", "手持", "穿戴", "尺寸"),
        "bms": ("电池", "锂电", "保护板", "bms", "sh36", "4s", "3s", "电芯"),
        "motor": ("电机", "无刷", "bldc", "foc", "驱动桥"),
    }
    inferred_tags = {"power"} if re.search(r"\d(?:\.\d+)?\s*w\b", ctx_low) else set()
    for tag, kws in zh_alias_map.items():
        if any(kw in ctx_low for kw in kws):
            inferred_tags.add(tag)

    scored: List[tuple[int, int, Dict[str, Any]]] = []
    for idx, ls in enumerate(lessons):
        tags = [str(t).lower() for t in (ls.get("applies_to") or [])]
        if "all" in tags or "general" in tags:
            score = 2
        else:
            score = 0
            for t in tags:
                if t in inferred_tags or (len(t) >= 3 and t in ctx_low):
                    score += 3
        if score > 0:
            sev_bonus = 2 if str(ls.get("severity") or "").upper() == "P0" else 0
            scored.append((score + sev_bonus, -idx, ls))

    if not scored:
        return []
    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [x[2] for x in scored[:max_items]]


def format_lessons_for_prompt(
    context_text: str = "",
    *,
    compact: bool = False,
    max_items: int = 8,
    stage: str = "all",
    project_dir: str = "",
    spec: Optional[Dict[str, Any]] = None,
    schematic_ir: Optional[Dict[str, Any]] = None,
    pinout: Optional[List[Dict[str, Any]]] = None,
    include_base_spec: bool = True,
) -> str:
    """将【第 1 层：项目实战经验军规】与【第 2 层：企业 60 篇设计规范底座】融合为低 Token 强制约束块。

    - 全平台三版本（标准版 / 专业版 / 定制版）及防线 4 Critic 共用同一套底座规范；
    - 实战经验库（`virgil_custom_lessons.json`）优先级高于企业底座规范，按当前电路特征与工序自动裁剪，
      避免全量灌入 220 页 PDF 导致上下文膨胀。
    """
    sections: List[str] = []

    matched = select_relevant_lessons(context_text, max_items=max_items)
    if matched:
        lines = [
            "## 项目实战经验军规（最高优先级 · 来自真实打板复盘，须严格落实并接受 R11/R12 与 Critic 核查）"
        ]
        for ls in matched:
            lid = ls.get("id", "EXP")
            sev = ls.get("severity", "P1")
            title = ls.get("title", "")
            summary = ls.get("rule_summary", "")
            lines.append(f"### [{lid} · {sev}] {title}")
            if summary:
                lines.append(f"- 核心结论：{summary}")
            if not compact:
                for d in (ls.get("dos") or [])[:5]:
                    lines.append(f"  - ✅ 必须：{d}")
                for dn in (ls.get("donts") or [])[:3]:
                    lines.append(f"  - ❌ 禁忌：{dn}")
            else:
                for chk in (ls.get("verification_checklist") or ls.get("dos") or [])[:3]:
                    lines.append(f"  - 核查点：{chk}")
        sections.append("\n".join(lines))

    if include_base_spec:
        try:
            from core.schematic_spec_engine import format_schematic_spec_for_prompt

            sch_md = format_schematic_spec_for_prompt(
                context_text=context_text,
                stage=stage,
                spec=spec,
                schematic_ir=schematic_ir,
                pinout=pinout,
                project_dir=project_dir,
                compact=compact,
                max_chars=1100 if compact else 2100,
            )
            if sch_md:
                sections.append(sch_md)
        except Exception:
            pass
        try:
            from core.design_spec_engine import format_design_spec_for_prompt

            # 原理图工序已加载 SCH-STD-01~12 时，适当收敛 PCB 60 篇配额，确保总提示词精炼不膨胀
            is_sch_stage = str(stage or "all").strip().lower() in ("spec", "schematic", "schematic_ir", "critic")
            pcb_budget = (1500 if compact else 2800) if is_sch_stage else (2200 if compact else 4200)
            base_md = format_design_spec_for_prompt(
                context_text=context_text,
                stage=stage,
                spec=spec,
                schematic_ir=schematic_ir,
                pinout=pinout,
                project_dir=project_dir,
                compact=compact,
                max_chars=pcb_budget,
            )
            if base_md:
                sections.append(base_md)
        except Exception:
            pass

    return "\n\n".join(sections)
