#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio 维吉尔 (Virgil) · 本地 Antigravity CLI (`agy`) 专业版流式设计桥接引擎

能力与设计原则：
  1. 面向「专业版 (Pro)」提供本地 Antigravity CLI (`agy`) 驱动的 PCB 设计执行链路，
     完全保留后台的 Google Gemini API 配置（`gemini-4-neon` + `xhigh` 等），支持随时一键切回或自动回退。
  2. 通过 `agy -p ... --output-format stream-json --dangerously-skip-permissions --disable-slash-commands`
     驱动本地 Antigravity CLI，实时将 NDJSON `step_update` / `text_delta` / `result` 映射为
     维吉尔前端标准 SSE 事件（`phase` / `tool_start` / `tool_end` / `delta` / `done` / `error`）。
  3. 按 `(username, project_dir)` 持久化 `conversation_id`（保存在工程 `docs/agy_sessions.json`），
     通过 `--resume <id>` 维持多轮连续设计上下文；并在「清空历史」时同步重置会话。
  4. 自动捕获执行前后工程快照与 Diff（支持前端一键撤销回滚）、检测硬件产物变更以刷新 2D/3D/BOM/DRC，
     并将本次真实 Token 消耗记入 `billing_engine` 加权账本。
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

from core.agent_runner import find_executable
from core.billing_engine import (
    PlanUpgradeRequiredError,
    QuotaExceededError,
    check_llm_quota_and_access,
    estimate_tokens_from_text,
    format_token_count,
    record_token_usage,
)
from core.project_manager import get_project_details
from core.skill_marketplace import SKILLS_ROOT, list_all_skills_and_marketplace

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07")

# 预设常用 Antigravity CLI 模型（在线探测失败时的兜底清单）
AGY_PRESET_MODELS: List[Dict[str, str]] = [
    {"id": "gemini-4-neon-xhigh", "label": "Neon (Extra High)"},
    {"id": "gemini-4-neon-high", "label": "Neon (High)"},
    {"id": "gemini-4-neon-medium", "label": "Neon (Medium)"},
    {"id": "gemini-4-carbon-high", "label": "Carbon (High)"},
    {"id": "gemini-4-carbon-medium", "label": "Carbon (Medium)"},
    {"id": "gemini-4-hydrogen-xhigh", "label": "Hydrogen (Extra High)"},
    {"id": "gemini-4-hydrogen-high", "label": "Hydrogen (High)"},
    {"id": "gemini-pro-orchestrator-neon", "label": "Orchestrator (Neon)"},
    {"id": "claude-opus-5-5-high", "label": "Claude Opus 5.5 (High)"},
    {"id": "claude-sonnet-5-5-high", "label": "Claude Sonnet 5.5 (High)"},
]

_AGY_PROBE_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_AGY_PROBE_TTL = 300.0


def _strip_ansi(text: str) -> str:
    if not text:
        return ""
    cleaned = _ANSI_RE.sub("", text)
    # 若终端输出包含 \r 旋转进度条，仅保留每行最后一个 \r 之后的内容
    lines = []
    for raw_line in cleaned.splitlines():
        if "\r" in raw_line:
            raw_line = raw_line.split("\r")[-1]
        lines.append(raw_line)
    return "\n".join(lines)


def _build_agy_env() -> Dict[str, str]:
    """构造适合后端子进程调用本地 `agy` 的干净环境变量（保留代理配置，补充常见 bin 路径）。"""
    env = os.environ.copy()
    extra_bins = [
        os.path.expanduser("~/.local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    cur_path = env.get("PATH", "")
    parts = [p for p in cur_path.split(os.pathsep) if p]
    for b in extra_bins:
        if os.path.isdir(b) and b not in parts:
            parts.insert(0, b)
    env["PATH"] = os.pathsep.join(parts)
    env.setdefault("NO_COLOR", "1")
    env.setdefault("TERM", "dumb")
    return env


def _parse_agy_models_output(raw_stdout: str) -> List[Dict[str, str]]:
    """解析 `agy models` 文本输出为结构化模型列表。"""
    cleaned = _strip_ansi(raw_stdout)
    models: List[Dict[str, str]] = []
    seen: set[str] = set()
    # 典型行格式（TTY 双空格对齐 / 管道输出单 Tab 分隔）:
    #   "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)"
    #   "  gemini-4-neon-xhigh                Neon (Extra High)"
    line_re = re.compile(r"^\s*([a-zA-Z0-9][a-zA-Z0-9._:/-]{2,})(?:\t+|\s{2,})(.+?)\s*$")
    for line in cleaned.splitlines():
        s = line.strip()
        if not s or s.startswith(("Available", "Fetching", "Tip:", "Run ", "Usage", "NAME", "MODEL", "-")):
            continue
        m = line_re.match(line)
        if not m:
            continue
        mid = m.group(1).strip()
        label = m.group(2).strip()
        # 过滤表头或明显非模型行的内容
        if mid.lower() in ("id", "model", "name") or mid in seen:
            continue
        seen.add(mid)
        models.append({"id": mid, "label": label})
    return models


def probe_antigravity_cli(refresh: bool = False) -> Dict[str, Any]:
    """探测本机 Antigravity CLI (`agy`) 安装状态、版本与可用模型列表（带 5 分钟缓存）。"""
    now = time.time()
    if not refresh and _AGY_PROBE_CACHE["data"] is not None and (now - _AGY_PROBE_CACHE["ts"]) < _AGY_PROBE_TTL:
        return dict(_AGY_PROBE_CACHE["data"])

    exe = find_executable(["agy", "antigravity"])
    if not exe:
        res = {
            "installed": False,
            "path": "",
            "version": "",
            "models": list(AGY_PRESET_MODELS),
        }
        _AGY_PROBE_CACHE["ts"] = now
        _AGY_PROBE_CACHE["data"] = res
        return dict(res)

    env = _build_agy_env()
    version_str = "已就绪"
    try:
        vp = subprocess.run(
            [exe, "--version"],
            capture_output=True,
            text=True,
            timeout=6,
            env=env,
        )
        v_raw = _strip_ansi((vp.stdout or "") + "\n" + (vp.stderr or "")).strip()
        if v_raw:
            first_line = next((ln.strip() for ln in v_raw.splitlines() if ln.strip()), "")
            if first_line:
                version_str = first_line[:80]
    except Exception:
        pass

    models: List[Dict[str, str]] = []
    try:
        mp = subprocess.run(
            [exe, "models"],
            capture_output=True,
            text=True,
            timeout=25,
            env=env,
        )
        if mp.returncode == 0 and mp.stdout:
            models = _parse_agy_models_output(mp.stdout)
    except Exception:
        pass

    if not models:
        models = list(AGY_PRESET_MODELS)

    res = {
        "installed": True,
        "path": exe,
        "version": version_str,
        "models": models,
    }
    _AGY_PROBE_CACHE["ts"] = now
    _AGY_PROBE_CACHE["data"] = res
    return dict(res)


# ==============================================================================
# Per-Project Antigravity Session Persistence (`--resume <conversation_id>`)
# ==============================================================================
def _agy_sessions_file(project_dir: str) -> str:
    docs_dir = os.path.join(project_dir, "docs")
    os.makedirs(docs_dir, exist_ok=True)
    return os.path.join(docs_dir, "agy_sessions.json")


def _load_agy_sessions(project_dir: str) -> Dict[str, Any]:
    sfile = _agy_sessions_file(project_dir)
    if not os.path.exists(sfile):
        return {}
    try:
        with open(sfile, "r", encoding="utf8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_agy_sessions(project_dir: str, data: Dict[str, Any]) -> None:
    sfile = _agy_sessions_file(project_dir)
    try:
        with open(sfile, "w", encoding="utf8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def get_agy_conversation_id(project_dir: str, username: str) -> str:
    uname = (username or "admin").strip().lower()
    sessions = _load_agy_sessions(project_dir)
    entry = sessions.get(uname)
    if isinstance(entry, dict):
        return str(entry.get("conversation_id") or "").strip()
    return ""


def get_agy_session_eda_mode(project_dir: str, username: str) -> str:
    uname = (username or "admin").strip().lower()
    sessions = _load_agy_sessions(project_dir)
    entry = sessions.get(uname)
    if isinstance(entry, dict):
        return str(entry.get("eda_mode") or "").strip().lower()
    return ""


def get_agy_session_cumulative_usage(project_dir: str, username: str, conversation_id: str) -> Optional[Dict[str, int]]:
    """读取同一 Antigravity 会话上次落盘的累计 Token 快照，用于 --resume 续聊时精准计算本轮增量消耗。"""
    cid = (conversation_id or "").strip()
    if not cid or not project_dir or not os.path.exists(project_dir):
        return None
    uname = (username or "admin").strip().lower()
    entry = _load_agy_sessions(project_dir).get(uname)
    if not isinstance(entry, dict) or str(entry.get("conversation_id") or "").strip() != cid:
        return None
    cu = entry.get("cumulative_usage")
    if isinstance(cu, dict) and any(int(cu.get(k) or 0) > 0 for k in ("input_tokens", "output_tokens", "thinking_tokens")):
        return {
            "input_tokens": int(cu.get("input_tokens") or 0),
            "output_tokens": int(cu.get("output_tokens") or 0),
            "thinking_tokens": int(cu.get("thinking_tokens") or 0),
            "cache_read_tokens": int(cu.get("cache_read_tokens") or 0),
        }
    return None


def save_agy_conversation_id(
    project_dir: str,
    username: str,
    conversation_id: str,
    cumulative_usage: Optional[Dict[str, Any]] = None,
    eda_mode: str = "",
) -> None:
    cid = (conversation_id or "").strip()
    if not cid or not project_dir or not os.path.exists(project_dir):
        return
    uname = (username or "admin").strip().lower()
    sessions = _load_agy_sessions(project_dir)
    prev = sessions.get(uname) if isinstance(sessions.get(uname), dict) else {}
    rec: Dict[str, Any] = {
        "conversation_id": cid,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    eff_eda = (eda_mode or str(prev.get("eda_mode") or "")).strip().lower()
    if eff_eda:
        rec["eda_mode"] = eff_eda
    if isinstance(cumulative_usage, dict) and any(
        int(cumulative_usage.get(k) or 0) > 0 for k in ("input_tokens", "output_tokens", "thinking_tokens")
    ):
        rec["cumulative_usage"] = {
            "input_tokens": int(cumulative_usage.get("input_tokens") or 0),
            "output_tokens": int(cumulative_usage.get("output_tokens") or 0),
            "thinking_tokens": int(cumulative_usage.get("thinking_tokens") or 0),
            "cache_read_tokens": int(cumulative_usage.get("cache_read_tokens") or 0),
        }
    elif str(prev.get("conversation_id") or "").strip() == cid and isinstance(prev.get("cumulative_usage"), dict):
        rec["cumulative_usage"] = prev["cumulative_usage"]
    sessions[uname] = rec
    _save_agy_sessions(project_dir, sessions)


def clear_agy_project_session(username: str, project_dir: str) -> None:
    """清空指定用户与工程绑定的 Antigravity CLI 会话 ID（用户清空对话历史时调用）。"""
    if not project_dir or not os.path.exists(project_dir):
        return
    uname = (username or "admin").strip().lower()
    sessions = _load_agy_sessions(project_dir)
    if uname in sessions:
        sessions.pop(uname, None)
        _save_agy_sessions(project_dir, sessions)


# ==============================================================================
# Prompt Builder & Tool Trace Formatting
# ==============================================================================
def _collect_project_brief_context(project_dir: str) -> Tuple[List[str], List[str], str]:
    """收集当前工程参考资料（含 PDF 页数）、已启用平台技能与本机嘉立创 CLI 路径，注入首轮系统上下文。"""
    req_docs: List[str] = []
    req_dir = os.path.join(project_dir, "docs", "requirements")
    if os.path.isdir(req_dir):
        for fn in sorted(os.listdir(req_dir)):
            if fn.startswith("."):
                continue
            fpath = os.path.join(req_dir, fn)
            if fn.lower().endswith(".pdf") and os.path.isfile(fpath):
                try:
                    import fitz

                    with fitz.open(fpath) as doc:
                        req_docs.append(f"{fn} ({len(doc)}页 PDF)")
                        continue
                except Exception:
                    pass
            req_docs.append(fn)

    enabled_skills: List[str] = []
    try:
        reg = list_all_skills_and_marketplace()
        for s in reg.get("installed") or []:
            if s.get("enabled", True):
                enabled_skills.append(f"{s.get('name')} ({s.get('title') or s.get('name')})")
    except Exception:
        pass

    lceda_hint = ""
    try:
        from core.jlc_eda_cli import probe_local_lceda_cli, query_local_lceda_mode

        jlc = probe_local_lceda_cli()
        if jlc.get("cli_ready") and jlc.get("cli_bin"):
            ver = jlc.get("detected_version") or jlc.get("version") or "4.1+"
            run_mode = query_local_lceda_mode(jlc["cli_bin"])
            lceda_hint = (
                f"本机嘉立创 EDA 专业版 CLI 已就绪: `{jlc['cli_bin']}` "
                f"(v{ver}, 模式: `{run_mode}`)"
            )
    except Exception:
        pass

    return req_docs, enabled_skills, lceda_hint


def _build_agy_virgil_prompt(
    project_dir: str,
    user_msg: str,
    eda_mode: str = "jlc",
    is_resume: bool = False,
    stage_intent: str = "all",
) -> str:
    """构造发送给本地 Antigravity CLI 的专业版维吉尔 PCB 硬件设计指令（支持嘉立创原生 CLI 与 KiCad 10 双引擎 + 先确认原理图再画 PCB 分步门禁）。"""
    from core.jlc_eda_cli import format_stage_gate_directive_for_prompt, normalize_eda_engine, probe_local_kicad_cli

    norm_eda = normalize_eda_engine(eda_mode, default="jlc")
    stage_gate_block = format_stage_gate_directive_for_prompt(stage_intent, eda_mode=norm_eda)
    kb_stage = "schematic" if stage_intent == "schematic_only" else ("pcb" if stage_intent == "unlock_and_run_pcb" else "all")
    try:
        from core.virgil_custom.requirement_spec import format_frozen_spec_injection_block
        frozen_spec_block = format_frozen_spec_injection_block(project_dir)
    except Exception:
        frozen_spec_block = ""
    try:
        from core.virgil_custom.engineering_lessons import format_lessons_for_prompt
        _lessons_md = format_lessons_for_prompt(
            f"{user_msg}\n{frozen_spec_block}",
            project_dir=project_dir,
            stage=kb_stage,
            compact=is_resume,
        )
        lessons_block = f"\n\n{_lessons_md}\n" if _lessons_md else ""
    except Exception:
        lessons_block = ""
    if stage_gate_block:
        lessons_block = f"{stage_gate_block}{lessons_block}"

    if norm_eda == "kicad":
        kicad_info = probe_local_kicad_cli()
        kicad_bin = kicad_info.get("cli_bin") or "kicad-cli"
        kicad_ver = kicad_info.get("version") or "10+"
        kicad_py = kicad_info.get("pcbnew_python") or "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3"

        if is_resume:
            return (
                f"[Vulcan Studio 专业版工程上下文 | 目录: {project_dir} | EDA 模式: KiCad {kicad_ver} 原生 CLI (`{kicad_bin}` + `pcbnew` + Freerouting v2.6)]\n"
                "【强约束提醒（续聊同样必须遵守）】\n"
                "1. **语言铁律**：所有对外进度提示、阶段汇报与最终总结**必须使用简体中文**，严禁输出英文进度句。\n"
                "2. 全流程采用 **本机 KiCad 10 原生工具链 (`kicad-cli` / `pcbnew`) + Freerouting v2.6** 设计 `.kicad_sch` / `.kicad_pcb` / `.kicad_pro`；**严禁调用 `lceda-pro` 或修改 `hardware/jlc_eda/*.eprj3`**。\n"
                "3. **严禁手写纯 Python A* 布线器**！原理图与版图可调用 `core.jlc_eda_cli.run_kicad_schematic_stage(project_dir, preserve_custom_ir=True)`、`core.jlc_eda_cli.run_kicad_place_route_stage(project_dir)` 或直接构建 `.kicad_sch`/`.kicad_pcb` 后调用 `core.autorouter.run_freerouting_autoroute(pcb_path, max_passes=25, timeout_sec=360)` 完成推挤布线与 `kicad-cli pcb drc --refill-zones --save-board` 验真。\n"
                "4. 确保 `hardware/out/` 中的 `render_2d_sch.svg`、`render_2d_pcb.svg`、`render_3d_top.png`、`render_3d_bottom.png`、`erc.json`、`drc.json`、`*_JLCPCB_Gerber.zip`、`*_JLC_BOM.csv`、`*_JLC_CPL.csv` 全部刷新为最新 KiCad 10 产物。\n"
                f"{lessons_block}\n"
                f"{user_msg}"
            )

        venv_py = os.path.join(PLATFORM_ROOT, ".venv", "bin", "python")
        python_bin = venv_py if os.path.isfile(venv_py) else "python3"
        req_docs, enabled_skills, _ = _collect_project_brief_context(project_dir)

        docs_str = "、".join(req_docs[:12]) if req_docs else "（当前目录暂无上传资料）"
        skills_str = "\n".join(f"  - `{SKILLS_ROOT}/{s.split(' ')[0]}/SKILL.md` — {s}" for s in enabled_skills[:12])
        if not skills_str:
            skills_str = f"  - 可浏览 `{SKILLS_ROOT}` 中的设计规范文档"

        return f"""你是「Vulcan Studio (TurboPCB) 专业版」的首席硬件与 PCB 架构师「维吉尔 (Virgil)」，当前通过本地 Antigravity CLI 直接工作在用户的 PCB 工程目录中。

## 当前工程环境
- **工程根目录 (CWD)**: `{project_dir}`
- **目标 EDA 模式**: **KiCad {kicad_ver} 原生 CLI (`{kicad_bin}` + `pcbnew` + Freerouting v2.6)**（用户已显式选择 KiCad 引擎）
- **本机 KiCad 工具链**:
  - `kicad-cli`: `{kicad_bin}` (v{kicad_ver})
  - `pcbnew` Python: `{kicad_py}`
  - 推挤布线器: `{PLATFORM_ROOT}/tools/freerouting-cli` (Freerouting v2.6 免 JVM ARM64)
- **工程参考资料 (`docs/requirements/`)**: {docs_str}
- **核心文件**：`spec.json`（1~6 层规格，`eda_engine: "kicad"`）、`pinout.json`（引脚表）、`hardware/schematic_ir.json`（完整器件与网表事实源）、`hardware/<工程名>.kicad_sch`、`hardware/<工程名>.kicad_pcb`、`hardware/<工程名>.kicad_pro`、`hardware/out/`（2D/3D 预览、ERC/DRC 报告、Gerber ZIP、BOM/CPL）、`firmware/Drivers/bsp_pinout.h`
- **平台 Python 工具链**（用 `PYTHONPATH="{PLATFORM_ROOT}" "{python_bin}" -c "..."` 调用）：
  - 立创实库查器件：`core.jlc_eda_cli.search_lcsc_devices_live(query, limit=10)`
  - 拉取真实 KiCad/LCSC 封装：`core.component_library.fetch_lcsc_component(lcsc_id, project_dir=project_dir)`、`core.component_library.resolve_real_footprint_mod_path(pkg, ref_prefix, lcsc_id)`、`core.component_library.search_local_kicad_libraries(query)`
  - PDF 关键页转高清图：`core.pcb_agent_tools.render_pdf_pages_to_png(abs_pdf_path, pages=[...], dpi=180, out_dir=...)`
  - 写入完整工程电路 IR：`core.schematic_ir.build_custom_schematic_ir(project_dir, spec, pinout, components=[...], summary="...")`
  - 60 篇企业设计规范按需精查/出图与 P0/P1 确定性审计：`core.design_spec_engine.lookup_design_spec(query, include_diagrams=True)`、`core.virgil_custom.electrical_linter.lint_project_schematic(project_dir)`、`core.pcb_spec_auditor.audit_project_pcb_spec(project_dir)`
  - 同步 SSOT：`core.project_manager.save_project_ssot(project_dir, spec, pinout)`
  - **KiCad 10 两阶段闭环**：
    - Stage A KiCad 原理图 + ERC + SVG：`core.jlc_eda_cli.run_kicad_schematic_stage(project_dir, preserve_custom_ir=True)`
    - Stage B KiCad 1~6 层 PCB 封装合成/布局 + Specctra DSN → Freerouting v2.6 → SES + `kicad-cli pcb drc --refill-zones --save-board` + Gerber/BOM/CPL/2D/3D 导出：`core.jlc_eda_cli.run_kicad_place_route_stage(project_dir)`
    - 单独运行 Freerouting v2.6 + DRC 重灌铜：`core.autorouter.run_freerouting_autoroute(pcb_path, max_passes=25, timeout_sec=360)`
    - 单独刷新 2D/3D/生产包：`core.scaffold_generator.render_project_2d_svg(project_dir, eda_mode="kicad")`、`core.project_manager.render_project_3d(project_dir, eda_mode="kicad")`、`core.scaffold_generator.export_production_package(project_dir, eda_mode="kicad")`

## 已启用的 PCB 专业技能库（已挂载，按需精读）
{skills_str}

## 专业 PCB 设计与 KiCad 10 原生闭环准则
1. **严格区分闲聊/询问 vs 落地设计**：
   - 若用户仅打招呼、询问状态或明确说“不要修改文件”，直接简短中文回复，**零文件修改**。
   - 若用户要求从零设计、按芯片手册画原理图/PCB、优化功率回路或修改板卡，执行以下 **5 步工程闭环**：
2. **KiCad 10 引擎铁律（禁止混用嘉立创 CLI 与手写布线器）**：
   - 本工程已切换至 **KiCad 10 模式**：全部原理图 (`.kicad_sch`)、版图 (`.kicad_pcb`)、工程配置 (`.kicad_pro`)、ERC、DRC、2D SVG、3D PNG、Gerber/Drill 与 JLC BOM/CPL 一律通过 **KiCad 10 (`kicad-cli` / `pcbnew`) + Freerouting v2.6** 产出。
   - **禁止调用 `lceda-pro` 或修改 `hardware/jlc_eda/*.eprj3`**！
   - **禁止从零手写纯 Python A* 网格布线脚本**！多层推挤布线必须调用 `run_freerouting_autoroute(...)` / `run_freerouting_on_dsn(...)`（底层为免 JVM 的 **Freerouting v2.6**），随后必须执行 `kicad-cli pcb drc --refill-zones --save-board --format json -o hardware/out/drc.json <pcb_path>` 验证。
3. **Step 1 · 多模态精读芯片手册与已有设计资产（绝不盲猜电路）**：
   - 若工程已有 `docs/requirements/` 资料或已验证的 `hardware/schematic_ir.json`，务必先完整审阅（PDF 典型应用电路/封装图用 `read_file` 或 `render_pdf_pages_to_png` 视觉精读），核对引脚拓扑、保护电路与电气安全。
   - 按需查阅上述 PCB Skill 规范（1~6 层叠层阻抗、Buck-Boost 最小热回路、ESD/TVS 靠近端口、嘉立创 4/6 层 DFM 工艺极限）。
4. **Step 2 · 完整 `schematic_ir.json` + 真实 KiCad 10 封装映射**：
   - 保持全部真实电路器件与引脚级网表完整（绝不退化为简易模板），使用 KiCad 10 官方库或 `fetch_lcsc_component` 拉取真实物理焊盘封装（特别是细间距 QFN、功率 MOS、大电感、Type-C、USB-A、FPC 连接器），确保焊盘编号与网表 100% 匹配，绝不遗漏焊盘或出现引脚号错配。
5. **Step 3 · KiCad 10 原生落图、分区布局、Freerouting v2.6 推挤布线与 0 DRC 闭环**：
   - 先运行 `run_kicad_schematic_stage(project_dir, preserve_custom_ir=True)` 或自写高可读性 `.kicad_sch` 并通过 `kicad-cli sch erc --format json` 验证 **0 Errors**。
   - 再运行 `run_kicad_place_route_stage(project_dir)` 或通过 `pcbnew` / S-Expression 精调物理分区布局（输入端口靠板边、功率热回路紧凑、高密 QFN 四周留足扇出通道、合理安排正反面避免重叠与 Courtyard 冲突），设置合理的多层板 `.kicad_pro` 设计规则（4/6 层板 0.10mm/4mil 线距线宽、0.45/0.20mm 过孔），运行 `Freerouting v2.6` 推挤布线 + `kicad-cli pcb drc --refill-zones --save-board` 循环优化，力争达到 **0 DRC Violations / 0 Unconnected**！
   - 最后通过 `kicad-cli` 刷新 `hardware/out/render_2d_sch.svg`、`render_2d_pcb.svg`、`render_3d_top.png`、`render_3d_bottom.png`、`*_JLCPCB_Gerber.zip`、`*_JLC_BOM.csv`、`*_JLC_CPL.csv`，并更新 `hardware/turbopcb_workflow.json`（含 `eda_engine: "kicad"`）。
6. **Step 4 · 视觉自检与全中文 Markdown 交付汇报**：
   - **所有对外进度说明与最终回复必须使用简体中文**，严禁输出英文进度句。
   - 用 `read_file` 检查 `hardware/out/render_3d_top.png` / `render_3d_bottom.png` 复核布局布线与丝印质量。
   - 清晰列出器件/网络总数、1~6 层叠层与设计规则、`kicad-cli sch erc` 结果、Freerouting v2.6 布线统计、`kicad-cli pcb drc` 验收结果及 `.kicad_sch`/`.kicad_pcb`/Gerber/BOM/CPL 产物路径。
7. **安全边界**：仅读写当前工程目录 `{project_dir}`，禁止修改 `{PLATFORM_ROOT}` 平台源码，禁止输出环境变量或密钥。{frozen_spec_block}{lessons_block}

---
## 用户指令
{user_msg}"""

    if is_resume:
        return (
            f"[Vulcan Studio 专业版工程上下文 | 目录: {project_dir} | EDA 模式: 嘉立创原生 CLI (`lceda-pro`) 直驱]\n"
            "【强约束提醒（续聊同样必须遵守）】\n"
            "1. **语言铁律**：所有对外进度提示、阶段汇报与最终总结**必须使用简体中文**，严禁输出英文进度句。\n"
            "2. 全流程采用**本机嘉立创 EDA 专业版原生 CLI (`lceda-pro`) 直驱 `.eprj3` 工程**；**严禁生成或修改 `.kicad_sch`/`.kicad_pcb`、严禁调用 `kicad-cli`、严禁在给用户的汇报中提及 KiCad**。\n"
            "3. **严禁手写纯 Python A* 布线器（如 v3/v4/v6 等自写脚本）**！原理图落盘直接调用已升级为 `SCH_Source*` 高速分批直写的 `core.jlc_eda_cli.run_jlc_schematic_stage(project_dir, preserve_custom_ir=True)`（写入 `schematic_ir.json` 时带 `\"custom_ir\": true`），多层推挤布线与制造包导出直接调用 "
            "`core.jlc_eda_cli.run_jlc_place_route_stage(project_dir)` / "
            "`core.jlc_eda_cli.run_lceda_native_pcb_build_and_route(project_dir, ...)` / "
            "`core.jlc_eda_cli.run_lceda_native_freerouting(project_dir, max_passes=20, timeout_sec=300)`"
            "（底层已安装免 JVM 的 **Freerouting v2.6** `tools/freerouting-cli`，并支持 200+ 器件分批布局永不超时）。\n"
            "4. 如需精调嘉立创原生原理图/PCB/DRC，先用 `core.jlc_eda_cli.query_local_lceda_doc(...)` 核实真实 `eda.*` API 签名，再通过 `core.jlc_eda_cli.invoke_local_lceda_cli(...)` 执行；临时探测工程用完后必须及时删除清理。\n"
            f"{lessons_block}\n"
            f"{user_msg}"
        )

    venv_py = os.path.join(PLATFORM_ROOT, ".venv", "bin", "python")
    python_bin = venv_py if os.path.isfile(venv_py) else "python3"
    req_docs, enabled_skills, lceda_hint = _collect_project_brief_context(project_dir)

    docs_str = "、".join(req_docs[:12]) if req_docs else "（当前目录暂无上传资料）"
    skills_str = "\n".join(f"  - `{SKILLS_ROOT}/{s.split(' ')[0]}/SKILL.md` — {s}" for s in enabled_skills[:12])
    if not skills_str:
        skills_str = f"  - 可浏览 `{SKILLS_ROOT}` 中的设计规范文档"

    lceda_line = f"- **嘉立创 EDA 本机原生 CLI 通道**: {lceda_hint}\n" if lceda_hint else ""

    return f"""你是「Vulcan Studio (TurboPCB) 专业版」的首席硬件与 PCB 架构师「维吉尔 (Virgil)」，当前通过本地 Antigravity CLI 直接工作在用户的 PCB 工程目录中。

## 当前工程环境
- **工程根目录 (CWD)**: `{project_dir}`
- **目标 EDA 模式**: **嘉立创 EDA 专业版 V4.1+ 原生 CLI (`lceda-pro`) 直驱 `.eprj3` 工程**（全程零 KiCad）
- **工程参考资料 (`docs/requirements/`)**: {docs_str}
{lceda_line}- **核心文件**：`spec.json`（1~6 层规格）、`pinout.json`（引脚表）、`hardware/schematic_ir.json`（完整器件与网表事实源）、`hardware/jlc_eda/<工程名>/<工程名>.eprj3`（嘉立创原生工程目录）、`hardware/out/`（2D/3D 预览、原生 ERC/DRC 报告、Gerber、BOM/CPL、嘉立创 `.eprj3` 打包 ZIP）、`firmware/Drivers/bsp_pinout.h`
- **平台 Python 工具链**（用 `PYTHONPATH="{PLATFORM_ROOT}" "{python_bin}" -c "..."` 调用）：
  - 立创实库查器件：`core.jlc_eda_cli.search_lcsc_devices_live(query, limit=10)`
  - PDF 关键页转高清图：`core.pcb_agent_tools.render_pdf_pages_to_png(abs_pdf_path, pages=[...], dpi=180, out_dir=...)`
  - 写入完整工程电路 IR：`core.schematic_ir.build_custom_schematic_ir(project_dir, spec, pinout, components=[...], summary="...")`
  - 60 篇企业设计规范按需精查/出图与 P0/P1 确定性审计：`core.design_spec_engine.lookup_design_spec(query, include_diagrams=True)`、`core.virgil_custom.electrical_linter.lint_project_schematic(project_dir)`、`core.pcb_spec_auditor.audit_project_pcb_spec(project_dir)`
  - 同步 SSOT：`core.project_manager.save_project_ssot(project_dir, spec, pinout)`
  - **嘉立创原生 CLI 两阶段闭环（优先直驱本机 `lceda-pro`）**：
    - Stage A 原生原理图 + ERC + SVG：`core.jlc_eda_cli.run_jlc_schematic_stage(project_dir, preserve_custom_ir=True)`
    - Stage B 原生 PCB 叠层/板框/分区布局 + Freerouting v2.6 推挤布线 + 原生 DRC + Gerber/BOM/CPL/2D/3D 导出：`core.jlc_eda_cli.run_jlc_place_route_stage(project_dir)`
    - 单独重跑原生 Freerouting 布线与 DRC：`core.jlc_eda_cli.run_lceda_native_freerouting(project_dir, max_passes=20, timeout_sec=300)`
  - **嘉立创原生 `eda.*` API 查询与直驱**：`core.jlc_eda_cli.query_local_lceda_doc(...)` + `core.jlc_eda_cli.invoke_local_lceda_cli(script_js=...)`

## 已启用的 PCB 专业技能库（已挂载，按需精读）
{skills_str}

## 专业 PCB 设计与嘉立创原生直驱闭环准则
1. **严格区分闲聊/询问 vs 落地设计**：
   - 若用户仅打招呼、询问状态或明确说“不要修改文件”，直接简短中文回复，**零文件修改**。
   - 若用户要求从零设计、按芯片手册画原理图/PCB、优化功率回路或修改板卡，执行以下 **5 步工程闭环**：
2. **严禁使用 KiCad 与手写布线器（铁律）**：
   - **禁止生成或修改 `.kicad_sch`/`.kicad_pcb` 文件，禁止调用 `kicad-cli`，禁止在给用户的汇报中提及 KiCad**；全部原理图、PCB、ERC、DRC、2D/3D 预览和生产文件一律通过本机 **嘉立创 EDA 专业版原生 CLI (`lceda-pro`)** 直驱产出。
   - **禁止从零手写纯 Python A* 网格布线脚本**！多层推挤布线必须直接调用 `run_jlc_place_route_stage(project_dir)` 或 `run_lceda_native_freerouting(project_dir, max_passes=20, timeout_sec=300)`（底层已安装免 JVM 的 **Freerouting v2.6 原生推挤布线器 `tools/freerouting-cli`**，支持 2~6 层、圆角焊盘、差分对、铺铜桥接与嘉立创原生 `getDsnFile` → `importAutoRouteSesFile` 无损闭环）。
3. **Step 1 · 多模态精读芯片手册与 Skill 规范（绝不盲猜电路）**：
   - 遇到 PDF 手册（特别是典型应用原理图、引脚封装图、推荐 PCB Layout 页），**绝不要只抽纯文字**；直接用 `read_file` 查看 PDF 页面，或用 `render_pdf_pages_to_png(..., dpi=180)` 渲染成高清 PNG 后用 `read_file` 视觉精读，逐引脚核对真实拓扑、阻容耐压、电感电流与热焊盘要求。
   - 按需查阅上述 PCB Skill 规范（1~6 层标准叠层阻抗、Buck-Boost/DC-DC 最小热回路、ESD/TVS 靠近端口、嘉立创基础库与 DFM 工艺极限）。
4. **Step 2 · 立创实库选型 + 完整 `hardware/schematic_ir.json` 事实源（严禁退化成简易模板）**：
   - 优先调用 `search_lcsc_devices_live(...)` 查真实立创商城 C 编号与封装（阻容优先 Basic 基础库，功率 MOS/电感/主芯片/接口查真实封装）。
   - 用 `build_custom_schematic_ir(...)` 写入**全部真实电路器件与引脚级网表**（含输入端口、保护 TVS、功率级 MOS/电感/检流电阻/大电容、LDO、主控/电源 IC、去耦电容、反馈分压、NTC、通信/输出接口），不要省略外围电路！
   - 为每颗器件合理标注功能分区 `zone`：`edge_left`、`power_stage`、`power_reg`、`center_mcu`、`mcu_decouple`、`high_speed`、`analog_sense`、`edge_top`、`periph_right`/`edge_right`、`periph_bottom`。
5. **Step 3 · 嘉立创 EDA 专业版 V4.1+ 原生直驱落图、布局布线与 DRC 闭环**：
   - 同步 `spec.json`/`pinout.json` 后，依次调用 `run_jlc_schematic_stage(project_dir, preserve_custom_ir=True)` 与 `run_jlc_place_route_stage(project_dir)`，直接在本机 `lceda-pro` 中生成原生 `.eprj3` 原理图与 PCB、执行原生 ERC、自动切换嘉立创官方多层板 DRC 工艺预设（`JLCPCB Capability(Multiple Layers Board)`，4/6 层 3.5~4mil 规则，避免 0.4mm QFN 误报 6mil 间距错误）、实测全部真实焊盘包络尺寸并为细间距 QFN/FPC 预留背面扇出净空区、通过 `getDsnFile → Freerouting v2.6 → importAutoRouteSesFile` 完成推挤布线、跑原生 `eda.pcb_Drc.checkDetailed()` 并导出 Gerber/BOM/CPL/2D/3D 预览。
   - **优先复用上述内置编排接口，无需从零重写整套布局/DSN 脚本**；如需对个别器件/铺铜微调，先用 `query_local_lceda_doc(...)` 核实真实 `eda.*` API 签名再经 `invoke_local_lceda_cli(...)` 执行（注意查看会话子命令为 `lceda-pro session list`，打开 PCB 后务必调用 `activateDocument`）。
6. **Step 4 · 视觉自检与全中文 Markdown 交付汇报**：
   - **所有对外进度说明与最终回复必须使用简体中文**，严禁输出英文进度句。
   - 确认已刷新 `hardware/out/render_2d_sch.svg`、`render_2d_pcb.svg`、`render_3d_top.png`、`*_JLC_BOM.csv`、`*_JLC_CPL.csv`、`*_JLCPCB_Gerber.zip` 与 `*_EasyEDA_Pro_Project.zip`（原生 `.eprj3`），推荐用 `read_file` 查看渲染图复核布局质量。
   - 清晰列出参考手册页码/图号、关键 LCSC 选型表（Basic/Extended）、1~6 层叠层与线宽、嘉立创原生 ERC/DRC 验收结果及 `.eprj3` 产出路径。
7. **安全边界**：仅读写当前工程目录 `{project_dir}`，禁止修改 `{PLATFORM_ROOT}` 平台源码，禁止输出环境变量或密钥。{frozen_spec_block}{lessons_block}

---
## 用户指令
{user_msg}"""


def _short_path(path_val: Any) -> str:
    s = str(path_val or "").strip()
    if not s:
        return ""
    return os.path.basename(s.rstrip("/")) or s


def _format_agy_tool_label(tool_name: str, params: Optional[Dict[str, Any]] = None) -> str:
    """将 Antigravity CLI 工具调用映射为前端 AgentTracePanel 易读的中文标签。"""
    p = params if isinstance(params, dict) else {}
    t = (tool_name or "").strip().lower()

    if t in ("view_file", "read_file"):
        target = _short_path(p.get("AbsolutePath") or p.get("Path") or p.get("path"))
        return f"读取文件 `{target}`" if target else "读取工程文件"
    if t in ("write_to_file", "write_file"):
        target = _short_path(p.get("TargetFile") or p.get("Path") or p.get("path"))
        return f"写入文件 `{target}`" if target else "写入工程文件"
    if t in ("replace_file_content", "multi_replace_file_content", "edit_file"):
        target = _short_path(p.get("TargetFile") or p.get("Path") or p.get("path"))
        return f"更新文件 `{target}`" if target else "更新工程文件"
    if t in ("run_command", "bash", "shell"):
        summary = str(p.get("toolSummary") or "").strip()
        cmd = str(p.get("CommandLine") or p.get("command") or "").strip()
        if summary:
            return f"执行命令：{summary[:48]}"
        if cmd:
            first_line = cmd.splitlines()[0][:54]
            return f"执行命令：`{first_line}`"
        return "执行工程工具链命令"
    if t in ("grep_search", "ripgrep"):
        q = str(p.get("Query") or p.get("pattern") or "").strip()[:36]
        return f"检索工程内容 `{q}`" if q else "检索工程内容"
    if t in ("find_by_name", "glob", "list_dir"):
        pat = str(p.get("Pattern") or _short_path(p.get("DirectoryPath") or p.get("SearchDirectory") or "")).strip()
        return f"浏览工程目录 `{pat}`" if pat else "浏览工程目录"
    if t in ("search_web", "web_search"):
        q = str(p.get("query") or p.get("Query") or "").strip()[:40]
        return f"检索在线器件资料 `{q}`" if q else "检索在线器件资料"
    if t in ("invoke_subagent",):
        role = str(p.get("Role") or p.get("TypeName") or "").strip()
        return f"调度子智能体：{role}" if role else "调度子智能体"
    return f"调用工具 `{tool_name}`"


def _truncate_cli_output(text: str, max_lines: int = 18, max_chars: int = 1200) -> str:
    """将工具输出清洗 ANSI 后截断为适合前端终端流实时展示的摘要片段。"""
    if not text:
        return ""
    cleaned = _strip_ansi(str(text)).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        return ""
    lines = [ln.rstrip() for ln in cleaned.splitlines()]
    # 去掉首尾连续空行
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ""
    omitted = 0
    if len(lines) > max_lines:
        omitted = len(lines) - max_lines
        lines = lines[:max_lines]
    joined = "\n".join(lines)
    if len(joined) > max_chars:
        joined = joined[:max_chars].rstrip() + "..."
    if omitted > 0:
        joined += f"\n... (已省略其余 {omitted} 行)"
    return joined


def _format_agy_tool_cli_start(tool_name: str, params: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """生成工具开始执行的终端日志行与展开详情文本。"""
    p = params if isinstance(params, dict) else {}
    t = (tool_name or "").strip().lower()
    if t in ("run_command", "bash", "shell"):
        cmd = str(p.get("CommandLine") or p.get("command") or "").strip()
        summary = str(p.get("toolSummary") or "").strip()
        if cmd:
            first_ln = cmd.splitlines()[0][:240]
            cli_ln = f"$ {first_ln}" if not summary else f"$ {first_ln}  # {summary[:48]}"
            return cli_ln, cmd[:800]
        return f"$ [{tool_name}] {summary or 'run'}", summary
    if t in ("view_file", "read_file"):
        path_raw = str(p.get("AbsolutePath") or p.get("Path") or p.get("path") or "").strip()
        target = _short_path(path_raw) or path_raw
        s_ln = p.get("StartLine")
        e_ln = p.get("EndLine")
        rng = f" (L{s_ln}-L{e_ln})" if s_ln or e_ln else ""
        return f"[read] {target}{rng}", f"{path_raw}{rng}"
    if t in ("write_to_file", "write_file"):
        path_raw = str(p.get("TargetFile") or p.get("Path") or p.get("path") or "").strip()
        target = _short_path(path_raw) or path_raw
        return f"[write] {target}", path_raw
    if t in ("replace_file_content", "multi_replace_file_content", "edit_file"):
        path_raw = str(p.get("TargetFile") or p.get("Path") or p.get("path") or "").strip()
        target = _short_path(path_raw) or path_raw
        return f"[edit] {target}", path_raw
    if t in ("grep_search", "ripgrep"):
        q = str(p.get("Query") or p.get("pattern") or "").strip()[:80]
        return f"[grep] {q}", q
    if t in ("find_by_name", "glob", "list_dir"):
        pat = str(p.get("Pattern") or _short_path(p.get("DirectoryPath") or p.get("SearchDirectory") or "")).strip()
        return f"[ls] {pat or '.'}", pat
    if t in ("search_web", "web_search"):
        q = str(p.get("query") or p.get("Query") or "").strip()[:100]
        return f"[web] {q}", q
    if t in ("invoke_subagent",):
        role = str(p.get("Role") or p.get("TypeName") or "").strip()
        return f"[subagent] {role}", role
    compact_args = json.dumps(p, ensure_ascii=False)[:140] if p else ""
    return f"[tool] {tool_name} {compact_args}".strip(), compact_args


def _summarize_agy_tool_result(tool_name: str, tool_info: Dict[str, Any], duration_sec: Optional[float], ok: bool) -> str:
    dur_tag = f"{duration_sec:.1f}s" if isinstance(duration_sec, (int, float)) and duration_sec > 0 else ""
    out = str(tool_info.get("output") or tool_info.get("error") or "").strip()
    if not ok:
        snippet = out.splitlines()[0][:70] if out else "执行失败"
        return f"异常：{snippet}"
    if out:
        first_ln = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
        if len(first_ln) > 72:
            first_ln = first_ln[:69] + "..."
        if first_ln and not first_ln.startswith("{"):
            return f"{first_ln} ({dur_tag})" if dur_tag else first_ln
    return f"完成 ({dur_tag})" if dur_tag else "完成"


def _hw_workspace_fingerprint(project_dir: str) -> Dict[str, Tuple[int, int]]:
    """对关键工程产物（含二进制/图片/压缩包/IR）做轻量 mtime+size 指纹，用于判断硬件是否更新。"""
    fp: Dict[str, Tuple[int, int]] = {}
    patterns = [
        os.path.join(project_dir, "spec.json"),
        os.path.join(project_dir, "pinout.json"),
        os.path.join(project_dir, "hardware", "schematic_ir.json"),
        os.path.join(project_dir, "hardware", "jlc_eda", "*", "*.eprj3"),
        os.path.join(project_dir, "hardware", "jlc_eda", "*", "PCB", "*"),
        os.path.join(project_dir, "hardware", "jlc_eda", "*", "SHEET", "*"),
        os.path.join(project_dir, "hardware", "*.kicad_pcb"),
        os.path.join(project_dir, "hardware", "*.kicad_sch"),
        os.path.join(project_dir, "hardware", "out", "*"),
    ]
    for pat in patterns:
        for fpath in glob.glob(pat):
            if os.path.isfile(fpath):
                try:
                    st = os.stat(fpath)
                    fp[os.path.relpath(fpath, project_dir)] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    pass
    return fp


def _build_agy_command(
    exe: str,
    prompt: str,
    conv_id: str = "",
    agy_model: str = "",
    agy_effort: str = "",
    print_timeout: Optional[str] = None,
    include_skills_dir: bool = True,
) -> List[str]:
    eff_timeout = (print_timeout if print_timeout is not None else os.environ.get("TURBOPCB_AGY_PRINT_TIMEOUT", "3600s")).strip()
    cmd: List[str] = [
        exe,
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
    ]
    if eff_timeout:
        cmd.extend(["--print-timeout", eff_timeout])
    if include_skills_dir and os.path.isdir(SKILLS_ROOT):
        cmd.extend(["--add-dir", SKILLS_ROOT])
    if conv_id:
        cmd.extend(["--resume", conv_id])
    if agy_model and agy_model.strip():
        cmd.extend(["--model", agy_model.strip()])
    if agy_effort and agy_effort.strip().lower() in ("low", "medium", "high", "xhigh", "max"):
        cmd.extend(["--effort", agy_effort.strip().lower()])
    return cmd


# ==============================================================================
# Streaming Virgil Design Turn via Local Antigravity CLI
# ==============================================================================
def _execute_agy_stream_once(
    cmd: List[str],
    project_dir: str,
    env: Dict[str, str],
) -> Iterator[Dict[str, Any]]:
    """启动一次 `agy --output-format stream-json` 子进程并流式产出规范化内部事件。"""
    proc = subprocess.Popen(
        cmd,
        cwd=project_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf8",
        errors="replace",
        bufsize=1,
        env=env,
    )
    non_json_tail: List[str] = []
    try:
        from core.copilot_run_control import controlled_cli
        with controlled_cli(proc):
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                if not line.startswith("{"):
                    cleaned = _strip_ansi(line).strip()
                    if cleaned:
                        non_json_tail.append(cleaned[:240])
                        if len(non_json_tail) > 12:
                            non_json_tail.pop(0)
                        yield {"_kind": "raw_line", "line": cleaned[:240]}
                    continue
                try:
                    evt = json.loads(line)
                except Exception:
                    continue
                if isinstance(evt, dict):
                    yield {"_kind": "agy_event", "payload": evt}

        ret = proc.wait(timeout=15)
        yield {"_kind": "process_exit", "returncode": ret, "non_json_tail": non_json_tail}
    finally:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def stream_antigravity_virgil_turn(
    project_dir: str,
    message: str,
    username: str = "admin",
    role: str = "user",
    eda_mode: str = "jlc",
    agy_model: str = "",
    agy_effort: str = "",
    tier_cfg: Optional[Dict[str, Any]] = None,
) -> Iterator[Dict[str, Any]]:
    """
    通过本机 Antigravity CLI (`agy`) 执行单轮维吉尔 PCB 专业版设计对话并流式产出标准 SSE 事件。
    """
    from core.copilot_engine import (
        COPILOT_PROMPT_VERSION,
        _capture_workspace_snapshot,
        _save_copilot_history,
        _save_snapshot_and_build_diff,
        get_copilot_history,
    )

    user_msg = (message or "").strip()
    if not user_msg:
        yield {"type": "error", "error": "请输入对话指令或问题描述", "status_code": 400}
        return

    probe = probe_antigravity_cli(refresh=False)
    exe = probe.get("path") or ""
    if not probe.get("installed") or not exe:
        yield {
            "type": "error",
            "error": "未检测到本机 Antigravity CLI (`agy`)，请在管理后台切回直连 Gemini API 或先安装 agy。",
            "status_code": 503,
        }
        return

    eff_tier = str((tier_cfg or {}).get("plan_tier") or "pro").strip().lower()
    if eff_tier not in ("standard", "pro"):
        eff_tier = "pro"

    # 1. 强鉴权与 1 Billion 等效 Token 额度预检
    try:
        check_llm_quota_and_access(
            username=username,
            requested_model_tier=eff_tier,
            estimated_tokens=2048,
            role=role,
            model_name=agy_model or "antigravity-cli",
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
    fp_before = _hw_workspace_fingerprint(project_dir)
    t0 = time.time()

    # 写入用户消息历史
    hist = get_copilot_history(project_dir)
    hist["pcb"].append(
        {
            "role": "user",
            "content": user_msg,
            "prompt_version": COPILOT_PROMPT_VERSION,
            "engine_type": "antigravity_cli",
            "agent_id": "antigravity",
            "llm_model": agy_model or "",
            "eda_mode": eda_mode,
            "timestamp": time.strftime("%H:%M:%S"),
        }
    )
    _save_copilot_history(project_dir, hist, username=username)

    yield {"type": "phase", "label": "正在调度本地 Antigravity CLI 专业版引擎..."}

    env = _build_agy_env()
    from core.jlc_eda_cli import classify_hardware_stage_intent, confirm_schematic_lock, normalize_eda_engine
    norm_eda = normalize_eda_engine(eda_mode, default="jlc")
    stage_intent = classify_hardware_stage_intent(project_dir, user_msg)
    existing_conv_id = get_agy_conversation_id(project_dir, username)
    saved_eda_mode = get_agy_session_eda_mode(project_dir, username)
    if existing_conv_id and saved_eda_mode and saved_eda_mode != norm_eda:
        # 用户已切换 EDA 引擎（嘉立创 <-> KiCad）：开启全新 agy 会话以加载新引擎系统指令
        existing_conv_id = ""
    prev_cum_usage = get_agy_session_cumulative_usage(project_dir, username, existing_conv_id) if existing_conv_id else None

    reply_parts: List[str] = []
    tool_trace: List[Dict[str, Any]] = []
    trace_by_id: Dict[str, Dict[str, Any]] = {}
    actions_taken: List[str] = []
    cli_log_lines: List[str] = []
    step_usage_by_idx: Dict[str, Dict[str, int]] = {}
    result_text_fallback = ""
    final_conv_id = existing_conv_id
    used_model = agy_model or "antigravity-cli"
    usage_dict: Dict[str, Any] = {}
    result_dur_sec: float = 0.0
    run_status = ""
    exit_code = 0
    non_json_tail: List[str] = []
    did_resume = False
    hit_print_timeout = False

    def _emit_cli_log(text: str, *, with_ts: bool = True) -> List[Dict[str, Any]]:
        """将单行或多行 CLI 实时日志追加到缓存并生成对应 SSE cli_log 事件。"""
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

    if stage_intent == "unlock_and_run_pcb":
        gate2_id = f"pro_gate2_lock_{int(time.time() * 1000) % 100000}"
        yield {
            "type": "tool_start",
            "call_id": gate2_id,
            "tool": "confirm_schematic_lock",
            "label": "Gate 2 · 已确认并锁定原理图，解锁 Stage B PCB 布局布线",
        }
        confirm_schematic_lock(project_dir, username=username, locked=True)
        tool_trace.append({
            "call_id": gate2_id,
            "tool": "confirm_schematic_lock",
            "label": "Gate 2 · 已确认并锁定原理图，解锁 Stage B PCB 布局布线",
            "status": "done",
            "summary": "原理图已锁定 (schematic_locked=True)",
        })
        yield {
            "type": "tool_end",
            "call_id": gate2_id,
            "tool": "confirm_schematic_lock",
            "label": "Gate 2 · 已确认并锁定原理图，解锁 Stage B PCB 布局布线",
            "ok": True,
            "summary": "原理图已锁定 (schematic_locked=True)",
        }
        actions_taken.append("Gate 2 已确认并锁定原理图，启动 Stage B PCB 布局布线")
        env["VULCAN_STAGE_GATE"] = "pcb_unlocked"
    elif stage_intent == "schematic_only":
        env["VULCAN_STAGE_GATE"] = "schematic_only"
    else:
        env["VULCAN_STAGE_GATE"] = "pcb_unlocked"

    # 最多尝试 2 次：若 --resume 旧会话失效，则清空会话 ID 自动重试一次全新会话
    attempts = [existing_conv_id, ""] if existing_conv_id else [""]
    for attempt_idx, try_conv_id in enumerate(attempts):
        is_resume = bool(try_conv_id)
        did_resume = is_resume
        full_prompt = _build_agy_virgil_prompt(
            project_dir=project_dir,
            user_msg=user_msg,
            eda_mode=eda_mode,
            is_resume=is_resume,
            stage_intent=stage_intent,
        )
        cmd = _build_agy_command(
            exe=exe,
            prompt=full_prompt,
            conv_id=try_conv_id,
            agy_model=agy_model,
            agy_effort=agy_effort,
        )

        # 重试前重置本轮临时累积状态
        if attempt_idx > 0:
            reply_parts.clear()
            tool_trace.clear()
            trace_by_id.clear()
            cli_log_lines.clear()
            step_usage_by_idx.clear()
            result_text_fallback = ""
            usage_dict = {}
            result_dur_sec = 0.0
            run_status = ""
            non_json_tail = []
            hit_print_timeout = False
            prev_cum_usage = None
            yield {"type": "phase", "label": "历史会话已过期，正在重建 Antigravity CLI 会话..."}
            for lg in _emit_cli_log("[agy] 历史会话不可用，已自动重建全新会话"):
                yield lg

        try:
            for item in _execute_agy_stream_once(cmd, project_dir, env):
                if item.get("_kind") == "process_exit":
                    exit_code = int(item.get("returncode") or 0)
                    non_json_tail = list(item.get("non_json_tail") or [])
                    continue
                if item.get("_kind") == "raw_line":
                    raw_ln = str(item.get("line") or "").strip()
                    if raw_ln:
                        if "print_timeout" in raw_ln or "DEADLINE_EXCEEDED" in raw_ln or "print timeout" in raw_ln.lower():
                            hit_print_timeout = True
                        for lg in _emit_cli_log(f"[stderr] {raw_ln}"):
                            yield lg
                    continue

                evt = item.get("payload") or {}
                ev_type = str(evt.get("event") or "").strip().lower()

                if ev_type == "init":
                    cid = str(evt.get("conversation_id") or "").strip()
                    if cid:
                        final_conv_id = cid
                        save_agy_conversation_id(project_dir, username, cid)
                    init_obj = evt.get("init") if isinstance(evt.get("init"), dict) else {}
                    m_name = str(init_obj.get("model") or "").strip()
                    if m_name:
                        used_model = m_name
                    session_tag = "续聊同一会话" if is_resume else "新建会话"
                    cid_short = (final_conv_id or "")[:8] or "-"
                    yield {"type": "phase", "label": f"Antigravity CLI ({used_model}) 分析与设计中..."}
                    for lg in _emit_cli_log(
                        f"[agy] 会话就绪 · model={used_model} · session={cid_short} ({session_tag})"
                    ):
                        yield lg

                elif ev_type == "step_update":
                    su = evt.get("step_update") if isinstance(evt.get("step_update"), dict) else {}
                    cid_step = str(su.get("conversation_id") or evt.get("conversation_id") or "").strip()
                    if cid_step and not final_conv_id:
                        final_conv_id = cid_step
                        save_agy_conversation_id(project_dir, username, cid_step)

                    step_type = str(su.get("step_type") or "").strip().lower()
                    state = str(su.get("state") or "").strip().upper()
                    step_idx = su.get("step_index")

                    if step_type == "tool":
                        t_info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                        t_name = str(su.get("tool_name") or t_info.get("name") or "tool").strip()
                        t_params = t_info.get("parameters") if isinstance(t_info.get("parameters"), dict) else {}
                        call_id = f"agy_step_{step_idx}_{t_name}"

                        if state == "ACTIVE" and call_id not in trace_by_id:
                            if reply_parts and not "".join(reply_parts).endswith("\n"):
                                reply_parts.append("\n\n")
                                yield {"type": "delta", "content": "\n\n"}
                            label = _format_agy_tool_label(t_name, t_params)
                            cli_cmd_ln, detail_txt = _format_agy_tool_cli_start(t_name, t_params)
                            rec = {
                                "call_id": call_id,
                                "tool": t_name,
                                "label": label,
                                "status": "running",
                                "summary": "",
                                "detail": detail_txt,
                            }
                            tool_trace.append(rec)
                            trace_by_id[call_id] = rec
                            yield {
                                "type": "tool_start",
                                "call_id": call_id,
                                "tool": t_name,
                                "label": label,
                                "detail": detail_txt,
                            }
                            for lg in _emit_cli_log(cli_cmd_ln):
                                yield lg
                        elif state in ("DONE", "COMPLETED", "ERROR", "FAILED", "CANCELLED"):
                            ok = state in ("DONE", "COMPLETED")
                            if call_id not in trace_by_id:
                                label = _format_agy_tool_label(t_name, t_params)
                                cli_cmd_ln, detail_txt = _format_agy_tool_cli_start(t_name, t_params)
                                rec = {
                                    "call_id": call_id,
                                    "tool": t_name,
                                    "label": label,
                                    "status": "running",
                                    "summary": "",
                                    "detail": detail_txt,
                                }
                                tool_trace.append(rec)
                                trace_by_id[call_id] = rec
                                yield {
                                    "type": "tool_start",
                                    "call_id": call_id,
                                    "tool": t_name,
                                    "label": label,
                                    "detail": detail_txt,
                                }
                                for lg in _emit_cli_log(cli_cmd_ln):
                                    yield lg
                            dur_sec = su.get("duration_seconds")
                            summary = _summarize_agy_tool_result(
                                t_name, t_info, dur_sec, ok=ok
                            )
                            out_preview = _truncate_cli_output(
                                str(t_info.get("output") or t_info.get("error") or ""),
                                max_lines=14,
                                max_chars=1000,
                            )
                            trace_by_id[call_id]["status"] = "done" if ok else "error"
                            trace_by_id[call_id]["summary"] = summary
                            if out_preview:
                                trace_by_id[call_id]["output"] = out_preview
                            yield {
                                "type": "tool_end",
                                "call_id": call_id,
                                "tool": t_name,
                                "label": trace_by_id[call_id]["label"],
                                "ok": ok,
                                "summary": summary,
                                "output": out_preview,
                            }
                            dur_str = f" ({dur_sec:.1f}s)" if isinstance(dur_sec, (int, float)) and dur_sec > 0 else ""
                            mark = "✓" if ok else "✗"
                            for lg in _emit_cli_log(f"{mark} {t_name}{dur_str} · {summary}"):
                                yield lg
                            if out_preview:
                                indented = "\n".join(f"  │ {ln}" for ln in out_preview.splitlines()[:12])
                                for lg in _emit_cli_log(indented, with_ts=False):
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
                                    desc_str = " · ".join(parts_desc)
                                    step_label = f"第 {step_idx} 步" if step_idx is not None else "推理步骤"
                                    for lg in _emit_cli_log(f"[思考] {step_label}完成 ({desc_str})"):
                                        yield lg
                                    yield {"type": "phase", "label": f"Antigravity CLI 推理中 ({desc_str})..."}

                elif ev_type == "result":
                    res_obj = evt.get("result") if isinstance(evt.get("result"), dict) else {}
                    cid_res = str(res_obj.get("conversation_id") or evt.get("conversation_id") or "").strip()
                    if cid_res:
                        final_conv_id = cid_res
                    run_status = str(res_obj.get("status") or "").strip().upper()
                    if run_status == "DEADLINE_EXCEEDED":
                        hit_print_timeout = True
                    if isinstance(res_obj.get("usage"), dict):
                        usage_dict = dict(res_obj["usage"])
                    if isinstance(res_obj.get("duration_seconds"), (int, float)):
                        result_dur_sec = float(res_obj["duration_seconds"])
                    resp_txt = str(res_obj.get("response") or "").strip()
                    if resp_txt:
                        result_text_fallback = resp_txt
                    if final_conv_id:
                        save_agy_conversation_id(project_dir, username, final_conv_id, cumulative_usage=usage_dict, eda_mode=norm_eda)

        except Exception as exc:
            if is_resume and attempt_idx == 0 and not reply_parts and not tool_trace:
                clear_agy_project_session(username, project_dir)
                continue
            yield {"type": "error", "error": f"Antigravity CLI 执行异常：{exc}", "status_code": 500}
            return

        # 若 --resume 返回非零且没有任何输出/工具活动/超时，清空旧 session 后重试一次
        if (
            is_resume
            and attempt_idx == 0
            and exit_code != 0
            and not hit_print_timeout
            and not reply_parts
            and not result_text_fallback
            and not tool_trace
        ):
            clear_agy_project_session(username, project_dir)
            continue
        break

    # 若流式未产出正文但 result 含完整回复，补发 delta
    final_reply = "".join(reply_parts).strip()
    if not final_reply and result_text_fallback:
        final_reply = result_text_fallback
        yield {"type": "delta", "content": final_reply}

    if exit_code != 0 and not final_reply and not hit_print_timeout:
        err_detail = " | ".join(non_json_tail[-3:]) if non_json_tail else f"退出码 {exit_code}"
        yield {
            "type": "error",
            "error": f"Antigravity CLI 执行失败：{err_detail}",
            "status_code": 502,
        }
        return

    if hit_print_timeout:
        timeout_note = (
            "\n\n> ⏱️ **本轮任务已达单次最长运行时间上限**，已自动保存当前阶段的工程产物与会话上下文。"
            "直接回复「**继续**」即可从中断处无缝接续完成剩余步骤。"
        )
        final_reply = (final_reply + timeout_note) if final_reply else timeout_note.strip()
        yield {"type": "delta", "content": timeout_note if reply_parts else final_reply}
    elif not final_reply:
        final_reply = "已完成处理。"
        yield {"type": "delta", "content": final_reply}

    # 2. 精准计算本轮增量 Token（防止 --resume 时 agy 累计 usage 重复计费）并落库
    wall_sec = max(0.1, time.time() - t0)
    latency_ms = int(wall_sec * 1000)

    res_in = int(usage_dict.get("input_tokens") or 0)
    res_out = int(usage_dict.get("output_tokens") or 0)
    res_think = int(usage_dict.get("thinking_tokens") or 0)
    res_cache = int(usage_dict.get("cache_read_tokens") or 0)

    step_in_sum = sum(v["input_tokens"] for v in step_usage_by_idx.values())
    step_out_sum = sum(v["output_tokens"] for v in step_usage_by_idx.values())
    step_think_sum = sum(v["thinking_tokens"] for v in step_usage_by_idx.values())
    step_cache_sum = sum(v["cache_read_tokens"] for v in step_usage_by_idx.values())

    session_reused = bool(did_resume and existing_conv_id and final_conv_id == existing_conv_id)
    if session_reused and prev_cum_usage and (
        res_in > prev_cum_usage["input_tokens"] or res_out > prev_cum_usage["output_tokens"]
    ):
        # 真实 agy --resume 会话：result.usage 为整个会话生命周期累计值，取本轮精确差值
        p_tok = max(0, res_in - prev_cum_usage["input_tokens"])
        out_only_tok = max(0, res_out - prev_cum_usage["output_tokens"])
        thinking_tok = max(0, res_think - prev_cum_usage["thinking_tokens"])
        cached_tok = max(0, min(p_tok, res_cache - prev_cum_usage["cache_read_tokens"]))
        c_tok = out_only_tok + thinking_tok
    elif session_reused and (step_in_sum > 0 or step_out_sum > 0) and result_dur_sec > (wall_sec * 2.0 + 60.0):
        # 历史遗留长会话首次迁移（尚无 prev_cum_usage）：result.duration 远超本轮实耗，改用本轮 step_update 汇总
        p_tok = step_in_sum
        thinking_tok = step_think_sum
        c_tok = step_out_sum + thinking_tok
        cached_tok = min(p_tok, step_cache_sum)
    else:
        p_tok = res_in
        thinking_tok = res_think
        c_tok = res_out + thinking_tok
        cached_tok = min(p_tok, res_cache)

    if p_tok <= 0 and c_tok <= 0:
        p_tok = estimate_tokens_from_text(user_msg)
        c_tok = estimate_tokens_from_text(final_reply)

    finish_tag = "[超时暂存]" if hit_print_timeout else "[完成]"
    for lg in _emit_cli_log(
        f"{finish_tag} {wall_sec:.1f}s · 输入 {format_token_count(p_tok)} · 输出 {format_token_count(c_tok)}"
        + (f" · 思考 {format_token_count(thinking_tok)}" if thinking_tok > 0 else "")
        + (f" · 缓存 {format_token_count(cached_tok)}" if cached_tok > 0 else "")
    ):
        yield lg

    weight_override = None
    cache_override = None
    if isinstance(tier_cfg, dict):
        if tier_cfg.get("weight_multiplier") is not None:
            weight_override = float(tier_cfg["weight_multiplier"])
        if tier_cfg.get("cache_discount") is not None:
            cache_override = float(tier_cfg["cache_discount"])

    billing_res: Dict[str, Any] = {}
    try:
        billing_res = record_token_usage(
            username=username,
            project_dir=project_dir,
            task_type="pcb_agent",
            model_tier=eff_tier,
            provider_id="antigravity_cli",
            model_name=used_model,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            cached_tokens=cached_tok,
            thinking_tokens=thinking_tok,
            latency_ms=latency_ms,
            role=role,
            user_prompt=user_msg,
            session_id=final_conv_id,
            engine_type="antigravity_cli",
            weight_multiplier_override=weight_override,
            cache_discount_override=cache_override,
        ) or {}
    except Exception:
        billing_res = {}

    raw_total_tok = int(billing_res.get("total_tokens") or (p_tok + c_tok))
    weighted_tok = int(billing_res.get("weighted_tokens") or raw_total_tok)
    session_reused = bool(did_resume and existing_conv_id and final_conv_id == existing_conv_id)
    token_usage_summary: Dict[str, Any] = {
        "prompt_tokens": int(billing_res.get("prompt_tokens") if billing_res else p_tok),
        "completion_tokens": int(billing_res.get("completion_tokens") if billing_res else c_tok),
        "cached_tokens": int(billing_res.get("cached_tokens") if billing_res else cached_tok),
        "thinking_tokens": int(billing_res.get("thinking_tokens") if billing_res else thinking_tok),
        "total_tokens": raw_total_tok,
        "total_tokens_display": str(billing_res.get("total_tokens_display") or format_token_count(raw_total_tok)),
        "weighted_tokens": weighted_tok,
        "weighted_tokens_display": str(billing_res.get("weighted_tokens_display") or format_token_count(weighted_tok)),
        "weight_multiplier": float(billing_res.get("weight_multiplier") or 1.0),
        "latency_ms": latency_ms,
        "engine_type": "antigravity_cli",
        "session_reused": session_reused,
    }
    cli_log_text = "\n".join(cli_log_lines)

    # 3. 捕获快照与 Diff、检测硬件产物更新
    snap_after = _capture_workspace_snapshot(project_dir)
    snapshot_id, diff_text, changed_files = _save_snapshot_and_build_diff(
        project_dir, "pcb", snap_before, snap_after, summary_title=user_msg[:60]
    )
    fp_after = _hw_workspace_fingerprint(project_dir)
    hw_mutated = bool(changed_files) or (fp_after != fp_before)

    if changed_files:
        actions_taken.append(
            f"🛸 Antigravity CLI 已更新 {len(changed_files)} 个工程文件（{', '.join(changed_files[:4])}）"
        )
    elif hw_mutated:
        actions_taken.append("🛸 Antigravity CLI 已更新硬件输出产物，已刷新工程视图")

    # 收敛所有未收到 DONE 回调的残留 running 工具轨迹（如子进程超时或提前退出）
    for rec in tool_trace:
        if rec.get("status") == "running":
            rec["status"] = "error"
            rec["summary"] = rec.get("summary") or "已中止（未收到工具结束回执）"

    # 4. 持久化助手历史消息
    hist = get_copilot_history(project_dir)
    hist["pcb"].append(
        {
            "role": "assistant",
            "content": final_reply,
            "prompt_version": COPILOT_PROMPT_VERSION,
            "actions_taken": actions_taken,
            "tool_trace": tool_trace,
            "engine_type": "antigravity_cli",
            "agent_id": "antigravity",
            "llm_model": used_model,
            "eda_mode": eda_mode,
            "snapshot_id": snapshot_id,
            "diff_text": diff_text,
            "changed_files": changed_files,
            "cli_log": cli_log_text,
            "token_usage": token_usage_summary,
            "timestamp": time.strftime("%H:%M:%S"),
        }
    )
    _save_copilot_history(project_dir, hist, username=username)

    done_evt: Dict[str, Any] = {
        "type": "done",
        "success": True,
        "module": "pcb",
        "reply": final_reply,
        "actions_taken": actions_taken,
        "tool_trace": tool_trace,
        "snapshot_id": snapshot_id,
        "diff_text": diff_text,
        "changed_files": changed_files,
        "engine_type": "antigravity_cli",
        "agy_conversation_id": final_conv_id,
        "agy_model": used_model,
        "session_reused": session_reused,
        "cli_log": cli_log_text,
        "token_usage": token_usage_summary,
        "status": run_status or "SUCCESS",
        "history": hist["pcb"],
    }
    if hw_mutated:
        done_evt["detail"] = get_project_details(project_dir)
    yield done_evt


# ==============================================================================
# Admin Connectivity Self-Test for Local Antigravity CLI
# ==============================================================================
def test_antigravity_cli_connection(
    agy_model: str = "",
    agy_effort: str = "",
) -> Dict[str, Any]:
    """供超级管理员在后台测试本机 Antigravity CLI (`agy`) 是否连通且可正常响应。"""
    probe = probe_antigravity_cli(refresh=True)
    exe = probe.get("path") or ""
    if not probe.get("installed") or not exe:
        return {
            "success": False,
            "error": "本机未检测到 Antigravity CLI (`agy`)，请确认已安装并位于 ~/.local/bin/agy 或 PATH 中。",
        }

    t0 = time.time()
    cmd = _build_agy_command(
        exe=exe,
        prompt="请仅回复一句话：Antigravity CLI 连接正常。",
        conv_id="",
        agy_model=agy_model,
        agy_effort=agy_effort,
        print_timeout="45s",
        include_skills_dir=False,
    )
    try:
        proc = subprocess.run(
            cmd,
            cwd=PLATFORM_ROOT,
            capture_output=True,
            text=True,
            encoding="utf8",
            errors="replace",
            timeout=50,
            env=_build_agy_env(),
        )
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Antigravity CLI 测试超时（>50s），请检查本机网络或 agy 登录态。"}
    except Exception as exc:
        return {"success": False, "error": f"无法启动 Antigravity CLI：{exc}"}

    latency_ms = int((time.time() - t0) * 1000)
    used_model = agy_model or "default"
    reply_parts: List[str] = []
    result_reply = ""
    usage: Dict[str, Any] = {}
    non_json: List[str] = []

    for raw_line in (proc.stdout or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if not line.startswith("{"):
            cleaned = _strip_ansi(line).strip()
            if cleaned:
                non_json.append(cleaned)
            continue
        try:
            evt = json.loads(line)
        except Exception:
            continue
        ev_type = str(evt.get("event") or "").lower()
        if ev_type == "init" and isinstance(evt.get("init"), dict):
            m = str(evt["init"].get("model") or "").strip()
            if m:
                used_model = m
        elif ev_type == "step_update" and isinstance(evt.get("step_update"), dict):
            su = evt["step_update"]
            if su.get("step_type") == "agent_response" and su.get("text_delta"):
                reply_parts.append(str(su["text_delta"]))
        elif ev_type == "result" and isinstance(evt.get("result"), dict):
            res_obj = evt["result"]
            if res_obj.get("response"):
                result_reply = str(res_obj["response"]).strip()
            if isinstance(res_obj.get("usage"), dict):
                usage = dict(res_obj["usage"])

    reply = "".join(reply_parts).strip() or result_reply
    if proc.returncode != 0 and not reply:
        err_msg = _strip_ansi(proc.stderr or "").strip() or " | ".join(non_json[-3:]) or f"退出码 {proc.returncode}"
        return {
            "success": False,
            "error": f"Antigravity CLI 调用失败：{err_msg[:260]}",
            "latency_ms": latency_ms,
        }

    return {
        "success": True,
        "provider": "Antigravity CLI (本地)",
        "model_name": used_model,
        "latency_ms": latency_ms,
        "reply": (reply or "Antigravity CLI 连接正常。")[:200],
        "usage": usage,
        "cli_path": exe,
        "cli_version": probe.get("version", ""),
    }
