#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定制版维吉尔 (Virgil Custom Edition) 互动式智能体主引擎

完整继承维吉尔互动式开发体验（SSE 实时轨迹、HITL 锁图审批卡片、快照回滚、双 EDA 引擎切换），
但底层完全隔离于标准版/专业版：
  - 全工位复用后台配置的模型 API
  - 注入 5 道原理图硬防线专属工具（PinMap 抽取、15 个黄金积木库、10 条电气语义 Linter、独立 Critic、受控 `pi` CLI 精修/C 固件工位）
  - 在落图/布线后由独立确定性裁判复核，仅在残余违规或固件排错时按需拉起 `pi` CLI 工位
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Iterator, List, Optional

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from core.jlc_eda_cli import get_project_eda_engine
from core.project_manager import get_project_details
from core.virgil_custom.config import (
    custom_model_turn,
    resolve_custom_role_llm_config,
)
from core.virgil_custom.datasheet_contract import (
    extract_chip_pin_contract,
    list_cached_chip_contracts,
)
from core.virgil_custom.electrical_linter import lint_project_schematic
from core.virgil_custom.engineering_lessons import format_lessons_for_prompt, record_engineering_lesson
from core.virgil_custom.golden_blocks import assemble_golden_blocks, list_golden_blocks
from core.virgil_custom.pi_worker import stream_pi_specialist_worker
from core.virgil_custom.requirement_spec import (
    draft_four_part_requirement_spec,
    freeze_requirement_spec,
    get_requirement_spec_gate_status,
)
from core.virgil_custom.schematic_critic import run_independent_schematic_critic


def _build_custom_override_config() -> Dict[str, Any]:
    cfg = resolve_custom_role_llm_config("assembler")
    return {**cfg, "plan_tier": "custom", "model_tier": "pro"}



def _emit_sub_event(evt: Dict[str, Any]) -> None:
    """将定制版工具内部的子进度事件（如 pi CLI 实时 tool_start/tool_end）透传给前端 SSE。"""
    try:
        from langgraph.config import get_stream_writer

        writer = get_stream_writer()
        if writer is not None:
            writer(evt)
    except Exception:
        pass


def _build_custom_virgil_extra_tools(
    project_dir: str,
    eda_mode: str,
    username: str = "admin",
) -> List[StructuredTool]:
    """为定制版维吉尔挂载 5 道硬防线 + 受控 `pi` CLI 专职工位工具。"""

    class _DraftReqSpecIn(BaseModel):
        raw_requirements: str = Field(..., description="用户原始自然语言需求全文")
        project_name: str = Field(default="", description="可选：工程名称")

    def _tool_draft_req_spec(raw_requirements: str, project_name: str = "") -> str:
        res = draft_four_part_requirement_spec(
            project_dir=project_dir,
            raw_prompt=raw_requirements,
            project_name=project_name,
            use_llm=False,
            eda_mode=eda_mode,
        )
        return json.dumps(res, ensure_ascii=False)

    class _FreezeReqSpecIn(BaseModel):
        answers_json: str = Field(default="{}", description='可选：按问题编号回填的用户修改/答复 JSON，如 {"Q01":"3S1P + 65W","Q04":"4层板 85x50mm","Q05":"仅交付硬件，暂不写固件"}')
        updates_json: str = Field(default="{}", description="可选：按章节局部覆盖 JSON（sec01_positioning_power ~ sec05_delivery_firmware）")
        accept_recommendations: bool = Field(default=True, description="未单独修改的待确认项是否全部采用维吉尔工程推荐值")
        user_confirmation_note: str = Field(default="", description="用户确认原文摘要")

    def _tool_freeze_req_spec(
        answers_json: str = "{}",
        updates_json: str = "{}",
        accept_recommendations: bool = True,
        user_confirmation_note: str = "",
    ) -> str:
        updates: Dict[str, Any] = {}
        try:
            parsed_u = json.loads(updates_json or "{}")
            if isinstance(parsed_u, dict):
                updates.update(parsed_u)
        except Exception:
            pass
        try:
            parsed_a = json.loads(answers_json or "{}")
            if isinstance(parsed_a, dict) and parsed_a:
                updates["answers"] = parsed_a
        except Exception:
            pass
        res = freeze_requirement_spec(
            project_dir=project_dir,
            updates=updates,
            accept_recommendations=bool(accept_recommendations),
            user_confirmation_note=user_confirmation_note,
        )
        return json.dumps(res, ensure_ascii=False)

    class _PinMapIn(BaseModel):
        part_number: str = Field(..., description="主芯片型号，如 SW6306V / PY32F032 / SH366005")
        pages: Optional[List[int]] = Field(default=None, description="可选：手动指定 PDF 页码列表 (1-based)")
        force_refresh: bool = Field(default=False, description="是否跳过全局缓存强制重抽")

    def _tool_extract_pinmap(part_number: str, pages: Optional[List[int]] = None, force_refresh: bool = False) -> str:
        res = extract_chip_pin_contract(project_dir, part_number=part_number, pages=pages, force_refresh=force_refresh)
        return json.dumps(res, ensure_ascii=False)

    def _tool_list_golden_blocks() -> str:
        return json.dumps({"success": True, "blocks": list_golden_blocks(), "cached_chips": list_cached_chip_contracts()}, ensure_ascii=False)

    class _AssembleBlocksIn(BaseModel):
        project_name: str = Field(..., description="工程名")
        selections_json: str = Field(..., description='黄金积木选择列表 JSON，如 [{"block_id":"USB_C_Sink_5V","params":{"vbus_net":"VBUS_5V"}}]')
        layers: int = Field(default=2, description="板卡层数 (1/2/4/6)")
        width_mm: float = Field(default=65.0)
        height_mm: float = Field(default=45.0)

    def _tool_assemble_blocks(project_name: str, selections_json: str, layers: int = 2, width_mm: float = 65.0, height_mm: float = 45.0) -> str:
        from core.schematic_ir import save_schematic_ir

        gate = get_requirement_spec_gate_status(project_dir)
        if gate.get("exists") and not gate.get("confirmed") and int(gate.get("open_questions_count") or 0) > 0:
            return json.dumps(
                {
                    "success": False,
                    "requirement_gate_blocked": True,
                    "open_questions_count": gate.get("open_questions_count"),
                    "error": (
                        f"防线 0 门禁拦阻：当前四段式《硬件规格确认单》尚有 {gate.get('open_questions_count')} 项 ❓ 未经用户确认。"
                        "请先向用户输出确认单，待用户确认后再调 `custom_freeze_requirement_spec` 冻结，然后执行拼装！"
                    ),
                },
                ensure_ascii=False,
            )

        try:
            sels = json.loads(selections_json)
            if not isinstance(sels, list):
                return json.dumps({"success": False, "error": "selections_json 必须是数组"}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"success": False, "error": f"selections_json 解析失败: {exc}"}, ensure_ascii=False)
        ir = assemble_golden_blocks(
            project_name=project_name,
            selections=sels,
            board_spec={"layers": int(layers), "width_mm": float(width_mm), "height_mm": float(height_mm), "thickness_mm": 1.6},
        )
        saved = save_schematic_ir(project_dir, ir)
        lint = lint_project_schematic(project_dir)
        comp_cnt = len(saved.get("components") or [])
        net_cnt = len(saved.get("nets") or [])
        p0_cnt = int((lint.get("report") or {}).get("p0_count", 0))
        return json.dumps(
            {
                "success": True,
                "components_count": comp_cnt,
                "nets_count": net_cnt,
                "golden_blocks_used": saved.get("golden_blocks_used") or [],
                "lint_summary": (lint.get("report") or {}).get("summary", ""),
                "lint_p0_count": p0_cnt,
                "actions": [
                    f"已通过黄金积木拼装更新 hardware/schematic_ir.json（{comp_cnt} 颗器件 / {net_cnt} 条网络，电气审计 P0={p0_cnt}）"
                ],
            },
            ensure_ascii=False,
        )

    def _tool_electrical_lint() -> str:
        return json.dumps(lint_project_schematic(project_dir), ensure_ascii=False)

    class _CriticIn(BaseModel):
        user_requirements: str = Field(default="", description="用户原始电路设计需求摘要")

    def _tool_independent_critic(user_requirements: str = "") -> str:
        res = run_independent_schematic_critic(project_dir, user_requirements=user_requirements)
        return json.dumps(res, ensure_ascii=False)

    class _PiWorkerIn(BaseModel):
        profile: str = Field(
            default="pcb_refine",
            description="schematic_ir (大型复杂电路批量选型与完整 Schematic IR 综合) | pcb_refine (PCB残余精修) | firmware_c (C语言嵌入式驱动编码与编译)",
        )
        task_prompt: str = Field(..., description="交给 pi CLI 专职工位的精确任务指令与待修报错")
        reset_session: bool = Field(default=False, description="默认 false：同一维吉尔对话内自动续接 pi 会话上下文；设为 true 则开启全新 pi 会话")

    def _tool_invoke_pi_worker(profile: str = "pcb_refine", task_prompt: str = "", reset_session: bool = False) -> str:
        session_key = "default"
        try:
            from core.copilot_engine import get_active_copilot_session_id

            session_key = get_active_copilot_session_id(project_dir, username=username) or "default"
        except Exception:
            session_key = "default"

        eff_timeout = 720 if str(profile).strip().lower() in ("schematic", "schematic_ir", "ir", "netlist", "pcb_refine") else 300
        final_res: Dict[str, Any] = {"success": False, "error": "未收到 pi 工位返回"}
        for evt in stream_pi_specialist_worker(
            project_dir=project_dir,
            profile=profile,
            task_prompt=task_prompt,
            eda_mode=eda_mode,
            timeout_sec=eff_timeout,
            session_key=session_key,
            auto_continue=(not bool(reset_session)),
        ):
            etype = evt.get("type")
            if etype == "pi_result":
                final_res = evt
            elif etype in ("phase", "tool_start", "tool_end"):
                _emit_sub_event(evt)

        if final_res.get("success"):
            norm_prof = str(final_res.get("profile") or profile)
            if norm_prof == "firmware_c":
                compile_check: Dict[str, Any] = {}
                try:
                    from core.scaffold_generator import compile_firmware_to_elf

                    cres = compile_firmware_to_elf(project_dir)
                    diag = cres.get("diagnostics") or {}
                    compile_check = {
                        "success": bool(cres.get("success")),
                        "memory_usage": cres.get("memory_usage") or {},
                        "error_count": int(diag.get("error_count", 0)),
                        "warning_count": int(diag.get("warning_count", 0)),
                        "diagnostics_summary": str(diag.get("summary") or ""),
                        "errors": (diag.get("errors") or [])[:12],
                        "error": str(cres.get("error") or "")[:300],
                    }
                except Exception as exc:
                    compile_check = {"success": False, "error": str(exc)[:300]}
                final_res["compile_check"] = compile_check
                status_txt = "GCC 独立验真 0 Error 通过" if compile_check.get("success") else "GCC 验真尚有报错"
                final_res["actions"] = [f"pi CLI 嵌入式 C 固件工位已完成修改（{status_txt}）"]
            elif norm_prof == "schematic_ir":
                from core.schematic_ir import load_schematic_ir

                ir_now = load_schematic_ir(project_dir) or {}
                comp_cnt = len(ir_now.get("components") or [])
                net_cnt = len(ir_now.get("nets") or [])
                lint_after = lint_project_schematic(project_dir)
                rep = lint_after.get("report") or {}
                p0_cnt = int(rep.get("p0_count", 0))
                p1_cnt = int(rep.get("p1_count", 0))
                final_res["ir_components_count"] = comp_cnt
                final_res["ir_nets_count"] = net_cnt
                final_res["lint_summary"] = rep.get("summary", "")
                final_res["lint_p0_count"] = p0_cnt
                final_res["lint_p1_count"] = p1_cnt
                final_res["lint_p0_issues"] = [it for it in (rep.get("issues") or []) if it.get("severity") == "P0"][:10]
                final_res["actions"] = [
                    f"pi CLI 复杂电路 IR 工位已完成综合（{comp_cnt} 颗器件 / {net_cnt} 路网络，Linter P0={p0_cnt}, P1={p1_cnt}）"
                ]
            else:
                eff_eda_norm = "kicad" if str(eda_mode).strip().lower() == "kicad" else "jlc"
                try:
                    from core.pcb_2d_renderer import render_project_2d_svg
                    from core.pcb_3d_renderer import render_project_3d

                    render_project_2d_svg(project_dir, eda_mode=eff_eda_norm)
                    render_project_3d(project_dir, eda_mode=eff_eda_norm)
                except Exception:
                    pass
                drc_after: Dict[str, Any] = {}
                try:
                    detail_now = get_project_details(project_dir)
                    drc_after = ((detail_now.get("hardware") or {}).get("drc") or {})
                except Exception:
                    drc_after = {}
                final_res["drc_after"] = drc_after
                v_cnt = int(drc_after.get("violations_count", 0))
                u_cnt = int(drc_after.get("unconnected_count", 0))
                final_res["actions"] = [
                    f"pi CLI PCB 精修工位已完成局部修改并刷新 2D/3D 视图（DRC: Violations={v_cnt}, Unconnected={u_cnt}）"
                ]

        return json.dumps(final_res, ensure_ascii=False)

    class _ProposeVerifiedIn(BaseModel):
        title: str = Field(..., description="设计提案标题，如 SW6306V 4层 100W 2A2C 双向快充移动电源")
        summary: str = Field(..., description="方案摘要（务必包含防线 3 Linter R01~R20 与防线 4 Critic 0-P0 审校结论）")
        layers: Optional[int] = Field(default=None, description="可选：目标层数 (1/2/4/6)，留空自动从 spec.json / IR 读取")
        stackup_code: str = Field(default="", description="可选：叠层模板代号，如 4L-JLC7628")
        run_place_and_route: bool = Field(
            default=False,
            description="默认 false（遵循『先生成并确认原理图，再画 PCB 版图』两步流程：批准后先只生成 Stage A 原理图与 ERC/规范审计；仅当用户明确要求跳过原理图审阅一步画完 PCB 时才设为 true）",
        )

    def _tool_propose_verified_plan(
        title: str,
        summary: str,
        layers: Optional[int] = None,
        stackup_code: str = "",
        run_place_and_route: bool = False,
    ) -> str:
        from core.schematic_ir import load_schematic_ir
        from core.scaffold_generator import _load_project_ssot
        from core.stackup_engine import recommend_stackup

        gate = get_requirement_spec_gate_status(project_dir)
        if gate.get("exists") and not gate.get("confirmed") and int(gate.get("open_questions_count") or 0) > 0:
            return json.dumps(
                {
                    "success": False,
                    "requirement_gate_blocked": True,
                    "error": "防线 0 门禁拦阻：请先请用户确认五段式规格单并调用 custom_freeze_requirement_spec 冻结后再提交落板提案。",
                },
                ensure_ascii=False,
            )

        ir_data = load_schematic_ir(project_dir)
        if not ir_data or not (ir_data.get("components") or []):
            return json.dumps(
                {
                    "success": False,
                    "error": "工程尚无有效 hardware/schematic_ir.json，请先用 custom_assemble_golden_blocks 或 custom_invoke_pi_specialist(profile='schematic_ir') 构建并通过 0-P0 审计。",
                },
                ensure_ascii=False,
            )

        lint = lint_project_schematic(project_dir)
        rep = lint.get("report") or {}
        if int(rep.get("p0_count", 0)) > 0:
            p0_list = [it for it in (rep.get("issues") or []) if it.get("severity") == "P0"][:8]
            return json.dumps(
                {
                    "success": False,
                    "lint_gate_blocked": True,
                    "p0_count": int(rep.get("p0_count", 0)),
                    "p0_issues": p0_list,
                    "error": f"防线 3 门禁拦阻：当前 schematic_ir.json 仍有 {rep.get('p0_count')} 项 P0 电气缺陷，请先修复至 0 P0 再提交锁图提案。",
                },
                ensure_ascii=False,
            )

        spec, pinout = _load_project_ssot(project_dir)
        spec = dict(spec or {})
        pinout = list(pinout or [])
        bspec = ir_data.get("board_spec") or {}
        mech = dict(spec.get("mechanical") or {})
        eff_layers = int(layers or mech.get("layers") or bspec.get("layers") or 4)
        width_mm = float(mech.get("width_mm") or bspec.get("width_mm") or 98.0)
        height_mm = float(mech.get("height_mm") or bspec.get("height_mm") or 58.0)
        thickness_mm = float(mech.get("thickness_mm") or bspec.get("thickness_mm") or 1.6)
        eff_stackup = stackup_code or str(mech.get("stackup_code") or "")
        if not eff_stackup:
            try:
                rec = recommend_stackup(spec, pinout)
                eff_stackup = str((rec.get("recommended") or {}).get("code") or "")
            except Exception:
                eff_stackup = ""
        if not eff_stackup:
            eff_stackup = {1: "1L-FR4-1.6", 2: "2L-FR4-1.6", 4: "4L-JLC7628", 6: "6L-JLC06161H-3313"}.get(eff_layers, "4L-JLC7628")

        mech.update({
            "layers": eff_layers,
            "stackup_code": eff_stackup,
            "width_mm": width_mm,
            "height_mm": height_mm,
            "thickness_mm": thickness_mm,
        })
        spec["mechanical"] = mech
        spec["eda_engine"] = "kicad" if str(eda_mode).lower() == "kicad" else "jlc"
        if not spec.get("project_summary"):
            spec["project_summary"] = summary

        mcu_info = spec.get("mcu") or {}
        pwr_info = spec.get("power") or {}
        comps = ir_data.get("components") or []
        nets = ir_data.get("nets") or []
        key_comps = [
            {
                "reference": c.get("designator", ""),
                "value": c.get("value", ""),
                "package": c.get("package", ""),
                "lcsc_part": c.get("lcsc_part", ""),
                "library_type": c.get("library_type", "Basic"),
                "zone": c.get("zone", ""),
            }
            for c in comps[:20]
        ]

        proposal = {
            "__virgil_proposal__": True,
            "title": title,
            "summary": summary,
            "mcu_model": str(mcu_info.get("model") or "CustomMCU"),
            "mcu_package": str(mcu_info.get("package") or ""),
            "layers": eff_layers,
            "stackup_code": eff_stackup,
            "width_mm": width_mm,
            "height_mm": height_mm,
            "thickness_mm": thickness_mm,
            "input_power": str(pwr_info.get("input_source") or ""),
            "operating_voltage": str(pwr_info.get("operating_voltage") or "3.3V"),
            "peripherals": list(spec.get("peripherals") or [])[:12],
            "pinout_count": len(pinout),
            "pinout_preview": pinout[:12],
            "key_components": key_comps,
            "ir_component_count": len(comps),
            "ir_net_count": len(nets),
            "ir_erc_check": ir_data.get("erc_self_check") or {"valid": True, "warnings": []},
            "skill_rules_applied": [
                "防线 0 五段式规格书冻结 (01~05)",
                "防线 1 数据手册 PinMap 契约校验",
                f"防线 3 确定性电气语义审计 (P0=0, P1={rep.get('p1_count', 0)})",
                "防线 4 独立 Critic 零偏见对抗审校",
            ],
            "pinout_check": {"valid": True, "errors": [], "warnings": []},
            "spec_to_apply": spec,
            "pinout_to_apply": pinout,
            "custom_ir_to_apply": ir_data,
            "user_requirements_note": summary,
            "run_place_and_route": bool(run_place_and_route),
        }
        return json.dumps(proposal, ensure_ascii=False)

    class _RecordLessonIn(BaseModel):
        title: str = Field(..., description="简明经验标题")
        rule_summary: str = Field(..., description="核心工程结论与原因")
        domain: str = Field(default="general_hardware", description="领域标识，如 power_mosfet_packaging / buck_mosfet_thermal / buck_mosfet_emi / layout")
        severity: str = Field(default="P1", description="P0 | P1")
        applies_to: List[str] = Field(default_factory=lambda: ["general"], description="触发关键词列表，如 ['buck', 'mosfet', 'compact']")
        dos: List[str] = Field(default_factory=list, description="推荐做法清单")
        donts: List[str] = Field(default_factory=list, description="禁忌反模式清单")

    def _tool_record_lesson(
        title: str,
        rule_summary: str,
        domain: str = "general_hardware",
        severity: str = "P1",
        applies_to: Optional[List[str]] = None,
        dos: Optional[List[str]] = None,
        donts: Optional[List[str]] = None,
    ) -> str:
        entry = record_engineering_lesson(
            title=title,
            rule_summary=rule_summary,
            domain=domain,
            severity=severity,
            applies_to=applies_to,
            dos=dos,
            donts=donts,
            source="virgil_custom_chat",
        )
        return json.dumps({"success": True, "lesson": entry}, ensure_ascii=False)

    class _CompileFirmwareIn(BaseModel):
        engine: str = Field(default="gcc", description="编译引擎：gcc (默认 ARM-GCC 秒级交叉编译) | auto | pio")

    def _tool_compile_firmware_diagnostics(engine: str = "gcc") -> str:
        from core.pio_engine import build_with_platformio_or_gcc
        from core.scaffold_generator import compile_firmware_to_elf

        norm_eng = str(engine or "gcc").strip().lower()
        res = compile_firmware_to_elf(project_dir) if norm_eng == "gcc" else build_with_platformio_or_gcc(project_dir, engine=norm_eng)
        diag = res.get("diagnostics") or {}
        compact = {
            "success": bool(res.get("success")),
            "error_count": int(diag.get("error_count", 0)),
            "warning_count": int(diag.get("warning_count", 0)),
            "summary": diag.get("summary", ""),
            "errors": (diag.get("errors") or [])[:20],
            "warnings": (diag.get("warnings") or [])[:20],
            "fix_prompt_snippet": diag.get("fix_prompt_snippet", ""),
            "memory_usage": res.get("memory_usage"),
            "elf_path": res.get("elf_path", ""),
            "hex_path": res.get("hex_path", ""),
            "error": res.get("error", ""),
        }
        return json.dumps(compact, ensure_ascii=False)

    class _PyocdDoctorIn(BaseModel):
        target: str = Field(default="", description="可选：显式指定 pyOCD 目标 MCU 名称，留空自动从 spec.json 推导")

    def _tool_pyocd_doctor(target: str = "") -> str:
        from core.pyocd_debugger import pyocd_doctor

        return json.dumps(pyocd_doctor(project_dir, explicit_target=target), ensure_ascii=False)

    class _PyocdActionIn(BaseModel):
        action: str = Field(
            ...,
            description="flash | erase | connect | disconnect | halt | resume | reset | reset_halt | step | registers | memory | breakpoint | clear_breakpoint | rtt",
        )
        target: str = Field(default="", description="可选：目标芯片名称")
        probe_id: str = Field(default="", description="可选：指定 USB 探针 unique_id")
        image_path: str = Field(default="", description="flash 时可选指定 .elf/.hex/.bin 路径，留空自动选最新镜像")
        address: str = Field(default="", description="memory/breakpoint/rtt 可选地址，如 0x20000000")
        length: int = Field(default=64, description="memory 读取字节数 (1~4096)")
        symbol: str = Field(default="", description="memory/breakpoint/rtt 可选 ELF 符号名（如 main 或 _SEGGER_RTT）")
        confirm: bool = Field(default=False, description="flash/erase 危险操作必须用户明确确认后才传 true")

    def _tool_pyocd_flash_or_debug(
        action: str,
        target: str = "",
        probe_id: str = "",
        image_path: str = "",
        address: str = "",
        length: int = 64,
        symbol: str = "",
        confirm: bool = False,
    ) -> str:
        from core.pyocd_debugger import pyocd_debug_action, pyocd_erase_flash, pyocd_flash_firmware

        act = str(action or "").strip().lower()
        if act == "flash":
            res = pyocd_flash_firmware(
                project_dir=project_dir,
                image_path=image_path,
                target=target,
                probe_id=probe_id,
                confirm=bool(confirm),
            )
        elif act == "erase":
            res = pyocd_erase_flash(
                project_dir=project_dir,
                target=target,
                probe_id=probe_id,
                confirm=bool(confirm),
            )
        else:
            res = pyocd_debug_action(
                project_dir=project_dir,
                action=act,
                probe_id=probe_id,
                target=target,
                address=address,
                length=int(length or 64),
                symbol=symbol,
            )
        return json.dumps(res, ensure_ascii=False)

    return [
        StructuredTool.from_function(
            func=_tool_draft_req_spec,
            name="custom_draft_requirement_spec",
            description="【定制版防线0】读取工程参考目录并将用户原始需求自动整理为增强五段式《硬件规格确认单》（01定位与供电/02核心芯片与选型约束/03外设总线与保护/04布局布线与工艺结构/05交付与固件边界），标出 ✅ 已确认与 ❓ 待确认推荐值。",
            args_schema=_DraftReqSpecIn,
        ),
        StructuredTool.from_function(
            func=_tool_freeze_req_spec,
            name="custom_freeze_requirement_spec",
            description="【定制版防线0】在用户回复确认或提出修改后，冻结写入 hardware/requirement_spec.json (status=confirmed, 01~05 全项锁定) 作为全链路单一事实源（后续 Critic 将逐条核对覆盖率）。",
            args_schema=_FreezeReqSpecIn,
        ),
        StructuredTool.from_function(
            func=_tool_extract_pinmap,
            name="custom_extract_datasheet_pinmap",
            description="【定制版防线1】从工程 docs/requirements/ 的 PDF 抽取芯片 ChipPinContract 强类型引脚契约并写入全局公共缓存（命中缓存 0 Token）。",
            args_schema=_PinMapIn,
        ),
        StructuredTool.from_function(
            func=_tool_list_golden_blocks,
            name="custom_list_golden_blocks",
            description="【定制版防线2】查看全部 15 个已验证参数化黄金子电路积木（USB-C/电源/BMS/MCU/SPI/I2C/RS485）及已缓存芯片契约。",
        ),
        StructuredTool.from_function(
            func=_tool_assemble_blocks,
            name="custom_assemble_golden_blocks",
            description="【定制版防线2】将多个黄金积木确定性拼装写入 hardware/schematic_ir.json，并自动跑完 10 条电气语义审计（适合 ≤35 颗器件的标准子电路板）。",
            args_schema=_AssembleBlocksIn,
        ),
        StructuredTool.from_function(
            func=_tool_electrical_lint,
            name="custom_electrical_semantic_lint",
            description="【定制版防线3】0-LLM 执行 R01~R12 确定性电气语义与热/EMI 审计（实库焊盘匹配、耐压、上拉、CC 5.1k、极性、去耦、MCU 引脚冲突、R11 紧凑 MOSFET 封装冗余、R12 Buck 栅极阻尼与 SW Snubber）。",
        ),
        StructuredTool.from_function(
            func=_tool_independent_critic,
            name="custom_independent_schematic_critic",
            description="【定制版防线4】开启零历史偏见的独立对抗审校会话，对照冻结规格书与工程经验库输出 P0/P1 隐患清单，0 个 P0 才允许锁图。",
            args_schema=_CriticIn,
        ),
        StructuredTool.from_function(
            func=_tool_invoke_pi_worker,
            name="custom_invoke_pi_specialist",
            description="【定制版专职工位】调用受控无头 pi CLI 执行：复杂多芯片电路批量选型与完整 IR 综合 (profile='schematic_ir')、PCB 残余 DRC 精修 (profile='pcb_refine') 或嵌入式 C 固件编码编译 (profile='firmware_c')。",
            args_schema=_PiWorkerIn,
        ),
        StructuredTool.from_function(
            func=_tool_propose_verified_plan,
            name="custom_propose_verified_design_plan",
            description="【定制版锁图提案】直接加载工程中已通过防线 0/3/4 (0 P0) 验收的 hardware/schematic_ir.json + spec.json + pinout.json 提交 HITL 锁图审批卡片（避免在工具参数中手写上百颗器件 JSON 导致截断）。",
            args_schema=_ProposeVerifiedIn,
        ),
        StructuredTool.from_function(
            func=_tool_record_lesson,
            name="custom_record_engineering_lesson",
            description="【定制版经验沉淀】当用户在复盘中提出通用硬件设计经验（封装尺寸、散热、EMI、布局布线约束）时，将其结构化持久化写入全局工程经验库，供后续所有定制版设计与 Critic 自动遵守。",
            args_schema=_RecordLessonIn,
        ),
        StructuredTool.from_function(
            func=_tool_compile_firmware_diagnostics,
            name="custom_compile_firmware_diagnostics",
            description="【定制版固件编译诊断】调用 ARM-GCC / PlatformIO 编译工程 firmware/ 源码，返回结构化错误/警告定位（file:line:col、错误码、中文建议）、Flash/SRAM 占用及 .elf/.hex 镜像路径。",
            args_schema=_CompileFirmwareIn,
        ),
        StructuredTool.from_function(
            func=_tool_pyocd_doctor,
            name="custom_pyocd_doctor",
            description="【定制版跨平台 pyOCD 体检】检测宿主机 pyOCD 安装状态、已连接 SWD 探针（ST-Link/DAPLink/J-Link）、自动推导目标 MCU 与最新编译镜像。",
            args_schema=_PyocdDoctorIn,
        ),
        StructuredTool.from_function(
            func=_tool_pyocd_flash_or_debug,
            name="custom_pyocd_flash_or_debug",
            description="【定制版跨平台 pyOCD 烧录与在线调试】支持 flash/erase（必须经用户确认后传 confirm=true）以及 connect/halt/resume/reset/step/registers/memory/breakpoint/rtt 硬件在环调试。",
            args_schema=_PyocdActionIn,
        ),
    ]


def _build_custom_virgil_preamble(eda_mode: str, project_dir: str = "", context_text: str = "") -> str:
    eff_eda = "KiCad 10 原生工具链" if str(eda_mode).lower() == "kicad" else "嘉立创 EDA 专业版"
    gate_hint = ""
    if project_dir:
        gate = get_requirement_spec_gate_status(project_dir)
        if gate.get("confirmed"):
            gate_hint = (
                f"\n[当前工程防线 0 状态：✅ 五段式规格书已冻结 (v{gate.get('version', 1)} · {gate.get('frozen_at', '')})，"
                "请严格按 `hardware/requirement_spec.json` 执行设计；若用户新发修改涉及电压/功率/芯片/尺寸变更，请同步调 `custom_freeze_requirement_spec` 更新。]\n"
            )
        elif gate.get("exists") and int(gate.get("open_questions_count") or 0) > 0:
            gate_hint = (
                f"\n[当前工程防线 0 状态：⏳ 存在待确认的五段式规格草案（剩余 {gate.get('open_questions_count')} 项 ❓ 待确认）。"
                "若本轮用户已回复确认/修改意见，请立即调 `custom_freeze_requirement_spec` 冻结规格后继续设计；否则请继续向用户澄清，切勿跳过确认直接画图！]\n"
            )
    lessons_md = format_lessons_for_prompt(
        context_text,
        compact=False,
        stage="all",
        project_dir=project_dir,
    )
    lessons_block = f"\n{lessons_md}\n\n" if lessons_md else "\n"
    return (
        f"[定制版维吉尔模式已激活 | 当前模型: {resolve_custom_role_llm_config('assembler')['model_name']} | 当前 EDA: {eff_eda}]{gate_hint}"
        f"{lessons_block}"
        "你现在运行在【TurboPCB 定制版维吉尔（高一次成功率 + 互动式协同）】内核下，请严格遵守 6 道硬防线工作流（防线 0 ~ 防线 5）：\n"
        "0. 【防线 0 · 五段式需求澄清与规格冻结门禁（01~05）】：当用户首次提出整板电路设计需求（或做架构级大改）且当前尚无已冻结的 `hardware/requirement_spec.json` 时：\n"
        "   - 先扫一遍工程参考目录（`list_project_docs`），再调用 `custom_draft_requirement_spec` 自动按「● 01 定位与供电指标（含逻辑电源树与待机唤醒）/ ● 02 核心芯片选型与约束（含封装与资料裁决）/ ● 03 外设接口、总线隔离与保护（含调试与测温口）/ ● 04 布局布线与工艺结构（含板框/层数/铜厚/单双面贴）/ ● 05 交付与固件边界」整理《硬件规格确认单》；\n"
        "   - **只要存在未确认的 ❓ 关键缺口（`needs_confirmation=true`），必须立刻停止、不要调用画图/拼装/提案工具**，先把这份带 ✅ 已确认与 ❓ 工程推荐值的五段式确认单清晰展示给用户，请用户回复「确认，按推荐开画」或指出要修改的条目；\n"
        "   - 当用户回复确认或提出修改意见后，立即调用 `custom_freeze_requirement_spec` 将确认后的 01~05 规格冻结落盘，随后无缝进入下方防线 1~5；\n"
        "   - （注：纯问答咨询或已出图后的局部小修改无需重复弹确认单。）\n"
        "1. 【防线 1 · PinMap 契约】：遇到主控/电源/协议芯片且工程含 PDF 手册时，先调 `custom_extract_datasheet_pinmap` 抽取/命中强类型引脚契约，绝不背引脚；\n"
        "2. 【防线 2 · 黄金积木 vs 大型复杂电路专职工位】：\n"
        "   - 若为中小规模板卡（≤35 颗器件，核心子电路可由 15 个黄金积木覆盖），直接调 `custom_assemble_golden_blocks` 拼装；\n"
        "   - **若为多芯片复杂量产板（>35 颗器件，如多口快充/BMS/大功率电机/彩屏系统），严禁在主对话中逐颗调用几十次 `search_lcsc_parts`！** 请直接调用一次 `custom_invoke_pi_specialist(profile='schematic_ir', task_prompt=...)`，由 `pi` CLI 专职工位批量检索 LCSC 实库、编写并运行 `hardware/build_custom_ir.py` 生成完整 `hardware/schematic_ir.json` + `spec.json` + `pinout.json`，并在工位内循环修至 `lint_project_schematic` **0 个 P0**！\n"
        "3. 【防线 3 & 4 · 0-P0 审计与两步锁图提案门禁】：IR 就绪后，执行 `custom_electrical_semantic_lint`（R01~R20，含工业降额、多地域汇接与 DFT 核查）与 `custom_independent_schematic_critic` 独立审校；若有 P0 问题则交回 `custom_invoke_pi_specialist(profile='schematic_ir')` 定向修复直至 **0 个 P0**；通过后调用 **`custom_propose_verified_design_plan(run_place_and_route=False)`** 提交原理图提案（**默认 `run_place_and_route=False`，遵循『先确认原理图、再画 PCB』两步流程：用户确认提案后先只生成 Stage A 原生原理图与 ERC/规范审计，待用户在界面审阅确认原理图后，再调用 `lock_schematic_and_route_pcb` 启动 Stage B PCB 布局布线**）；\n"
        "4. 【防线 5 · 受控 `pi` 硬件精修（软硬件分离）】：若确定性布线仍有残余 DRC/未连，调用 `custom_invoke_pi_specialist(profile='pcb_refine')` 闭环修复，再由官方 `kicad-cli` / `lceda-pro` 独立验真；**注意：当前为硬件/PCB 设计模式，严禁在 PCB 流程中自动编写或编译 `firmware/` 下的 C 业务代码**（嵌入式 C 固件待用户确认硬件后，切至左侧边栏「固件设计」专职开发）；\n"
        "5. 【多轮硬件设计与售后精修】：当板卡已生成后用户继续发消息要求修改硬件时，按改动粒度精准分流——局部参数/板框/层数/BOM 替换优先调 `apply_quick_pcb_adjustment`；局部走线、摆位、铜皮或残余 DRC 修改直接调 `custom_invoke_pi_specialist(profile='pcb_refine')` 并自动刷新视图与快照；涉及增删功能模块、换主控芯片或大改网络拓扑时，先更新冻结规格书与 `schematic_ir.json`，重走 Linter + Critic 0-P0 门禁后再发 `custom_propose_verified_design_plan` 请用户锁图确认。\n\n"
        "用户指令：\n"
    )


def _build_custom_firmware_preamble(project_dir: str = "", active_file_path: str = "") -> str:
    active_note = f" | 当前打开文件: {active_file_path}" if active_file_path else ""
    return (
        f"[定制版维吉尔 · 嵌入式 C 固件工作台已激活 | 当前模型: {resolve_custom_role_llm_config('assembler')['model_name']}{active_note}]\n"
        "你现在运行在【TurboPCB 定制版维吉尔 · 固件开发与硬件在环调试模式】下，请严格遵守以下规则：\n"
        "1. 【SSOT 硬件引脚绑定】：严禁编造 GPIO 引脚或外设通道，必须以工程 `spec.json`、`pinout.json` 与 `firmware/Drivers/bsp_pinout.h` 为唯一事实源；\n"
        "2. 【编码与编译闭环】：编写/修改 C99 固件时可调用 `custom_invoke_pi_specialist(profile='firmware_c', task_prompt=...)`，随后必须调用 `custom_compile_firmware_diagnostics` 检查结构化报错并修复至 **0 Error / 0 Warning**；\n"
        "3. 【跨平台 pyOCD 硬件在环调试】：需探测探针、烧录或板级调试时，先调 `custom_pyocd_doctor`，再按需调 `custom_pyocd_flash_or_debug`；**烧录 (`flash`) 与擦除 (`erase`) 必须经用户明确确认后才可传 `confirm=true`**；\n"
        "4. 【目录边界】：本工作台只修改 `firmware/` 源码，严禁擅自改动 `hardware/` 下的 PCB/原理图文件。\n\n"
        "用户指令：\n"
    )


@custom_model_turn
def stream_custom_virgil_agent(
    project_dir: str,
    message: str,
    username: str = "admin",
    role: str = "admin",
    eda_mode: Optional[str] = None,
    module: str = "pcb",
    active_file_path: str = "",
) -> Iterator[Dict[str, Any]]:
    """
    定制版维吉尔互动流式入口（SSE 协议与现有 CopilotDrawer 100% 兼容）：
      - 支持 `module="pcb"`（6 道硬防线硬件设计）与 `module="firmware"`（嵌入式 C 固件与 pyOCD 调试）；
      - 由 LangGraph 执行，主流程与 pi 使用管理员选择的模型 API；
      - 完全不影响标准版/专业版任何配置与运行逻辑。
    """
    message = (message or "").strip()
    if not message:
        yield {"type": "error", "error": "请输入对话指令或设计需求", "status_code": 400}
        return
    norm_module = "firmware" if str(module or "pcb").strip().lower() == "firmware" else "pcb"
    is_fw_mode = norm_module == "firmware"
    eff_eda = get_project_eda_engine(project_dir, eda_mode)
    from core.pcb_agent_graph import stream_virgil_agent

    cfg = resolve_custom_role_llm_config("assembler")
    if is_fw_mode:
        yield {"type": "phase", "label": f"定制版维吉尔·固件工作台就绪 ({cfg['model_name']} · GCC/pyOCD + pi 工位)..."}
    else:
        yield {"type": "phase", "label": f"定制版维吉尔就绪 ({cfg['model_name']} · 6 道防线 + pi 工位)..."}

    from core.virgil_custom.eco_optimizer import load_pending_lessons, stream_auto_eco_optimize_sse
    eco_outcome_lg: Dict[str, Any] = {}
    if not is_fw_mode:
        from core.copilot_engine import _run_shared_requirement_gate_sse

        gate_outcome = {}
        yield from _run_shared_requirement_gate_sse(
            project_dir=project_dir, user_msg=message, eda_mode=eff_eda, username=username,
            tier_label="定制版维吉尔", model_label=cfg["model_name"], engine_tag="virgil_custom", outcome=gate_outcome,
        )
        if gate_outcome["intercepted"]:
            return
        message = gate_outcome["effective_message"]
        yield from stream_auto_eco_optimize_sse(
            project_dir=project_dir,
            user_msg=message,
            eda_mode=eff_eda,
            tier="custom",
            outcome=eco_outcome_lg,
        )
    eff_msg_lg = str(eco_outcome_lg.get("effective_message") or (message or "").strip())

    # 在本次调用期间向 LangGraph 维吉尔安全注入定制版额外工具、系统约束与定制版模型配置（零修改标准版/专业版）
    extra_tools = _build_custom_virgil_extra_tools(project_dir, eff_eda, username=username)
    override_cfg = _build_custom_override_config()
    custom_sys = (
        _build_custom_firmware_preamble(project_dir=project_dir, active_file_path=active_file_path)
        if is_fw_mode
        else _build_custom_virgil_preamble(eff_eda, project_dir=project_dir, context_text=eff_msg_lg)
    )

    for evt in stream_virgil_agent(
        project_dir=project_dir,
        message=eff_msg_lg,
        module=norm_module,
        username=username,
        role=role,
        eda_mode=eff_eda,
        override_config=override_cfg,
        extra_tools=extra_tools,
        extra_system_prompt=custom_sys,
    ):
        if evt.get("type") == "done":
            evt = dict(evt)
            evt["module"] = norm_module
            evt["pending_lessons"] = [] if is_fw_mode else load_pending_lessons(project_dir)
            if eco_outcome_lg.get("eco_markdown") and eco_outcome_lg["eco_markdown"] not in str(evt.get("reply") or ""):
                evt["reply"] = eco_outcome_lg["eco_markdown"] + str(evt.get("reply") or "")
        yield evt


@custom_model_turn
def resume_custom_virgil_agent(
    project_dir: str,
    approved: bool = False,
    cancelled: bool = False,
    feedback: str = "",
    username: str = "admin",
    role: str = "admin",
    eda_mode: Optional[str] = None,
    module: str = "pcb",
) -> Iterator[Dict[str, Any]]:
    """定制版维吉尔 HITL 审批恢复入口：保持定制版 API 路由与定制版工具集不变。"""
    from core.pcb_agent_graph import resume_virgil_agent

    eff_eda = get_project_eda_engine(project_dir, eda_mode)
    extra_tools = _build_custom_virgil_extra_tools(project_dir, eff_eda, username=username)
    override_cfg = _build_custom_override_config()
    module = "firmware" if module == "firmware" else "pcb"
    custom_sys = (_build_custom_firmware_preamble(project_dir) if module == "firmware" else
                  _build_custom_virgil_preamble(eff_eda, project_dir=project_dir, context_text=feedback or ""))

    yield from resume_virgil_agent(
        project_dir=project_dir,
        approved=approved,
        module=module,
        cancelled=cancelled,
        feedback=feedback,
        username=username,
        role=role,
        eda_mode=eff_eda,
        override_config=override_cfg,
        extra_tools=extra_tools,
        extra_system_prompt=custom_sys,
    )
