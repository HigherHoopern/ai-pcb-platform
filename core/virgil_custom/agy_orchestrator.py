#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定制版维吉尔本机 `agy` 订阅通道 6 道硬防线编排器 (Custom Edition `agy` Orchestrator)

架构原则（零侵入标准版/专业版，完全不修改 `core/antigravity_virgil.py` 与 `tier_model_configs`）：
  1. 外层硬门禁（Python 强控，不可被模型绕过）：
     - 防线 0：首次整板设计请求先 0-LLM 扫描目录 PDF 生成 01~05《硬件规格确认单》并暂停等待用户确认；
       用户点击「确认，按推荐开画」或微调 Q01~Q05 后，立即冻结 `hardware/requirement_spec.json` 并启动 6 道防线设计。
  2. 执行层使用后台选定的本机订阅 CLI，
     使用完全独立的会话索引文件 `docs/virgil_custom_agy_sessions.json`（绝不与专业版 `docs/agy_sessions.json` 冲突），
     支持多轮售后精修 `--resume` 续聊与新会话自动隔离。
  3. 强制贯穿防线 1~5：
     - 防线 1：芯片手册 `ChipPinContract` 强契约抽取与全局 SQLite 缓存
     - 防线 2：黄金积木装配 / 复杂多芯片板批处理 IR 综合（规范封装名，严禁模糊 `SMD`/`插件`）
     - 防线 3：R01~R10 确定性电气语义审计硬门禁（0 P0）
     - 防线 4：零历史隔离 `agy` 独立对抗 Critic 审校（对照 01~05 冻结规格核查覆盖率，0 P0）
     - 防线 5：官方嘉立创/KiCad 落图布线 + 强制 3D/2D 视觉复核与 DRC 清理 + 可选 C 固件 GCC 0-Error 编译验真
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from typing import Any, Dict, Iterator, List, Optional

from core.antigravity_virgil import (
    _build_agy_command,
    _build_agy_env,
    _format_agy_tool_cli_start,
    _format_agy_tool_label,
    _hw_workspace_fingerprint,
    _summarize_agy_tool_result,
    _truncate_cli_output,
    probe_antigravity_cli,
)
from core.billing_engine import format_token_count
from core.jlc_eda_cli import get_project_eda_engine, normalize_eda_engine, probe_local_kicad_cli, probe_local_lceda_cli
from core.project_manager import get_project_details
from core.virgil_custom.codex_subscription import subscription_binary, subscription_command, subscription_env, subscription_event
from core.virgil_custom.config import get_custom_model_route
from core.virgil_custom.agy_llm import invoke_custom_structured_json, resolve_custom_agy_model
from core.virgil_custom.engineering_lessons import format_lessons_for_prompt
from core.virgil_custom.requirement_spec import (
    draft_four_part_requirement_spec,
    freeze_requirement_spec,
    get_requirement_spec_gate_status,
    load_requirement_spec,
    render_requirement_spec_markdown,
)

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILLS_DIR = os.path.join(PLATFORM_ROOT, "skills")


def _custom_agy_session_file(project_dir: str, channel: str) -> str:
    name = "virgil_custom_codex_sessions.json" if channel == "codex_gpt" else "virgil_custom_agy_sessions.json"
    return os.path.join(project_dir, "docs", name)


def _custom_session_slot_key(project_dir: str, username: str, eda_mode: str, module: str = "pcb") -> str:
    norm_u = (username or "admin").strip().lower()
    norm_m = "firmware" if str(module or "pcb").strip().lower() == "firmware" else "pcb"
    norm_e = normalize_eda_engine(eda_mode, default="jlc")
    sid = "default"
    try:
        from core.copilot_engine import get_active_copilot_session_id

        sid = get_active_copilot_session_id(project_dir, username=norm_u) or "default"
    except Exception:
        sid = "default"
    if norm_m == "firmware":
        return f"{norm_u}:{sid}:firmware"
    return f"{norm_u}:{sid}:{norm_e}"


def _load_custom_agy_conv_id(project_dir: str, username: str, eda_mode: str, module: str = "pcb", channel: str = "agy_cli") -> str:
    sf = _custom_agy_session_file(project_dir, channel)
    if not os.path.isfile(sf):
        return ""
    try:
        with open(sf, "r", encoding="utf-8") as f:
            data = json.load(f)
        key = _custom_session_slot_key(project_dir, username, eda_mode, module=module)
        rec = data.get(key) if isinstance(data, dict) else None
        if isinstance(rec, dict):
            return str(rec.get("conversation_id") or "").strip()
    except Exception:
        pass
    return ""


def _save_custom_agy_conv_id(project_dir: str, username: str, eda_mode: str, conv_id: str, module: str = "pcb", channel: str = "agy_cli") -> None:
    if not conv_id:
        return
    sf = _custom_agy_session_file(project_dir, channel)
    os.makedirs(os.path.dirname(sf), exist_ok=True)
    data: Dict[str, Any] = {}
    if os.path.isfile(sf):
        try:
            with open(sf, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    key = _custom_session_slot_key(project_dir, username, eda_mode, module=module)
    data[key] = {
        "conversation_id": conv_id,
        "eda_mode": normalize_eda_engine(eda_mode, default="jlc"),
        "module": "firmware" if str(module or "pcb").strip().lower() == "firmware" else "pcb",
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(sf, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _clear_custom_agy_conv_id(project_dir: str, username: str, eda_mode: str, module: str = "pcb", channel: str = "agy_cli") -> None:
    sf = _custom_agy_session_file(project_dir, channel)
    if not os.path.isfile(sf):
        return
    try:
        with open(sf, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.pop(_custom_session_slot_key(project_dir, username, eda_mode, module=module), None)
            with open(sf, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _is_casual_or_readonly_query(msg: str) -> bool:
    s = (msg or "").strip()
    if not s:
        return True
    if len(s) <= 12 and re.match(r"^(你好|您好|hi|hello|在吗|测试|收到|好的|谢谢|ok)[!！。？?]*$", s, re.I):
        return True
    if re.search(r"不要修改文件|不用改文件|先不用画图|只回答|仅回答|简短回复|查询一下|有哪些文件|什么状态", s):
        return True
    return False


def _is_draft_confirmation_msg(msg: str) -> bool:
    s = (msg or "").strip()
    if not s:
        return False
    return bool(
        re.search(
            r"确认|同意|按推荐|冻结|开画|可以|没问题|就这样|开始设计|Q0[1-5]|其余确认|改[成为]|仅交付硬件",
            s,
            re.I,
        )
    )


def _has_custom_modifications_in_confirm(msg: str) -> bool:
    s = (msg or "").strip()
    # 纯“确认，按推荐开画”不含具体改动数字/Qxx 覆盖项
    if re.search(r"Q0[1-5]\s*(?:改|为|:|：)|改成|改为|换成|不要写固件|仅交付硬件|2\s*层|3S1P|65W|\d+\s*[x×*]\s*\d+", s, re.I):
        return True
    return False


def _parse_user_spec_tweaks_with_agy(project_dir: str, user_msg: str) -> Dict[str, Any]:
    """当用户在确认规格单时附带了局部修改意见，用快速隔离 agy 抽取出结构化 answers 覆盖映射。"""
    spec = load_requirement_spec(project_dir)
    if spec is None:
        return {}
    q_lines = "\n".join(
        f"- {q.id} (第{q.section}节): {q.question} | 推荐={q.recommended}"
        for q in spec.open_questions
    )
    prompt = (
        "你是需求规格解析助手。请把用户对《硬件规格确认单》的修改意见解析为 JSON 对象。\n"
        "禁止修改任何文件，仅输出纯 JSON，格式如下：\n"
        '{"answers": {"Q01": "用户改后的明确内容"}, "sec04_layout_routing": {"layers": 4, "board_size_mm": "85x50mm"}}\n'
        "说明：仅包含用户明确修改的字段/题号，未提及的题号留空（系统将自动采用推荐默认值）。\n\n"
        f"## 当前待确认题号\n{q_lines}\n\n"
        f"## 用户回复原文\n{user_msg}\n"
    )
    res = invoke_custom_structured_json(prompt=prompt, project_dir=project_dir, role="fast", thinking_level="low", timeout_sec=60)
    if res.get("success") and isinstance(res.get("parsed"), dict):
        return res["parsed"]
    return {}


def _list_docs_summary(project_dir: str) -> str:
    req_dir = os.path.join(project_dir, "docs", "requirements")
    if not os.path.isdir(req_dir):
        return "（无 docs/requirements 参考资料）"
    items: List[str] = []
    for root, _, fns in os.walk(req_dir):
        for fn in sorted(fns):
            if fn.startswith("."):
                continue
            items.append(fn)
    return "、".join(items[:20]) if items else "（无 docs/requirements 参考资料）"


def _detect_stale_3d_artifacts(project_dir: str) -> List[str]:
    """检测最新 PCB 源码（.epcb2 / .kicad_pcb）修改后，3D 正反图或 GLB 是否未同步刷新（滞后 >15s）。
    若当前工程尚处于 Stage A 原理图审阅待锁图阶段（尚未执行过 Stage B PCB 布局布线），则不误报缺失 3D 产物。
    """
    import glob
    from core.jlc_eda_cli import get_project_workflow_state

    out_dir = os.path.join(project_dir, "hardware", "out")
    checks = [
        ("render_3d_top.png", os.path.join(out_dir, "render_3d_top.png")),
        ("render_3d_bottom.png", os.path.join(out_dir, "render_3d_bottom.png")),
        ("model_3d/board.glb", os.path.join(out_dir, "model_3d", "board.glb")),
    ]
    wf = get_project_workflow_state(project_dir)
    if (
        wf.get("stage") == "schematic_generated"
        and not wf.get("schematic_locked")
        and not wf.get("pcb_routed")
        and not any(os.path.isfile(fp) for _, fp in checks)
    ):
        return []

    pcb_files = (
        glob.glob(os.path.join(project_dir, "hardware", "jlc_eda", "**", "*.epcb2"), recursive=True)
        + glob.glob(os.path.join(project_dir, "hardware", "*.kicad_pcb"))
    )
    if not pcb_files:
        return []
    latest_pcb_mtime = max(os.path.getmtime(p) for p in pcb_files if os.path.isfile(p))
    stale: List[str] = []
    for label, fp in checks:
        if not os.path.isfile(fp):
            stale.append(f"{label}（缺失）")
        elif latest_pcb_mtime - os.path.getmtime(fp) > 15.0:
            stale.append(f"{label}（早于最新 PCB）")
    return stale


def _build_custom_6defense_agy_prompt(
    project_dir: str,
    user_msg: str,
    eda_mode: str,
    is_resume: bool = False,
    stage_intent: str = "all",
) -> str:
    from core.jlc_eda_cli import format_stage_gate_directive_for_prompt

    norm_eda = normalize_eda_engine(eda_mode, default="jlc")
    venv_py = os.path.join(PLATFORM_ROOT, ".venv", "bin", "python")
    py_bin = venv_py if os.path.isfile(venv_py) else "python3"
    spec_obj = load_requirement_spec(project_dir)
    frozen_md = render_requirement_spec_markdown(spec_obj) if spec_obj is not None else "（暂无冻结规格书，按用户指令执行）"
    kb_stage = "schematic" if stage_intent == "schematic_only" else ("pcb" if stage_intent == "unlock_and_run_pcb" else "all")
    lessons_md = format_lessons_for_prompt(
        f"{user_msg}\n{frozen_md}",
        project_dir=project_dir,
        stage=kb_stage,
        compact=is_resume,
    )
    lessons_block = f"\n{lessons_md}\n\n" if lessons_md else "\n"
    stage_gate_block = format_stage_gate_directive_for_prompt(stage_intent, eda_mode=norm_eda)

    if is_resume:
        return (
            f"【Vulcan Studio 定制版维吉尔 · 续聊多轮修改 | EDA: {'KiCad 10' if norm_eda == 'kicad' else '嘉立创专业版'}】\n"
            f"{stage_gate_block}"
            f"- 若涉及电压/功率/芯片/尺寸等规格变更，同步更新 `hardware/requirement_spec.json`；\n"
            f"- 若用户提出可复用的通用硬件设计经验（如封装选型、热/EMI 规范），可调用 `core.virgil_custom.engineering_lessons.record_engineering_lesson(...)` 永久沉淀进经验库；\n"
            f"- 修改原理图 IR 后必须重新通过 `core.virgil_custom.electrical_linter.lint_project_schematic` (R01~R20, 0 P0，含降额/多地域汇接/DFT/Layout 批注) + `core.virgil_custom.schematic_critic.run_independent_schematic_critic` (0 P0) + `core.schematic_spec_auditor.audit_project_schematic_spec` (SCH-P0=0)；\n"
            f"- 修改 PCB（仅在原理图已确认锁定后执行！）必须同时通过官方 DRC 与 `core.pcb_spec_auditor.audit_project_pcb_spec(project_dir)` (0 P0 规范红线)，遇复杂接口细则/示意图可调 `core.design_spec_engine.lookup_design_spec(query, include_diagrams=True)`；\n"
            f"- **软硬件分离铁律**：当前处于【硬件与 PCB 设计模式】，仅同步 `spec.json` / `pinout.json` / `bsp_pinout.h` 引脚头文件，**严禁在 PCB 回合自动编写或编译 `firmware/` 下的嵌入式 C 驱动与业务代码**（C 固件由用户确认硬件后在侧边栏「固件设计」独立完成）。\n"
            f"- **Specctra DSN 保护内层地平面铁律**：实测 Freerouting v2.6 中对 `Inner1` 写 `(keepout)` 或 `(wire_keepout)` 都会封死穿层通孔导致打出 0 颗过孔与数百条未连接网络，保护 L2 完整地平面必须用 `(layer Inner1 (type power))` + `(plane \"GND\" (polygon Inner1 ...))`；背面器件须避让正面通孔接插件（如 Type-C 壳脚/定位柱）。\n"
            f"{lessons_block}"
            f"用户新指令：\n{user_msg}"
        )

    docs_str = _list_docs_summary(project_dir)
    if norm_eda == "kicad":
        k_probe = probe_local_kicad_cli()
        eda_block = (
            f"- **目标 EDA 模式**：**KiCad 10 原生工具链**（`kicad-cli` {k_probe.get('version', '10')} + `pcbnew` + Freerouting v2.6）。**严禁调用 `lceda-pro` 或生成 `.eprj3`**。\n"
            "- Stage A 原生原理图 + ERC + 原理图规范审计：`core.jlc_eda_cli.run_kicad_schematic_stage(project_dir, preserve_custom_ir=True)` + `core.schematic_spec_auditor.audit_project_schematic_spec(project_dir)`\n"
            "- Stage B（须待用户审阅确认锁定原理图后执行！）原生 PCB + 布局 + Freerouting v2.6 + DRC + 2D/3D/生产包：`core.jlc_eda_cli.run_kicad_place_route_stage(project_dir, layers=..., stackup_code=...)`\n"
        )
    else:
        j_probe = probe_local_lceda_cli()
        eda_block = (
            f"- **目标 EDA 模式**：**嘉立创 EDA 专业版 V4.1+ 原生 CLI (`lceda-pro`) 直驱 `.eprj3` 工程**（{j_probe.get('hint', '')}）。**严禁生成 `.kicad_sch`/`.kicad_pcb` 或调用 `kicad-cli`**。\n"
            "- Stage A 原生原理图 + ERC + SVG + 原理图规范审计：`core.jlc_eda_cli.run_jlc_schematic_stage(project_dir, preserve_custom_ir=True)` + `core.schematic_spec_auditor.audit_project_schematic_spec(project_dir)`\n"
            "- Stage B（须待用户审阅确认锁定原理图后执行！）原生 PCB 叠层/板框/分区布局 + Freerouting v2.6 + 原生 DRC + Gerber/BOM/CPL/2D/3D：`core.jlc_eda_cli.run_jlc_place_route_stage(project_dir, layers=..., stackup_code=..., preserve_existing_placement=False, auto_lock_schematic_if_ready=True, eda_mode='jlc')`\n"
            "- **嘉立创原生视觉与 DRC 强制纠偏铁律**：Stage B 完成后必须检查 `hardware/out/drc.json` 并用 `read_file` 目视检查 `hardware/out/render_3d_top.png` 与 `render_2d_pcb.svg`！若发现**板框与器件上下/左右错位（所有器件飘在板框外）、母座重叠、或 DRC 违规/未连接过多**，必须调用 `core.jlc_eda_cli.query_local_lceda_doc(...)` + `core.jlc_eda_cli.invoke_local_lceda_cli(...)` 核查板框轮廓与器件坐标象限，修正板框/摆位并重跑 Freerouting + 重新导出 3D/2D/DRC/生产包，切勿交出板框错位或大量违规的半成品！\n"
        )

    return (
        "你是「Vulcan Studio 定制版维吉尔（6 道硬防线高一次成功率架构 · 本机 `agy` 订阅通道）」首席硬件架构师。\n"
        f"- **工程根目录 (CWD)**：`{project_dir}`（严禁修改此目录之外的平台源码 `{PLATFORM_ROOT}`！）\n"
        f"- **参考资料 (`docs/requirements/`)**：{docs_str}\n"
        f"{eda_block}"
        f"- **平台 Python 调用约定**：统一使用 `PYTHONPATH=\"{PLATFORM_ROOT}\" \"{py_bin}\" ...`\n"
        f"{stage_gate_block}\n"
        "## 已冻结【防线 0】五段式硬件与固件规格书（`hardware/requirement_spec.json` · 必须 100% 兑现）\n"
        f"{frozen_md}\n"
        f"{lessons_block}"
        "## 定制版【防线 1 ~ 防线 5】强制工程流水线（严格遵循「先确认原理图、再画 PCB 版图」分步闭环）\n"
        "1. **防线 1 · 芯片手册 PinMap 强契约（绝不背引脚）**：\n"
        "   - 对全部核心芯片调用 `core.virgil_custom.datasheet_contract.extract_chip_pin_contract(project_dir, part_number=...)`（命中全局缓存 0 耗时，未命中则自动渲染关键页并视觉抽取入库）；\n"
        "   - 对工程目录中的官方 EVB 原理图 / 彩屏转接板 PDF，调用 `core.pcb_agent_tools.render_pdf_pages_to_png(..., dpi=200)` 后用 `read_file` 视觉精读，逐引脚核对拓扑、阻容耐压与保护电路。\n"
        "2. **防线 2 · 黄金积木 / 批处理工程级 Schematic IR 综合（遵循 SCH-STD-01~12 原理图标准）**：\n"
        "   - 中小规模板卡（≤35 器件）优先调用 `core.virgil_custom.golden_blocks.assemble_golden_blocks(...)`；\n"
        "   - 多芯片复杂量产板（>35 器件）编写 `hardware/build_custom_ir.py` 批量调用 `core.jlc_eda_cli.search_lcsc_devices_live(...)` 核实真实 LCSC 编号（优先 Basic 基础库），调用 `core.schematic_ir.build_custom_schematic_ir(...)` + `core.project_manager.save_project_ssot(project_dir, spec, pinout)` 写出完整量产级 `hardware/schematic_ir.json`（自动附带 `layout_directives`）。\n"
        "   - **封装命名、工业降额与多地域汇接铁律**：每颗器件的 `package` 必须填写规范物理封装名（如 `TYPE-C-16P`、`USB-A-5P`、`FPC-24P-0.5mm`、`QFN-60-7x7`、`QFN-40-5x5`、`QFN-32-4x4`、`PDFN3333`、`DFN3x3-8`、`SOIC-8-208mil`、`0603`、`0805`、`2512`），**严禁写模糊的 `SMD` 或 `插件`**；MLCC 耐压 ≥1.5× 工作电压（禁 Y5V），电阻功率 ≤50% 额定值，异名地 (`AGND/PGND/GND`) 显式单点汇接，MCU 引出 `SWD/UART` 烧录测试点；紧凑板优先 `PDFN3333` / 双管合封，Buck 开关管栅极串联 `0Ω~4.7Ω` $R_G$ 并在 `SW` 预留 RC Snubber！\n"
        "3. **防线 3 · 20 条确定性电气语义、降额与原理图规范审计（0-P0 硬门禁，R01~R20）**：\n"
        "   - 运行 `core.virgil_custom.electrical_linter.lint_project_schematic(project_dir)`。\n"
        "   - **只要 `p0_count > 0`，严禁落图！** 对 `R11~R20` 告警也须优先消解。\n"
        "4. **防线 4 · 零历史独立对抗 Critic 审校（0-P0 硬门禁）**：\n"
        "   - Linter 通过后，运行 `core.virgil_custom.schematic_critic.run_independent_schematic_critic(project_dir)`。\n"
        "   - **若 Critic 返回 `pass_gate=False` 或任意 `P0`，必须修改原理图 IR，重跑 Linter + Critic 直至双双 0 P0 通过！**\n"
        "5. **防线 5 · 分步 Stage A（原理图落图与锁图确认）➔ Stage B（PCB 布局布线与 3D/DRC 验收）**：\n"
        "   - **当处于 Stage A（`VULCAN_STAGE_GATE=schematic_only`）时**：仅执行 Stage A 原理图落图 + 原生 ERC（0 Error）+ `core.schematic_spec_auditor.audit_project_schematic_spec(project_dir)`（0 P0，严禁四线十字交叉节点与标题栏压占），**严禁在本回合执行 Stage B PCB 布局布线**！完成后请用户在『原理图』画布审阅确认并点击「✅ 确认锁图并开始画 PCB」。\n"
        "   - **当用户已确认锁定原理图进入 Stage B 时**：执行 Stage B 4/2/6 层叠层布局（落实 Buck 功率热回路最小化、SW 铜皮最小化、Drain 散热过孔阵、热源隔离及 L2 完整 GND 屏蔽平面；Specctra DSN 保护内层地必须用 `(layer Inner1 (type power))` + `(plane \"GND\" ...)`，严禁 `(keepout)`）+ Freerouting v2.6 + 原生 DRC + `core.pcb_spec_auditor.audit_project_pcb_spec(project_dir)`（0 P0）+ `read_file` 复核 `render_3d_top.png`/`render_3d_bottom.png` + 生产包导出。\n"
        "   - **【软硬件流程分离铁律】**：严禁在硬件/PCB 流程中编写或编译 `firmware/*.c` 嵌入式业务代码！\n"
        "6. **汇报规范**：全程使用简体中文 Markdown 汇报各道防线真实实测指标与文件路径；Stage A 结束时引导用户审阅锁定原理图以启动画 PCB，Stage B 结束时提醒用户可切至左侧边栏『固件设计』开发嵌入式 C 程序。\n\n"
        f"---\n## 用户指令\n{user_msg}"
    )


def _fw_workspace_fingerprint(project_dir: str) -> str:
    """计算 firmware/ 目录内源码与编译产物的轻量指纹，用于判定固件变更与快照刷新。"""
    fw_dir = os.path.join(project_dir, "firmware")
    if not os.path.isdir(fw_dir):
        return ""
    entries: List[str] = []
    for root, dirs, fns in os.walk(fw_dir):
        dirs[:] = sorted(d for d in dirs if d not in (".pio", "__pycache__"))
        for fn in sorted(fns):
            if fn.endswith((".c", ".h", ".s", ".S", ".ld", ".ini", ".elf", ".hex", ".bin")) or fn == "Makefile":
                fp = os.path.join(root, fn)
                try:
                    st = os.stat(fp)
                    rel = os.path.relpath(fp, fw_dir)
                    entries.append(f"{rel}:{st.st_size}:{int(st.st_mtime_ns)}")
                except OSError:
                    continue
    return "|".join(entries)


def _build_custom_firmware_agy_prompt(
    project_dir: str,
    user_msg: str,
    active_file_path: str = "",
    is_resume: bool = False,
) -> str:
    venv_py = os.path.join(PLATFORM_ROOT, ".venv", "bin", "python")
    py_bin = venv_py if os.path.isfile(venv_py) else "python3"
    fw_skill = os.path.join(SKILLS_DIR, "stm32-hal-ll-driver-expert", "SKILL.md")

    if is_resume:
        active_hint = f"- 当前编辑器打开文件：`{active_file_path}`\n" if active_file_path else ""
        return (
            "【TurboPCB 定制版维吉尔 · 嵌入式 C 固件工作台续聊】\n"
            f"{active_hint}"
            "- 修改固件后必须运行 `compile_firmware_to_elf(project_dir)` 检查 `diagnostics.errors` / `diagnostics.warnings`，修至 0 Error / 0 Warning 再汇报；\n"
            "- 若用户请求烧录/擦除芯片，必须先征得用户明确确认后才可在 `core.pyocd_debugger` 中传 `confirm=True`；\n"
            "- 严禁修改 `hardware/` 下的 PCB/原理图文件。\n\n"
            f"用户新指令：\n{user_msg}"
        )

    mcu_summary = "未指定（请读取 spec.json）"
    spec_path = os.path.join(project_dir, "spec.json")
    if os.path.isfile(spec_path):
        try:
            with open(spec_path, "r", encoding="utf-8", errors="ignore") as f:
                spec_d = json.load(f)
            mcu_obj = spec_d.get("mcu") or {}
            mcu_summary = f"{mcu_obj.get('model') or mcu_obj.get('family') or '未知'} ({mcu_obj.get('package') or '默认封装'})"
        except Exception:
            pass

    fw_dir = os.path.join(project_dir, "firmware")
    fw_files: List[str] = []
    if os.path.isdir(fw_dir):
        for root, dirs, fns in os.walk(fw_dir):
            dirs[:] = sorted(d for d in dirs if d not in ("build", ".pio", "__pycache__"))
            for fn in sorted(fns):
                fw_files.append(os.path.relpath(os.path.join(root, fn), project_dir).replace("\\", "/"))
    fw_tree_str = "、".join(fw_files[:30]) if fw_files else "（尚无固件源码，可调用 generate_firmware_scaffold 生成）"
    active_line = f"- **当前编辑器打开文件**：`{active_file_path}`\n" if active_file_path else ""

    return (
        "你是「TurboPCB 定制版维吉尔 · 嵌入式 C 固件与硬件在环调试架构师（本机 `agy` 订阅通道）」。\n"
        f"- **工程根目录 (CWD)**：`{project_dir}`（严禁修改此目录之外的平台源码 `{PLATFORM_ROOT}`！）\n"
        f"- **目标 MCU**：{mcu_summary}\n"
        f"- **现有固件文件**：{fw_tree_str}\n"
        f"{active_line}"
        f"- **固件编码技能参考**：`{fw_skill}`\n"
        f"- **平台 Python 调用约定**：统一使用 `PYTHONPATH=\"{PLATFORM_ROOT}\" \"{py_bin}\" ...`\n\n"
        "## 定制版嵌入式 C 固件工作台 5 条硬铁律\n"
        "1. **SSOT 已确认硬件强绑定（绝不猜引脚、绝不漏外设）**：\n"
        "   - 动笔前先完整读取已确认的硬件事实源：`spec.json`、`pinout.json`、`hardware/requirement_spec.json`、`hardware/schematic_ir.json`（核实板上全部外挂芯片型号、I2C/SPI/UART/ADC/PWM 连接拓扑与参考手册 `docs/requirements/`）以及 `firmware/Drivers/bsp_pinout.h`（若头文件缺失或滞后，先运行 `core.project_manager.sync_project_bsp_header(project_dir)`；若尚无固件工程骨架，先运行 `core.scaffold_generator.generate_firmware_scaffold(project_dir)`）。\n"
        "   - 所有 GPIO 端口、I2C/SPI/UART/ADC/PWM 通道与电平极性必须 100% 严格对齐 `bsp_pinout.h` 宏定义。\n"
        "2. **嵌入式 C99 工程规范**：\n"
        "   - 遵循 `stm32-hal-ll-driver-expert` 规范：纯 C99、`-Wall -Wextra` 零告警、外设寄存器与中断共享状态使用 `volatile`、ISR 短小无阻塞、禁止裸机动态 `malloc`、防除零与数组越界。\n"
        "3. **结构化编译诊断闭环（0 Error / 0 Warning）**：\n"
        "   - 每次修改 `.c/.h/.s/.ld` 后，必须调用 `core.scaffold_generator.compile_firmware_to_elf(project_dir)`（或 `core.pio_engine.build_with_platformio_or_gcc(project_dir)`）执行真实 ARM-GCC 编译链接。\n"
        "   - 检查返回结果中的 `diagnostics.errors`、`diagnostics.warnings`（含精准 `file:line:col` 与中文根因建议）与 `memory_usage`（Flash/SRAM 占用），逐条修复直至 **0 Error / 0 Warning**。\n"
        "4. **跨平台 pyOCD 烧录与在线硬件调试安全门禁**：\n"
        "   - 硬件探针检测：`core.pyocd_debugger.pyocd_doctor(project_dir)`\n"
        "   - 烧录 / 擦除：`core.pyocd_debugger.pyocd_flash_firmware(project_dir, ..., confirm=...)` / `pyocd_erase_flash(...)`——**严禁在未获用户明确确认前传 `confirm=True`！**\n"
        "   - 在线调试（SWD 停机/单步/寄存器/内存/断点/SEGGER RTT）：`core.pyocd_debugger.pyocd_debug_action(project_dir, action=...)`\n"
        "5. **工作区范围隔离**：\n"
        "   - 本工作台专注于 `firmware/` 目录固件设计与调试，**严禁擅自修改 `hardware/` 下的原理图、PCB 或 BOM 文件**；若排查发现硬件引脚或电路缺陷，请在汇报中清晰指出供用户切回 PCB 画布修改。\n"
        "   - 全程使用简体中文简洁汇报：修改的文件清单、ARM-GCC 编译诊断结果（Error/Warning 数）、Flash/SRAM 占用与下一步建议。\n\n"
        f"---\n## 用户指令\n{user_msg}"
    )


def stream_custom_virgil_agy(
    project_dir: str,
    message: str,
    username: str = "admin",
    role: str = "admin",
    eda_mode: Optional[str] = None,
    module: str = "pcb",
    active_file_path: str = "",
    channel: str = "agy_cli",
) -> Iterator[Dict[str, Any]]:
    """定制版维吉尔（本机 `agy` 订阅通道 · 支持 PCB 6 道硬防线 & 嵌入式固件工作台）SSE 真流式主入口。"""
    from core.copilot_engine import (
        COPILOT_PROMPT_VERSION,
        _capture_workspace_snapshot,
        _save_copilot_history,
        _save_snapshot_and_build_diff,
        get_copilot_history,
    )

    user_msg = (message or "").strip()
    if not user_msg:
        yield {"type": "error", "error": "请输入对话指令或设计需求", "status_code": 400}
        return

    codex = channel == "codex_gpt"
    route = get_custom_model_route()
    cli_label = "codex-gpt" if codex else "agy"
    engine_id = "virgil_custom_codex" if codex else "virgil_custom_agy"
    exe = subscription_binary() if codex else probe_antigravity_cli(refresh=False).get("path")
    if not exe:
        yield {"type": "error", "error": f"未检测到本机 {cli_label} 订阅通道", "status_code": 503}
        return

    norm_module = "firmware" if str(module or "pcb").strip().lower() == "firmware" else "pcb"
    is_fw_mode = norm_module == "firmware"
    norm_eda = normalize_eda_engine(get_project_eda_engine(project_dir, eda_mode), default="jlc")
    agy_model = route["model_name"] if codex else resolve_custom_agy_model(role="assembler")

    snap_before = _capture_workspace_snapshot(project_dir)
    fp_before = _fw_workspace_fingerprint(project_dir) if is_fw_mode else _hw_workspace_fingerprint(project_dir)
    t0 = time.time()

    # 记录用户消息至 copilot_history（统一时间线存储，标记 module 以便区分硬件/固件对话）
    hist = get_copilot_history(project_dir)
    hist["pcb"].append(
        {
            "role": "user",
            "content": user_msg,
            "module": norm_module,
            "prompt_version": COPILOT_PROMPT_VERSION,
            "engine_type": engine_id,
            "agent_id": "virgil_custom",
            "llm_model": agy_model,
            "eda_mode": norm_eda,
            "timestamp": time.strftime("%H:%M:%S"),
        }
    )
    _save_copilot_history(project_dir, hist, username=username)

    if is_fw_mode:
        yield {"type": "phase", "label": f"定制版维吉尔·固件工作台就绪 (本机 {cli_label} 订阅 · {agy_model} · GCC/pyOCD)..."}
    else:
        yield {"type": "phase", "label": f"定制版维吉尔就绪 (本机 {cli_label} 订阅 · {agy_model} · 6 道防线)..."}

    tool_trace: List[Dict[str, Any]] = []
    actions_taken: List[str] = []
    had_hw_mutation = False

    # =========================================================================
    # 外层硬控【防线 0】：仅 PCB 模式启用五段式《硬件规格确认单》拦截与冻结门禁
    # =========================================================================
    if not is_fw_mode:
        gate = get_requirement_spec_gate_status(project_dir)
        has_existing_ir = os.path.isfile(os.path.join(project_dir, "hardware", "schematic_ir.json"))
        is_casual = _is_casual_or_readonly_query(user_msg)

        # Case A: 当前存在未确认的 draft 规格单，且用户回复了确认/微调 -> 立即冻结并无缝进入 6 道防线执行
        if gate.get("exists") and not gate.get("confirmed") and _is_draft_confirmation_msg(user_msg):
            call_id = f"custom_def0_freeze_{uuid.uuid4().hex[:6]}"
            yield {
                "type": "tool_start",
                "call_id": call_id,
                "tool": "custom_freeze_requirement_spec",
                "label": "定制版防线 0 · 冻结五段式硬件与固件规格书 (01~05)",
            }
            updates: Dict[str, Any] = {}
            if _has_custom_modifications_in_confirm(user_msg):
                yield {"type": "phase", "label": "防线 0 · 正在解析您的规格微调项并写入冻结契约..."}
                updates = _parse_user_spec_tweaks_with_agy(project_dir, user_msg)
            freeze_res = freeze_requirement_spec(
                project_dir=project_dir,
                updates=updates,
                accept_recommendations=True,
                user_confirmation_note=user_msg,
            )
            ok_f = bool(freeze_res.get("success"))
            summary_f = f"已冻结 v{freeze_res.get('version', 2)}（01~05 全项锁定）" if ok_f else str(freeze_res.get("error", "失败"))
            tool_trace.append({
                "call_id": call_id,
                "tool": "custom_freeze_requirement_spec",
                "label": "定制版防线 0 · 冻结五段式硬件与固件规格书 (01~05)",
                "status": "done" if ok_f else "error",
                "summary": summary_f,
            })
            yield {
                "type": "tool_end",
                "call_id": call_id,
                "tool": "custom_freeze_requirement_spec",
                "label": "定制版防线 0 · 冻结五段式硬件与固件规格书 (01~05)",
                "ok": ok_f,
                "summary": summary_f,
            }
            if ok_f:
                actions_taken.extend(freeze_res.get("actions") or [])
                had_hw_mutation = True

        # Case B: 新工程首次设计请求（尚无 confirmed 规格单、尚无 schematic_ir.json、且非闲聊/纯查询）-> 先出 01~05 确认单并停止
        elif (not gate.get("confirmed")) and (not has_existing_ir) and (not is_casual):
            call_id = f"custom_def0_draft_{uuid.uuid4().hex[:6]}"
            yield {
                "type": "tool_start",
                "call_id": call_id,
                "tool": "custom_draft_requirement_spec",
                "label": "定制版防线 0 · 扫描参考资料并生成五段式《硬件规格确认单》",
            }
            draft_res = draft_four_part_requirement_spec(
                project_dir=project_dir,
                raw_prompt=user_msg,
                eda_mode=norm_eda,
                use_llm=False,
            )
            ok_d = bool(draft_res.get("success"))
            open_q = int(draft_res.get("open_questions_count") or 0)
            summary_d = f"检出 {open_q} 项关键待确认（01~05 五段式确认单已就绪）"
            tool_trace.append({
                "call_id": call_id,
                "tool": "custom_draft_requirement_spec",
                "label": "定制版防线 0 · 扫描参考资料并生成五段式《硬件规格确认单》",
                "status": "done" if ok_d else "error",
                "summary": summary_d,
            })
            yield {
                "type": "tool_end",
                "call_id": call_id,
                "tool": "custom_draft_requirement_spec",
                "label": "定制版防线 0 · 扫描参考资料并生成五段式《硬件规格确认单》",
                "ok": ok_d,
                "summary": summary_d,
            }
            if ok_d and draft_res.get("needs_confirmation"):
                md = str(draft_res.get("markdown") or "")
                ref_cnt = len((draft_res.get("spec") or {}).get("referenced_docs") or [])
                intro = (
                    f"我已扫描工程 `docs/requirements/` 目录（识别到 **{ref_cnt} 份参考资料**），"
                    f"并在正式抽取芯片引脚契约和开画前，为您自动整理了以下五段式确认单（有 **{open_q} 项待确认**）：\n\n"
                )
                full_md = intro + md
                yield {"type": "delta", "content": full_md}
                hist = get_copilot_history(project_dir)
                hist["pcb"].append(
                    {
                        "role": "assistant",
                        "content": full_md,
                        "module": "pcb",
                        "prompt_version": COPILOT_PROMPT_VERSION,
                        "actions_taken": [f"防线 0 已生成五段式《硬件规格确认单》（{open_q} 项待确认）"],
                        "tool_trace": tool_trace,
                        "engine_type": engine_id,
                        "agent_id": "virgil_custom",
                        "llm_model": agy_model,
                        "eda_mode": norm_eda,
                        "snapshot_id": "",
                        "diff_text": "",
                        "changed_files": [],
                        "cli_log": "",
                        "timestamp": time.strftime("%H:%M:%S"),
                    }
                )
                _save_copilot_history(project_dir, hist, username=username)
                yield {
                    "type": "done",
                    "success": True,
                    "module": "pcb",
                    "reply": full_md,
                    "actions_taken": [f"防线 0 已生成五段式《硬件规格确认单》（{open_q} 项待确认）"],
                    "tool_trace": tool_trace,
                    "snapshot_id": "",
                    "diff_text": "",
                    "changed_files": [],
                    "history": hist["pcb"],
                }
                return

    # =========================================================================
    # 自动 ECO 改板指令优化（仅 PCB 模式启用；固件模式跳过硬件改板 ECO 重写）
    # =========================================================================
    from core.virgil_custom.eco_optimizer import load_pending_lessons, stream_auto_eco_optimize_sse
    eco_outcome: Dict[str, Any] = {}
    if not is_fw_mode:
        yield from stream_auto_eco_optimize_sse(
            project_dir=project_dir,
            user_msg=user_msg,
            eda_mode=norm_eda,
            tier="custom",
            outcome=eco_outcome,
        )
        if eco_outcome.get("tool_trace"):
            tool_trace.extend(eco_outcome["tool_trace"])
    eff_user_msg = str(eco_outcome.get("effective_message") or user_msg)
    eco_banner_md = str(eco_outcome.get("eco_markdown") or "")

    # =========================================================================
    # 主执行引擎：本机 `agy` 订阅通道驱动（PCB 6 道硬防线 / 嵌入式固件工作台）
    # =========================================================================
    existing_conv_id = _load_custom_agy_conv_id(project_dir, username, norm_eda, module=norm_module, channel=channel)
    env = subscription_env() if codex else _build_agy_env()
    env["VULCAN_CUSTOM_BILLING_USER"] = username
    stage_intent = "all"
    if not is_fw_mode and not _is_casual_or_readonly_query(user_msg):
        from core.jlc_eda_cli import classify_hardware_stage_intent, confirm_schematic_lock

        stage_intent = classify_hardware_stage_intent(project_dir, user_msg)
        if stage_intent == "unlock_and_run_pcb":
            gate2_id = f"custom_gate2_lock_{uuid.uuid4().hex[:6]}"
            yield {
                "type": "tool_start",
                "call_id": gate2_id,
                "tool": "confirm_schematic_lock",
                "label": "Gate 2 · 已确认并锁定原理图，解锁 Stage B PCB 版图布局布线",
            }
            lock_res = confirm_schematic_lock(project_dir, username=username, locked=True)
            lock_ok = bool(lock_res.get("success"))
            tool_trace.append({
                "call_id": gate2_id,
                "tool": "confirm_schematic_lock",
                "label": "Gate 2 · 已确认并锁定原理图，解锁 Stage B PCB 版图布局布线",
                "status": "done" if lock_ok else "error",
                "summary": "原理图已锁定 (schematic_locked=True)，启动 Stage B PCB 布局布线",
            })
            yield {
                "type": "tool_end",
                "call_id": gate2_id,
                "tool": "confirm_schematic_lock",
                "label": "Gate 2 · 已确认并锁定原理图，解锁 Stage B PCB 版图布局布线",
                "ok": lock_ok,
                "summary": "原理图已锁定 (schematic_locked=True)，启动 Stage B PCB 布局布线",
            }
            actions_taken.append("Gate 2 已确认并锁定原理图，解锁 Stage B PCB 版图布局布线")
            had_hw_mutation = True
            env["VULCAN_STAGE_GATE"] = "pcb_unlocked"
        elif stage_intent == "schematic_only":
            env["VULCAN_STAGE_GATE"] = "schematic_only"
        else:
            env["VULCAN_STAGE_GATE"] = "pcb_unlocked"

    reply_parts: List[str] = []
    trace_by_id: Dict[str, Dict[str, Any]] = {}
    cli_log_lines: List[str] = []
    step_usage_by_idx: Dict[str, Dict[str, int]] = {}
    result_text_fallback = ""
    final_conv_id = existing_conv_id
    used_model = agy_model
    usage_dict: Dict[str, Any] = {}
    hit_print_timeout = False
    exit_code = 0

    def _emit_cli_log(text: str, *, with_ts: bool = True) -> List[Dict[str, Any]]:
        evts: List[Dict[str, Any]] = []
        if not text:
            return evts
        ts = time.strftime("%H:%M:%S")
        for idx_ln, ln in enumerate(str(text).splitlines()):
            if not ln.strip():
                continue
            formatted = f"[{ts}] {ln}" if (with_ts and idx_ln == 0) else ln
            if len(cli_log_lines) < 260:
                cli_log_lines.append(formatted)
            evts.append({"type": "cli_log", "line": formatted})
        return evts

    attempts = [existing_conv_id, ""] if existing_conv_id else [""]
    for attempt_idx, try_conv_id in enumerate(attempts):
        is_resume = bool(try_conv_id)
        if is_fw_mode:
            full_prompt = _build_custom_firmware_agy_prompt(
                project_dir=project_dir,
                user_msg=eff_user_msg,
                active_file_path=active_file_path,
                is_resume=is_resume,
            )
        else:
            full_prompt = _build_custom_6defense_agy_prompt(
                project_dir=project_dir,
                user_msg=eff_user_msg,
                eda_mode=norm_eda,
                is_resume=is_resume,
                stage_intent=stage_intent,
            )
        if codex:
            cmd = subscription_command(exe, agy_model, route["thinking_level"], full_prompt, session=try_conv_id)
        else:
            cmd = _build_agy_command(exe=exe, prompt=full_prompt, conv_id=try_conv_id, agy_model=agy_model, agy_effort="")
        cli_error = ""
        turn_completed = False
        if attempt_idx > 0:
            reply_parts.clear()
            trace_by_id.clear()
            cli_log_lines.clear()
            step_usage_by_idx.clear()
            result_text_fallback = ""
            usage_dict = {}
            hit_print_timeout = False
            yield {"type": "phase", "label": f"定制版历史 {cli_label} 会话已过期，正在重建新会话..."}

        proc: Optional[subprocess.Popen] = None
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=project_dir,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            assert proc.stdout is not None
            import queue as _q
            import threading as _th

            line_queue: "_q.Queue[Optional[str]]" = _q.Queue()

            def _pump_stdout() -> None:
                try:
                    assert proc is not None and proc.stdout is not None
                    for _rl in proc.stdout:
                        line_queue.put(_rl)
                finally:
                    line_queue.put(None)

            _reader_th = _th.Thread(target=_pump_stdout, daemon=True)
            _reader_th.start()

            while True:
                try:
                    raw_line = line_queue.get(timeout=15.0)
                except _q.Empty:
                    if proc.poll() is not None and not _reader_th.is_alive():
                        break
                    # 长耗时工具（Freerouting/Critic/嘉立创导出）期间每 15s 发送 SSE 保活心跳，防止连接静默断开
                    yield {"type": "heartbeat"}
                    continue
                if raw_line is None:
                    break
                line = raw_line.strip()
                if not line or not line.startswith("{"):
                    if codex and line:
                        cli_error = line[:300]
                    continue
                try:
                    evt = json.loads(line)
                except Exception:
                    continue
                if codex:
                    evt = subscription_event(evt) or {}
                ev_type = str(evt.get("event") or evt.get("type") or "")
                if ev_type == "cli_error":
                    cli_error = evt["message"]
                elif ev_type == "init":
                    init_obj = evt.get("init") if isinstance(evt.get("init"), dict) else {}
                    cid = str(evt.get("conversation_id") or init_obj.get("conversation_id") or "").strip()
                    if cid:
                        final_conv_id = cid
                        _save_custom_agy_conv_id(project_dir, username, norm_eda, cid, module=norm_module, channel=channel)
                    m_name = str(init_obj.get("model") or evt.get("model") or "").strip()
                    if m_name:
                        used_model = m_name
                    mode_lbl = "固件工作台" if is_fw_mode else "6 道防线"
                    yield {"type": "phase", "label": f"定制版维吉尔 ({used_model} · {mode_lbl}) 执行中..."}
                    for lg in _emit_cli_log(f"[{cli_label}:{norm_module}] 会话就绪 · model={used_model} · session={(final_conv_id or '-')[:8]}"):
                        yield lg
                elif ev_type == "step_update":
                    su = evt.get("step_update") if isinstance(evt.get("step_update"), dict) else {}
                    cid_step = str(su.get("conversation_id") or evt.get("conversation_id") or "").strip()
                    if cid_step and not final_conv_id:
                        final_conv_id = cid_step
                        _save_custom_agy_conv_id(project_dir, username, norm_eda, cid_step, module=norm_module, channel=channel)
                    step_type = str(su.get("step_type") or "").strip().lower()
                    state = str(su.get("state") or "").strip().upper()
                    step_idx = su.get("step_index")

                    if step_type == "tool":
                        t_info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                        t_name = str(su.get("tool_name") or t_info.get("name") or "tool").strip()
                        t_params = t_info.get("parameters") if isinstance(t_info.get("parameters"), dict) else {}
                        call_id = f"cagy_{step_idx}_{t_name}"
                        if state == "ACTIVE" and call_id not in trace_by_id:
                            if reply_parts and not "".join(reply_parts).endswith("\n"):
                                reply_parts.append("\n\n")
                                yield {"type": "delta", "content": "\n\n"}
                            label = _format_agy_tool_label(t_name, t_params)
                            cli_cmd_ln, detail_txt = _format_agy_tool_cli_start(t_name, t_params)
                            rec = {"call_id": call_id, "tool": t_name, "label": label, "status": "running", "summary": "", "detail": detail_txt}
                            tool_trace.append(rec)
                            trace_by_id[call_id] = rec
                            yield {"type": "tool_start", "call_id": call_id, "tool": t_name, "label": label, "detail": detail_txt}
                            for lg in _emit_cli_log(cli_cmd_ln):
                                yield lg
                        elif state in ("DONE", "COMPLETED", "ERROR", "FAILED", "CANCELLED"):
                            ok = state in ("DONE", "COMPLETED")
                            if call_id not in trace_by_id:
                                label = _format_agy_tool_label(t_name, t_params)
                                cli_cmd_ln, detail_txt = _format_agy_tool_cli_start(t_name, t_params)
                                rec = {"call_id": call_id, "tool": t_name, "label": label, "status": "running", "summary": "", "detail": detail_txt}
                                tool_trace.append(rec)
                                trace_by_id[call_id] = rec
                                yield {"type": "tool_start", "call_id": call_id, "tool": t_name, "label": label, "detail": detail_txt}
                            dur_sec = su.get("duration_seconds")
                            summary = _summarize_agy_tool_result(t_name, t_info, dur_sec, ok=ok)
                            out_preview = _truncate_cli_output(str(t_info.get("output") or t_info.get("error") or ""), max_lines=14, max_chars=1000)
                            trace_by_id[call_id]["status"] = "done" if ok else "error"
                            trace_by_id[call_id]["summary"] = summary
                            if out_preview:
                                trace_by_id[call_id]["output"] = out_preview
                            yield {"type": "tool_end", "call_id": call_id, "tool": t_name, "label": trace_by_id[call_id]["label"], "ok": ok, "summary": summary, "output": out_preview}
                            for lg in _emit_cli_log(f"{'✓' if ok else '✗'} {t_name} · {summary}"):
                                yield lg
                    elif step_type == "agent_response":
                        delta = str(su.get("text_delta") or "")
                        if delta:
                            reply_parts.append(delta)
                            yield {"type": "delta", "content": delta}
                        if state in ("DONE", "COMPLETED"):
                            step_dur = su.get("duration_seconds")
                            step_u = su.get("usage") if isinstance(su.get("usage"), dict) else {}
                            step_think = int(step_u.get("thinking_tokens") or 0)
                            step_in = int(step_u.get("input_tokens") or 0)
                            step_out = int(step_u.get("output_tokens") or 0)
                            step_cache = int(step_u.get("cache_read_tokens") or 0)
                            if step_in > 0 or step_out > 0 or step_think > 0:
                                skey = str(step_idx if step_idx is not None else f"s_{len(step_usage_by_idx)}")
                                step_usage_by_idx[skey] = {
                                    "input_tokens": step_in,
                                    "output_tokens": step_out,
                                    "thinking_tokens": step_think,
                                    "cache_read_tokens": step_cache,
                                }
                            if not delta:
                                parts_desc = []
                                if isinstance(step_dur, (int, float)) and step_dur > 0:
                                    parts_desc.append(f"{step_dur:.1f}s")
                                if step_think > 0:
                                    parts_desc.append(f"thinking {format_token_count(step_think)}")
                                if step_in > 0 or step_out > 0:
                                    parts_desc.append(f"in {format_token_count(step_in)} / out {format_token_count(step_out)}")
                                if parts_desc:
                                    yield {"type": "phase", "label": f"定制版 {cli_label} 推理中 ({' · '.join(parts_desc)})..."}
                elif ev_type == "result":
                    turn_completed = True
                    res_obj = evt.get("result") if isinstance(evt.get("result"), dict) else {}
                    cid_res = str(res_obj.get("conversation_id") or evt.get("conversation_id") or "").strip()
                    if cid_res:
                        final_conv_id = cid_res
                        _save_custom_agy_conv_id(project_dir, username, norm_eda, cid_res, module=norm_module, channel=channel)
                    if str(res_obj.get("status") or "").strip().upper() == "DEADLINE_EXCEEDED":
                        hit_print_timeout = True
                    if isinstance(res_obj.get("usage"), dict):
                        usage_dict = dict(res_obj["usage"])
                    resp_txt = str(res_obj.get("response") or "").strip()
                    if resp_txt:
                        result_text_fallback = resp_txt

            exit_code = proc.wait(timeout=15)
        except Exception as exc:
            if proc and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            if is_resume and attempt_idx == 0 and not reply_parts and not trace_by_id:
                _clear_custom_agy_conv_id(project_dir, username, norm_eda, module=norm_module, channel=channel)
                continue
            yield {"type": "error", "error": f"定制版 {cli_label} 通道执行异常：{exc}", "status_code": 500}
            return

        finally:
            if codex and proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

        if is_resume and attempt_idx == 0 and exit_code != 0 and not hit_print_timeout and not reply_parts and not trace_by_id and not result_text_fallback:
            _clear_custom_agy_conv_id(project_dir, username, norm_eda, module=norm_module, channel=channel)
            continue
        if codex and (exit_code != 0 or not turn_completed):
            yield {"type": "error", "error": f"codex-gpt 未完成调用：{cli_error or exit_code}", "status_code": 502}
            return
        break

    default_done_msg = "已完成定制版固件工作台处理。" if is_fw_mode else "已完成定制版 6 道防线处理。"
    final_reply = "".join(reply_parts).strip() or result_text_fallback or default_done_msg
    if not reply_parts and final_reply:
        yield {"type": "delta", "content": final_reply}

    # 汇总 Token 统计并落入统一账本（确保管理后台按用户/按工程每日与累计消耗实时可查）
    in_tok = int(usage_dict.get("input_tokens") or sum(v["input_tokens"] for v in step_usage_by_idx.values()))
    out_tok = int(usage_dict.get("output_tokens") or sum(v["output_tokens"] for v in step_usage_by_idx.values()))
    think_tok = int(usage_dict.get("thinking_tokens") or sum(v["thinking_tokens"] for v in step_usage_by_idx.values()))
    cache_tok = int(usage_dict.get("cache_read_tokens") or sum(v["cache_read_tokens"] for v in step_usage_by_idx.values()))
    raw_tot = in_tok + out_tok
    latency_ms = int((time.time() - t0) * 1000)
    billing_res: Optional[Dict[str, Any]] = None
    if raw_tot > 0:
        try:
            from core.billing_engine import record_token_usage

            billing_res = record_token_usage(
                username=username,
                project_dir=project_dir,
                task_type="virgil_custom_firmware" if is_fw_mode else "virgil_custom_pcb",
                model_tier="pro",
                provider_id=engine_id,
                model_name=used_model or agy_model,
                prompt_tokens=in_tok,
                completion_tokens=out_tok,
                latency_ms=latency_ms,
                role=role,
                cached_tokens=cache_tok,
                thinking_tokens=think_tok,
                user_prompt=user_msg,
                session_id=final_conv_id,
                engine_type=engine_id,
            )
        except Exception:
            billing_res = None

    eff_weighted = int((billing_res or {}).get("weighted_tokens") or raw_tot)
    token_usage_summary = {
        "prompt_tokens": in_tok,
        "completion_tokens": out_tok,
        "cached_tokens": cache_tok,
        "thinking_tokens": think_tok,
        "total_tokens": raw_tot,
        "total_tokens_display": format_token_count(raw_tot),
        "weighted_tokens": eff_weighted,
        "weighted_tokens_display": format_token_count(eff_weighted),
        "weight_multiplier": float((billing_res or {}).get("weight_multiplier") or 1.0),
        "latency_ms": latency_ms,
        "engine_type": engine_id,
        "session_reused": bool(existing_conv_id),
    }

    fp_after = _fw_workspace_fingerprint(project_dir) if is_fw_mode else _hw_workspace_fingerprint(project_dir)
    if fp_after != fp_before:
        had_hw_mutation = True

    if had_hw_mutation:
        snap_after = _capture_workspace_snapshot(project_dir)
        snapshot_id, diff_text, changed_files = _save_snapshot_and_build_diff(
            project_dir, norm_module, snap_before, snap_after, summary_title=user_msg[:60]
        )
    else:
        snapshot_id, diff_text, changed_files = "", "", []

    if eco_banner_md and eco_banner_md not in final_reply:
        final_reply = eco_banner_md + final_reply

    stale_artifacts = _detect_stale_3d_artifacts(project_dir) if (had_hw_mutation and not is_fw_mode) else []
    if hit_print_timeout:
        warn_lines = [
            "\n\n---",
            "> ⚠️ **单次运行超时告警（`DEADLINE_EXCEEDED`）**：本轮执行已达单次最长限时并被系统强制中止，后期验收或导出可能未完整执行。",
        ]
        if stale_artifacts:
            warn_lines.append(f"> - 检测到滞后/缺失的 3D 预览产物：`{'`、`'.join(stale_artifacts)}`（页面显示的 3D 视图可能仍是旧版板卡）。")
        warn_lines.append(
            "> - 建议直接回复「继续完成剩余固件修改与编译验收」接续执行。"
            if is_fw_mode
            else "> - 建议直接回复「继续完成剩余布线、DRC=0 验收并刷新 2D/3D 导出」接续执行。"
        )
        timeout_banner = "\n".join(warn_lines)
        final_reply = (final_reply + timeout_banner).strip()
        yield {"type": "delta", "content": timeout_banner}
        actions_taken.append("⚠️ 本轮触发单次运行超时中止（DEADLINE_EXCEEDED），需接续完成最终验收与导出")
    elif stale_artifacts:
        stale_note = f"\n\n> ⚠️ **产物同步提醒**：检测到最新 PCB 已变更，但以下 3D 预览尚未同步刷新：`{'`、`'.join(stale_artifacts)}`。"
        final_reply = (final_reply + stale_note).strip()
        yield {"type": "delta", "content": stale_note}

    pending_lessons = load_pending_lessons(project_dir) if not is_fw_mode else []

    hist = get_copilot_history(project_dir)
    hist["pcb"].append(
        {
            "role": "assistant",
            "content": final_reply,
            "module": norm_module,
            "prompt_version": COPILOT_PROMPT_VERSION,
            "actions_taken": actions_taken,
            "tool_trace": tool_trace,
            "engine_type": engine_id,
            "agent_id": "virgil_custom",
            "llm_model": used_model,
            "eda_mode": norm_eda,
            "snapshot_id": snapshot_id,
            "diff_text": diff_text,
            "changed_files": changed_files,
            "cli_log": "\n".join(cli_log_lines),
            "token_usage": token_usage_summary,
            "timestamp": time.strftime("%H:%M:%S"),
        }
    )
    _save_copilot_history(project_dir, hist, username=username)

    done_evt: Dict[str, Any] = {
        "type": "done",
        "success": not hit_print_timeout,
        "timed_out": bool(hit_print_timeout),
        "stale_artifacts": stale_artifacts,
        "module": norm_module,
        "reply": final_reply,
        "actions_taken": actions_taken,
        "tool_trace": tool_trace,
        "snapshot_id": snapshot_id,
        "diff_text": diff_text,
        "changed_files": changed_files,
        "cli_log": "\n".join(cli_log_lines),
        "token_usage": token_usage_summary,
        "pending_lessons": pending_lessons,
        "history": hist["pcb"],
    }
    if had_hw_mutation:
        done_evt["detail"] = get_project_details(project_dir)
    yield done_evt
