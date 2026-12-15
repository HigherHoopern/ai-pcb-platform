#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全版本共享 · 工程变更提示词优化 (ECO Prompt Optimizer) 与事后确认经验沉淀引擎

面向标准版 / 专业版 / 定制版统一提供：
  1. 自动识别多轮改板阶段的口语痛点/评审意见（如封装太大、发热、EMI、缩板、换料），
     读取当前工程真实网表/板框/Linter R01~R12 指标，将其转译为结构化可执行的 ECO 改板指令；
  2. 支持前端「✨ 优化改板指令」按钮手动触发预优化并回填输入框，以及发送时自动优化并直接执行；
  3. 同步提炼带「适用边界 (applies_to / scope_note)」且已去重比对（新增 vs 合并升级已有 EXP-xxx）的
     拟沉淀经验草案，暂存于工程 `hardware/pending_lessons.json`，执行完成后由用户一键确认才写入
     全局经验库 `config/virgil_custom_lessons.json`，杜绝特例污染全局规范。
"""

from __future__ import annotations

import collections
import json
import os
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from core.schematic_ir import load_schematic_ir
from core.virgil_custom.electrical_linter import run_electrical_semantic_lint
from core.virgil_custom.engineering_lessons import (
    load_engineering_lessons,
    record_engineering_lesson,
)
from core.virgil_custom.requirement_spec import (
    is_requirement_gate_bypass_or_readonly,
    project_has_existing_hardware,
)

ECO_PROMPT_MARKER = "【ECO 工程变更执行单】"


def _pending_lessons_path(project_dir: str) -> str:
    return os.path.join(project_dir, "hardware", "pending_lessons.json")


def is_already_optimized_eco_prompt(msg: str) -> bool:
    s = (msg or "").strip()
    if not s:
        return False
    if ECO_PROMPT_MARKER in s or "【自动优化的工程变更" in s:
        return True
    # 若用户已手写或经按钮回填了带 3 条以上编号且较长的严谨清单，避免重复二次改写
    numbered = len(re.findall(r"(?:^|\n)\s*[1-5][\.、\)]\s+", s))
    if numbered >= 3 and len(s) >= 180:
        return True
    return False


def should_auto_optimize_eco(project_dir: str, user_msg: str) -> bool:
    """判断当前多轮消息是否应自动触发 ECO 提示词优化 + 经验提炼（随后无缝直接执行）。"""
    s = (user_msg or "").strip()
    if not s or len(s) < 6:
        return False
    if not project_dir or not project_has_existing_hardware(project_dir):
        return False
    if is_requirement_gate_bypass_or_readonly(s):
        return False
    if is_already_optimized_eco_prompt(s):
        return False
    # 排除确认规格单的快捷指令
    if re.search(r"确认.*开画|冻结.*规格|仅交付硬件|Q0[1-5]\s*(?:改|为|:|：)", s):
        return False

    # 简单明确单点改值（如“把 R5 改成 10k”“删除 C3”）直通执行，不打断
    if len(s) <= 24 and re.search(r"^[把将]?\s*[A-Z]{1,3}\d+\s*(?:改|换|删|移)", s, re.I):
        if not re.search(r"发热|温度|散热|干扰|EMI|EMC|太大|缩板|尺寸|优化|全部", s, re.I):
            return False

    # 命中硬件痛点 / 评审反馈 / 封装缩板 / 热与 EMI / 架构优化类表达时自动触发
    eco_trigger_pat = re.compile(
        r"(封装.*(?:大|小|换|缩)|(?:太|有点|偏|过)(?:大|挤|热|烫|贵|高|宽|长)|"
        r"缩小|缩板|减板|板子尺寸|板框|紧凑|小型化|"
        r"发热|发烫|温度|温升|散热|热回路|热隔离|过热|"
        r"电磁干扰|干扰|EMI|EMC|振铃|过冲|串扰|Snubber|吸收|阻尼|地平面|"
        r"DFN|PDFN|QFN|SO-?8|MOS|NMOS|PMOS|BUCK|BULCK|BOOST|LDO|"
        r"降本|降成本|基础库|换料|优化.*(?:布局|布线|封装|电源|功率|电路|板子|尺寸|散热|走线)|"
        r"不合理|隐患|风险|问题.*(?:改|修|优化)|双面|单面|4\s*层|2\s*层)",
        re.I,
    )
    return bool(eco_trigger_pat.search(s))


def collect_project_eco_context(project_dir: str) -> Dict[str, Any]:
    """0-LLM 毫秒级扫描当前工程真实硬件状态（网表、封装分布、尺寸、Linter R01~R12、已有经验库）。"""
    ir_data = load_schematic_ir(project_dir) or {}
    comps = [c for c in (ir_data.get("components") or []) if isinstance(c, dict)]
    spec: Dict[str, Any] = {}
    pinout: List[Dict[str, Any]] = []
    try:
        spec_p = os.path.join(project_dir, "spec.json")
        if os.path.isfile(spec_p):
            spec = json.load(open(spec_p, "r", encoding="utf-8"))
        pin_p = os.path.join(project_dir, "pinout.json")
        if os.path.isfile(pin_p):
            pinout = json.load(open(pin_p, "r", encoding="utf-8"))
    except Exception:
        pass

    board_spec = ir_data.get("board_spec") if isinstance(ir_data.get("board_spec"), dict) else {}
    mech = spec.get("mechanical") if isinstance(spec.get("mechanical"), dict) else {}
    width_mm = float(board_spec.get("width_mm") or mech.get("width_mm") or 0)
    height_mm = float(board_spec.get("height_mm") or mech.get("height_mm") or 0)
    layers = int(board_spec.get("layers") or mech.get("layers") or 4)

    pkg_counts = collections.Counter()
    mosfets: List[Dict[str, Any]] = []
    large_5x6_mos: List[str] = []
    buck_mos: List[str] = []
    sw_nodes: set[str] = set()
    large_pat = re.compile(r"(?:P?DFN[\-_ ]*(?:8[\-_ ]*)?\(?5(?:\.\d+)?[x×*]6|PDFN5060|DFN5060|DFN5X6|TO[\-_ ]?252|DPAK)", re.I)
    sw_pat = re.compile(
        r"^(?!.*(?:KEY|BTN|BUTTON|LED|WAKE|RST|INT|EN))(?:.*_)?(?:SW\d{0,2}|LX\d{0,2}|BUCK_?(?:PH|SW)|PHASE)(?:$|_)",
        re.I,
    )
    gate_pat = re.compile(r"(?:^|_)(?:HG\d*|LG\d*|HDRV\d*|LDRV\d*|HO\d*|LO\d*|TG\d*|BG\d*)(?:$|_)", re.I)

    for c in comps:
        ref = str(c.get("designator") or c.get("ref") or "").strip()
        pkg = str(c.get("package") or c.get("footprint") or "").strip()
        val = str(c.get("value") or "").strip()
        if pkg:
            pkg_counts[pkg] += 1
        if re.match(r"^Q\d+", ref, re.I):
            pins = c.get("pins") if isinstance(c.get("pins"), dict) else {}
            nets = [str(v or "").strip() for v in pins.values() if str(v or "").strip()]
            is_buck = any(sw_pat.search(n) or gate_pat.search(n) for n in nets)
            is_large = bool(large_pat.search(pkg))
            mosfets.append({"ref": ref, "value": val, "package": pkg, "is_buck": is_buck, "is_large_5x6": is_large})
            if is_large:
                large_5x6_mos.append(ref)
            if is_buck:
                buck_mos.append(ref)
                for n in nets:
                    if sw_pat.search(n):
                        sw_nodes.add(n)

    lint_issues: List[Dict[str, Any]] = []
    if comps:
        try:
            rep = run_electrical_semantic_lint(ir_data, spec=spec, pinout=pinout)
            lint_issues = [it.model_dump() for it in rep.issues]
        except Exception:
            lint_issues = []

    drc_summary: Dict[str, Any] = {}
    drc_p = os.path.join(project_dir, "hardware", "out", "drc.json")
    if os.path.isfile(drc_p):
        try:
            raw_drc = json.load(open(drc_p, "r", encoding="utf-8"))
            drc_summary = {
                "violations_count": int(raw_drc.get("violations_count") or 0),
                "unconnected_count": int(raw_drc.get("unconnected_count") or 0),
            }
        except Exception:
            pass

    has_build_ir_script = os.path.isfile(os.path.join(project_dir, "hardware", "build_custom_ir.py"))
    existing_lessons = load_engineering_lessons(only_enabled=False)

    return {
        "project_name": os.path.basename(project_dir.rstrip("/\\")),
        "component_count": len(comps),
        "net_count": len(ir_data.get("nets") or []),
        "width_mm": width_mm,
        "height_mm": height_mm,
        "layers": layers,
        "top_packages": pkg_counts.most_common(10),
        "mosfet_count": len(mosfets),
        "large_5x6_mos": large_5x6_mos,
        "buck_mos": buck_mos,
        "sw_nodes": sorted(sw_nodes),
        "lint_issues": lint_issues,
        "drc": drc_summary,
        "has_build_ir_script": has_build_ir_script,
        "existing_lessons_brief": [
            {
                "id": ls.get("id", ""),
                "domain": ls.get("domain", ""),
                "title": ls.get("title", ""),
                "applies_to": ls.get("applies_to", []),
            }
            for ls in existing_lessons
        ],
    }


def _match_existing_lesson(
    domain: str,
    title: str,
    applies_to: List[str],
    existing_lessons: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """检查拟沉淀经验是否与全局经验库已有条目同域/高重合，决定「合并升级」还是「新增」。"""
    d_low = (domain or "").strip().lower()
    t_low = (title or "").strip().lower()
    tags = {str(x).lower() for x in (applies_to or [])}
    # 1. 优先精确匹配 domain
    if d_low:
        for ls in existing_lessons:
            if str(ls.get("domain") or "").strip().lower() == d_low:
                return ls
    # 2. 其次按标题包含或高重合关键词匹配
    for ls in existing_lessons:
        ls_title = str(ls.get("title") or "").strip().lower()
        if t_low and ls_title and (t_low in ls_title or ls_title in t_low):
            return ls
        ls_tags = {str(x).lower() for x in (ls.get("applies_to") or [])}
        if len(tags & ls_tags) >= 3 and any(k in t_low and k in ls_title for k in ("pdfn", "dfn", "散热", "emi", "snubber", "阻尼")):
            return ls
    return None


def _build_deterministic_eco_plan(
    ctx: Dict[str, Any],
    user_msg: str,
    *,
    eda_mode: str = "jlc",
    tier: str = "custom",
) -> Dict[str, Any]:
    """零依赖确定性 ECO 转译与经验提炼引擎（极速兜底 + 精准量化工程数据）。"""
    msg_u = (user_msg or "").upper()
    msg_raw = (user_msg or "").strip()
    existing_lessons = load_engineering_lessons(only_enabled=False)

    w_mm = float(ctx.get("width_mm") or 0)
    h_mm = float(ctx.get("height_mm") or 0)
    layers = int(ctx.get("layers") or 4)
    large_mos = list(ctx.get("large_5x6_mos") or [])
    buck_mos = list(ctx.get("buck_mos") or [])
    sw_nodes = list(ctx.get("sw_nodes") or [])
    lint_issues = list(ctx.get("lint_issues") or [])

    r12_missing_rg = [it for it in lint_issues if it.get("rule_id") == "R12" and "阻尼" in str(it.get("title") or "")]
    r12_missing_snub = [it for it in lint_issues if it.get("rule_id") == "R12" and "Snubber" in str(it.get("title") or "")]

    mentions_dfn_shrink = bool(re.search(r"DFN|PDFN|封装.*大|缩小|缩板|尺寸|紧凑|5\s*[x×*]\s*6", msg_raw, re.I))
    mentions_buck_thermal = bool(re.search(r"温度|发热|发烫|散热|温升|功率器件|热", msg_raw, re.I))
    mentions_emi = bool(re.search(r"电磁干扰|干扰|EMI|EMC|振铃|过冲|Snubber|吸收|阻尼|BUCK|BULCK", msg_raw, re.I))
    mentions_cost = bool(re.search(r"成本|太贵|基础库|换料|BOM", msg_raw, re.I))

    diagnosis: List[str] = []
    steps: List[str] = []
    candidates: List[Dict[str, Any]] = []

    if w_mm > 0 and h_mm > 0:
        diagnosis.append(f"当前板框 `{w_mm:g}×{h_mm:g}mm`（{layers} 层板，共 {ctx.get('component_count', 0)} 器件 / {ctx.get('net_count', 0)} 网络）")
    if large_mos:
        diagnosis.append(
            f"检出 **{len(large_mos)} 颗** `DFN-8(5×6)` 类大封装 MOSFET（{', '.join(large_mos[:8])}{'...' if len(large_mos) > 8 else ''}，约占 {len(large_mos) * 48} mm²）"
        )
    if buck_mos:
        rg_note = "存在未串栅极阻尼电阻的开关管" if r12_missing_rg else "栅极已带阻尼电阻"
        snub_note = f"{', '.join(sw_nodes)} 尚缺 RC Snubber 吸收网络" if (r12_missing_snub and sw_nodes) else (
            f"开关节点 {', '.join(sw_nodes)} 已检出" if sw_nodes else ""
        )
        diagnosis.append(f"Buck/升降压功率开关管 {len(buck_mos)} 颗（{', '.join(buck_mos[:6])}）：{rg_note}" + (f"，{snub_note}" if snub_note else ""))

    target_files_hint = (
        "同步修改 `hardware/build_custom_ir.py` 与 `hardware/schematic_ir.json`"
        if ctx.get("has_build_ir_script")
        else "同步更新当前工程的 `hardware/schematic_ir.json` 与 `spec.json`"
    )

    if mentions_dfn_shrink and large_mos:
        steps.append(
            f"将当前工程的 {len(large_mos)} 颗大封装 MOSFET（{', '.join(large_mos[:12])}）缩换为立创有货的低 $R_{{DS(on)}}$（≤4~8mΩ）/ 低 $Q_g$ `PDFN3333 (3.3×3.3mm)`"
            "（端口 VBUS 路径开关管可优先双 N-CH 合封），务必查实每颗料号的真实 LCSC 编号与物理焊盘引脚定义（1~3=S, 4=G, 5~8/EP=D），确保 100% 不错脚不丢网"
        )
    elif mentions_dfn_shrink:
        steps.append(
            "梳理当前工程中占板较大的功率器件/MOSFET，优先替换为立创有货的 `PDFN3333 (3.3×3.3mm)` 或更紧凑合封封装，并核实 LCSC 实库编号与焊盘定义"
        )

    if mentions_emi or r12_missing_snub or r12_missing_rg:
        sw_label = " / ".join(sw_nodes) if sw_nodes else "SW 开关节点"
        emi_parts = []
        if r12_missing_rg or not buck_mos:
            emi_parts.append("每颗 Buck 功率 NMOS 栅极串联 0Ω~4.7Ω (0402/0603) 阻尼电阻 R_G")
        else:
            emi_parts.append("核查并保留每颗 Buck 功率 NMOS 栅极串联阻尼电阻 R_G")
        emi_parts.append(f"在 {sw_label} 各补 1 组对 PGND 的 RC Snubber 吸收网络（2.2Ω 0805 + 1nF/50V 0603，可标 DNP/按需贴装）")
        emi_parts.append("功率桥输入端紧贴 MOSFET 同层 (<5mm) 布置 100nF X7R + 10uF MLCC 高频热回路去耦，最小化 SW 铜皮面积，保持 4 层板 L2 (In1.Cu) 为无割裂完整 GND 屏蔽地平面")
        steps.append("Buck 开关 EMI 抑制：" + "；".join(emi_parts))

    if mentions_buck_thermal:
        steps.append(
            "Buck 功率 NMOS 散热加固：在功率管 Drain 散热焊盘内/紧邻区域布置 0.3/0.55mm 散热过孔阵列直连内层/底层扩展散热铜皮（大功率可考虑 2oz 铜厚或底层阻焊开窗导热），"
            "并将功率 MOS 与主电感同电解电容、MCU、晶振及非测温 NTC 保持 ≥5~8mm 热隔离距离"
        )

    if mentions_dfn_shrink and w_mm > 0 and h_mm > 0:
        target_w = max(55, int(round(w_mm * 0.86)))
        target_h = max(38, int(round(h_mm * 0.90)))
        steps.append(
            f"紧凑缩板重排：将 {layers} 层板尺寸从 `{w_mm:g}×{h_mm:g}mm` 尽量缩小至约 `{target_w}×{target_h}mm`（以零器件碰撞、零 DRC 违规且接口齐边出线为前提取可落地的最小尺寸）"
        )

    if mentions_cost:
        steps.append("BOM 降本优化：将常规 0402/0603/0805 阻容尽可能替换为嘉立创 LCSC Basic 基础库料号，降低扩展库换料费")

    if not steps:
        steps.append(f"针对用户评审意见「{msg_raw}」，先核查当前工程 `schematic_ir.json` 与 PCB 布局中对应的受影响器件与网络，给出最小侵入的工程整改方案并落实修改")

    verify_line = (
        "重跑防线 3 确定性审计（R01~R12，确保 0 P0 且消解 R11/R12 告警）→ 防线 4 独立 Critic 审校（0 P0）→ "
        if tier == "custom"
        else "重跑电气一致性核验 → "
    ) + (
        f"执行 {'KiCad 10' if eda_mode == 'kicad' else '嘉立创专业版'} Stage A 原理图与 Stage B 布局布线，验收 ERC=0、物理 DRC=0、未连接=0，并刷新 2D 分层矢量图与正反 3D 预览模型"
    )
    steps.append(verify_line)

    numbered_steps = "\n".join(f"{i}. {st}；" for i, st in enumerate(steps, start=1))
    optimized_prompt = (
        f"{ECO_PROMPT_MARKER}（{target_files_hint}）\n"
        f"原始反馈：{msg_raw}\n"
        f"执行清单：\n{numbered_steps}"
    )

    # 提炼拟沉淀通用经验（带适用边界 + 自动比对全局经验库标注 新增 / 合并升级）
    def _mk_cand(
        domain: str,
        title: str,
        severity: str,
        applies_to: List[str],
        scope_note: str,
        rule_summary: str,
        dos: List[str],
        donts: List[str],
    ) -> Dict[str, Any]:
        matched = _match_existing_lesson(domain, title, applies_to, existing_lessons)
        return {
            "candidate_id": f"cand_{uuid.uuid4().hex[:8]}",
            "action": "merge" if matched else "create",
            "target_lesson_id": str(matched.get("id") or "") if matched else "",
            "target_lesson_title": str(matched.get("title") or "") if matched else "",
            "domain": domain,
            "severity": severity,
            "title": title,
            "applies_to": applies_to,
            "scope_note": scope_note,
            "rule_summary": rule_summary,
            "dos": dos,
            "donts": donts,
            "verification_checklist": dos[:2],
            "source": "eco_review_distill",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    if mentions_dfn_shrink:
        candidates.append(
            _mk_cand(
                domain="power_mosfet_packaging",
                title="紧凑板卡优先 PDFN3333 (3.3×3.3mm) 或双管合封，避免冗余堆叠 DFN-8 (5×6mm)",
                severity="P1",
                applies_to=["power", "buck", "buck-boost", "pd", "compact", "mosfet"],
                scope_note="适用于 ≤100W 紧凑便携板 / 端口 ≤5A 路径开关；>140W 超高持续单管电流场景除外",
                rule_summary="DFN-8(5×6) 占板面积过大，多颗堆叠将严重阻碍整板小型化；紧凑板应按电流分级优先选用 PDFN3333 或双管合封。",
                dos=[
                    "USB VBUS 端口开关管（≤5A）与 BMS 保护管优先 PDFN3333 (3.3×3.3mm) 或双 N-CH 合封",
                    "≤100W Buck/Buck-Boost 开关管优选低 Rds(on)（≤4~8mΩ）+ 低 Qg 的 PDFN3333 或半桥合封",
                ],
                donts=[
                    "避免在 100mm 以内紧凑板上全盘一刀切堆叠 DFN-8 (5×6mm)",
                ],
            )
        )
    if mentions_buck_thermal:
        candidates.append(
            _mk_cand(
                domain="buck_mosfet_thermal",
                title="Buck 功率 NMOS 必须落实三维散热过孔阵与热敏器件物理隔离",
                severity="P0",
                applies_to=["power", "buck", "buck-boost", "mosfet", "dcdc"],
                scope_note="适用于 ≥20W 同步 Buck / Buck-Boost 开关电源功率级",
                rule_summary="Buck 功率 NMOS 同时承担导通损耗与高频开关损耗，缩小封装后必须通过 Drain 散热过孔阵、扩展铜皮与热隔离确保满载温升可控。",
                dos=[
                    "在功率管 Drain 焊盘布置 0.3/0.55mm、间距 0.8~1.0mm 的散热过孔阵连通内层/底层散热铜岛",
                    "功率 MOS 与主电感距电解电容、MCU、晶振及非测温 NTC 保持 ≥5~8mm 热隔离",
                ],
                donts=[
                    "严禁电解电容紧贴高热 Buck 功率 MOS 摆放或使 Drain 焊盘孤立无散热过孔",
                ],
            )
        )
    if mentions_emi:
        candidates.append(
            _mk_cand(
                domain="buck_mosfet_emi",
                title="Buck 开关功率级 EMI 抑制铁律（栅极阻尼 R_G / SW RC Snubber / 最小热回路 / L2 地屏蔽）",
                severity="P0",
                applies_to=["power", "buck", "buck-boost", "mosfet", "dcdc", "emi"],
                scope_note="适用于 ≥30W 高频 Buck / Buck-Boost 功率开关电路",
                rule_summary="Buck 高频 di/dt 与 dv/dt 是整板 EMI 首要来源，须在原理图预留 R_G 与 SW Snubber，在 PCB 最小化热回路与 SW 铜皮并保持 L2 完整地屏蔽。",
                dos=[
                    "每颗 Buck 开关管栅极串联 0Ω~4.7Ω 阻尼电阻 R_G，SW 节点对 PGND 预留 RC Snubber（2.2Ω + 1nF/50V）",
                    "功率输入 100nF+10uF MLCC 同层 <5mm 紧贴 MOS 构成最小热回路，SW 铜皮最小化，L2 保持完整无割裂 GND 平面",
                ],
                donts=[
                    "严禁对 SW 开关节点大面积铺铜或让 I2C/SPI/CC/NTC 走线贴邻穿越 SW 与电感下方",
                ],
            )
        )

    return {
        "diagnosis": diagnosis,
        "optimized_prompt": optimized_prompt,
        "proposed_lessons": candidates,
        "optimizer_mode": "deterministic",
    }


def _try_llm_refine_eco(
    project_dir: str,
    user_msg: str,
    ctx: Dict[str, Any],
    base_plan: Dict[str, Any],
    *,
    eda_mode: str = "jlc",
    tier: str = "custom",
) -> Optional[Dict[str, Any]]:
    """通过当前版本的模型通道，依据工程实测数据整理用户的评审意见。"""
    # 若确定性引擎已精准覆盖本次所有关键词（如典型 DFN5x6/Buck 热/EMI 痛点），直接零延迟返回，避免额外等待
    if base_plan.get("proposed_lessons") and len(base_plan.get("diagnosis") or []) >= 2:
        return None
    try:
        if tier != "custom":
            from core.antigravity_virgil import probe_antigravity_cli
            if not probe_antigravity_cli(refresh=False).get("installed"):
                return None

        prompt = (
            "你是资深 PCB 硬件总工，负责把用户的口语改板反馈转译为可直接交给 EDA 工程师执行的《ECO 工程变更单》，并判断其中是否有值得长期沉淀的通用硬件经验。\n"
            "【严禁调用任何工具，直接输出纯 JSON】格式：\n"
            "{\n"
            '  "diagnosis": ["基于下方工程实测数据的1~2句现状诊断"],\n'
            '  "optimized_prompt": "以【ECO 工程变更执行单】开头的清晰可执行改板指令（含编号步骤、封装/电气/布局要点与验收标准）",\n'
            '  "proposed_lessons": [\n'
            "    {\n"
            '      "domain": "英文下划线领域名",\n'
            '      "severity": "P0 或 P1",\n'
            '      "title": "简明可复用的工程经验标题",\n'
            '      "applies_to": ["英文触发标签"],\n'
            '      "scope_note": "明确适用边界与例外条件，防止跨功率/跨品类冲突",\n'
            '      "rule_summary": "一句核心结论",\n'
            '      "dos": ["具体做法"],\n'
            '      "donts": ["禁忌反模式"]\n'
            "    }\n"
            "  ]\n"
            "}\n"
            "注意：若用户反馈只是针对当前单板的一次性特例（无通用复用价值），proposed_lessons 返回空数组 []。\n\n"
            f"## 目标 EDA / 版本\nEDA={eda_mode} | tier={tier}\n\n"
            f"## 当前工程实测摘要\n{json.dumps(ctx, ensure_ascii=False)[:3500]}\n\n"
            f"## 用户口语反馈原文\n{user_msg}\n"
        )
        if tier == "custom":
            from core.virgil_custom.config import resolve_custom_role_llm_config
            from core.virgil_custom.model_api import invoke_custom_json
            model_used = resolve_custom_role_llm_config("fast")["model_name"]
            parsed = invoke_custom_json(prompt, project_dir=project_dir, role="fast", timeout=35)
        else:
            from core.virgil_custom.agy_llm import invoke_agy_structured_json
            res = invoke_agy_structured_json(prompt=prompt, project_dir=project_dir, role="fast", thinking_level="low", timeout_sec=35)
            parsed = res.get("parsed") if res.get("success") else None
            model_used = res.get("model_used", "agy")
        if not parsed or not str(parsed.get("optimized_prompt") or "").strip():
            return None

        existing_lessons = load_engineering_lessons(only_enabled=False)
        refined_cands: List[Dict[str, Any]] = []
        for raw_c in (parsed.get("proposed_lessons") or [])[:3]:
            if not isinstance(raw_c, dict) or not str(raw_c.get("title") or "").strip():
                continue
            dom = str(raw_c.get("domain") or "general_hardware").strip()
            ttl = str(raw_c.get("title") or "").strip()
            tags = [str(x).strip().lower() for x in (raw_c.get("applies_to") or ["general"]) if str(x).strip()]
            matched = _match_existing_lesson(dom, ttl, tags, existing_lessons)
            dos = [str(x).strip() for x in (raw_c.get("dos") or []) if str(x).strip()]
            donts = [str(x).strip() for x in (raw_c.get("donts") or []) if str(x).strip()]
            refined_cands.append({
                "candidate_id": f"cand_{uuid.uuid4().hex[:8]}",
                "action": "merge" if matched else "create",
                "target_lesson_id": str(matched.get("id") or "") if matched else "",
                "target_lesson_title": str(matched.get("title") or "") if matched else "",
                "domain": dom,
                "severity": "P0" if str(raw_c.get("severity") or "").upper() == "P0" else "P1",
                "title": ttl,
                "applies_to": tags or ["general"],
                "scope_note": str(raw_c.get("scope_note") or "通用硬件工程参考，具体设计请结合板级功率与工艺边界").strip(),
                "rule_summary": str(raw_c.get("rule_summary") or ttl).strip(),
                "dos": dos,
                "donts": donts,
                "verification_checklist": dos[:2],
                "source": "eco_llm_distill",
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            })

        opt_txt = str(parsed.get("optimized_prompt") or "").strip()
        if ECO_PROMPT_MARKER not in opt_txt:
            opt_txt = f"{ECO_PROMPT_MARKER}\n{opt_txt}"
        return {
            "diagnosis": [str(x).strip() for x in (parsed.get("diagnosis") or []) if str(x).strip()] or base_plan.get("diagnosis", []),
            "optimized_prompt": opt_txt,
            "proposed_lessons": refined_cands,
            "optimizer_mode": f"llm ({model_used})",
        }
    except Exception:
        return None


def render_eco_banner_markdown(plan: Dict[str, Any]) -> str:
    """将优化后的 ECO 变更单渲染为简洁 Markdown 卡片，流式置顶展示后再无缝开始执行。"""
    lines = ["### ✨ 已自动生成《ECO 工程变更单》（立即开始执行）"]
    diag = plan.get("diagnosis") or []
    if diag:
        lines.append("**现状定位**：" + "；".join(diag))
    lines.append("")
    lines.append(str(plan.get("optimized_prompt") or "").strip())
    cands = plan.get("proposed_lessons") or []
    if cands:
        lines.append("")
        lines.append(
            f"> 💡 同步提炼了 **{len(cands)} 条** 可复用硬件经验（已暂存待审，本次改板完成后可在下方一键确认是否沉淀至全局经验库）。"
        )
    lines.append("\n---\n")
    return "\n".join(lines)


def optimize_eco_prompt_and_lessons(
    project_dir: str,
    user_msg: str,
    *,
    eda_mode: str = "jlc",
    tier: str = "custom",
    use_llm: bool = True,
    persist_pending_lessons: bool = True,
) -> Dict[str, Any]:
    """一站式执行：扫描工程现状 -> 生成精准 ECO 改板指令 -> 提炼带适用边界的待确认经验草案。"""
    ctx = collect_project_eco_context(project_dir)
    plan = _build_deterministic_eco_plan(ctx, user_msg, eda_mode=eda_mode, tier=tier)
    if use_llm:
        refined = _try_llm_refine_eco(project_dir, user_msg, ctx, plan, eda_mode=eda_mode, tier=tier)
        if refined:
            plan = refined

    proposed = plan.get("proposed_lessons") or []
    if persist_pending_lessons and proposed and project_dir and os.path.isdir(project_dir):
        save_pending_lessons(project_dir, proposed, source_prompt=user_msg)

    return {
        "success": True,
        "diagnosis": plan.get("diagnosis") or [],
        "optimized_prompt": str(plan.get("optimized_prompt") or user_msg),
        "eco_markdown": render_eco_banner_markdown(plan),
        "proposed_lessons": proposed,
        "optimizer_mode": plan.get("optimizer_mode") or "deterministic",
        "context_summary": {
            "component_count": ctx.get("component_count", 0),
            "width_mm": ctx.get("width_mm", 0),
            "height_mm": ctx.get("height_mm", 0),
            "layers": ctx.get("layers", 4),
            "large_5x6_mos_count": len(ctx.get("large_5x6_mos") or []),
            "buck_mos_count": len(ctx.get("buck_mos") or []),
            "sw_nodes": ctx.get("sw_nodes") or [],
        },
    }


def save_pending_lessons(project_dir: str, candidates: List[Dict[str, Any]], source_prompt: str = "") -> List[Dict[str, Any]]:
    """将本次 ECO 提炼的拟沉淀经验暂存到工程目录（等待用户事后一键确认入库）。"""
    if not project_dir or not os.path.isdir(project_dir):
        return []
    path = _pending_lessons_path(project_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    existing = load_pending_lessons(project_dir)
    by_key: Dict[str, Dict[str, Any]] = {}
    for item in existing:
        k = str(item.get("target_lesson_id") or item.get("domain") or item.get("title") or item.get("candidate_id"))
        by_key[k] = item
    for cand in candidates:
        if not isinstance(cand, dict) or not cand.get("title"):
            continue
        rec = dict(cand)
        rec.setdefault("candidate_id", f"cand_{uuid.uuid4().hex[:8]}")
        rec["source_prompt"] = (source_prompt or "")[:300]
        rec["status"] = "pending"
        k = str(rec.get("target_lesson_id") or rec.get("domain") or rec.get("title") or rec.get("candidate_id"))
        by_key[k] = rec
    merged = list(by_key.values())[-8:]
    payload = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "pending_lessons": merged,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return merged


def load_pending_lessons(project_dir: str) -> List[Dict[str, Any]]:
    if not project_dir:
        return []
    path = _pending_lessons_path(project_dir)
    if not os.path.isfile(path):
        return []
    try:
        data = json.load(open(path, "r", encoding="utf-8"))
        items = data.get("pending_lessons") if isinstance(data, dict) else []
        return [x for x in items if isinstance(x, dict) and x.get("status", "pending") == "pending"]
    except Exception:
        return []


def confirm_pending_lessons(
    project_dir: str,
    candidate_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """用户事后确认沉淀：将选中的待确认经验写入全局经验库 `config/virgil_custom_lessons.json` 并清空待审队列。"""
    pending = load_pending_lessons(project_dir)
    if not pending:
        return {"success": True, "committed_count": 0, "committed": [], "remaining": []}

    wanted = set(candidate_ids) if candidate_ids else None
    committed: List[Dict[str, Any]] = []
    remaining: List[Dict[str, Any]] = []
    for item in pending:
        cid = str(item.get("candidate_id") or "")
        if wanted is not None and cid not in wanted:
            remaining.append(item)
            continue
        scope_note = str(item.get("scope_note") or "").strip()
        summary = str(item.get("rule_summary") or item.get("title") or "").strip()
        if scope_note and scope_note not in summary:
            summary = f"{summary}（适用边界：{scope_note}）"
        saved = record_engineering_lesson(
            title=str(item.get("title") or ""),
            rule_summary=summary,
            domain=str(item.get("domain") or "general_hardware"),
            severity=str(item.get("severity") or "P1"),
            applies_to=item.get("applies_to") if isinstance(item.get("applies_to"), list) else ["general"],
            dos=item.get("dos") if isinstance(item.get("dos"), list) else [],
            donts=item.get("donts") if isinstance(item.get("donts"), list) else [],
            verification_checklist=item.get("verification_checklist") if isinstance(item.get("verification_checklist"), list) else [],
            source=str(item.get("source") or "eco_user_confirmed"),
            lesson_id=str(item.get("target_lesson_id") or "") if item.get("action") == "merge" else "",
        )
        committed.append(saved)

    path = _pending_lessons_path(project_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(
            {"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "pending_lessons": remaining},
            f,
            ensure_ascii=False,
            indent=2,
        )
    return {
        "success": True,
        "committed_count": len(committed),
        "committed": committed,
        "remaining": remaining,
    }


def dismiss_pending_lessons(
    project_dir: str,
    candidate_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """用户选择「暂不沉淀」，移除指定（或全部）待确认经验且不改动全局经验库。"""
    pending = load_pending_lessons(project_dir)
    wanted = set(candidate_ids) if candidate_ids else None
    remaining = [] if wanted is None else [x for x in pending if str(x.get("candidate_id") or "") not in wanted]
    path = _pending_lessons_path(project_dir)
    if os.path.isdir(os.path.dirname(path)):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(
                {"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "pending_lessons": remaining},
                f,
                ensure_ascii=False,
                indent=2,
            )
    return {"success": True, "dismissed_count": len(pending) - len(remaining), "remaining": remaining}


def stream_auto_eco_optimize_sse(
    *,
    project_dir: str,
    user_msg: str,
    eda_mode: str = "jlc",
    tier: str = "custom",
    outcome: Dict[str, Any],
    use_llm: bool = True,
):
    """全版本共享 SSE 前置钩子：检测到复杂改板痛点时自动产出 ECO 变更单 + 暂存待审经验，随后不阻断、立即交给主引擎执行。"""
    outcome["optimized"] = False
    outcome["effective_message"] = user_msg
    outcome["eco_markdown"] = ""
    outcome["pending_lessons"] = load_pending_lessons(project_dir)
    outcome["tool_trace"] = []

    if not should_auto_optimize_eco(project_dir, user_msg):
        return

    call_id = f"eco_opt_{uuid.uuid4().hex[:6]}"
    yield {"type": "phase", "label": "ECO 工程语义分析 · 自动优化改板指令并提炼待审经验..."}
    yield {
        "type": "tool_start",
        "call_id": call_id,
        "tool": "eco_prompt_optimizer",
        "label": "ECO 改板指令自动优化与经验提炼",
    }
    eco_res = optimize_eco_prompt_and_lessons(
        project_dir=project_dir,
        user_msg=user_msg,
        eda_mode=eda_mode,
        tier=tier,
        use_llm=use_llm,
        persist_pending_lessons=True,
    )
    cand_cnt = len(eco_res.get("proposed_lessons") or [])
    summary = (
        f"已结合工程网表自动转译为可执行 ECO 指令"
        + (f"（同步暂存 {cand_cnt} 条待确认经验）" if cand_cnt else "")
    )
    trace_rec = {
        "call_id": call_id,
        "tool": "eco_prompt_optimizer",
        "label": "ECO 改板指令自动优化与经验提炼",
        "status": "done",
        "summary": summary,
    }
    outcome["tool_trace"] = [trace_rec]
    yield {
        "type": "tool_end",
        "call_id": call_id,
        "tool": "eco_prompt_optimizer",
        "label": "ECO 改板指令自动优化与经验提炼",
        "ok": True,
        "summary": summary,
    }
    eco_md = str(eco_res.get("eco_markdown") or "")
    if eco_md:
        yield {"type": "delta", "content": eco_md}
    pending_all = load_pending_lessons(project_dir)
    yield {
        "type": "eco_optimized",
        "eco": eco_res,
        "pending_lessons": pending_all,
    }
    outcome["optimized"] = True
    outcome["effective_message"] = str(eco_res.get("optimized_prompt") or user_msg)
    outcome["eco_markdown"] = eco_md
    outcome["pending_lessons"] = pending_all

