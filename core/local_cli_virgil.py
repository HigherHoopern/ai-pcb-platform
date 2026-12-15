#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio 维吉尔 (Virgil) · 本地 Codex CLI / Claude Code CLI 驱动本地模型流式设计桥接引擎

能力与设计原则：
  1. 支持使用本机安装的 **Codex CLI (`codex exec --json`)** 或 **Claude Code CLI (`claude -p --bare --output-format stream-json`)**
     作为主设计智能体，直接驱动管理后台配置的本地/私有或云端模型（如 `Qwen3.8-27B` vLLM `/v1/responses` 与 `/v1/messages`）。
  2. 复用该版本下方已配置的 `base_url`、`api_key`、`model_name`，零额外配置、不污染用户的 `~/.codex` 或 `~/.claude` 设置。
  3. 针对本地 32K 上下文模型专门优化：
     - Claude Code 自动开启 `--bare --system-prompt --tools Bash,Read,Edit,Write,Glob,Grep`，将开场上下文压缩到 ~1.5K tokens；
     - Codex CLI 使用 `--ignore-user-config` 临时覆写自定义 `model_providers.turbopcb_local` 指向目标 `base_url`；
     - 自动检测局域网/本机 IP 绕过系统代理，确保零延迟直连本地 vLLM；
     - 实时通过 `_StreamThinkFilter` 过滤模型思考标签，并将工具调用与文本增量映射为维吉尔标准 SSE 事件。
  4. 按 `(engine, username, project_dir)` 持久化会话 ID（`docs/cli_sessions.json`），支持多轮续聊、清空同步重置、
     执行前后快照 Diff / 一键撤销、硬件刷新与 1B 加权 Token 账本计量。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

from core.agent_runner import find_executable
from core.antigravity_virgil import (
    PLATFORM_ROOT,
    _collect_project_brief_context,
    _hw_workspace_fingerprint,
    _short_path,
    _strip_ansi,
    _truncate_cli_output,
    probe_antigravity_cli,
)
from core.billing_engine import (
    PlanUpgradeRequiredError,
    QuotaExceededError,
    check_llm_quota_and_access,
    estimate_tokens_from_text,
    format_token_count,
    record_token_usage,
)
from core.llm_client import _StreamThinkFilter
from core.model_router import PRO_CODEX_EFFORT, PRO_CODEX_MODEL
from core.project_manager import get_project_details
from core.skill_marketplace import SKILLS_ROOT

SUPPORTED_CLI_ENGINES = ("antigravity_cli", "codex_cli", "claude_cli")
SUPPORTED_DESIGN_ENGINES = ("llm_api", "antigravity_cli", "codex_cli", "claude_cli")

_LOCAL_CLI_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_LOCAL_CLI_TTL = 300.0


def _is_local_or_lan_url(url: str) -> bool:
    u = (url or "").strip().lower()
    return any(h in u for h in ("127.0.0.1", "localhost", "0.0.0.0", "192.168.", "10.", "100.", "172."))


def _probe_single_cli(binaries: List[str], version_arg: str = "--version") -> Dict[str, Any]:
    exe = find_executable(binaries)
    if not exe:
        return {"installed": False, "path": "", "version": ""}
    env = os.environ.copy()
    exe_dir = os.path.dirname(exe)
    extra_bins = [exe_dir, os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    cur_path = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    for b in extra_bins:
        if b and os.path.isdir(b) and b not in cur_path:
            cur_path.insert(0, b)
    env["PATH"] = os.pathsep.join(cur_path)
    version_str = "已就绪"
    try:
        vp = subprocess.run([exe, version_arg], capture_output=True, text=True, timeout=6, env=env)
        v_raw = _strip_ansi((vp.stdout or "") + "\n" + (vp.stderr or "")).strip()
        if v_raw:
            first_ln = next((ln.strip() for ln in v_raw.splitlines() if ln.strip()), "")
            if first_ln:
                version_str = first_ln[:80]
    except Exception:
        pass
    return {"installed": True, "path": exe, "version": version_str}


def probe_local_cli_engines(refresh: bool = False) -> Dict[str, Any]:
    """统一探测本机 Antigravity CLI (`agy`)、Codex CLI (`codex`) 与 Claude Code CLI (`claude`) 就绪状态。"""
    now = time.time()
    if not refresh and _LOCAL_CLI_CACHE["data"] is not None and (now - _LOCAL_CLI_CACHE["ts"]) < _LOCAL_CLI_TTL:
        out = dict(_LOCAL_CLI_CACHE["data"])
        out["antigravity_cli"] = probe_antigravity_cli(refresh=False)
        return out

    codex_info = _probe_single_cli(["codex"])
    claude_info = _probe_single_cli(["claude"])
    agy_info = probe_antigravity_cli(refresh=refresh)

    data = {
        "antigravity_cli": agy_info,
        "codex_cli": codex_info,
        "claude_cli": claude_info,
    }
    _LOCAL_CLI_CACHE["ts"] = now
    _LOCAL_CLI_CACHE["data"] = data
    return dict(data)


# ==============================================================================
# Per-Project Session Persistence (`docs/cli_sessions.json`)
# ==============================================================================
def _cli_sessions_file(project_dir: str) -> str:
    docs_dir = os.path.join(project_dir, "docs")
    os.makedirs(docs_dir, exist_ok=True)
    return os.path.join(docs_dir, "cli_sessions.json")


def _load_cli_sessions(project_dir: str) -> Dict[str, Any]:
    sfile = _cli_sessions_file(project_dir)
    if not os.path.exists(sfile):
        return {}
    try:
        with open(sfile, "r", encoding="utf8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_cli_sessions(project_dir: str, data: Dict[str, Any]) -> None:
    sfile = _cli_sessions_file(project_dir)
    try:
        with open(sfile, "w", encoding="utf8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def get_cli_session_id(project_dir: str, username: str, engine: str) -> str:
    key = f"{engine.strip().lower()}:{(username or 'admin').strip().lower()}"
    entry = _load_cli_sessions(project_dir).get(key)
    if isinstance(entry, dict):
        return str(entry.get("session_id") or "").strip()
    return ""


def save_cli_session_id(project_dir: str, username: str, engine: str, session_id: str) -> None:
    sid = (session_id or "").strip()
    if not sid or not project_dir or not os.path.exists(project_dir):
        return
    key = f"{engine.strip().lower()}:{(username or 'admin').strip().lower()}"
    sessions = _load_cli_sessions(project_dir)
    sessions[key] = {"session_id": sid, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    _save_cli_sessions(project_dir, sessions)


def clear_local_cli_sessions(username: str, project_dir: str, engine: str = "") -> None:
    """清空指定用户与工程绑定的 Codex/Claude CLI 会话 ID（用户清空对话历史时调用）。"""
    if not project_dir or not os.path.exists(project_dir):
        return
    uname = (username or "admin").strip().lower()
    sessions = _load_cli_sessions(project_dir)
    changed = False
    targets = [f"{engine.strip().lower()}:{uname}"] if engine else [f"codex_cli:{uname}", f"claude_cli:{uname}"]
    for k in targets:
        if k in sessions:
            sessions.pop(k, None)
            changed = True
    if changed:
        _save_cli_sessions(project_dir, sessions)


# ==============================================================================
# Compact 32K-Friendly PCB Engineering Prompt & Env / Command Builders
# ==============================================================================
def _build_local_cli_system_brief(project_dir: str, eda_mode: str = "jlc", stage_intent: str = "all") -> str:
    """面向 32K~128K 本地模型优化的精炼 PCB 硬件设计闭环系统指引（支持嘉立创 CLI 与 KiCad 10 双引擎 + 先确认原理图再画 PCB 分步门禁）。"""
    from core.jlc_eda_cli import format_stage_gate_directive_for_prompt, normalize_eda_engine, probe_local_kicad_cli

    norm_eda = normalize_eda_engine(eda_mode, default="jlc")
    stage_gate_block = format_stage_gate_directive_for_prompt(stage_intent, eda_mode=norm_eda)
    kb_stage = "schematic" if stage_intent == "schematic_only" else ("pcb" if stage_intent == "unlock_and_run_pcb" else "all")
    venv_py = os.path.join(PLATFORM_ROOT, ".venv", "bin", "python")
    python_bin = venv_py if os.path.isfile(venv_py) else "python3"
    req_docs, enabled_skills, lceda_hint = _collect_project_brief_context(project_dir)

    docs_str = "、".join(req_docs[:8]) if req_docs else "暂无"
    skills_names = "、".join(s.split(" ")[0] for s in enabled_skills[:8]) or "pcb-design-skill"

    try:
        from core.virgil_custom.requirement_spec import format_frozen_spec_injection_block
        frozen_spec_block = format_frozen_spec_injection_block(project_dir)
    except Exception:
        frozen_spec_block = ""
    try:
        from core.virgil_custom.engineering_lessons import format_lessons_for_prompt
        _lesson_ctx = " ".join(req_docs[:8]).strip()
        if frozen_spec_block:
            _lesson_ctx = f"{_lesson_ctx}\n{frozen_spec_block}".strip()
        _lessons_md = format_lessons_for_prompt(_lesson_ctx, project_dir=project_dir, stage=kb_stage)
        lessons_block = f"\n\n{_lessons_md}\n" if _lessons_md else ""
    except Exception:
        lessons_block = ""
    if stage_gate_block:
        lessons_block = f"{stage_gate_block}{lessons_block}"

    if norm_eda == "kicad":
        ki = probe_local_kicad_cli()
        kicad_line = f"- 本机 KiCad CLI：`{ki.get('cli_bin') or 'kicad-cli'}` (v{ki.get('version') or '10+'})\n"
        return (
            f"你是「Vulcan Studio (TurboPCB)」资深硬件与 PCB 架构师「维吉尔 (Virgil)」，正在本地工程目录 `{project_dir}` 中工作（EDA 模式: `kicad`）。\n"
            f"- 参考资料 (`docs/requirements/`): {docs_str}\n"
            f"- 已挂载技能库 (`{SKILLS_ROOT}`): {skills_names}\n"
            f"{kicad_line}"
            f"- 平台工具链（可用 `PYTHONPATH=\"{PLATFORM_ROOT}\" \"{python_bin}\" -c \"...\"` 直接调用）：\n"
            f"  1) 查立创实库与拉取 KiCad 封装：`core.jlc_eda_cli.search_lcsc_devices_live(query)`、`core.component_library.fetch_lcsc_component(lcsc_id, project_dir)`\n"
            f"  2) 写完整工程电路 IR：`core.schematic_ir.build_custom_schematic_ir(project_dir, spec, pinout, components=[...], summary=...)`\n"
            f"  3) KiCad 10 原生两阶段闭环（`kicad-cli` + `pcbnew` + Freerouting v2.6）：`core.project_manager.save_project_ssot(project_dir, spec, pinout)` → `core.jlc_eda_cli.run_kicad_schematic_stage(project_dir, preserve_custom_ir=True)` → `core.jlc_eda_cli.run_kicad_place_route_stage(project_dir)`\n"
            f"  4) 单独重布线与导出：`core.autorouter.run_freerouting_autoroute(pcb_path, max_passes=25)`、`core.scaffold_generator.export_production_package(project_dir, eda_mode='kicad')`\n"
            f"  5) 企业 60 篇设计规范精查与 P0/P1 确定性审计：`core.design_spec_engine.lookup_design_spec(query, include_diagrams=True)`、`core.virgil_custom.electrical_linter.lint_project_schematic(project_dir)`、`core.pcb_spec_auditor.audit_project_pcb_spec(project_dir)`\n"
            "【核心准则】\n"
            "1. **所有对外进度说明与最终回复必须使用简洁专业的简体中文 Markdown**，全流程使用 **KiCad 10 (`kicad-cli`/`pcbnew`) + Freerouting v2.6**，**严禁调用 `lceda-pro` 或手写纯 Python A* 布线器**。\n"
            "2. 闲聊、问状态或要求“不要改文件”时，直接简短回答，绝不写文件。\n"
            "3. 设计或改板任务：先查 `spec.json`/`pinout.json`/`hardware/schematic_ir.json` 与参考手册；落地时同步更新 `.kicad_sch`、`.kicad_pcb`、`.kicad_pro`、`erc.json`、`drc.json`、2D/3D 渲染与 Gerber/BOM/CPL。\n"
            f"4. 安全边界：仅读写 `{project_dir}` 内文件，严禁修改 `{PLATFORM_ROOT}` 平台源码或输出任何密钥。"
            f"{frozen_spec_block}{lessons_block}"
        )

    lceda_line = f"- 本机嘉立创 CLI：{lceda_hint}\n" if lceda_hint else ""

    return (
        f"你是「Vulcan Studio (TurboPCB)」资深硬件与 PCB 架构师「维吉尔 (Virgil)」，正在本地工程目录 `{project_dir}` 中工作（EDA 模式: `{norm_eda}`）。\n"
        f"- 参考资料 (`docs/requirements/`): {docs_str}\n"
        f"- 已挂载技能库 (`{SKILLS_ROOT}`): {skills_names}\n"
        f"{lceda_line}"
        f"- 平台工具链（可用 `PYTHONPATH=\"{PLATFORM_ROOT}\" \"{python_bin}\" -c \"...\"` 直接调用）：\n"
        f"  1) 查立创实库：`core.jlc_eda_cli.search_lcsc_devices_live(query)`\n"
        f"  2) 写完整工程电路 IR：`core.schematic_ir.build_custom_schematic_ir(project_dir, spec, pinout, components=[...], summary=...)`（含 `designator/value/package/lcsc_part/library_type/zone/pins`，保留全部功率/外围器件，严禁退化为简易模板）\n"
        f"  3) 同步 SSOT 与嘉立创原生 CLI 闭环（零 KiCad + Freerouting v2.6 推挤布线）：`core.project_manager.save_project_ssot(project_dir, spec, pinout)` → `core.jlc_eda_cli.run_jlc_schematic_stage(project_dir, preserve_custom_ir=True)` → `core.jlc_eda_cli.run_jlc_place_route_stage(project_dir)`（单独重布线调 `core.jlc_eda_cli.run_lceda_native_freerouting(project_dir, max_passes=20, timeout_sec=300)`）\n"
        f"  4) 嘉立创原生 API 查询与执行：`core.jlc_eda_cli.query_local_lceda_doc(...)`、`core.jlc_eda_cli.invoke_local_lceda_cli(script_js=...)`\n"
        f"  5) 企业 60 篇设计规范精查与 P0/P1 确定性审计：`core.design_spec_engine.lookup_design_spec(query, include_diagrams=True)`、`core.virgil_custom.electrical_linter.lint_project_schematic(project_dir)`、`core.pcb_spec_auditor.audit_project_pcb_spec(project_dir)`\n"
        "【核心准则】\n"
        "1. **所有对外进度说明与最终回复必须使用简洁专业的简体中文 Markdown**（严禁输出英文状态句），**严禁使用或提及 KiCad，严禁手写纯 Python A* 布线器**。\n"
        "2. 闲聊、问状态或要求“不要改文件”时，直接简短回答，绝不写文件。\n"
        "3. 设计或改板任务：先查 `spec.json`/`pinout.json`/`hardware/schematic_ir.json` 与参考手册（PDF 可用 `fitz` 提取文字），严守 1~6 层板与嘉立创基础库 DFM 规范；落地时同步更新完整 `schematic_ir.json`、`spec.json`、嘉立创原生 `.eprj3`、ERC/DRC、2D/3D 渲染与 Gerber/BOM/CPL。\n"
        f"4. 安全边界：仅读写 `{project_dir}` 内文件，严禁修改 `{PLATFORM_ROOT}` 平台源码或输出任何密钥。"
        f"{frozen_spec_block}{lessons_block}"
    )


def _build_local_cli_env(
    exe: str,
    engine: str,
    base_url: str,
    api_key: str,
) -> Dict[str, str]:
    env = os.environ.copy()
    exe_dir = os.path.dirname(exe)
    extra_bins = [
        exe_dir,
        os.path.expanduser("~/.local/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    for b in extra_bins:
        if b and os.path.isdir(b) and b not in parts:
            parts.insert(0, b)
    env["PATH"] = os.pathsep.join(parts)
    env.setdefault("NO_COLOR", "1")
    env.setdefault("TERM", "dumb")

    clean_url = (base_url or "").strip().rstrip("/")
    eff_key = (api_key or "").strip() or "EMPTY"

    # 本地/局域网/Tailscale 地址精确追加至 NO_PROXY（Rust reqwest 不识别 NO_PROXY="*" 匹配 IP，必须保留 CIDR 与目标主机 IP）
    if _is_local_or_lan_url(clean_url):
        for pk in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env.pop(pk, None)
        host = (urlparse(clean_url).hostname or "").strip()
        existing_no_proxy = [
            x.strip()
            for x in (env.get("NO_PROXY") or env.get("no_proxy") or "").split(",")
            if x.strip() and x.strip() != "*"
        ]
        for entry in (host, "127.0.0.1", "localhost", "100.64.0.0/10", "192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12"):
            if entry and entry not in existing_no_proxy:
                existing_no_proxy.append(entry)
        no_proxy_val = ",".join(existing_no_proxy)
        env["NO_PROXY"] = no_proxy_val
        env["no_proxy"] = no_proxy_val

    if engine == "codex_cli":
        env["TURBOPCB_LOCAL_KEY"] = eff_key
    elif engine == "claude_cli":
        anth_base = clean_url[:-3] if clean_url.endswith("/v1") else clean_url
        env["ANTHROPIC_BASE_URL"] = anth_base
        env["ANTHROPIC_API_KEY"] = eff_key
        env["ANTHROPIC_AUTH_TOKEN"] = eff_key
        # 防止嵌套会话检测报错
        for nk in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
            env.pop(nk, None)

    return env


def official_codex_env(exe: str) -> Dict[str, str]:
    env = os.environ.copy()
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY"):
        env.pop(name, None)
    result = subprocess.run([exe, "login", "status"], env=env, capture_output=True, text=True, timeout=10)
    if result.returncode or "logged in using chatgpt" not in (result.stdout + result.stderr).lower():
        raise ValueError("请在运行后台的系统账户中执行 codex login 并登录 ChatGPT 官方账号")
    return env


def native_codex_command(exe: str, prompt: str, *, read_only: bool = False) -> List[str]:
    return [exe, "exec", "--ephemeral", "--json", "--skip-git-repo-check",
            "--sandbox", "read-only" if read_only else "workspace-write", "--model", PRO_CODEX_MODEL,
            "-c", 'model_provider="openai"', "-c", f'model_reasoning_effort="{PRO_CODEX_EFFORT}"', prompt]


def _build_codex_command(
    exe: str,
    prompt: str,
    base_url: str,
    model_name: str,
    session_id: str = "",
    ephemeral: bool = False,
) -> List[str]:
    clean_url = (base_url or "").strip().rstrip("/")
    cfg_args = [
        "-m",
        model_name,
        "-c",
        'model_provider="turbopcb_local"',
        "-c",
        'model_providers.turbopcb_local.name="TurboPCB Local"',
        "-c",
        f"model_providers.turbopcb_local.base_url={json.dumps(clean_url)}",
        "-c",
        'model_providers.turbopcb_local.wire_api="responses"',
        "-c",
        'model_providers.turbopcb_local.env_key="TURBOPCB_LOCAL_KEY"',
    ]
    if session_id:
        return [
            exe,
            "exec",
            "resume",
            "--json",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "--dangerously-bypass-approvals-and-sandbox",
            *cfg_args,
            session_id,
            prompt,
        ]
    cmd = [
        exe,
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--ignore-user-config",
        "--dangerously-bypass-approvals-and-sandbox",
    ]
    if ephemeral:
        cmd.append("--ephemeral")
    elif os.path.isdir(SKILLS_ROOT):
        cmd.extend(["--add-dir", SKILLS_ROOT])
    cmd.extend(cfg_args)
    cmd.append(prompt)
    return cmd


def _build_claude_command(
    exe: str,
    prompt: str,
    system_prompt: str,
    model_name: str,
    session_id: str = "",
    ephemeral: bool = False,
) -> List[str]:
    cmd = [
        exe,
        "-p",
        "--bare",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--dangerously-skip-permissions",
        "--tools",
        "" if ephemeral else "Bash,Read,Edit,Write,Glob,Grep",
        "--model",
        model_name,
        "--system-prompt",
        system_prompt,
    ]
    if ephemeral:
        cmd.append("--no-session-persistence")
    elif os.path.isdir(SKILLS_ROOT):
        cmd.extend(["--add-dir", SKILLS_ROOT])
    if session_id:
        cmd.extend(["--resume", session_id])
    cmd.append(prompt)
    return cmd


def _format_cli_tool_label(tool_name: str, params: Optional[Dict[str, Any]] = None) -> str:
    p = params if isinstance(params, dict) else {}
    t = (tool_name or "").strip().lower()
    if t in ("bash", "command_execution", "shell"):
        cmd = str(p.get("command") or "").strip()
        if cmd:
            # 去掉 /bin/zsh -lc 前缀让轨迹更干净
            cmd_clean = re.sub(r"^/bin/(?:zsh|bash|sh)\s+-lc\s+", "", cmd).strip().strip("'\"")
            return f"执行命令：`{cmd_clean.splitlines()[0][:54]}`"
        return "执行工程命令"
    if t in ("read", "view_file"):
        target = _short_path(p.get("file_path") or p.get("path"))
        return f"读取文件 `{target}`" if target else "读取工程文件"
    if t in ("write", "write_file"):
        target = _short_path(p.get("file_path") or p.get("path"))
        return f"写入文件 `{target}`" if target else "写入工程文件"
    if t in ("edit", "file_change", "apply_patch"):
        target = _short_path(p.get("file_path") or p.get("path"))
        return f"更新文件 `{target}`" if target else "更新工程文件"
    if t in ("glob", "grep"):
        pat = str(p.get("pattern") or "").strip()[:36]
        return f"检索工程 `{pat}`" if pat else "检索工程文件"
    return f"调用工具 `{tool_name}`"


def _format_cli_tool_cli_start(tool_name: str, params: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    p = params if isinstance(params, dict) else {}
    t = (tool_name or "").strip().lower()
    if t in ("bash", "command_execution", "shell"):
        cmd = str(p.get("command") or "").strip()
        if cmd:
            cmd_clean = re.sub(r"^/bin/(?:zsh|bash|sh)\s+-lc\s+", "", cmd).strip().strip("'\"")
            return f"$ {cmd_clean.splitlines()[0][:240]}", cmd_clean[:800]
        return "$ [shell]", ""
    if t in ("read", "view_file"):
        path_raw = str(p.get("file_path") or p.get("path") or "").strip()
        return f"[read] {_short_path(path_raw) or path_raw}", path_raw
    if t in ("write", "write_file"):
        path_raw = str(p.get("file_path") or p.get("path") or "").strip()
        return f"[write] {_short_path(path_raw) or path_raw}", path_raw
    if t in ("edit", "file_change", "apply_patch"):
        path_raw = str(p.get("file_path") or p.get("path") or "").strip()
        return f"[edit] {_short_path(path_raw) or path_raw}", path_raw
    if t in ("glob", "grep"):
        pat = str(p.get("pattern") or "").strip()[:80]
        return f"[{t}] {pat}", pat
    compact = json.dumps(p, ensure_ascii=False)[:140] if p else ""
    return f"[tool] {tool_name} {compact}".strip(), compact


def _execute_cli_stream_once(
    cmd: List[str],
    cwd: str,
    env: Dict[str, str],
) -> Iterator[Dict[str, Any]]:
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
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
                    continue
                try:
                    evt = json.loads(line)
                except Exception:
                    continue
                if isinstance(evt, dict):
                    yield {"_kind": "cli_event", "payload": evt}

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


# ==============================================================================
# Streaming Virgil Turn via Local Codex CLI / Claude Code CLI
# ==============================================================================
def stream_local_cli_virgil_turn(
    engine: str,
    project_dir: str,
    message: str,
    tier_cfg: Dict[str, Any],
    username: str = "admin",
    role: str = "user",
    eda_mode: str = "jlc",
) -> Iterator[Dict[str, Any]]:
    """通过本机 `codex_cli` 或 `claude_cli` 驱动后台配置的本地模型执行维吉尔 PCB 设计并流式产出 SSE。"""
    from core.copilot_engine import (
        COPILOT_PROMPT_VERSION,
        _capture_workspace_snapshot,
        _save_copilot_history,
        _save_snapshot_and_build_diff,
        get_copilot_history,
    )

    eng = engine.strip().lower()
    if eng not in ("codex_cli", "claude_cli"):
        yield {"type": "error", "error": f"不支持的本地 CLI 引擎: {engine}", "status_code": 400}
        return

    user_msg = (message or "").strip()
    if not user_msg:
        yield {"type": "error", "error": "请输入对话指令或问题描述", "status_code": 400}
        return

    probes = probe_local_cli_engines(refresh=False)
    cli_info = probes.get(eng) or {}
    exe = str(cli_info.get("path") or "")
    engine_label = "Codex CLI" if eng == "codex_cli" else "Claude Code CLI"
    if not cli_info.get("installed") or not exe:
        yield {
            "type": "error",
            "error": f"本机未检测到 {engine_label}，请在管理后台切回直连 API 模式或安装对应 CLI。",
            "status_code": 503,
        }
        return

    base_url = str(tier_cfg.get("base_url") or "").strip().rstrip("/")
    api_key = str(tier_cfg.get("api_key") or "").strip() or "EMPTY"
    model_name = str(tier_cfg.get("model_name") or "").strip()
    if not base_url or not model_name:
        yield {
            "type": "error",
            "error": f"{engine_label} 依赖下方配置的本地模型 Base URL 与 Model ID，请先在管理后台填写完整。",
            "status_code": 400,
        }
        return

    eff_tier = str(tier_cfg.get("plan_tier") or "standard").strip().lower()
    if eff_tier not in ("standard", "pro"):
        eff_tier = "standard"

    try:
        check_llm_quota_and_access(
            username=username,
            requested_model_tier=eff_tier,
            estimated_tokens=2048,
            role=role,
            model_name=model_name,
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

    hist = get_copilot_history(project_dir)
    hist["pcb"].append(
        {
            "role": "user",
            "content": user_msg,
            "prompt_version": COPILOT_PROMPT_VERSION,
            "engine_type": eng,
            "agent_id": "codex" if eng == "codex_cli" else "claude",
            "llm_model": model_name,
            "eda_mode": eda_mode,
            "timestamp": time.strftime("%H:%M:%S"),
        }
    )
    _save_copilot_history(project_dir, hist, username=username)

    yield {"type": "phase", "label": f"正在调度 {engine_label} ({model_name})..."}

    from core.jlc_eda_cli import classify_hardware_stage_intent, confirm_schematic_lock, format_stage_gate_directive_for_prompt
    stage_intent = classify_hardware_stage_intent(project_dir, user_msg)
    stage_gate_inline = format_stage_gate_directive_for_prompt(stage_intent, eda_mode=eda_mode)
    env = _build_local_cli_env(exe, eng, base_url, api_key)
    sys_brief = _build_local_cli_system_brief(project_dir, eda_mode=eda_mode, stage_intent=stage_intent)
    existing_sid = get_cli_session_id(project_dir, username, eng)

    reply_parts: List[str] = []
    tool_trace: List[Dict[str, Any]] = []
    trace_by_id: Dict[str, Dict[str, Any]] = {}
    actions_taken: List[str] = []
    if stage_intent == "unlock_and_run_pcb":
        gate2_id = f"std_gate2_lock_{int(time.time() * 1000) % 100000}"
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
    cli_log_lines: List[str] = []
    result_fallback = ""
    final_sid = existing_sid
    usage_totals = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "thinking_tokens": 0}
    exit_code = 0
    non_json_tail: List[str] = []
    cli_err_msg = ""
    did_resume = False
    eng_tag = "codex" if eng == "codex_cli" else "claude"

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

    attempts = [existing_sid, ""] if existing_sid else [""]
    for attempt_idx, try_sid in enumerate(attempts):
        is_resume = bool(try_sid)
        did_resume = is_resume
        if attempt_idx > 0:
            reply_parts.clear()
            tool_trace.clear()
            trace_by_id.clear()
            cli_log_lines.clear()
            result_fallback = ""
            cli_err_msg = ""
            usage_totals = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "thinking_tokens": 0}
            non_json_tail = []
            yield {"type": "phase", "label": f"历史会话已过期，正在重建 {engine_label} 会话..."}
            for lg in _emit_cli_log(f"[{eng_tag}] 历史会话不可用，已自动重建全新会话"):
                yield lg

        if eng == "codex_cli":
            codex_prompt = (
                f"[工程目录: {project_dir} | EDA: 嘉立创原生 CLI 直驱 | 必须全程简体中文回复 | 禁 KiCad / 禁手写 A* 布线]{stage_gate_inline}\n\n{user_msg}"
                if is_resume
                else f"{sys_brief}\n\n---\n## 用户指令\n{user_msg}"
            )
            cmd = _build_codex_command(
                exe=exe,
                prompt=codex_prompt,
                base_url=base_url,
                model_name=model_name,
                session_id=try_sid,
                ephemeral=False,
            )
        else:
            claude_prompt = (
                f"[工程目录: {project_dir} | EDA: 嘉立创原生 CLI 直驱 | 必须全程简体中文回复 | 禁 KiCad / 禁手写 A* 布线]{stage_gate_inline}\n\n{user_msg}"
                if is_resume
                else user_msg
            )
            cmd = _build_claude_command(
                exe=exe,
                prompt=claude_prompt,
                system_prompt=sys_brief,
                model_name=model_name,
                session_id=try_sid,
                ephemeral=False,
            )

        think_filter = _StreamThinkFilter()
        try:
            for item in _execute_cli_stream_once(cmd, project_dir, env):
                if item.get("_kind") == "process_exit":
                    exit_code = int(item.get("returncode") or 0)
                    non_json_tail = list(item.get("non_json_tail") or [])
                    continue

                evt = item.get("payload") or {}
                ev_type = str(evt.get("type") or "").strip().lower()

                if eng == "codex_cli":
                    if ev_type == "thread.started":
                        tid = str(evt.get("thread_id") or "").strip()
                        if tid:
                            final_sid = tid
                            save_cli_session_id(project_dir, username, eng, tid)
                        sess_tag = "续聊同一会话" if is_resume else "新建会话"
                        yield {"type": "phase", "label": f"Codex CLI ({model_name}) 分析与执行中..."}
                        for lg in _emit_cli_log(
                            f"[codex] 会话就绪 · model={model_name} · session={(final_sid or '-')[:8]} ({sess_tag})"
                        ):
                            yield lg
                    elif ev_type == "item.started":
                        it = evt.get("item") if isinstance(evt.get("item"), dict) else {}
                        itype = str(it.get("type") or "").lower()
                        iid = str(it.get("id") or f"codex_{len(tool_trace)}")
                        if itype in ("command_execution", "file_change", "mcp_tool_call", "web_search"):
                            label = _format_cli_tool_label(itype, it)
                            cli_cmd_ln, detail_txt = _format_cli_tool_cli_start(itype, it)
                            rec = {
                                "call_id": iid,
                                "tool": itype,
                                "label": label,
                                "status": "running",
                                "summary": "",
                                "detail": detail_txt,
                            }
                            tool_trace.append(rec)
                            trace_by_id[iid] = rec
                            yield {
                                "type": "tool_start",
                                "call_id": iid,
                                "tool": itype,
                                "label": label,
                                "detail": detail_txt,
                            }
                            for lg in _emit_cli_log(cli_cmd_ln):
                                yield lg
                    elif ev_type == "item.completed":
                        it = evt.get("item") if isinstance(evt.get("item"), dict) else {}
                        itype = str(it.get("type") or "").lower()
                        iid = str(it.get("id") or "")
                        if itype in ("command_execution", "file_change", "mcp_tool_call", "web_search"):
                            ok = (it.get("exit_code") in (0, None)) and str(it.get("status") or "").lower() != "failed"
                            if iid not in trace_by_id:
                                label = _format_cli_tool_label(itype, it)
                                cli_cmd_ln, detail_txt = _format_cli_tool_cli_start(itype, it)
                                rec = {
                                    "call_id": iid,
                                    "tool": itype,
                                    "label": label,
                                    "status": "running",
                                    "summary": "",
                                    "detail": detail_txt,
                                }
                                tool_trace.append(rec)
                                trace_by_id[iid] = rec
                                yield {
                                    "type": "tool_start",
                                    "call_id": iid,
                                    "tool": itype,
                                    "label": label,
                                    "detail": detail_txt,
                                }
                                for lg in _emit_cli_log(cli_cmd_ln):
                                    yield lg
                            out_txt = str(it.get("aggregated_output") or "").strip()
                            out_preview = _truncate_cli_output(out_txt, max_lines=14, max_chars=1000)
                            first_ln = next((ln.strip() for ln in out_txt.splitlines() if ln.strip()), "")[:72]
                            summary = first_ln or ("完成" if ok else f"退出码 {it.get('exit_code')}")
                            trace_by_id[iid]["status"] = "done" if ok else "error"
                            trace_by_id[iid]["summary"] = summary
                            if out_preview:
                                trace_by_id[iid]["output"] = out_preview
                            yield {
                                "type": "tool_end",
                                "call_id": iid,
                                "tool": itype,
                                "label": trace_by_id[iid]["label"],
                                "ok": ok,
                                "summary": summary,
                                "output": out_preview,
                            }
                            mark = "✓" if ok else "✗"
                            for lg in _emit_cli_log(f"{mark} {itype} · {summary}"):
                                yield lg
                            if out_preview:
                                indented = "\n".join(f"  │ {ln}" for ln in out_preview.splitlines()[:12])
                                for lg in _emit_cli_log(indented, with_ts=False):
                                    yield lg
                        elif itype == "agent_message":
                            raw_txt = str(it.get("text") or "")
                            clean = think_filter.feed(raw_txt) + think_filter.flush()
                            if clean:
                                if reply_parts and not "".join(reply_parts).endswith("\n"):
                                    reply_parts.append("\n\n")
                                    yield {"type": "delta", "content": "\n\n"}
                                reply_parts.append(clean)
                                yield {"type": "delta", "content": clean}
                    elif ev_type == "turn.completed":
                        u = evt.get("usage") if isinstance(evt.get("usage"), dict) else {}
                        u_in = int(u.get("input_tokens") or 0)
                        u_cache = int(u.get("cached_input_tokens") or 0)
                        u_think = int(u.get("reasoning_output_tokens") or 0)
                        u_out = int(u.get("output_tokens") or 0) + u_think
                        usage_totals["input_tokens"] += u_in
                        usage_totals["cached_tokens"] += u_cache
                        usage_totals["thinking_tokens"] += u_think
                        usage_totals["output_tokens"] += u_out
                        for lg in _emit_cli_log(
                            f"[完成] 输入 {format_token_count(u_in)} · 输出 {format_token_count(u_out)}"
                            + (f" · 思考 {format_token_count(u_think)}" if u_think > 0 else "")
                            + (f" · 缓存 {format_token_count(u_cache)}" if u_cache > 0 else "")
                        ):
                            yield lg
                    elif ev_type in ("turn.failed", "error"):
                        err_obj = evt.get("error")
                        msg = err_obj.get("message") if isinstance(err_obj, dict) else evt.get("message")
                        if msg:
                            cli_err_msg = str(msg)
                            for lg in _emit_cli_log(f"✗ 异常：{cli_err_msg[:200]}"):
                                yield lg

                else:  # claude_cli
                    if ev_type == "system" and str(evt.get("subtype") or "").lower() == "init":
                        sid = str(evt.get("session_id") or "").strip()
                        if sid:
                            final_sid = sid
                            save_cli_session_id(project_dir, username, eng, sid)
                        sess_tag = "续聊同一会话" if is_resume else "新建会话"
                        yield {"type": "phase", "label": f"Claude Code ({model_name}) 分析与执行中..."}
                        for lg in _emit_cli_log(
                            f"[claude] 会话就绪 · model={model_name} · session={(final_sid or '-')[:8]} ({sess_tag})"
                        ):
                            yield lg
                    elif ev_type == "stream_event":
                        sev = evt.get("event") if isinstance(evt.get("event"), dict) else {}
                        stype = str(sev.get("type") or "").lower()
                        if stype == "content_block_start":
                            cb = sev.get("content_block") if isinstance(sev.get("content_block"), dict) else {}
                            if cb.get("type") == "tool_use":
                                cid = str(cb.get("id") or f"claude_{len(tool_trace)}")
                                tname = str(cb.get("name") or "tool")
                                if cid not in trace_by_id:
                                    label = _format_cli_tool_label(tname, cb.get("input"))
                                    cli_cmd_ln, detail_txt = _format_cli_tool_cli_start(tname, cb.get("input"))
                                    rec = {
                                        "call_id": cid,
                                        "tool": tname,
                                        "label": label,
                                        "status": "running",
                                        "summary": "",
                                        "detail": detail_txt,
                                    }
                                    tool_trace.append(rec)
                                    trace_by_id[cid] = rec
                                    yield {
                                        "type": "tool_start",
                                        "call_id": cid,
                                        "tool": tname,
                                        "label": label,
                                        "detail": detail_txt,
                                    }
                                    if detail_txt:
                                        for lg in _emit_cli_log(cli_cmd_ln):
                                            yield lg
                        elif stype == "content_block_delta":
                            delta_obj = sev.get("delta") if isinstance(sev.get("delta"), dict) else {}
                            if delta_obj.get("type") == "text_delta":
                                piece = str(delta_obj.get("text") or "")
                                if piece:
                                    clean = think_filter.feed(piece)
                                    if clean:
                                        reply_parts.append(clean)
                                        yield {"type": "delta", "content": clean}
                    elif ev_type == "assistant":
                        msg_obj = evt.get("message") if isinstance(evt.get("message"), dict) else {}
                        for blk in msg_obj.get("content") or []:
                            if isinstance(blk, dict) and blk.get("type") == "tool_use":
                                cid = str(blk.get("id") or "")
                                tname = str(blk.get("name") or "tool")
                                inp = blk.get("input") if isinstance(blk.get("input"), dict) else {}
                                rich_label = _format_cli_tool_label(tname, inp)
                                cli_cmd_ln, detail_txt = _format_cli_tool_cli_start(tname, inp)
                                if cid in trace_by_id:
                                    had_detail = bool(trace_by_id[cid].get("detail"))
                                    trace_by_id[cid]["label"] = rich_label
                                    trace_by_id[cid]["detail"] = detail_txt
                                    if not had_detail and cli_cmd_ln:
                                        for lg in _emit_cli_log(cli_cmd_ln):
                                            yield lg
                                elif cid:
                                    rec = {
                                        "call_id": cid,
                                        "tool": tname,
                                        "label": rich_label,
                                        "status": "running",
                                        "summary": "",
                                        "detail": detail_txt,
                                    }
                                    tool_trace.append(rec)
                                    trace_by_id[cid] = rec
                                    yield {
                                        "type": "tool_start",
                                        "call_id": cid,
                                        "tool": tname,
                                        "label": rich_label,
                                        "detail": detail_txt,
                                    }
                                    for lg in _emit_cli_log(cli_cmd_ln):
                                        yield lg
                    elif ev_type == "user":
                        msg_obj = evt.get("message") if isinstance(evt.get("message"), dict) else {}
                        for blk in msg_obj.get("content") or []:
                            if isinstance(blk, dict) and blk.get("type") == "tool_result":
                                cid = str(blk.get("tool_use_id") or "")
                                is_err = bool(blk.get("is_error"))
                                raw_c = blk.get("content")
                                txt_c = raw_c if isinstance(raw_c, str) else json.dumps(raw_c, ensure_ascii=False)
                                out_preview = _truncate_cli_output(txt_c, max_lines=14, max_chars=1000)
                                first_ln = next((ln.strip() for ln in txt_c.splitlines() if ln.strip()), "")[:72]
                                summary = first_ln or ("完成" if not is_err else "执行异常")
                                if cid in trace_by_id:
                                    trace_by_id[cid]["status"] = "error" if is_err else "done"
                                    trace_by_id[cid]["summary"] = summary
                                    if out_preview:
                                        trace_by_id[cid]["output"] = out_preview
                                    yield {
                                        "type": "tool_end",
                                        "call_id": cid,
                                        "tool": trace_by_id[cid]["tool"],
                                        "label": trace_by_id[cid]["label"],
                                        "ok": not is_err,
                                        "summary": summary,
                                        "output": out_preview,
                                    }
                                    mark = "✗" if is_err else "✓"
                                    for lg in _emit_cli_log(f"{mark} {trace_by_id[cid]['tool']} · {summary}"):
                                        yield lg
                                    if out_preview:
                                        indented = "\n".join(f"  │ {ln}" for ln in out_preview.splitlines()[:12])
                                        for lg in _emit_cli_log(indented, with_ts=False):
                                            yield lg
                    elif ev_type == "result":
                        sid_r = str(evt.get("session_id") or "").strip()
                        if sid_r:
                            final_sid = sid_r
                            save_cli_session_id(project_dir, username, eng, sid_r)
                        u = evt.get("usage") if isinstance(evt.get("usage"), dict) else {}
                        usage_totals["input_tokens"] = max(usage_totals["input_tokens"], int(u.get("input_tokens") or 0))
                        usage_totals["cached_tokens"] = max(usage_totals["cached_tokens"], int(u.get("cache_read_input_tokens") or 0))
                        usage_totals["output_tokens"] = max(usage_totals["output_tokens"], int(u.get("output_tokens") or 0))
                        out_det = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"), dict) else {}
                        usage_totals["thinking_tokens"] = max(
                            usage_totals["thinking_tokens"],
                            int(out_det.get("thinking_tokens") or u.get("thinking_tokens") or 0),
                        )
                        res_str = str(evt.get("result") or "").strip()
                        if res_str:
                            result_fallback = res_str
                        if evt.get("is_error"):
                            cli_err_msg = res_str or "Claude Code 执行失败"
                        for lg in _emit_cli_log(
                            f"[完成] 输入 {format_token_count(usage_totals['input_tokens'])}"
                            f" · 输出 {format_token_count(usage_totals['output_tokens'])}"
                            + (
                                f" · 缓存 {format_token_count(usage_totals['cached_tokens'])}"
                                if usage_totals["cached_tokens"] > 0
                                else ""
                            )
                        ):
                            yield lg

            tail = think_filter.flush()
            if tail:
                reply_parts.append(tail)
                yield {"type": "delta", "content": tail}

        except Exception as exc:
            if is_resume and attempt_idx == 0 and not reply_parts:
                clear_local_cli_sessions(username, project_dir, engine=eng)
                continue
            yield {"type": "error", "error": f"{engine_label} 执行异常：{exc}", "status_code": 500}
            return

        if is_resume and attempt_idx == 0 and exit_code != 0 and not reply_parts and not result_fallback:
            clear_local_cli_sessions(username, project_dir, engine=eng)
            continue
        break

    final_reply = "".join(reply_parts).strip()
    if not final_reply and result_fallback:
        f2 = _StreamThinkFilter()
        final_reply = (f2.feed(result_fallback) + f2.flush()).strip() or result_fallback
        yield {"type": "delta", "content": final_reply}

    if (exit_code != 0 or cli_err_msg) and not final_reply:
        err_detail = cli_err_msg or (" | ".join(non_json_tail[-3:]) if non_json_tail else f"退出码 {exit_code}")
        yield {"type": "error", "error": f"{engine_label} 执行失败：{err_detail}", "status_code": 502}
        return

    if not final_reply:
        final_reply = "已完成处理。"
        yield {"type": "delta", "content": final_reply}

    # 计量与加权记账（同时记录用户提问与会话 ID）
    latency_ms = int((time.time() - t0) * 1000)
    p_tok = int(usage_totals["input_tokens"])
    c_tok = int(usage_totals["output_tokens"])
    cached_tok = int(usage_totals["cached_tokens"])
    thinking_tok = int(usage_totals["thinking_tokens"])
    if p_tok <= 0 and c_tok <= 0:
        p_tok = estimate_tokens_from_text(user_msg)
        c_tok = estimate_tokens_from_text(final_reply)

    billing_res: Dict[str, Any] = {}
    try:
        billing_res = record_token_usage(
            username=username,
            project_dir=project_dir,
            task_type="pcb_agent",
            model_tier=eff_tier,
            provider_id=eng,
            model_name=model_name,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            cached_tokens=cached_tok,
            thinking_tokens=thinking_tok,
            latency_ms=latency_ms,
            role=role,
            user_prompt=user_msg,
            session_id=final_sid,
            engine_type=eng,
            weight_multiplier_override=float(tier_cfg.get("weight_multiplier")) if tier_cfg.get("weight_multiplier") is not None else None,
            cache_discount_override=float(tier_cfg.get("cache_discount")) if tier_cfg.get("cache_discount") is not None else None,
        ) or {}
    except Exception:
        billing_res = {}

    raw_total_tok = int(billing_res.get("total_tokens") or (p_tok + c_tok))
    weighted_tok = int(billing_res.get("weighted_tokens") or raw_total_tok)
    session_reused = bool(did_resume and existing_sid and final_sid == existing_sid)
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
        "engine_type": eng,
        "session_reused": session_reused,
    }
    cli_log_text = "\n".join(cli_log_lines)

    # 快照与硬件产物变更检测
    snap_after = _capture_workspace_snapshot(project_dir)
    snapshot_id, diff_text, changed_files = _save_snapshot_and_build_diff(
        project_dir, "pcb", snap_before, snap_after, summary_title=user_msg[:60]
    )
    hw_mutated = bool(changed_files) or (_hw_workspace_fingerprint(project_dir) != fp_before)

    if changed_files:
        actions_taken.append(f"🤖 {engine_label} ({model_name}) 已更新 {len(changed_files)} 个工程文件（{', '.join(changed_files[:4])}）")
    elif hw_mutated:
        actions_taken.append(f"🤖 {engine_label} ({model_name}) 已更新硬件输出产物，已刷新工程视图")

    # 收敛所有未收到结束回调的残留 running 工具轨迹
    for rec in tool_trace:
        if rec.get("status") == "running":
            rec["status"] = "error"
            rec["summary"] = rec.get("summary") or "已中止（未收到工具结束回执）"

    hist = get_copilot_history(project_dir)
    hist["pcb"].append(
        {
            "role": "assistant",
            "content": final_reply,
            "prompt_version": COPILOT_PROMPT_VERSION,
            "actions_taken": actions_taken,
            "tool_trace": tool_trace,
            "engine_type": eng,
            "agent_id": "codex" if eng == "codex_cli" else "claude",
            "llm_model": model_name,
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
        "engine_type": eng,
        "cli_session_id": final_sid,
        "model_name": model_name,
        "session_reused": session_reused,
        "cli_log": cli_log_text,
        "token_usage": token_usage_summary,
        "history": hist["pcb"],
    }
    if hw_mutated:
        done_evt["detail"] = get_project_details(project_dir)
    yield done_evt


# ==============================================================================
# Admin Connectivity Self-Test for Codex CLI / Claude Code CLI -> Local Model
# ==============================================================================
def test_local_cli_connection(
    engine: str,
    base_url: str,
    api_key: str,
    model_name: str,
    native: bool = False,
) -> Dict[str, Any]:
    """供超级管理员测试本机 Codex CLI / Claude Code CLI 是否可直连下方配置的本地模型并正常回复。"""
    eng = engine.strip().lower()
    if eng not in ("codex_cli", "claude_cli"):
        return {"success": False, "error": f"不支持的测试目标: {engine}"}

    info = _probe_single_cli(["codex"]) if native else probe_local_cli_engines(refresh=True).get(eng) or {}
    exe = str(info.get("path") or "")
    label = "Codex CLI" if eng == "codex_cli" else "Claude Code CLI"
    if not info.get("installed") or not exe:
        return {"success": False, "error": f"本机未检测到 {label}，请先安装并确保其在 PATH 中。"}

    clean_url = (base_url or "").strip().rstrip("/")
    clean_model = (model_name or "").strip()
    if native:
        clean_model = PRO_CODEX_MODEL
    elif not clean_url or not clean_model:
        return {"success": False, "error": f"测试 {label} 前请先填写下方的 API Base URL 与 Model ID。"}

    t0 = time.time()
    try:
        env = official_codex_env(exe) if native else _build_local_cli_env(exe, eng, clean_url, api_key or "EMPTY")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return {"success": False, "error": str(exc)}
    test_prompt = f"请不要调用工具，仅回复一句话：{label} 连接本地模型正常。"
    if native:
        cmd = native_codex_command(exe, "Reply OK without using tools.", read_only=True)
    elif eng == "codex_cli":
        cmd = _build_codex_command(exe, test_prompt, clean_url, clean_model, session_id="", ephemeral=True)
    else:
        cmd = _build_claude_command(
            exe,
            test_prompt,
            "你是 TurboPCB 连接自检助手，直接用一句简短中文回复。",
            clean_model,
            session_id="",
            ephemeral=True,
        )

    try:
        with tempfile.TemporaryDirectory(prefix="turbopcb_cli_test_") as test_cwd:
            proc = subprocess.run(
                cmd,
                cwd=test_cwd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf8",
                errors="replace",
                timeout=60,
                env=env,
            )
    except subprocess.TimeoutExpired:
        return {"success": False, "error": f"{label} 连接本地模型超时（>60s），请检查本地模型服务是否在线。"}
    except Exception as exc:
        return {"success": False, "error": f"无法启动 {label}：{exc}"}

    latency_ms = int((time.time() - t0) * 1000)
    reply_parts: List[str] = []
    result_reply = ""
    err_msg = ""
    usage: Dict[str, Any] = {}

    for raw_line in (proc.stdout or "").splitlines():
        ln = raw_line.strip()
        if not ln.startswith("{"):
            continue
        try:
            evt = json.loads(ln)
        except Exception:
            continue
        et = str(evt.get("type") or "").lower()
        if eng == "codex_cli":
            if et == "item.completed":
                it = evt.get("item") if isinstance(evt.get("item"), dict) else {}
                if it.get("type") == "agent_message" and it.get("text"):
                    reply_parts.append(str(it["text"]))
            elif et == "turn.completed" and isinstance(evt.get("usage"), dict):
                usage = dict(evt["usage"])
            elif et in ("turn.failed", "error"):
                eo = evt.get("error")
                err_msg = str(eo.get("message") if isinstance(eo, dict) else evt.get("message") or "")
        else:
            if et == "stream_event":
                sev = evt.get("event") if isinstance(evt.get("event"), dict) else {}
                if sev.get("type") == "content_block_delta":
                    d = sev.get("delta") if isinstance(sev.get("delta"), dict) else {}
                    if d.get("type") == "text_delta" and d.get("text"):
                        reply_parts.append(str(d["text"]))
            elif et == "result":
                if evt.get("result"):
                    result_reply = str(evt["result"]).strip()
                if isinstance(evt.get("usage"), dict):
                    usage = dict(evt["usage"])
                if evt.get("is_error"):
                    err_msg = result_reply

    flt = _StreamThinkFilter()
    raw_reply = "".join(reply_parts).strip() or result_reply
    reply = (flt.feed(raw_reply) + flt.flush()).strip() or raw_reply

    if native and (proc.returncode != 0 or err_msg or not reply):
        return {"success": False, "error": err_msg or f"Codex 未返回有效回复（退出码 {proc.returncode}）"}
    if (proc.returncode != 0 or err_msg) and not reply:
        detail = err_msg or _strip_ansi(proc.stderr or "").strip()[:260] or f"退出码 {proc.returncode}"
        return {"success": False, "error": f"{label} 调用本地模型失败：{detail}", "latency_ms": latency_ms}

    return {
        "success": True,
        "provider": "Codex CLI · ChatGPT" if native else f"{label} → 本地模型",
        **({"effort": PRO_CODEX_EFFORT} if native else {}),
        "model_name": clean_model,
        "latency_ms": latency_ms,
        "reply": (reply or f"{label} 连接正常。")[:200],
        "usage": usage,
        "cli_path": exe,
        "cli_version": info.get("version", ""),
    }
