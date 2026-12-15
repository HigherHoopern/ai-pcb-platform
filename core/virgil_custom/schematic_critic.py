#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""防线 4：独立无历史偏见对抗审校节点 (Independent Schematic Critic)

设计铁律：
  - 另起完全干净的独立会话，**绝不传入设计者的对话历史与自我辩解**，避免确认偏误
  - 仅输入：用户原始需求 + 芯片 PinMap 契约 + 紧凑结构化网表摘要 + 确定性电气语义 Linter 报告
  - 使用管理员配置的模型与推理强度，输出强类型 Pydantic `CriticReport`
  - 只要存在任意 `P0` 阻断问题（`p0_count > 0`），硬门禁打回设计工位修正
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from core.schematic_ir import load_schematic_ir
from core.virgil_custom.config import resolve_custom_role_llm_config
from core.virgil_custom.electrical_linter import LintReport, run_electrical_semantic_lint
from core.virgil_custom.engineering_lessons import format_lessons_for_prompt
from core.virgil_custom.requirement_spec import load_requirement_spec, render_requirement_spec_markdown


class CriticIssue(BaseModel):
    issue_id: str = Field(default="C01")
    severity: str = Field(..., description="P0 (必须修复才可锁图) | P1 (优化建议)")
    category: str = Field(default="topology", description="power|protection|bus|pinout|thermal|bom|topology")
    refs: List[str] = Field(default_factory=list)
    nets: List[str] = Field(default_factory=list)
    problem: str = Field(..., description="具体硬件电路缺陷描述")
    fix_suggestion: str = Field(..., description="可执行修改方案")


class CriticReport(BaseModel):
    pass_gate: bool = Field(..., description="是否允许放行进入人工锁图（0 个 P0 才为 True）")
    p0_count: int = 0
    p1_count: int = 0
    model_used: str = ""
    summary: str = ""
    issues: List[CriticIssue] = Field(default_factory=list)


def _compact_ir_digest(ir_data: Dict[str, Any]) -> str:
    """将完整 schematic_ir.json 压缩成高密度硬件审图摘要（控制上下文长度且保留全部关键 IC 与功率链路）。"""
    comps = ir_data.get("components") or []
    key_comps = []
    passive_cnt = 0
    for c in comps:
        ref = str(c.get("designator") or "")
        pref = re.match(r"^[A-Za-z]+", ref).group(0).upper() if re.match(r"^[A-Za-z]+", ref) else ""
        if pref in ("R", "C") and len(c.get("pins") or {}) <= 2 and "2512" not in str(c.get("package") or ""):
            passive_cnt += 1
            continue
        key_comps.append({
            "ref": ref,
            "val": c.get("value", ""),
            "pkg": c.get("package", ""),
            "zone": c.get("zone", ""),
            "pins": c.get("pins", {}),
        })

    net_summary: Dict[str, List[str]] = {}
    for c in comps:
        ref = str(c.get("designator") or "")
        for pnum, nn in (c.get("pins") or {}).items():
            s = str(nn or "").strip()
            if s:
                net_summary.setdefault(s, []).append(f"{ref}.{pnum}")

    compact_nets = {k: v[:10] + ([f"...(+{len(v)-10})"] if len(v) > 10 else []) for k, v in sorted(net_summary.items())}
    payload = {
        "board_spec": ir_data.get("board_spec", {}),
        "total_components": len(comps),
        "passive_rc_count": passive_cnt,
        "key_ics_and_power_parts": key_comps[:100],
        "netlist_degree_preview": compact_nets,
    }
    return json.dumps(payload, ensure_ascii=False)


def run_independent_schematic_critic(
    project_dir: str,
    user_requirements: str = "",
    ir_data: Optional[Dict[str, Any]] = None,
    lint_report: Optional[LintReport] = None,
) -> Dict[str, Any]:
    """
    执行零历史独立对抗审校：
      - 若确定性 Linter 已存在 P0，会一并传入供 Critic 联合诊断并强制保持 pass_gate=False
      - 使用管理员配置的模型与推理强度
    """
    from core.scaffold_generator import _load_project_ssot

    eff_ir = ir_data or load_schematic_ir(project_dir)
    if not eff_ir or not eff_ir.get("components"):
        return {"success": False, "error": "工程尚无有效 schematic_ir.json，无法执行独立 Critic 审校"}

    spec, pinout = _load_project_ssot(project_dir)
    eff_lint = lint_report or run_electrical_semantic_lint(eff_ir, spec=spec, pinout=pinout)
    req_spec = load_requirement_spec(project_dir)
    req_spec_status = req_spec.status if req_spec is not None else "missing"
    req_spec_checked = bool(req_spec is not None and req_spec.status == "confirmed")

    cfg = resolve_custom_role_llm_config("critic")
    if not cfg.get("api_key"):
        # 无 API 密钥时诚实回退：不伪造 LLM 审校通过，仅基于确定性 Linter 返回状态
        fb_report = CriticReport(
            pass_gate=eff_lint.passed,
            p0_count=eff_lint.p0_count,
            p1_count=eff_lint.p1_count,
            model_used="deterministic_linter_only (no_api_key)",
            summary=f"未配置定制版模型 API Key，当前仅执行了确定性语义审计：{eff_lint.summary}",
            issues=[
                CriticIssue(
                    issue_id=it.rule_id,
                    severity=it.severity,
                    category="lint",
                    refs=it.refs,
                    nets=it.nets,
                    problem=f"{it.title}：{it.detail}",
                    fix_suggestion=it.fix_hint,
                )
                for it in eff_lint.issues
            ],
        )
        return {
            "success": True,
            "llm_invoked": False,
            "requirement_spec_checked": req_spec_checked,
            "requirement_spec_status": req_spec_status,
            "critic": fb_report.model_dump(),
            "lint": eff_lint.model_dump(),
        }

    frozen_spec_block = (
        f"\n## 防线 0 冻结五段式《硬件与固件规格书》(status={req_spec.status}, v{req_spec.version})\n"
        f"{render_requirement_spec_markdown(req_spec)}\n"
        if req_spec is not None
        else ""
    )
    lessons_block = format_lessons_for_prompt(
        f"{user_requirements or spec.get('project_summary') or ''}\n{frozen_spec_block}",
        compact=False,
        stage="critic",
        project_dir=project_dir,
        spec=spec,
        schematic_ir=eff_ir,
        pinout=pinout,
    )
    lessons_section = f"\n{lessons_block}\n" if lessons_block else ""

    # 注入防线 1 已缓存的芯片 PinMap 强契约，杜绝 Critic 凭记忆套用 STM32 等其他芯片引脚表产生误报
    pinmap_lines: List[str] = []
    try:
        from core.virgil_custom.datasheet_contract import get_cached_chip_contract

        seen_pn: set[str] = set()
        for comp in (eff_ir.get("components") or []):
            val = str(comp.get("value") or "").strip()
            if not val or val.upper() in seen_pn or len(comp.get("pins") or {}) < 8:
                continue
            contract = get_cached_chip_contract(val)
            if contract is None:
                continue
            seen_pn.add(val.upper())
            pin_pairs = ", ".join(f"{p.pin}:{p.name}({p.direction})" for p in contract.pins[:64])
            pinmap_lines.append(f"- `{contract.part_number}` ({contract.package}): {pin_pairs}")
    except Exception:
        pass
    pinmap_section = (
        "\n## 防线 1 已核验芯片 PinMap 强契约（以此表为唯一引脚真相，严禁套用其他芯片引脚定义）\n"
        + "\n".join(pinmap_lines)
        + "\n"
        if pinmap_lines
        else ""
    )

    eda_engine_note = str(spec.get("eda_engine") or "jlc").strip().lower()
    eda_r01_hint = (
        "（注：当前工程为嘉立创 EDA 专业版模式，若器件已填写有效立创 `Cxxxxxx` 实库编号，Linter R01 的本地 `.kicad_mod` 未命中告警仅为 KiCad 提示，非 P0 阻断缺陷。）"
        if eda_engine_note != "kicad"
        else ""
    )

    schema_json = json.dumps(CriticReport.model_json_schema(), ensure_ascii=False)
    prompt = (
        "你是独立的硬件总工（Schematic Critic），负责对另一位工程师提交的原理图网表进行严格、冷静、零偏见的挑刺审查。\n"
        "【严禁客套，严禁调用任何工具（禁止 read_file/view_file/run_command/list_dir/grep_search 等，所有必需信息均已在下方直接给出），直接在一轮内输出纯 JSON】重点检查：\n"
        "1. 需求覆盖度（对照防线 0 五段式规格书 01~05 逐条核查）：01 供电电压/功率/逻辑电源树与待机唤醒隔离、02 全部锁定核心芯片与封装约束、03 全部接口/独立总线/跨压域防倒灌/SWD 调试口/NTC 与硬件保护（熔断/TVS/ESD）、04 层数与分区约束是否全部在网表中真实兑现？有任何遗漏或降配标为 P0；\n"
        "2. 电气安全：高电压域/低电压域直连、耐压不足、MOS/TVS 极性、漏上拉/漏限流/漏退耦？核对芯片引脚时必须以【防线 1 PinMap 强契约】为准，禁止臆测他型号封装引脚；\n"
        "3. 协议与总线：I2C 地址/上拉、SPI 片选/WP/HOLD、USB CC/ESD、电池保护背靠背 MOS？\n"
        "4. 功率封装紧凑度、工业降额、热管理与开关 EMI（对照 SCH-STD-01~12 与实战经验库）：MLCC 耐压是否 ≥1.5× 工作电压（禁 Y5V）、电阻功率是否 ≤50% 额定值、异名地（AGND/PGND/GND）是否单点汇接、紧凑板卡是否存在冗余 `DFN-8 (5×6mm)`、Buck 功率 NMOS 栅极是否串联阻尼电阻 `R_G`（0Ω~4.7Ω）、`SW` 节点是否预留 RC Snubber？\n"
        f"5. 确定性 Linter 已报出的问题必须纳入综合判断；仅将真正会导致烧板/无法工作/违背冻结规格的硬伤标为 P0，其余优化建议标为 P1。{eda_r01_hint}\n\n"
        f"## 用户需求摘要\n{user_requirements or spec.get('project_summary') or '（见 spec.json）'}\n"
        f"{frozen_spec_block}"
        f"{pinmap_section}"
        f"{lessons_section}\n"
        f"## 确定性电气语义、降额与原理图规范审计报告 (Linter R01~R20)\n{eff_lint.model_dump_json()}\n\n"
        f"## 原理图网表与核心器件摘要\n{_compact_ir_digest(eff_ir)}\n\n"
        f"请仅输出严格符合下方 JSON Schema 的纯 JSON：\n{schema_json}"
    )

    from core.virgil_custom.model_api import invoke_custom_json
    try:
        parsed = invoke_custom_json(prompt, project_dir=project_dir, role="critic", timeout=240)
        parsed["model_used"] = cfg["model_name"]
        critic = CriticReport.model_validate(parsed)
        # 强制一致性：计数与 pass_gate 由代码兜底复核，Linter P0 也不可被跳过
        critic.p0_count = sum(1 for x in critic.issues if str(x.severity).upper() == "P0")
        critic.p1_count = sum(1 for x in critic.issues if str(x.severity).upper() != "P0")
        critic.pass_gate = (critic.p0_count == 0 and eff_lint.p0_count == 0)
        return {
            "success": True,
            "llm_invoked": True,
            "requirement_spec_checked": req_spec_checked,
            "requirement_spec_status": req_spec_status,
            "critic": critic.model_dump(),
            "lint": eff_lint.model_dump(),
        }
    except Exception as exc:
        return {
            "success": False,
            "llm_invoked": True,
            "error": f"独立 Critic 审校调用失败 ({cfg['model_name']}): {exc}",
            "lint": eff_lint.model_dump(),
        }
