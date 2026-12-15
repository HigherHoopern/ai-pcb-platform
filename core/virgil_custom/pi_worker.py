#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""受控 `pi` CLI v0.85+ 专业工位执行器（PCB 残余精修工位 & C 语言嵌入式工位）

核心安全与工程约束：
  1. 严格使用 `-nc -ne -ns --no-prompt-templates --no-themes` 隔离宿主机配置，禁止污染个人环境
  2. 服务商、协议、地址和模型继承当前定制版工作流的配置
  3. 写盘前自动对工程目录拍快照；结束后绝不轻信 Agent 自述，强制由独立裁判（`kicad-cli` / `arm-none-eabi-gcc`）验收
  4. 实时解析 `--mode json` 事件流，转译为维吉尔前端标准 SSE 事件（`phase`/`tool_start`/`tool_end`/`delta`）
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import tempfile
from threading import Event, Timer
from pathlib import Path
import uuid
from typing import Any, Dict, Iterator, List, Optional

from core.virgil_custom.config import PI_PROTOCOLS, probe_pi_cli, resolve_custom_role_llm_config
from core.virgil_custom.engineering_lessons import format_lessons_for_prompt

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _normalize_pi_profile(profile: str) -> str:
    p = str(profile or "").strip().lower()
    if p in ("firmware", "firmware_c", "c"):
        return "firmware_c"
    if p in ("schematic", "schematic_ir", "ir", "netlist"):
        return "schematic_ir"
    return "pcb_refine"


def _build_pi_system_prompt(profile: str, project_dir: str, eda_mode: str = "kicad", context_text: str = "") -> str:
    venv_py = os.path.join(PLATFORM_ROOT, ".venv", "bin", "python")
    py_bin = venv_py if os.path.isfile(venv_py) else "python3"
    norm_p = _normalize_pi_profile(profile)
    lessons_md = (
        format_lessons_for_prompt(
            context_text,
            compact=True,
            stage=("schematic_ir" if norm_p == "schematic_ir" else "pcb_refine"),
            project_dir=project_dir,
        )
        if norm_p in ("schematic_ir", "pcb_refine")
        else ""
    )
    lessons_block = f"\n{lessons_md}\n" if lessons_md else ""
    if norm_p == "firmware_c":
        return (
            "你是 TurboPCB 定制版维吉尔的「嵌入式 C 语言固件专职工位」。\n"
            f"- 工程目录：{project_dir}（严禁修改此目录之外的任何平台源码！）\n"
            "- 铁律 1：先阅读 `pinout.json` 与 `firmware/Drivers/bsp_pinout.h`，所有引脚宏必须 100% 与硬件原理图一致。\n"
            "- 铁律 2：严格遵循嵌入式 C 规范——禁止使用 `malloc`/`free` 动态堆分配，中断共享变量必须标注 `volatile`，外设寄存器名必须核对芯片手册或现有 HAL 头文件，绝不瞎编寄存器。\n"
            f"- 铁律 3：改完 C 代码后必须通过 `PYTHONPATH=\"{PLATFORM_ROOT}\" \"{py_bin}\" -c \"from core.scaffold_generator import compile_firmware_to_elf; print(compile_firmware_to_elf({json.dumps(project_dir)}))\"` 完成真实交叉编译验证，确保 0 Error / 0 Warning。\n"
            "- 全程用简体中文简洁汇报修改了哪些文件与编译结果。"
        )
    if norm_p == "schematic_ir":
        eda_hint = (
            "当前目标 EDA 为嘉立创 EDA 专业版（`eda_mode='jlc'`）：严禁调用 `kicad-cli` 或生成 `.kicad_*` 文件；"
            "批量通过 `core.jlc_eda_cli.search_lcsc_devices_live(query, limit=6)` 检索真实立创 C 编号与标准封装名称（注意：Type-C 必须标 `TYPE-C-16P`，USB-A 标 `USB-A-5P`，QFN 标 `QFN-60`/`QFN-40`/`QFN-32`，不要写模糊的 `SMD` 或 `插件`，确保实库封装焊盘与引脚号 100% 匹配）。"
            if str(eda_mode).lower() != "kicad"
            else "当前目标 EDA 为 KiCad 10（`eda_mode='kicad'`）：所有封装名须严格对齐本地 KiCad 10 / LCSC 真实封装。"
        )
        return (
            "你是 TurboPCB 定制版维吉尔的「大型复杂电路 Schematic IR 综合与选型专职工位」。\n"
            f"- 工程目录：{project_dir}（严禁修改此目录之外的任何平台源码！）\n"
            f"- {eda_hint}\n"
            "- 工作步骤（高效批处理，严禁逐颗零散瞎猜）：\n"
            "  1. 先读取 `hardware/requirement_spec.json`（冻结的 01~05 规格书）与已缓存的芯片 PinMap 契约（调用 `core.virgil_custom.datasheet_contract.list_cached_chip_contracts()` / `get_cached_chip_contract(pn)`），并按需用 `core.pcb_agent_tools.render_pdf_pages_to_png` 配合 `read` 查看 `docs/requirements/` 中的官方 EVB 原理图/关键引脚页。\n"
            "  2. 写一个 Python 批处理脚本批量调用 `core.jlc_eda_cli.search_lcsc_devices_live` 核实核心 IC、MOS、电感、检流电阻、电容、接插件与保护器件的真实 LCSC 编号与封装。\n"
            "  3. 编写 `hardware/build_custom_ir.py` 调用 `core.schematic_ir.build_custom_schematic_ir(project_dir, spec, pinout, components=[...], summary=...)` 与 `core.project_manager.save_project_ssot(project_dir, spec, pinout)`，写出**完整量产级原理图网表**（覆盖 01~05 冻结规格中的全部核心芯片、功率 H 桥/电感/电容、BMS 一/二级保护、逻辑高压 Buck、双独立 SPI/I2C 上拉、四口 TVS/低容 ESD、NTC、按键、SWD 调试口与完整去耦网络，每颗器件标明合理 `zone`）。\n"
            "  4. **硬验收铁律**：运行 `core.virgil_custom.electrical_linter.lint_project_schematic(project_dir)`（R01~R20，含电容耐压/电阻功率降额、异名地 AGND/PGND 单点汇接、DFT 烧录引出与 Layout 批注），若存在任意 `P0` 阻断缺陷必须立刻修复直至 `p0_count == 0`；对 `R11~R20` 告警也须优先落实消解！\n"
            f"{lessons_block}"
            f"- 调用平台 Python 工具链统一使用：`PYTHONPATH=\"{PLATFORM_ROOT}\" \"{py_bin}\" ...`\n"
            "- 注意：本工位只负责生成并通过 0-P0 审计的 `spec.json`、`pinout.json` 与 `hardware/schematic_ir.json`，不要在此阶段提前触发落板布线（落板由后续独立 Critic 审校与人工确认后统一执行）。\n"
            "- 全程用简体中文简洁汇报最终器件数、网络数、关键 LCSC 选型与 Linter 0-P0 验收结果。"
        )
    eda_rule = (
        "当前为 KiCad 10 模式：严禁调用 `lceda-pro` 或修改 `.eprj3`，严禁手写纯 Python A* 布线器；"
        "所有布线须调用 `core.autorouter.run_freerouting_autoroute(...)`，所有 DRC 验收须调用 `kicad-cli pcb drc --refill-zones --save-board`。"
        if str(eda_mode).lower() == "kicad"
        else "当前为嘉立创模式：仅通过 `core.jlc_eda_cli` 官方接口操作，严禁生成 `.kicad_pcb`。"
    )
    return (
        "你是 TurboPCB 定制版维吉尔的「PCB 物理精修专职工位」。\n"
        f"- 工程目录：{project_dir}（严禁修改此目录之外的任何平台源码！）\n"
        f"- {eda_rule}\n"
        "- 铁律：只针对 DRC 报告中真实的违规项、未连接项或用户指定的大电流铜皮/局部摆位进行外科手术式精修，绝不允许通过放宽 DRC 规则或删除有效器件来伪造 0 违规。\n"
        "- 功率热/EMI 精修铁律：移动或补铜 Buck 功率 NMOS 时，保持输入高频 100nF MLCC 同层 <5mm 紧贴、SW 铜皮最小化、Drain 焊盘补散热过孔阵、与电解电容/MCU 保持 ≥5~8mm 热隔离，且保持 L2 GND 屏蔽地平面无割裂。\n"
        f"{lessons_block}"
        f"- 调用平台工具链时使用 `PYTHONPATH=\"{PLATFORM_ROOT}\" \"{py_bin}\" -c \"...\"`。\n"
        "- 全程使用简体中文简洁汇报每项精修动作与最终官方 DRC 指标。"
    )


def resolve_pi_session_dir(project_dir: str, profile: str, session_key: str = "") -> str:
    """按维吉尔会话 ID + 专职工位隔离 `pi` CLI 会话目录，实现同会话连续记忆、新会话自动清空隔离。"""
    norm_profile = _normalize_pi_profile(profile)
    raw_key = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(session_key or "").strip()).strip("._")
    safe_key = raw_key[:48] if raw_key else "default"
    return os.path.join(project_dir, ".virgil_custom_pi", safe_key, norm_profile)


def _has_existing_pi_session(session_dir: str) -> bool:
    if not os.path.isdir(session_dir):
        return False
    try:
        return any(name.endswith(".jsonl") for name in os.listdir(session_dir))
    except Exception:
        return False


def _pi_registry(cfg):
    from core.virgil_custom.model_api import google_endpoint

    protocol, provider = cfg["api_protocol"], cfg["provider"]
    url = cfg["base_url"]
    model = {"id": cfg["model_name"], "input": ["text", "image"], "reasoning": bool(cfg["thinking_level"]),
             "maxTokens": cfg["max_tokens"]}
    entry = {"api": PI_PROTOCOLS[protocol], "baseUrl": url, "apiKey": "$VIRGIL_MODEL_API_KEY", "models": [model]}
    if protocol == "gemini":
        base, version = google_endpoint(url)
        entry["baseUrl"] = base + "/" + version
    if cfg["thinking_level"] == "xhigh":
        model["thinkingLevelMap"] = {"xhigh": "high" if protocol == "gemini" else "xhigh"}
    if protocol == "openai" and provider == "deepseek":
        model["compat"] = {"thinkingFormat": "deepseek", "supportsDeveloperRole": False, "requiresReasoningContentOnAssistantMessages": True, "maxTokensField": "max_tokens"}
        model["thinkingLevelMap"] = {"low": "high", "medium": "high", "high": "high", "xhigh": "max"}
    return {"providers": {"virgil-" + provider: entry}}


def stream_pi_specialist_worker(
    project_dir: str,
    profile: str,
    task_prompt: str,
    eda_mode: str = "kicad",
    timeout_sec: int = 240,
    continue_session: bool = False,
    session_key: str = "",
    auto_continue: bool = True,
) -> Iterator[Dict[str, Any]]:
    """
    以受控无头 `--mode json` 启动本机 `pi` CLI 专业工位并流式输出维吉尔兼容事件，
    最后一条产出 `{"type": "pi_result", "success": bool, "reply": str, ...}`。
    支持同一维吉尔会话内自动 `--continue` 续接上下文，开启新会话自动隔离。
    """
    cfg = resolve_custom_role_llm_config("pi_worker")
    pi_info = probe_pi_cli(refresh=False)
    if not pi_info.get("installed") or not pi_info.get("bin_path"):
        yield {
            "type": "pi_result",
            "success": False,
            "error": "本机未检测到 `pi` CLI，请确认已安装 `@mariozechner/pi-coding-agent`。",
            "reply": "",
        }
        return

    if not cfg.get("api_key"):
        yield {
            "type": "pi_result",
            "success": False,
            "error": "请在管理后台配置定制版模型 API Key。",
            "reply": "",
        }
        return

    norm_profile = _normalize_pi_profile(profile)
    session_dir = resolve_pi_session_dir(project_dir, norm_profile, session_key=session_key)
    os.makedirs(session_dir, exist_ok=True)
    will_continue = bool(continue_session or (auto_continue and _has_existing_pi_session(session_dir)))
    sys_prompt = _build_pi_system_prompt(norm_profile, project_dir, eda_mode=eda_mode, context_text=task_prompt)

    cmd: List[str] = [
        pi_info["bin_path"],
        "--mode", "json",
        "--print",
        "--no-context-files",
        "--no-extensions",
        "--no-skills",
        "--no-prompt-templates",
        "--no-themes",
        "--provider", "virgil-" + cfg["provider"],
        "--model", cfg["model_name"],
        "--session-dir", session_dir,
        "--system-prompt", sys_prompt,
        "--tools", "read,edit,write,bash",
    ]
    if cfg["thinking_level"]:
        cmd.extend(["--thinking", cfg["thinking_level"]])
    if will_continue:
        cmd.append("--continue")
    cmd.extend(["--", task_prompt])

    env = os.environ.copy()
    env["PI_OFFLINE"] = "1"  # The injected model registry is sufficient for this worker.
    env["VIRGIL_MODEL_API_KEY"] = cfg["api_key"]
    env["PYTHONPATH"] = f"{PLATFORM_ROOT}:{env.get('PYTHONPATH', '')}".rstrip(":")

    label_map = {
        "firmware_c": "pi CLI 嵌入式 C 固件工位",
        "schematic_ir": "pi CLI 复杂电路 IR 综合与选型工位",
        "pcb_refine": "pi CLI PCB 精修工位",
    }
    label = label_map.get(norm_profile, "pi CLI PCB 精修工位")
    yield {"type": "phase", "label": f"正在启动 {label} ({cfg['model_name']})..."}

    from core.copilot_run_control import active_clock
    t0 = active_clock()
    reply_chunks: List[str] = []
    tool_calls_seen = 0
    proc: Optional[subprocess.Popen] = None
    finished = Event()
    expired = Event()
    timer = None
    api_error = ""

    agent_dir = tempfile.TemporaryDirectory(prefix="virgil-pi-")
    stderr = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
    try:
        Path(agent_dir.name, "models.json").write_text(json.dumps(_pi_registry(cfg)), encoding="utf-8")
        env["PI_CODING_AGENT_DIR"] = agent_dir.name
        proc = subprocess.Popen(
            cmd,
            cwd=project_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
            bufsize=1,
        )
        def stop_on_timeout():
            nonlocal timer
            remaining = timeout_sec - (active_clock() - t0)
            if remaining > 0 and not finished.is_set():
                timer = Timer(max(0.5, remaining), stop_on_timeout)
                timer.daemon = True
                timer.start()
            elif not finished.is_set() and proc.poll() is None:
                expired.set()
                proc.kill()

        stop_on_timeout()
        from core.copilot_run_control import controlled_cli
        with controlled_cli(proc):
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                except Exception:
                    continue

                etype = str(evt.get("type") or "")
                if etype == "message_update":
                    ae = evt.get("assistantMessageEvent") or {}
                    atype = str(ae.get("type") or "")
                    if atype == "text_delta":
                        delta = str(ae.get("delta") or "")
                        if delta:
                            reply_chunks.append(delta)
                            yield {"type": "delta", "content": delta}
                    elif atype == "toolcall_start":
                        tool_calls_seen += 1
                        tname = str((ae.get("partial") or {}).get("name") or ae.get("toolName") or "bash")
                        yield {
                            "type": "tool_start",
                            "call_id": f"pi_{tool_calls_seen}_{uuid.uuid4().hex[:4]}",
                            "tool": f"pi:{tname}",
                            "label": f"{label} · 执行 `{tname}`",
                        }
                elif etype == "tool_execution_start":
                    tool_calls_seen += 1
                    tname = str(evt.get("toolName") or "tool")
                    yield {
                        "type": "tool_start",
                        "call_id": str(evt.get("toolCallId") or f"pi_{tool_calls_seen}"),
                        "tool": f"pi:{tname}",
                        "label": f"{label} · 调用 `{tname}`",
                    }
                elif etype == "tool_execution_end":
                    tname = str(evt.get("toolName") or "tool")
                    is_err = bool(evt.get("isError", False))
                    yield {
                        "type": "tool_end",
                        "call_id": str(evt.get("toolCallId") or f"pi_{tool_calls_seen}"),
                        "tool": f"pi:{tname}",
                        "label": f"{label} · `{tname}`",
                        "ok": not is_err,
                        "summary": "执行完成" if not is_err else "工具返回错误，工位自愈中",
                    }
                elif etype == "message_end":
                    msg = evt.get("message") or {}
                    if msg.get("role") == "assistant":
                        if msg.get("stopReason") in ("error", "aborted"):
                            api_error = str(msg.get("errorMessage") or "模型调用未完成")
                        usage = msg.get("usage") or {}
                        if usage.get("totalTokens"):
                            from core.virgil_custom.model_api import record_worker_usage
                            cache = usage.get("cacheRead", 0)
                            record_worker_usage(cfg, project_dir, norm_profile,
                                                usage.get("input", 0) + cache + usage.get("cacheWrite", 0),
                                                usage.get("output", 0), cache)
                    if msg.get("role") == "assistant" and not reply_chunks:
                        for blk in (msg.get("content") or []):
                            if isinstance(blk, dict) and blk.get("type") == "text":
                                txt = str(blk.get("text") or "")
                                if txt:
                                    reply_chunks.append(txt)

        rc = proc.wait()
        timed_out = expired.is_set()
        stderr.seek(0)
        stderr_txt = stderr.read(1000).strip()
        elapsed = round(active_clock() - t0, 2)
        final_reply = "".join(reply_chunks).strip()
        ok = (not timed_out) and rc == 0 and not api_error
        yield {
            "type": "pi_result",
            "success": ok,
            "profile": norm_profile,
            "model_used": cfg["model_name"],
            "pi_version": pi_info.get("version", ""),
            "continued_session": will_continue,
            "session_dir": session_dir,
            "elapsed_sec": elapsed,
            "tool_calls": tool_calls_seen,
            "reply": final_reply,
            "error": (f"{label} 超时 ({timeout_sec}s)" if timed_out else ((api_error or stderr_txt)[:400] if not ok else "")),
        }
    except Exception as exc:
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        yield {
            "type": "pi_result",
            "success": False,
            "profile": norm_profile,
            "model_used": cfg["model_name"],
            "elapsed_sec": round(active_clock() - t0, 2),
            "reply": "".join(reply_chunks).strip(),
            "error": f"{label} 执行异常: {exc}",
        }
    finally:
        finished.set()
        if timer:
            timer.cancel()
        stderr.close()
        if proc and proc.poll() is None:
            proc.kill()
            proc.wait()
        agent_dir.cleanup()
