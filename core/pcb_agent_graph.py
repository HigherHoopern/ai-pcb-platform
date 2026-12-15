#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio 维吉尔 (Virgil) · LangGraph 有环 PCB 设计智能体状态图引擎

状态图拓扑：
  START -> classify_intent
    ├─ casual      -> casual_reply -> END
    └─ engineering -> agent_reason
                        ├─ (tool_calls & step < 12) -> tool_executor
                        │     ├─ (含设计提案) -> human_approval_gate (LangGraph interrupt)
                        │     │     ├─ approved  -> apply_design_and_build -> verify_drc_dfm
                        │     │     │                                          ├─ (有错 & 轮次<2) -> auto_heal_node -> verify_drc_dfm
                        │     │     │                                          └─ (通过/上限)     -> final_summary -> END
                        │     │     ├─ feedback  -> agent_reason (带用户修改意见重新规划)
                        │     │     └─ cancelled -> END
                        │     └─ (普通工具结果) -> agent_reason
                        └─ (无 tool_calls) -> END
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import time
import uuid
from typing import Annotated, Any, Dict, Iterator, List, Literal, Optional, TypedDict

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

from core.agent_llm_adapter import build_agent_chat_model, build_bound_tool_model
from core.billing_engine import PlanUpgradeRequiredError, QuotaExceededError
from core.jlc_eda_cli import (
    confirm_schematic_lock,
    run_jlc_place_route_stage,
    run_jlc_schematic_stage,
)
from core.llm_client import _StreamThinkFilter
from core.pcb_agent_tools import (
    build_pcb_agent_tools,
    format_tool_friendly_label,
)
from core.pipeline_orchestrator import auto_heal_pcb_drc
from core.project_manager import (
    get_project_details,
    render_project_3d,
    save_project_ssot,
)
from core.scaffold_generator import render_project_2d_svg
from core.schematic_ir import save_schematic_ir
from core.turbopcb_db import get_db_path

MAX_AGENT_TOOL_STEPS = 24
MAX_DRC_HEAL_ROUNDS = 2


class VirgilAgentState(TypedDict):
    messages: Annotated[List[AnyMessage], add_messages]
    project_dir: str
    username: str
    role: str
    eda_mode: str
    intent: Literal["casual", "engineering"]
    step_count: int
    drc_heal_round: int
    pending_proposal: Optional[Dict[str, Any]]
    approval_status: str  # "" | "approved" | "feedback" | "cancelled"
    actions_taken: List[str]
    build_summary: str
    had_hw_mutation: bool


def _checkpoint_db_path() -> str:
    """将 LangGraph Checkpoint SQLite 库放在主库同目录（测试时自动跟随 TURBOPCB_DB_PATH 隔离）。"""
    main_db = get_db_path()
    parent = os.path.dirname(os.path.abspath(main_db))
    os.makedirs(parent, exist_ok=True)
    return os.path.join(parent, "virgil_checkpoints.db")


def build_virgil_thread_id(username: str, project_dir: str, session_id: Optional[str] = None, module: str = "pcb") -> str:
    norm_user = (username or "admin").strip().lower()
    norm_dir = os.path.realpath(project_dir or "")
    digest = hashlib.sha1(norm_dir.encode("utf8")).hexdigest()[:12]
    eff_sid = session_id
    if eff_sid is None:
        try:
            from core.copilot_engine import get_active_copilot_session_id

            eff_sid = get_active_copilot_session_id(project_dir, username=norm_user)
        except Exception:
            eff_sid = ""
    clean_sid = str(eff_sid or "").strip()
    tid = f"virgil:{norm_user}:{digest}" + (f":{clean_sid}" if clean_sid else "")
    return tid + (":firmware" if module == "firmware" else "")


def clear_virgil_thread_checkpoint(username: str, project_dir: str, session_id: Optional[str] = None, module: str = "all") -> None:
    """清空指定用户、工程及会话对应的 LangGraph Checkpoint 记录。"""
    db_path = _checkpoint_db_path()
    if not os.path.exists(db_path):
        return
    tid = build_virgil_thread_id(username, project_dir, session_id=session_id)
    try:
        conn = sqlite3.connect(db_path, timeout=10.0)
        try:
            for tbl in ("checkpoints", "checkpoint_blobs", "checkpoint_writes", "writes"):
                try:
                    targets = [tid + ":firmware"] if module == "firmware" else [tid, tid + ":firmware"]
                    conn.executemany(f"DELETE FROM {tbl} WHERE thread_id = ?", [(t,) for t in targets])
                except sqlite3.OperationalError:
                    pass
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def _is_casual_greeting_msg(text: str) -> bool:
    from core.copilot_engine import _is_casual_greeting

    return _is_casual_greeting(text)


def _extract_text_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for blk in content:
            if isinstance(blk, str):
                parts.append(blk)
            elif isinstance(blk, dict) and blk.get("type") == "text":
                parts.append(str(blk.get("text") or ""))
        return "".join(parts)
    return ""


def _summarize_tool_output(tool_name: str, raw_out: str) -> str:
    """把工具返回的 JSON 浓缩成一句简洁可读的状态摘要供前端轨迹卡片展示。"""
    try:
        data = json.loads(raw_out)
    except Exception:
        return (raw_out or "")[:100]
    if not isinstance(data, dict):
        return str(data)[:100]
    if data.get("error"):
        return f"异常：{str(data['error'])[:80]}"
    if tool_name == "list_project_docs":
        cnt = data.get("doc_count", 0)
        names = [d.get("filename", "") for d in (data.get("docs") or [])[:3]]
        return f"发现 {cnt} 份参考资料" + (f"（{', '.join(names)} 等）" if names else "")
    if tool_name == "search_project_doc":
        return f"命中 {data.get('hit_count', 0)} 页（共 {data.get('total_pages', '?')} 页）"
    if tool_name == "read_project_doc":
        if data.get("file_type") == "pdf":
            return f"已精读第 {data.get('pages_read')} 页 / 共 {data.get('total_pages')} 页"
        return f"已读取 {len(str(data.get('content') or ''))} 字符"
    if tool_name == "inspect_pdf_page_visual":
        pgs = data.get("pages_rendered") or []
        return f"已视觉载入第 {','.join(str(p) for p in pgs)} 页高清电路图"
    if tool_name == "inspect_schematic_ir":
        if not data.get("exists"):
            return "尚未生成 schematic_ir.json"
        return f"共 {data.get('component_count', 0)} 颗器件 / {data.get('net_count', 0)} 路网络"
    if tool_name == "list_pcb_skills":
        skills = [s.get("skill_name", "") for s in (data.get("enabled_skills") or [])]
        return f"已启用 {len(skills)} 个技能：{', '.join(skills[:4])}"
    if tool_name == "read_skill_section":
        if data.get("file"):
            return f"已加载 {data.get('skill_name')}/{data.get('file')}"
        mf = data.get("matched_files") or []
        return f"已命中 {len(mf)} 个规范章节（{', '.join(mf[:2])}）" if mf else "已查阅技能目录"
    if tool_name == "inspect_project_state":
        mcu = (data.get("mcu") or {}).get("model", "未知")
        drc = data.get("drc") or {}
        return f"主控 {mcu} · DRC {drc.get('violations_count', 0)} 违规 / {drc.get('unconnected_count', 0)} 未连接"
    if tool_name == "search_lcsc_parts":
        return f"匹配到 {len(data.get('matches') or [])} 款立创参考器件"
    if tool_name == "preview_stackup":
        st = data.get("stackup") or {}
        return f"{st.get('layers', '?')} 层板 ({st.get('code', '')}) · 50Ω={st.get('se_50_width_mm', '?')}mm"
    if tool_name == "validate_design_draft":
        pv = data.get("pinout_validation") or {}
        errs = len(pv.get("errors") or [])
        return "引脚与层数预检通过" if errs == 0 and data.get("layer_valid") else f"发现 {errs} 项引脚/规则问题"
    if tool_name == "propose_pcb_design_plan":
        return f"提案已就绪：{data.get('title', 'PCB 设计方案')}（等待人工确认）"
    if tool_name == "apply_quick_pcb_adjustment":
        acts = data.get("actions") or []
        return acts[0] if acts else "微调已完成"
    if tool_name == "run_drc_and_heal":
        if data.get("mode") == "auto_heal":
            af = data.get("after") or {}
            return f"自愈完成：违规 {af.get('violations_count', 0)} / 未连接 {af.get('unconnected_count', 0)}"
        return f"DRC：违规 {data.get('violations_count', 0)} / 未连接 {data.get('unconnected_count', 0)}"
    if tool_name == "jlc_cli_status_and_sessions":
        if data.get("cli_ready"):
            return f"嘉立创 V{data.get('detected_version', '4.1+')} 已就绪（{len(data.get('sessions') or [])} 个活跃窗口）"
        return "本机嘉立创 CLI 未就绪"
    if tool_name == "jlc_cli_query_doc":
        return "已获取嘉立创官方 API 文档" if data.get("ok") else f"文档查询失败：{str(data.get('error', ''))[:60]}"
    if tool_name == "jlc_cli_invoke_script":
        if data.get("ok"):
            return f"嘉立创窗口执行成功（{data.get('duration_ms', '?')}ms）"
        return f"执行失败：{str(data.get('error') or '请检查脚本返回值')[:70]}"
    if tool_name == "jlc_cli_create_project":
        if data.get("ok"):
            return f"已新建并打开工程「{data.get('friendly_name', '')}」（模式：{data.get('mode', '')}）"
        return f"新建工程失败：{str(data.get('error', ''))[:70]}"
    if tool_name == "jlc_cli_export_project_to_dir":
        if data.get("ok"):
            return f"已导出至 {data.get('saved_path', '')}"
        return f"导出失败：{str(data.get('error', ''))[:70]}"
    return "执行完成"


def _build_ui_proposal_view(proposal: Dict[str, Any]) -> Dict[str, Any]:
    """裁剪出给前端审批卡片展示的干净数据结构（不含庞大的冗余字段）。"""
    return {
        "title": proposal.get("title") or "PCB 设计方案",
        "summary": proposal.get("summary") or "",
        "mcu_model": proposal.get("mcu_model") or "",
        "mcu_package": proposal.get("mcu_package") or "",
        "layers": proposal.get("layers", 4),
        "stackup_code": proposal.get("stackup_code") or "",
        "width_mm": proposal.get("width_mm", 80),
        "height_mm": proposal.get("height_mm", 50),
        "thickness_mm": proposal.get("thickness_mm", 1.6),
        "input_power": proposal.get("input_power") or "",
        "operating_voltage": proposal.get("operating_voltage") or "3.3V",
        "peripherals": proposal.get("peripherals") or [],
        "pinout_count": proposal.get("pinout_count", 0),
        "pinout_preview": (proposal.get("pinout_preview") or [])[:10],
        "key_components": (proposal.get("key_components") or [])[:12],
        "skill_rules_applied": (proposal.get("skill_rules_applied") or [])[:6],
        "pinout_check": proposal.get("pinout_check") or {"valid": True, "errors": [], "warnings": []},
        "run_place_and_route": bool(proposal.get("run_place_and_route", False)),
    }


def _agent_system_prompt(project_name: str, eda_mode: str) -> str:
    is_kicad = str(eda_mode or "").strip().lower() in ("kicad", "kicad_cli", "kicad10", "pcbnew")
    eda_label = "KiCad 10 原生工具链 (kicad-cli + pcbnew + Freerouting v2.6)" if is_kicad else "嘉立创 EDA 专业版 CLI (lceda-pro)"
    eda_line = (
        "   - 当前为 **KiCad 10 模式**：审批确认后将通过本机 KiCad 10 工具链生成 `.kicad_sch`/`.kicad_pcb` 并执行 `kicad-cli sch erc`、Freerouting v2.6 自动布线与 `kicad-cli pcb drc --refill-zones --save-board`，严禁调用嘉立创 `jlc_cli_*` 脚本工具。\n"
        if is_kicad
        else "   - 需要直接驱动本机嘉立创 EDA 专业版 V4.1+ 时：先调 `jlc_cli_status_and_sessions`；如需新建工程或本地导出，直接调 `jlc_cli_create_project` 或 `jlc_cli_export_project_to_dir`；写自定义 `eda.*` 脚本前必须先调 `jlc_cli_query_doc` 核实真实 API 签名，再用 `jlc_cli_invoke_script` 执行。\n"
    )
    return (
        f"你是Vulcan Studio 平台的资深硬件与 PCB 设计智能体「维吉尔 (Virgil)」，当前打开工程为「{project_name}」，EDA 引擎为 {eda_label}。\n\n"
        "【核心工程工作流（必须严格遵守）】\n"
        "1. **先查事实 + 视觉看图，绝不凭空猜电路**：\n"
        "   - 涉及芯片型号、封装、引脚定义、典型应用原理图或需求文档时：先调 `list_project_docs`，再用 `search_project_doc` 定位关键页，再用 `read_project_doc` 精读文字；**只要页面含典型应用原理图、封装引脚图或推荐 PCB Layout 图（或提示建议视觉精读），必须调用 `inspect_pdf_page_visual` 直接用多模态视觉看懂真实电路拓扑、器件值与引脚号！**\n"
        "   - **企业 60 篇设计规范底座已按本板特征强制注入**：涉及具体接口细则或需要看原文示意图（如 Type-C/HDMI 挖空、网口变压器隔离、DDR4 拓扑、BGA 扇出）时，调用 `lookup_design_spec(query=..., include_diagrams=True)`；PCB 落板后可调用 `audit_pcb_design_spec()` 执行 0-LLM 确定性 P0/P1 规范几何核查。\n"
        "   - 涉及叠层阻抗、线宽线距、过孔、阻焊、DC-DC/Buck-Boost 电源热回路、高速/EMC 或嘉立创 DFM 规范时：亦可配合 `list_pcb_skills` / `read_skill_section` 按需查阅对应 Skill。\n"
        "   - 涉及器件选型与封装核实时：调用 `search_lcsc_parts` 实时查立创商城真实 C 编号与封装（常规阻容优先 Basic 基础库，功率芯片/MOS/电感/接插件查真实封装）。\n"
        "   - 涉及当前板子状态、已有完整电路 IR、未连接网络或物料库时：调用 `inspect_project_state`、`inspect_schematic_ir` 或 `run_drc_and_heal(auto_heal=False)`。\n"
        f"{eda_line}"
        "2. **严禁虚构命令或退化为简化模板**：\n"
        "   - 绝不要编造不存在的 CLI 参数；发现 `spec.json` 与参考手册冲突时以参考手册为准。\n"
        "   - 提交 `propose_pcb_design_plan` 时，**务必同时填报完整的 `ir_components` 工程级器件与引脚级网表清单**（覆盖输入端口、TVS/ESD、功率 MOS/电感/检流电阻/输入输出大电容、LDO、主控/电源 IC、去耦电容、反馈分压/NTC 及输出外设，并为每颗器件标注合理的功能分区 `zone` 如 `edge_left`/`power_stage`/`power_reg`/`center_mcu`/`mcu_decouple`/`high_speed`/`analog_sense`/`edge_top`/`periph_right`/`edge_right`/`periph_bottom`），确保批准后直接以完整电路 IR 落图、分区布局与布线，而不是退化成简易模板！\n"
        "3. **遵循『先确认原理图、再画 PCB 版图』标准两步流程与大改/小改分流**：\n"
        "   - **第一阶段（原理图设计）**：从零设计或大改电路架构时，读完参考资料与规范、查清真实 LCSC 编号并用 `validate_design_draft` 预检通过后，调用 `propose_pcb_design_plan`（**默认保持 `run_place_and_route=False`**）提交含完整 `ir_components` 的原理图方案；用户批准后系统先执行 Stage A 生成原生原理图、ERC 与原理图规范审计，供用户审阅图纸。\n"
        "   - **第二阶段（锁定原理图并画 PCB）**：当用户在审阅原理图后回复「原理图确认，开始画 PCB」或点击锁图按钮时，直接调用 `lock_schematic_and_route_pcb` 完成 Gate 2 锁图、1~6 层分区布局、Freerouting 自动布线、DRC 验真与 2D/3D/生产包导出。\n"
        "   - **小项参数微调**（线宽/过孔规则、单个 LCSC 物料替换、基础库优化、导出生产包或 `.eprj3` 嘉立创包）：直接调用 `apply_quick_pcb_adjustment`。\n"
        "   - **仅查询或讨论问题**：只调用只读工具，不要擅自修改工程文件。\n"
        "4. **概念准确**：区分「天博科技 PCB 裸板免费打板（板框尺寸、层数与月度次数）」与「SMT 贴片基础库/扩展库（扩展库影响贴片换料费，不影响裸板免费打样）」。\n"
        "5. **回复简洁专业**：用清晰的中文 Markdown 总结依据的参考资料页码/图号、遵循的 Skill 规范条款、完整电路模块与 LCSC 关键物料、叠层/阻抗参数与下一步建议。"
    )


def _estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    ascii_cnt = sum(1 for ch in text if ord(ch) < 128)
    non_ascii_cnt = len(text) - ascii_cnt
    return int(ascii_cnt * 0.45 + non_ascii_cnt * 0.95) + 4


def _estimate_message_tokens(msg: AnyMessage) -> int:
    content = getattr(msg, "content", "")
    toks = 8
    if isinstance(content, list):
        for blk in content:
            if isinstance(blk, str):
                toks += _estimate_text_tokens(blk)
            elif isinstance(blk, dict):
                if blk.get("type") == "image_url":
                    toks += 600  # 每张视觉页面图像按约 600 token 预算估算
                elif blk.get("type") == "text":
                    toks += _estimate_text_tokens(str(blk.get("text") or ""))
    else:
        toks += _estimate_text_tokens(str(content or ""))
    tcalls = getattr(msg, "tool_calls", None)
    if tcalls:
        try:
            toks += _estimate_text_tokens(json.dumps(tcalls, ensure_ascii=False))
        except Exception:
            toks += 64 * len(tcalls)
    return toks


def _resolve_context_token_budget(model_meta: Dict[str, Any]) -> int:
    """按当前主路由模型上下文窗口计算对话消息的安全输入 Token 预算（已扣除系统提示、工具 Schema 与输出预留）。"""
    viable = model_meta.get("viable_routes") or []
    primary = viable[0] if viable else {}
    proto = str(primary.get("api_protocol") or "").lower()
    mname = str(primary.get("model_name") or model_meta.get("catalog_model_id") or "").lower()
    burl = str(primary.get("base_url") or "").lower()
    is_local = any(h in burl for h in ("127.0.0.1", "localhost", "100.", "192.168.", "10.", "172."))
    if proto == "gemini" or ("gemini" in mname and not is_local):
        return 96_000
    if proto == "anthropic" or "claude" in mname:
        return 96_000
    if is_local or "qwen" in mname or "27b" in mname or "32b" in mname:
        return 16_500
    return 32_000


def _model_supports_vision(model_meta: Dict[str, Any]) -> bool:
    """判断当前主路由模型是否支持多模态图像输入（Gemini / Claude / GPT-4o / VL 等）。"""
    viable = model_meta.get("viable_routes") or []
    primary = viable[0] if viable else {}
    proto = str(primary.get("api_protocol") or "").lower()
    mname = str(primary.get("model_name") or model_meta.get("catalog_model_id") or "").lower()
    if proto in ("gemini", "anthropic"):
        return True
    return any(k in mname for k in ("gemini", "claude", "gpt-4o", "gpt-5", "gpt-6", "vl", "vision"))


def _resolve_max_tool_steps(model_meta: Dict[str, Any]) -> int:
    """长上下文旗舰模型放宽至 24 步深度工具闭环，本地 32K 模型维持 12 步防止溢出。"""
    return MAX_AGENT_TOOL_STEPS if _resolve_context_token_budget(model_meta) >= 40_000 else 12


def _strip_stale_images(messages: List[AnyMessage], allow_vision: bool) -> List[AnyMessage]:
    """仅保留最新一条多模态用户消息的图像载荷（若目标模型不支持视觉则剥离全部图像），避免历史图片撑爆上下文或导致纯文本回退模型报错。"""
    last_img_idx = -1
    if allow_vision:
        for idx, m in enumerate(messages):
            if isinstance(m, HumanMessage) and isinstance(m.content, list):
                if any(isinstance(b, dict) and b.get("type") == "image_url" for b in m.content):
                    last_img_idx = idx

    out: List[AnyMessage] = []
    for idx, m in enumerate(messages):
        if isinstance(m, HumanMessage) and isinstance(m.content, list):
            has_img = any(isinstance(b, dict) and b.get("type") == "image_url" for b in m.content)
            if has_img and (not allow_vision or idx != last_img_idx):
                text_parts = [
                    str(b.get("text") or "")
                    for b in m.content
                    if isinstance(b, dict) and b.get("type") == "text"
                ]
                note = "\n".join(p for p in text_parts if p).strip()
                out.append(HumanMessage(content=(note + "\n[该步视觉页面图像已完成识别并自动释放]").strip()))
                continue
        out.append(m)
    return out


def _compact_tool_message(msg: ToolMessage, max_chars: int) -> ToolMessage:
    raw = _extract_text_content(msg.content)
    if len(raw) <= max_chars:
        return msg
    keep_head = max(120, int(max_chars * 0.78))
    keep_tail = max(40, max_chars - keep_head - 48)
    omitted = max(0, len(raw) - keep_head - keep_tail)
    note = f"\n...[已自动压缩 {omitted} 字符以控制上下文长度]...\n"
    short = raw[:keep_head] + note + (raw[-keep_tail:] if keep_tail > 0 else "")
    return ToolMessage(content=short, tool_call_id=msg.tool_call_id, name=msg.name)


def _compact_ai_text_message(msg: AIMessage, max_chars: int) -> AIMessage:
    if getattr(msg, "tool_calls", None):
        return msg
    raw = _extract_text_content(msg.content)
    if len(raw) <= max_chars:
        return msg
    short = raw[:max_chars] + "\n...[较早回复已精简]..."
    return AIMessage(content=short)


def _group_atomic_message_units(messages: List[AnyMessage]) -> List[List[AnyMessage]]:
    """将消息切分为不可拆分的原子单元，修复孤立 ToolMessage 或因异常中断遗留的悬空工具批次。"""
    units: List[List[AnyMessage]] = []
    i = 0
    n = len(messages)
    while i < n:
        m = messages[i]
        if isinstance(m, ToolMessage):
            # 孤立 ToolMessage（缺少前置 AIMessage(tool_calls)），跳过
            i += 1
            continue
        if isinstance(m, AIMessage) and getattr(m, "tool_calls", None):
            grp: List[AnyMessage] = [m]
            j = i + 1
            while j < n and isinstance(messages[j], ToolMessage):
                grp.append(messages[j])
                j += 1
            if len(grp) == 1:
                # 仅有 tool_calls 却没有对应 ToolMessage（上次中途崩溃），退化为纯文本或跳过
                txt = _extract_text_content(m.content).strip()
                if txt:
                    units.append([AIMessage(content=txt)])
            else:
                # 若工具结果后紧跟新的 HumanMessage（说明上一轮在工具后崩溃），补齐一条过渡 AIMessage 以满足 Gemini/OpenAI 严格轮次约束
                if j < n and isinstance(messages[j], HumanMessage):
                    grp.append(AIMessage(content="（上一轮工具查询已完成，因上下文或网络异常中断，以下继续响应新消息。）"))
                units.append(grp)
            i = j
            continue
        units.append([m])
        i += 1
    return units


def _enforce_strict_turn_order(
    flat: List[AnyMessage],
    orig_messages: List[AnyMessage],
) -> List[AnyMessage]:
    """强约束消息轮次合法性（满足 Gemini / Anthropic / OpenAI 严格规范）：
    1. 首条消息必须是 HumanMessage（绝不能以 AIMessage(tool_calls) 开头）。
    2. 合并相邻重复/连续的 HumanMessage。
    3. AIMessage(tool_calls) 只能紧跟在 HumanMessage 或 ToolMessage 之后，绝不能紧跟在纯文本 AIMessage 之后。
    4. ToolMessage 之后若紧跟 HumanMessage，自动补齐过渡 AIMessage。
    """
    if not flat:
        return []

    # 1. 确保序列以 HumanMessage 开头
    if not isinstance(flat[0], HumanMessage):
        anchor_human: Optional[HumanMessage] = None
        for m in reversed(orig_messages):
            if isinstance(m, HumanMessage):
                anchor_human = m
                break
        if anchor_human is None:
            anchor_human = HumanMessage(content="请基于当前工程资料继续完成 PCB 设计分析。")
        flat = [anchor_human, *flat]

    sanitized: List[AnyMessage] = []
    for m in flat:
        if isinstance(m, HumanMessage):
            if sanitized and isinstance(sanitized[-1], HumanMessage):
                # 若当前或前一条包含多模态图像块，直接保留图像列表避免丢失视觉载荷
                if isinstance(m.content, list) or isinstance(sanitized[-1].content, list):
                    prev_blocks = sanitized[-1].content if isinstance(sanitized[-1].content, list) else [{"type": "text", "text": str(sanitized[-1].content or "")}]
                    cur_blocks = m.content if isinstance(m.content, list) else [{"type": "text", "text": str(m.content or "")}]
                    sanitized[-1] = HumanMessage(content=[*prev_blocks, *cur_blocks])
                else:
                    prev_txt = _extract_text_content(sanitized[-1].content).strip()
                    cur_txt = _extract_text_content(m.content).strip()
                    if cur_txt and cur_txt != prev_txt:
                        merged_txt = f"{prev_txt}\n\n{cur_txt}" if prev_txt else cur_txt
                        sanitized[-1] = HumanMessage(content=merged_txt)
                continue
            if sanitized and isinstance(sanitized[-1], ToolMessage):
                sanitized.append(AIMessage(content="（上一步工具查询已完成，以下继续响应新消息。）"))
            sanitized.append(m)
            continue

        if isinstance(m, AIMessage) and getattr(m, "tool_calls", None):
            # Gemini 要求 function_call 只能出现在 user turn 或 function_response turn 之后
            if sanitized and isinstance(sanitized[-1], AIMessage) and not getattr(sanitized[-1], "tool_calls", None):
                sanitized.append(HumanMessage(content="请继续执行下一步工具调用。"))
            sanitized.append(m)
            continue

        sanitized.append(m)

    return sanitized


def _trim_messages_for_llm(
    messages: List[AnyMessage],
    max_tail: int = 24,
    token_budget: int = 18_000,
) -> List[AnyMessage]:
    """按消息条数 + 真实 Token 预算进行分级压缩，绝不破坏 HumanMessage 锚点与 AIMessage(tool_calls)/ToolMessage 配对。"""
    units = _group_atomic_message_units(messages)
    if not units:
        return []

    def _find_last_human_idx(u_list: List[List[AnyMessage]]) -> int:
        for idx in range(len(u_list) - 1, -1, -1):
            if len(u_list[idx]) == 1 and isinstance(u_list[idx][0], HumanMessage):
                return idx
        return -1

    # 1. 先按条数裁剪，始终保留本轮锚定 HumanMessage（防止首条落到 AIMessage(tool_calls) 上触发 Gemini 400）
    last_human_idx = _find_last_human_idx(units)
    while len(units) > 2 and sum(len(u) for u in units) > max_tail:
        if last_human_idx > 0:
            units.pop(0)
            last_human_idx -= 1
        elif len(units) > 2:
            # 本轮单次已累计超多并行工具批次：保留 index=0 的 HumanMessage，淘汰 index=1 最老工具批次
            units.pop(1)
        else:
            break

    def _total_tokens(u_list: List[List[AnyMessage]]) -> int:
        return sum(_estimate_message_tokens(m) for u in u_list for m in u)

    if _total_tokens(units) <= token_budget:
        return _enforce_strict_turn_order([m for u in units for m in u], messages)

    # 找到最后一个工具批次（保持本步刚拉取的最新工具结果尽量完整）
    last_tool_unit_idx = -1
    for idx in range(len(units) - 1, -1, -1):
        if any(isinstance(m, ToolMessage) for m in units[idx]):
            last_tool_unit_idx = idx
            break

    # 2. 阶段 A：优先压缩更早步骤的 ToolMessage 至 900 字符
    for idx, u in enumerate(units):
        if idx == last_tool_unit_idx:
            continue
        units[idx] = [_compact_tool_message(m, 900) if isinstance(m, ToolMessage) else m for m in u]

    if _total_tokens(units) <= token_budget:
        return _enforce_strict_turn_order([m for u in units for m in u], messages)

    # 3. 阶段 B：进一步压缩较早步骤的 ToolMessage 至 280 字符、较早 AI 长回复至 1000 字符
    for idx, u in enumerate(units):
        if idx == last_tool_unit_idx:
            continue
        new_u: List[AnyMessage] = []
        for m in u:
            if isinstance(m, ToolMessage):
                new_u.append(_compact_tool_message(m, 280))
            elif isinstance(m, AIMessage) and idx < len(units) - 2:
                new_u.append(_compact_ai_text_message(m, 1000))
            else:
                new_u.append(m)
        units[idx] = new_u

    if _total_tokens(units) <= token_budget:
        return _enforce_strict_turn_order([m for u in units for m in u], messages)

    # 4. 阶段 C：从最老的完整单元开始丢弃，始终保留最近一轮 HumanMessage 及其最新工具上下文
    last_human_idx = _find_last_human_idx(units)
    while len(units) > 2 and _total_tokens(units) > token_budget:
        if last_human_idx > 0:
            units.pop(0)
            last_human_idx -= 1
            if last_tool_unit_idx > 0:
                last_tool_unit_idx -= 1
        elif len(units) > 2:
            units.pop(1)
            if last_tool_unit_idx > 1:
                last_tool_unit_idx -= 1
        else:
            break

    if _total_tokens(units) <= token_budget:
        return _enforce_strict_turn_order([m for u in units for m in u], messages)

    # 5. 阶段 D（兜底硬限）：若当前单步并行返回多个超长 ToolMessage 仍超预算，按比例裁剪本批 ToolMessage
    flat = [m for u in units for m in u]
    tool_indices = [idx for idx, m in enumerate(flat) if isinstance(m, ToolMessage)]
    if tool_indices:
        non_tool_toks = sum(_estimate_message_tokens(m) for idx, m in enumerate(flat) if idx not in tool_indices)
        avail_toks = max(1200, token_budget - non_tool_toks)
        per_tool_chars = max(450, int((avail_toks / len(tool_indices)) / 0.78))
        for idx in tool_indices:
            flat[idx] = _compact_tool_message(flat[idx], per_tool_chars)  # type: ignore[arg-type]

    return _enforce_strict_turn_order(flat, messages)


def _is_context_length_error(exc: Exception) -> bool:
    low = str(exc or "").lower()
    return any(
        k in low
        for k in (
            "maximum context length",
            "context_length_exceeded",
            "context length",
            "too many tokens",
            "prompt is too long",
            "exceeds the maximum number of tokens",
        )
    )


def _compile_virgil_graph(
    checkpointer: Any,
    project_dir: str,
    username: str,
    role: str,
    chat_model: Any,
    model_meta: Dict[str, Any],
    billing_cb: Any,
    extra_tools: Optional[List[Any]] = None,
    extra_system_prompt: str = "",
) -> Any:
    """编译带有 SQLite Checkpoint 与 HITL 门控的 LangGraph 状态图。"""
    tools = build_pcb_agent_tools(project_dir=project_dir, username=username, role=role)
    if extra_tools:
        tools = list(tools) + list(extra_tools)
    tools_by_name = {t.name: t for t in tools}
    tool_bound_model = build_bound_tool_model(chat_model, tools, model_meta)
    project_name = os.path.basename(project_dir.rstrip(os.sep)) or "未命名工程"

    def _emit_custom(evt: Dict[str, Any]) -> None:
        try:
            writer = get_stream_writer()
            if writer is not None:
                writer(evt)
        except Exception:
            pass

    def classify_intent_node(state: VirgilAgentState) -> Dict[str, Any]:
        last_human = ""
        for m in reversed(state.get("messages") or []):
            if isinstance(m, HumanMessage):
                last_human = _extract_text_content(m.content).strip()
                break
        intent: Literal["casual", "engineering"] = "casual" if _is_casual_greeting_msg(last_human) else "engineering"
        return {
            "intent": intent,
            "step_count": 0,
            "drc_heal_round": 0,
            "pending_proposal": None,
            "approval_status": "",
            "actions_taken": [],
            "build_summary": "",
            "had_hw_mutation": False,
        }

    def casual_reply_node(state: VirgilAgentState) -> Dict[str, Any]:
        _emit_custom({"type": "phase", "label": "维吉尔回复中..."})
        last_human = "你好"
        for m in reversed(state.get("messages") or []):
            if isinstance(m, HumanMessage):
                last_human = _extract_text_content(m.content).strip() or "你好"
                break
        sys_msg = SystemMessage(
            content=(
                f"你是Vulcan Studio 平台的 PCB 设计智能体「维吉尔 (Virgil)」，当前打开工程为「{project_name}」。\n"
                "用户刚刚在向你打招呼或询问你的身份。请用 1~2 句简洁友善的中文自然回应，"
                "简要说明你可以研读工程目录中的参考资料、调用 PCB 设计技能库完成原理图与 1~6 层板设计、嘉立创落图布线和 DRC 排错即可。\n"
                "【严格禁止】：不要主动输出工程状态概览、主控型号、DFM/DRC 数据或长篇建议。"
            )
        )
        resp = chat_model.invoke(
            [sys_msg, HumanMessage(content=last_human)],
            config={"callbacks": [billing_cb]} if billing_cb is not None else None,
        )
        return {"messages": [resp]}

    def agent_reason_node(state: VirgilAgentState) -> Dict[str, Any]:
        step_now = int(state.get("step_count") or 0)
        max_steps = _resolve_max_tool_steps(model_meta)
        allow_vision = _model_supports_vision(model_meta)
        _emit_custom(
            {
                "type": "phase",
                "label": "维吉尔思考与规划中..." if step_now == 0 else f"分析工具结果（第 {step_now + 1} 步）...",
            }
        )
        base_sys = _agent_system_prompt(project_name, state.get("eda_mode", "jlc"))
        if extra_system_prompt:
            base_sys = base_sys + "\n\n" + extra_system_prompt
        # 若调用方（如专业版 LangGraph）尚未注入企业 60 篇设计规范底座，在此按工程特征强制注入（防漏调且硬控 Token）
        if "企业级 PCB 设计规范底座" not in base_sys:
            try:
                from core.virgil_custom.engineering_lessons import format_lessons_for_prompt

                _last_user_txt = ""
                for _m in reversed(list(state.get("messages") or [])):
                    if isinstance(_m, HumanMessage):
                        _c = getattr(_m, "content", "")
                        _last_user_txt = _c if isinstance(_c, str) else str(_c)
                        break
                _spec_block = format_lessons_for_prompt(
                    _last_user_txt,
                    project_dir=project_dir,
                    stage="all",
                    compact=False,
                )
                if _spec_block:
                    base_sys = base_sys + "\n\n" + _spec_block
            except Exception:
                pass
        sys_msg = SystemMessage(content=base_sys)
        token_budget = _resolve_context_token_budget(model_meta)
        max_tail = 80 if token_budget >= 40_000 else 24
        raw_messages = _strip_stale_images(list(state.get("messages") or []), allow_vision=allow_vision)
        window = _trim_messages_for_llm(raw_messages, max_tail=max_tail, token_budget=token_budget)
        invoke_cfg = {"callbacks": [billing_cb]} if billing_cb is not None else None

        # 若达到工具调用上限，使用未绑定工具的纯模型强制收敛输出总结
        if step_now >= max_steps:
            force_note = HumanMessage(
                content="【系统提示】已达到本轮最大工具调用步数，请立即基于已收集的资料与工具结果直接给用户清晰、准确的 Markdown 总结，不要再尝试调用工具。"
            )
            try:
                resp = chat_model.invoke([sys_msg, *window, force_note], config=invoke_cfg)
            except Exception as exc:
                if not _is_context_length_error(exc):
                    raise
                compact_window = _trim_messages_for_llm(
                    _strip_stale_images(raw_messages, allow_vision=False), max_tail=12, token_budget=11_000
                )
                resp = chat_model.invoke([sys_msg, *compact_window, force_note], config=invoke_cfg)
            return {"messages": [resp]}

        try:
            resp = tool_bound_model.invoke([sys_msg, *window], config=invoke_cfg)
        except Exception as exc:
            if not _is_context_length_error(exc):
                raise
            # 自动压缩上下文并无感重试（适配 32K 模型或 Gemini 回退至本地 Qwen 的极端长上下文场景）
            _emit_custom({"type": "phase", "label": "上下文较长，正在自动精简历史资料并重试..."})
            compact_window = _trim_messages_for_llm(
                _strip_stale_images(raw_messages, allow_vision=False), max_tail=12, token_budget=11_000
            )
            resp = tool_bound_model.invoke([sys_msg, *compact_window], config=invoke_cfg)
        return {"messages": [resp]}

    def tool_executor_node(state: VirgilAgentState) -> Dict[str, Any]:
        msgs = state.get("messages") or []
        last_msg = msgs[-1] if msgs else None
        tool_calls = getattr(last_msg, "tool_calls", None) or []

        new_messages: List[AnyMessage] = []
        actions_taken = list(state.get("actions_taken") or [])
        had_hw_mutation = bool(state.get("had_hw_mutation"))
        pending_proposal: Optional[Dict[str, Any]] = None
        pending_visual_pages: List[Dict[str, Any]] = []

        for tc in tool_calls:
            tname = str(tc.get("name") or "")
            targs = tc.get("args") or {}
            tid = str(tc.get("id") or f"call_{uuid.uuid4().hex[:8]}")
            friendly = format_tool_friendly_label(tname, targs)

            _emit_custom(
                {
                    "type": "tool_start",
                    "call_id": tid,
                    "tool": tname,
                    "label": friendly,
                }
            )

            tool_obj = tools_by_name.get(tname)
            if tool_obj is None:
                out_str = json.dumps({"error": f"未知工具：{tname}"}, ensure_ascii=False)
                _emit_custom(
                    {
                        "type": "tool_end",
                        "call_id": tid,
                        "tool": tname,
                        "label": friendly,
                        "ok": False,
                        "summary": f"未知工具：{tname}",
                    }
                )
                new_messages.append(ToolMessage(content=out_str, tool_call_id=tid, name=tname))
                continue

            ok_exec = True
            try:
                from core.copilot_run_control import checkpoint
                checkpoint()
                raw_out = tool_obj.invoke(targs)
                out_str = raw_out if isinstance(raw_out, str) else json.dumps(raw_out, ensure_ascii=False)
            except Exception as exc:
                ok_exec = False
                out_str = json.dumps({"error": str(exc)}, ensure_ascii=False)

            summary = _summarize_tool_output(tname, out_str)

            # 解析是否触发了工程微调、DRC 自愈或 HITL 设计提案
            try:
                parsed = json.loads(out_str)
            except Exception:
                parsed = None

            if isinstance(parsed, dict):
                if parsed.get("error"):
                    ok_exec = False
                if parsed.get("__virgil_proposal__"):
                    pending_proposal = parsed
                    # 传回给 LLM 的 ToolMessage 去掉庞大原始数组，保持上下文紧凑
                    out_str = json.dumps(
                        {
                            "status": "proposal_submitted_for_user_approval",
                            "title": parsed.get("title"),
                            "layers": parsed.get("layers"),
                            "mcu": f"{parsed.get('mcu_model')} ({parsed.get('mcu_package')})",
                            "pinout_count": parsed.get("pinout_count", 0),
                        },
                        ensure_ascii=False,
                    )
                if parsed.get("__virgil_visual_pages__"):
                    vpages = parsed.get("__virgil_visual_pages__")
                    if isinstance(vpages, list):
                        pending_visual_pages.extend(vp for vp in vpages if isinstance(vp, dict))
                    clean_vis = {k: v for k, v in parsed.items() if k != "__virgil_visual_pages__"}
                    out_str = json.dumps(clean_vis, ensure_ascii=False)
                if isinstance(parsed.get("actions"), list) and parsed["actions"]:
                    actions_taken.extend(str(a) for a in parsed["actions"])
                    had_hw_mutation = True

            _emit_custom(
                {
                    "type": "tool_end",
                    "call_id": tid,
                    "tool": tname,
                    "label": friendly,
                    "ok": ok_exec,
                    "summary": summary,
                }
            )
            new_messages.append(ToolMessage(content=out_str, tool_call_id=tid, name=tname))

        # 若本步调用了 inspect_pdf_page_visual 且当前模型支持多模态视觉（如 Gemini 4 Neon / Claude），
        # 在 ToolMessage 后按合法轮次注入高清页面图像供模型直接“看图读电路”！
        if pending_visual_pages and _model_supports_vision(model_meta):
            mm_blocks: List[Dict[str, Any]] = []
            desc_lines: List[str] = []
            for vp in pending_visual_pages[:2]:
                png_p = str(vp.get("png_path") or "")
                if not png_p or not os.path.isfile(png_p):
                    continue
                try:
                    with open(png_p, "rb") as img_f:
                        raw_bytes = img_f.read()
                    if len(raw_bytes) > 6 * 1024 * 1024:
                        continue
                    ext = os.path.splitext(png_p)[1].lower()
                    mime = "image/jpeg" if ext in (".jpg", ".jpeg") else "image/png"
                    b64 = base64.b64encode(raw_bytes).decode("ascii")
                    focus_hint = f"（重点关注：{vp.get('focus')}）" if vp.get("focus") else ""
                    desc_lines.append(f"- `{vp.get('rel_path')}` 第 {vp.get('page')} 页{focus_hint}")
                    mm_blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                except Exception:
                    continue
            if mm_blocks:
                header_text = (
                    "以下是 `inspect_pdf_page_visual` 渲染的高清参考文档/电路图页面，请直接用视觉精准辨识其中的典型应用电路拓扑、"
                    "关键器件参数值、引脚号与 PCB Layout 要求：\n" + "\n".join(desc_lines)
                )
                new_messages.append(AIMessage(content="已接收到高清电路图页面，正在进行多模态视觉精读。"))
                new_messages.append(HumanMessage(content=[{"type": "text", "text": header_text}, *mm_blocks]))

        return {
            "messages": new_messages,
            "step_count": int(state.get("step_count") or 0) + 1,
            "actions_taken": actions_taken,
            "had_hw_mutation": had_hw_mutation,
            "pending_proposal": pending_proposal,
        }

    def human_approval_gate_node(state: VirgilAgentState) -> Dict[str, Any]:
        proposal = state.get("pending_proposal") or {}
        ui_view = _build_ui_proposal_view(proposal)

        # LangGraph 原生 interrupt：持久化 Checkpoint 并挂起，等待前端 POST /api/copilot/chat/resume 恢复
        decision = interrupt(ui_view)
        if not isinstance(decision, dict):
            decision = {"approved": bool(decision)}

        if decision.get("cancelled"):
            cancel_msg = AIMessage(content="好的，已取消本次设计方案应用，未对工程文件做任何修改。如需调整方案请随时告诉我。")
            return {
                "approval_status": "cancelled",
                "pending_proposal": None,
                "messages": [cancel_msg],
            }

        if decision.get("approved"):
            return {"approval_status": "approved"}

        feedback = str(decision.get("feedback") or "请根据我的要求重新调整设计方案").strip()
        return {
            "approval_status": "feedback",
            "pending_proposal": None,
            "messages": [HumanMessage(content=f"我暂不直接应用上述方案，请按以下修改意见重新规划并更新提案：{feedback}")],
        }

    def apply_design_and_build_node(state: VirgilAgentState) -> Dict[str, Any]:
        proposal = state.get("pending_proposal") or {}
        spec_to_apply = proposal.get("spec_to_apply")
        pinout_to_apply = proposal.get("pinout_to_apply")
        actions_taken = list(state.get("actions_taken") or [])
        summary_lines: List[str] = []

        # 1. 落盘 SSOT (spec.json + pinout.json + bsp_pinout.h)
        step1_id = f"build_ssot_{uuid.uuid4().hex[:6]}"
        _emit_custom({"type": "tool_start", "call_id": step1_id, "tool": "save_project_ssot", "label": "写入核实后的规格书与引脚矩阵"})
        if isinstance(spec_to_apply, dict):
            save_project_ssot(project_dir, spec_to_apply, pinout_to_apply if isinstance(pinout_to_apply, list) else [])
            actions_taken.append(
                f"已更新 SSOT 规格：{proposal.get('mcu_model')} ({proposal.get('mcu_package')}) · "
                f"{proposal.get('width_mm')}×{proposal.get('height_mm')}mm · {proposal.get('layers')} 层板"
            )
            summary_lines.append(
                f"- SSOT 规格落盘：主控 `{proposal.get('mcu_model')} ({proposal.get('mcu_package')})`，"
                f"板框 `{proposal.get('width_mm')}×{proposal.get('height_mm')}mm`，`{proposal.get('layers')}` 层板（`{proposal.get('stackup_code')}`），"
                f"引脚 `{len(pinout_to_apply or [])}` 项"
            )
        _emit_custom(
            {
                "type": "tool_end",
                "call_id": step1_id,
                "tool": "save_project_ssot",
                "label": "写入核实后的规格书与引脚矩阵",
                "ok": True,
                "summary": "spec.json / pinout.json / bsp_pinout.h 已同步",
            }
        )

        # 2. 若提案携带完整工程级 custom_ir_to_apply，直接写入 hardware/schematic_ir.json 作为唯一事实源
        custom_ir_to_apply = proposal.get("custom_ir_to_apply")
        has_custom_ir = isinstance(custom_ir_to_apply, dict) and bool(custom_ir_to_apply.get("components"))
        if has_custom_ir:
            save_schematic_ir(project_dir, custom_ir_to_apply)
            actions_taken.append(
                f"已落盘完整工程级 Schematic IR（{len(custom_ir_to_apply.get('components') or [])} 颗真实器件 / "
                f"{len(custom_ir_to_apply.get('nets') or [])} 路网络，保留全部功率/外围拓扑）"
            )
            summary_lines.append(
                f"- 工程级完整电路 IR：`{len(custom_ir_to_apply.get('components') or [])}` 颗器件 / "
                f"`{len(custom_ir_to_apply.get('nets') or [])}` 路网络（按功能分区直驱原理图与 PCB，未退化为简易模板）"
            )

        # 3. Stage A：生成通用 Schematic IR + 原理图（按当前 EDA 引擎自动路由至 KiCad 10 或嘉立创）
        eff_eda = str(state.get("eda_mode") or "jlc").strip().lower()
        is_kicad_mode = eff_eda in ("kicad", "kicad_cli", "kicad10", "pcbnew")
        sch_label = "生成通用电路 IR 与 KiCad 10 原理图" if is_kicad_mode else "生成通用电路 IR 与嘉立创原理图"
        step2_id = f"build_sch_{uuid.uuid4().hex[:6]}"
        _emit_custom({"type": "tool_start", "call_id": step2_id, "tool": "run_jlc_schematic_stage", "label": sch_label})
        sch_kwargs: Dict[str, Any] = {
            "project_dir": project_dir,
            "username": username,
            "user_requirements": str(proposal.get("user_requirements_note") or proposal.get("summary") or ""),
            "role": role,
            "use_llm_enrichment": False,
            "eda_mode": "kicad" if is_kicad_mode else "jlc",
        }
        if has_custom_ir:
            sch_kwargs["custom_ir"] = custom_ir_to_apply
            sch_kwargs["preserve_custom_ir"] = True
        sch_res = run_jlc_schematic_stage(**sch_kwargs)
        sch_ok = bool(sch_res.get("success"))
        sch_mode = sch_res.get("execution_mode", "local_kicad_cli" if is_kicad_mode else "cloud_fallback")
        if sch_ok:
            if is_kicad_mode:
                actions_taken.append(f"已生成通用电路 IR 与 KiCad 10 原理图（模式：{sch_mode}）")
                summary_lines.append(
                    f"- 原理图与 IR：共 `{sch_res.get('components_count', 0)}` 个器件，执行通道 `{sch_mode}`（本机 KiCad 10 原生落图与 ERC 验真）"
                )
            else:
                actions_taken.append(f"已生成通用电路 IR 与嘉立创原理图脚本（模式：{sch_mode}）")
                summary_lines.append(
                    f"- 原理图与 IR：共 `{sch_res.get('components_count', 0)}` 个器件，执行通道 `{sch_mode}`"
                    + ("（已直连嘉立创 EDA CLI/Gateway）" if sch_res.get("live_dispatched") else "（云端确定性生成，已同步导出嘉立创脚本）")
                )
        else:
            summary_lines.append(f"- 原理图阶段告警：{sch_res.get('error', '未知错误')}")
        _emit_custom(
            {
                "type": "tool_end",
                "call_id": step2_id,
                "tool": "run_jlc_schematic_stage",
                "label": sch_label,
                "ok": sch_ok,
                "summary": sch_res.get("message", "")[:90] if sch_ok else str(sch_res.get("error", "失败"))[:90],
            }
        )

        # 3. Stage B：仅在显式指定 run_place_and_route=True 时同轮直连布局布线；默认(False)停在 Stage A 等待用户审阅确认原理图
        if sch_ok and proposal.get("run_place_and_route", False):
            pr_label = "执行 KiCad 10 自动布局布线与 2D/3D 渲染" if is_kicad_mode else "执行嘉立创布局布线与 2D/3D 渲染"
            step3_id = f"build_pr_{uuid.uuid4().hex[:6]}"
            _emit_custom({"type": "tool_start", "call_id": step3_id, "tool": "run_jlc_place_route_stage", "label": pr_label})
            confirm_schematic_lock(project_dir, username=username, locked=True)
            pr_res = run_jlc_place_route_stage(
                project_dir=project_dir,
                username=username,
                layers=int(proposal.get("layers") or 4),
                stackup_code=str(proposal.get("stackup_code") or ""),
                preserve_existing_placement=False,
                auto_lock_schematic_if_ready=True,
                eda_mode="kicad" if is_kicad_mode else "jlc",
            )
            pr_ok = bool(pr_res.get("success"))
            pr_mode = pr_res.get("execution_mode", sch_mode)
            if pr_ok:
                actions_taken.append(f"已完成 {proposal.get('layers', 4)} 层板布局布线与生产包刷新（模式：{pr_mode}）")
                summary_lines.append(
                    f"- 布局布线与生产包：执行通道 `{pr_mode}`，2D/3D 视图、BOM/CPL 与 Gerber 包已刷新"
                )
            else:
                summary_lines.append(f"- 布局布线阶段告警：{pr_res.get('error', '未知错误')}")
            _emit_custom(
                {
                    "type": "tool_end",
                    "call_id": step3_id,
                    "tool": "run_jlc_place_route_stage",
                    "label": pr_label,
                    "ok": pr_ok,
                    "summary": pr_res.get("message", "")[:90] if pr_ok else str(pr_res.get("error", "失败"))[:90],
                }
            )
        elif sch_ok:
            summary_lines.append(
                "- **分步门禁状态**：Stage A 原理图已落盘并完成 ERC/规范校验（`schematic_locked=False`），请引导用户在『原理图』视图审阅确认后点击「✅ 确认锁图并开始画 PCB」进入 Stage B 布局布线。"
            )

        return {
            "actions_taken": actions_taken,
            "had_hw_mutation": True,
            "pending_proposal": None,
            "build_summary": "\n".join(summary_lines),
        }

    def verify_drc_dfm_node(state: VirgilAgentState) -> Dict[str, Any]:
        step_id = f"verify_drc_{uuid.uuid4().hex[:6]}"
        _emit_custom({"type": "tool_start", "call_id": step_id, "tool": "verify_drc_dfm", "label": "执行 DRC 与 DFM 验收核查"})
        detail = get_project_details(project_dir)
        hw = detail.get("hardware") or {}
        drc = hw.get("drc") or {}
        if drc.get("violations_count") is None or drc.get("unconnected_count") is None:
            note = "缺少原生 DRC 检查结果，PCB 验收未完成。"
            _emit_custom({"type": "tool_end", "call_id": step_id, "tool": "verify_drc_dfm", "ok": False, "summary": note})
            return {"build_summary": (state.get("build_summary") or "") + "\n" + note}
        dfm = hw.get("jlc_dfm") or {}
        v_cnt = int(drc.get("violations_count", 0))
        u_cnt = int(drc.get("unconnected_count", 0))

        _emit_custom(
            {
                "type": "tool_end",
                "call_id": step_id,
                "tool": "verify_drc_dfm",
                "label": "执行 DRC 与 DFM 验收核查",
                "ok": (v_cnt == 0 and u_cnt == 0),
                "summary": f"DRC 违规 {v_cnt} · 未连接 {u_cnt} · 基础库 {dfm.get('basic_count', 0)} 项",
            }
        )

        # 将最新验收结果追加至 build_summary
        prev_sum = state.get("build_summary") or ""
        check_line = (
            f"- 最新物理 DRC：Violations=`{v_cnt}`，Unconnected=`{u_cnt}`\n"
            f"- 物料与 DFM：板框免费打板合规=`{dfm.get('free_tier_eligible')}`，"
            f"基础库 `{dfm.get('basic_count', 0)}` 项 / 扩展库 `{dfm.get('extended_count', 0)}` 项"
        )
        return {"build_summary": (prev_sum + "\n" + check_line).strip()}

    def auto_heal_node(state: VirgilAgentState) -> Dict[str, Any]:
        round_idx = int(state.get("drc_heal_round") or 0) + 1
        step_id = f"heal_drc_{uuid.uuid4().hex[:6]}"
        _emit_custom({"type": "tool_start", "call_id": step_id, "tool": "auto_heal_drc", "label": f"执行第 {round_idx} 轮 DRC 自愈修复"})
        eff_eda_heal = str(state.get("eda_mode") or "jlc").strip().lower()
        heal_eda = "kicad" if eff_eda_heal in ("kicad", "kicad_cli", "kicad10", "pcbnew") else "jlc"
        heal_res = auto_heal_pcb_drc(project_dir)
        render_project_2d_svg(project_dir, eda_mode=heal_eda)
        render_project_3d(project_dir, eda_mode=heal_eda)
        after = heal_res.get("after") or {}
        actions_taken = list(state.get("actions_taken") or [])
        actions_taken.append(
            f"第 {round_idx} 轮 DRC 自愈完成（Violations={after.get('violations_count', 0)}, Unconnected={after.get('unconnected_count', 0)}）"
        )
        _emit_custom(
            {
                "type": "tool_end",
                "call_id": step_id,
                "tool": "auto_heal_drc",
                "label": f"执行第 {round_idx} 轮 DRC 自愈修复",
                "ok": bool(heal_res.get("success")),
                "summary": f"修复后违规 {after.get('violations_count', 0)} · 未连接 {after.get('unconnected_count', 0)}",
            }
        )
        return {"drc_heal_round": round_idx, "actions_taken": actions_taken}

    def final_summary_node(state: VirgilAgentState) -> Dict[str, Any]:
        _emit_custom({"type": "phase", "label": "生成交付总结..."})
        summary_ctx = state.get("build_summary") or "工程变更已执行完成。"
        sys_msg = SystemMessage(
            content=(
                "你是Vulcan Studio 平台的 PCB 设计智能体「维吉尔 (Virgil)」。"
                "用户的 PCB 设计方案已经确认并执行完毕。请依据下方真实执行结果，用简洁、结构化的中文 Markdown 向用户汇报：\n"
                "1. 本次已完成的核心硬件变更与嘉立创落图/布线执行模式；\n"
                "2. DRC 物理验收与 DFM 物料状态（如有剩余未连接网络，明确提醒原因与后续建议）；\n"
                "3. 提醒用户可在右侧原理图/PCB 视图检查结果，或点击「撤销此次修改」一键回滚。"
            )
        )
        user_note = HumanMessage(content=f"【本次自动构建与验收真实结果】\n{summary_ctx}")
        resp = chat_model.invoke(
            [sys_msg, user_note],
            config={"callbacks": [billing_cb]} if billing_cb is not None else None,
        )
        return {"messages": [resp]}

    # ---- 条件路由函数 ----
    def route_after_classify(state: VirgilAgentState) -> str:
        return "casual_reply" if state.get("intent") == "casual" else "agent_reason"

    def route_after_reason(state: VirgilAgentState) -> str:
        msgs = state.get("messages") or []
        last_msg = msgs[-1] if msgs else None
        tcalls = getattr(last_msg, "tool_calls", None) or []
        if tcalls and int(state.get("step_count") or 0) < _resolve_max_tool_steps(model_meta):
            return "tool_executor"
        return END

    def route_after_tools(state: VirgilAgentState) -> str:
        if state.get("pending_proposal"):
            return "human_approval_gate"
        return "agent_reason"

    def route_after_approval(state: VirgilAgentState) -> str:
        st = state.get("approval_status")
        if st == "approved":
            return "apply_design_and_build"
        if st == "feedback":
            return "agent_reason"
        return END

    def route_after_verify(state: VirgilAgentState) -> str:
        detail = get_project_details(project_dir)
        drc = (detail.get("hardware") or {}).get("drc") or {}
        v_cnt = int(drc.get("violations_count", 0))
        u_cnt = int(drc.get("unconnected_count", 0))
        if (v_cnt > 0 or u_cnt > 0) and int(state.get("drc_heal_round") or 0) < MAX_DRC_HEAL_ROUNDS:
            return "auto_heal_node"
        return "final_summary"

    from core.copilot_run_control import controlled_node
    builder = StateGraph(VirgilAgentState)
    builder.add_node("classify_intent", controlled_node(classify_intent_node))
    builder.add_node("casual_reply", controlled_node(casual_reply_node))
    builder.add_node("agent_reason", controlled_node(agent_reason_node))
    builder.add_node("tool_executor", controlled_node(tool_executor_node))
    builder.add_node("human_approval_gate", controlled_node(human_approval_gate_node))
    builder.add_node("apply_design_and_build", controlled_node(apply_design_and_build_node))
    builder.add_node("verify_drc_dfm", controlled_node(verify_drc_dfm_node))
    builder.add_node("auto_heal_node", controlled_node(auto_heal_node))
    builder.add_node("final_summary", controlled_node(final_summary_node))

    builder.add_edge(START, "classify_intent")
    builder.add_conditional_edges("classify_intent", route_after_classify, {"casual_reply": "casual_reply", "agent_reason": "agent_reason"})
    builder.add_edge("casual_reply", END)
    builder.add_conditional_edges("agent_reason", route_after_reason, {"tool_executor": "tool_executor", END: END})
    builder.add_conditional_edges("tool_executor", route_after_tools, {"human_approval_gate": "human_approval_gate", "agent_reason": "agent_reason"})
    builder.add_conditional_edges(
        "human_approval_gate",
        route_after_approval,
        {"apply_design_and_build": "apply_design_and_build", "agent_reason": "agent_reason", END: END},
    )
    builder.add_edge("apply_design_and_build", "verify_drc_dfm")
    builder.add_conditional_edges("verify_drc_dfm", route_after_verify, {"auto_heal_node": "auto_heal_node", "final_summary": "final_summary"})
    builder.add_edge("auto_heal_node", "verify_drc_dfm")
    builder.add_edge("final_summary", END)

    return builder.compile(checkpointer=checkpointer)


def _run_graph_stream_core(
    project_dir: str,
    username: str,
    role: str,
    eda_mode: str,
    graph_input: Any,
    user_display_msg: Optional[str],
    override_config: Optional[Dict[str, Any]] = None,
    model_id: str = "",
    extra_tools: Optional[List[Any]] = None,
    extra_system_prompt: str = "",
    module: str = "pcb",
) -> Iterator[Dict[str, Any]]:
    """统一执行 LangGraph 启动或 Resume 流式事件分发、快照捕获与历史持久化。"""
    from core.copilot_engine import (
        COPILOT_PROMPT_VERSION,
        _capture_workspace_snapshot,
        _save_copilot_history,
        _save_snapshot_and_build_diff,
        get_copilot_history,
    )

    hist = get_copilot_history(project_dir)
    model_name = (override_config or {}).get("model_name", "")
    if user_display_msg is not None:
        hist[module].append(
            {
                "role": "user",
                "content": user_display_msg,
                "prompt_version": COPILOT_PROMPT_VERSION,
                "engine_type": "langgraph",
                "agent_id": "",
                "llm_model": model_name,
                "eda_mode": eda_mode,
                "timestamp": time.strftime("%H:%M:%S"),
            }
        )
        _save_copilot_history(project_dir, hist, username=username)

    # 必须在首轮 _save_copilot_history 初始化活跃会话 ID 之后再计算 thread_id，
    # 否则首轮挂起审批与 resume 阶段会因 active_session_id 从空变为新 ID 而命中不同 Checkpoint！
    thread_id = build_virgil_thread_id(username, project_dir, module=module)
    try:
        chat_model, model_meta, billing_cb = build_agent_chat_model(
            project_dir=project_dir,
            task_type=f"{module}_agent",
            override_config=override_config,
            model_id=model_id,
            username=username,
            role=role,
            user_prompt=user_display_msg or "",
            session_id=thread_id,
        )
    except QuotaExceededError as qe:
        yield {"type": "error", "error": str(qe), "error_code": "QUOTA_EXCEEDED", "status_code": 402}
        return
    except PlanUpgradeRequiredError as pe:
        yield {"type": "error", "error": str(pe), "error_code": "PLAN_UPGRADE_REQUIRED", "status_code": 403}
        return
    except Exception as exc:
        yield {"type": "error", "error": str(exc), "status_code": 500}
        return

    snap_before = _capture_workspace_snapshot(project_dir)
    run_config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 64}

    yield {"type": "phase", "label": "维吉尔思考中..."}

    think_filter = _StreamThinkFilter()
    reply_parts: List[str] = []
    tool_trace: List[Dict[str, Any]] = []
    trace_by_id: Dict[str, Dict[str, Any]] = {}
    pending_interrupt_payload: Optional[Dict[str, Any]] = None
    actions_taken: List[str] = []
    had_hw_mutation = False

    db_path = _checkpoint_db_path()
    try:
        with SqliteSaver.from_conn_string(db_path) as checkpointer:
            checkpointer.setup()
            graph = _compile_virgil_graph(
                checkpointer=checkpointer,
                project_dir=project_dir,
                username=username,
                role=role,
                chat_model=chat_model,
                model_meta=model_meta,
                billing_cb=billing_cb,
                extra_tools=extra_tools,
                extra_system_prompt=extra_system_prompt,
            )

            for mode, chunk in graph.stream(
                graph_input,
                config=run_config,
                stream_mode=["messages", "updates", "custom"],
            ):
                if mode == "custom" and isinstance(chunk, dict):
                    ctype = chunk.get("type")
                    if ctype == "tool_start":
                        if reply_parts and not "".join(reply_parts).endswith("\n"):
                            reply_parts.append("\n\n")
                            yield {"type": "delta", "content": "\n\n"}
                        rec = {
                            "call_id": chunk.get("call_id", ""),
                            "tool": chunk.get("tool", ""),
                            "label": chunk.get("label", ""),
                            "status": "running",
                            "summary": "",
                        }
                        tool_trace.append(rec)
                        trace_by_id[rec["call_id"]] = rec
                    elif ctype == "tool_end":
                        cid = chunk.get("call_id", "")
                        if cid in trace_by_id:
                            trace_by_id[cid]["status"] = "done" if chunk.get("ok", True) else "error"
                            trace_by_id[cid]["summary"] = chunk.get("summary", "")
                    yield chunk

                elif mode == "messages":
                    msg_chunk, meta_chunk = chunk
                    node_name = (meta_chunk or {}).get("langgraph_node", "")
                    if node_name not in ("casual_reply", "agent_reason", "final_summary"):
                        continue
                    if isinstance(msg_chunk, (AIMessageChunk, AIMessage)):
                        # 如果该 chunk 只携带 tool_call 片段且无正文，则跳过
                        text_piece = _extract_text_content(msg_chunk.content)
                        if text_piece:
                            clean = think_filter.feed(text_piece)
                            if clean:
                                reply_parts.append(clean)
                                yield {"type": "delta", "content": clean}

                elif mode == "updates" and isinstance(chunk, dict):
                    if "__interrupt__" in chunk:
                        intr_tuple = chunk["__interrupt__"]
                        if intr_tuple:
                            first_intr = intr_tuple[0]
                            val = getattr(first_intr, "value", first_intr)
                            if isinstance(val, dict):
                                pending_interrupt_payload = val
                    for node_k, node_val in chunk.items():
                        if not isinstance(node_val, dict):
                            continue
                        if isinstance(node_val.get("actions_taken"), list) and node_val["actions_taken"]:
                            actions_taken = list(node_val["actions_taken"])
                        if node_val.get("had_hw_mutation"):
                            had_hw_mutation = True
                        # 兼容非流式 FakeChatModel（未走 messages 模式直接返回完整 AIMessage 时补发 delta）
                        if node_k in ("casual_reply", "agent_reason", "final_summary", "human_approval_gate"):
                            for m in node_val.get("messages") or []:
                                if isinstance(m, AIMessage) and not getattr(m, "tool_calls", None):
                                    full_c = _extract_text_content(m.content).strip()
                                    if full_c and not reply_parts:
                                        reply_parts.append(full_c)
                                        yield {"type": "delta", "content": full_c}

            tail = think_filter.flush()
            if tail:
                reply_parts.append(tail)
                yield {"type": "delta", "content": tail}

    except QuotaExceededError as qe:
        yield {"type": "error", "error": str(qe), "error_code": "QUOTA_EXCEEDED", "status_code": 402}
        return
    except PlanUpgradeRequiredError as pe:
        yield {"type": "error", "error": str(pe), "error_code": "PLAN_UPGRADE_REQUIRED", "status_code": 403}
        return
    except Exception as exc:
        yield {"type": "error", "error": f"智能体执行异常：{exc}", "status_code": 500}
        return

    # 如果处于人工审批中断状态：暂不落盘普通完成消息，推送 approval_required 事件等待前端恢复
    if pending_interrupt_payload is not None:
        preamble = "".join(reply_parts).strip()
        yield {
            "type": "approval_required",
            "thread_id": thread_id,
            "proposal": pending_interrupt_payload,
            "preamble": preamble,
            "tool_trace": tool_trace,
        }
        return

    final_reply = "".join(reply_parts).strip()
    if not final_reply:
        final_reply = "已完成处理。"

    if had_hw_mutation:
        snap_after = _capture_workspace_snapshot(project_dir)
        snapshot_id, diff_text, changed_files = _save_snapshot_and_build_diff(
            project_dir, module, snap_before, snap_after, summary_title=(user_display_msg or "PCB 智能体方案")[:60]
        )
    else:
        snapshot_id, diff_text, changed_files = "", "", []

    token_usage_summary: Optional[Dict[str, Any]] = None
    if billing_cb is not None and hasattr(billing_cb, "get_turn_usage_summary") and getattr(billing_cb, "llm_calls", 0) > 0:
        token_usage_summary = billing_cb.get_turn_usage_summary()

    hist = get_copilot_history(project_dir)
    assistant_entry: Dict[str, Any] = {
        "role": "assistant",
        "content": final_reply,
        "module": module,
        "prompt_version": COPILOT_PROMPT_VERSION,
        "actions_taken": actions_taken,
        "tool_trace": tool_trace,
        "engine_type": "langgraph",
        "agent_id": "",
        "llm_model": model_name,
        "eda_mode": eda_mode,
        "snapshot_id": snapshot_id,
        "diff_text": diff_text,
        "changed_files": changed_files,
        "cli_log": "",
        "timestamp": time.strftime("%H:%M:%S"),
    }
    if token_usage_summary is not None:
        assistant_entry["token_usage"] = token_usage_summary
    hist[module].append(assistant_entry)
    _save_copilot_history(project_dir, hist, username=username)

    done_evt: Dict[str, Any] = {
        "type": "done",
        "success": True,
        "module": module,
        "reply": final_reply,
        "actions_taken": actions_taken,
        "tool_trace": tool_trace,
        "snapshot_id": snapshot_id,
        "diff_text": diff_text,
        "changed_files": changed_files,
        "history": hist[module],
    }
    if token_usage_summary is not None:
        done_evt["token_usage"] = token_usage_summary
    if had_hw_mutation:
        done_evt["detail"] = get_project_details(project_dir)
    yield done_evt


def stream_virgil_agent(
    project_dir: str,
    message: str,
    username: str = "admin",
    role: str = "user",
    eda_mode: str = "jlc",
    override_config: Optional[Dict[str, Any]] = None,
    model_id: str = "",
    extra_tools: Optional[List[Any]] = None,
    extra_system_prompt: str = "",
    module: str = "pcb",
) -> Iterator[Dict[str, Any]]:
    """启动新一轮 LangGraph 维吉尔智能体对话并流式产出 SSE 事件。"""
    user_msg = (message or "").strip()
    if not user_msg:
        yield {"type": "error", "error": "请输入对话指令或问题描述", "status_code": 400}
        return

    graph_input: Dict[str, Any] = {
        "messages": [HumanMessage(content=user_msg)],
        "project_dir": project_dir,
        "username": username,
        "role": role,
        "eda_mode": eda_mode,
    }
    yield from _run_graph_stream_core(
        project_dir=project_dir,
        username=username,
        role=role,
        eda_mode=eda_mode,
        module=module,
        graph_input=graph_input,
        user_display_msg=user_msg,
        override_config=override_config,
        model_id=model_id,
        extra_tools=extra_tools,
        extra_system_prompt=extra_system_prompt,
    )


def resume_virgil_agent(
    project_dir: str,
    approved: bool = False,
    cancelled: bool = False,
    feedback: str = "",
    username: str = "admin",
    role: str = "user",
    eda_mode: str = "jlc",
    override_config: Optional[Dict[str, Any]] = None,
    model_id: str = "",
    extra_tools: Optional[List[Any]] = None,
    extra_system_prompt: str = "",
    module: str = "pcb",
) -> Iterator[Dict[str, Any]]:
    """恢复处于人工审批挂起态的 LangGraph Checkpoint 并继续流式输出。"""
    decision = {
        "approved": bool(approved),
        "cancelled": bool(cancelled),
        "feedback": (feedback or "").strip(),
    }
    display_user: Optional[str] = None
    if not approved and not cancelled and decision["feedback"]:
        display_user = f"修改意见：{decision['feedback']}"

    yield from _run_graph_stream_core(
        project_dir=project_dir,
        username=username,
        role=role,
        eda_mode=eda_mode,
        module=module,
        graph_input=Command(resume=decision),
        user_display_msg=display_user,
        override_config=override_config,
        model_id=model_id,
        extra_tools=extra_tools,
        extra_system_prompt=extra_system_prompt,
    )


def get_pending_virgil_approval(project_dir: str, username: str = "admin", module: str = "pcb") -> Optional[Dict[str, Any]]:
    """检查当前用户与工程是否存在挂起待确认的 LangGraph HITL 提案（用于刷新页面恢复审批卡片）。"""
    db_path = _checkpoint_db_path()
    if not os.path.exists(db_path):
        return None
    thread_id = build_virgil_thread_id(username, project_dir, module=module)
    try:
        with SqliteSaver.from_conn_string(db_path) as checkpointer:
            checkpointer.setup()
            # 用与真实状态图同名的节点骨架读取 Checkpoint，确保可完整还原 pending interrupts
            sk = StateGraph(VirgilAgentState)
            for node_name in (
                "classify_intent",
                "casual_reply",
                "agent_reason",
                "tool_executor",
                "human_approval_gate",
                "apply_design_and_build",
                "verify_drc_dfm",
                "auto_heal_node",
                "final_summary",
            ):
                sk.add_node(node_name, lambda s: {})
            sk.add_edge(START, "classify_intent")
            sk.add_edge("classify_intent", END)
            g = sk.compile(checkpointer=checkpointer)
            snap = g.get_state({"configurable": {"thread_id": thread_id}})
            for task in getattr(snap, "tasks", None) or []:
                for intr in getattr(task, "interrupts", None) or []:
                    val = getattr(intr, "value", None)
                    if isinstance(val, dict):
                        return {"thread_id": thread_id, "proposal": val}
    except Exception:
        return None
    return None
