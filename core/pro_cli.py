"""Run one scoped engineering task through the selected subscription CLI with live tool trace & terminal log streaming."""

import os
import shutil
import time

from core.antigravity_virgil import (
    _build_agy_command,
    _build_agy_env,
    _execute_agy_stream_once,
    _format_agy_tool_cli_start,
    _format_agy_tool_label,
    _summarize_agy_tool_result,
    _truncate_cli_output,
)
from core.billing_engine import (
    check_llm_quota_and_access,
    estimate_tokens_from_text,
    record_token_usage,
)
from core.local_cli_virgil import (
    PRO_CODEX_MODEL,
    _execute_cli_stream_once,
    _format_cli_tool_cli_start,
    _format_cli_tool_label,
    native_codex_command,
    official_codex_env,
)


def _emit_log_lines(emit, text: str, *, with_ts: bool = True) -> None:
    if not text:
        return
    ts = time.strftime("%H:%M:%S")
    for idx, ln in enumerate(str(text).splitlines()):
        if not ln.strip():
            continue
        formatted = f"[{ts}] {ln}" if (with_ts and idx == 0) else ln
        emit({"type": "cli_log", "line": formatted})


def execute_stage(cwd, project, prompt, message, module, username, role, cfg, emit):
    engine = cfg.get("design_engine")
    if engine not in ("codex_cli", "antigravity_cli"):
        raise ValueError("请选择专业版执行引擎")
    codex = engine == "codex_cli"
    name = "codex" if codex else "agy"
    model = PRO_CODEX_MODEL if codex else cfg.get("agy_model") or "antigravity-cli"
    exe = shutil.which(name) or shutil.which(
        name, path=os.path.expanduser("~/.local/bin")
    )
    if not exe:
        raise ValueError(f"服务器未安装所选的 {name} CLI")
    check_llm_quota_and_access(
        username=username,
        requested_model_tier="pro",
        estimated_tokens=2048,
        role=role,
        model_name=model,
    )
    if codex:
        events = _execute_cli_stream_once(
            native_codex_command(exe, prompt), str(cwd), official_codex_env(exe)
        )
    else:
        cmd = _build_agy_command(
            exe,
            prompt,
            agy_model=cfg.get("agy_model", ""),
            agy_effort=cfg.get("agy_effort", ""),
            include_skills_dir=True,
        )
        events = _execute_agy_stream_once(cmd, str(cwd), _build_agy_env())

    start = time.monotonic()
    reply, error, session = "", "", ""
    streamed_delta = False
    completed, rc, usage = False, None, {}
    active_tools: dict[str, str] = {}
    tool_seq = 0

    for item in events:
        item_kind = item.get("_kind")
        if item_kind == "process_exit":
            rc = item["returncode"]
            continue
        if item_kind == "raw_line":
            raw_ln = str(item.get("line") or "").strip()
            if raw_ln:
                _emit_log_lines(emit, f"[{name}] {raw_ln}")
            continue

        ev = item.get("payload", {})
        kind = ev.get("type") if codex else (ev.get("event") or ev.get("type"))
        if kind == "thread.started":
            session = ev.get("thread_id", "")
            _emit_log_lines(
                emit,
                f"[codex] 会话启动 · model={model} · session={(session or '-')[:8]}",
            )
        elif kind == "item.started":
            it = ev.get("item") if isinstance(ev.get("item"), dict) else {}
            itype = str(it.get("type") or "").strip()
            low_type = itype.lower()
            emit({"type": "phase", "label": f"{name} · {itype or '执行任务'}"})
            if low_type in ("command_execution", "file_change", "mcp_tool_call", "web_search"):
                tool_seq += 1
                cid = str(it.get("id") or f"codex_{tool_seq}")
                label = _format_cli_tool_label(low_type, it)
                cli_ln, detail_txt = _format_cli_tool_cli_start(low_type, it)
                active_tools[cid] = label
                emit(
                    {
                        "type": "tool_start",
                        "call_id": cid,
                        "tool": low_type,
                        "label": label,
                        "detail": detail_txt,
                    }
                )
                _emit_log_lines(emit, cli_ln)
        elif kind == "item.completed":
            it = ev.get("item") if isinstance(ev.get("item"), dict) else {}
            itype = str(it.get("type") or "").strip()
            low_type = itype.lower()
            if low_type == "agent_message":
                txt = str(it.get("text") or "")
                reply = txt
                if txt and not streamed_delta:
                    emit({"type": "delta", "content": txt})
                    streamed_delta = True
            elif low_type in ("command_execution", "file_change", "mcp_tool_call", "web_search"):
                tool_seq += 1
                cid = str(it.get("id") or f"codex_{tool_seq}")
                ok = (it.get("exit_code") in (0, None)) and str(it.get("status") or "").lower() != "failed"
                if cid not in active_tools:
                    label = _format_cli_tool_label(low_type, it)
                    cli_ln, detail_txt = _format_cli_tool_cli_start(low_type, it)
                    active_tools[cid] = label
                    emit(
                        {
                            "type": "tool_start",
                            "call_id": cid,
                            "tool": low_type,
                            "label": label,
                            "detail": detail_txt,
                        }
                    )
                    _emit_log_lines(emit, cli_ln)
                out_txt = str(it.get("aggregated_output") or "").strip()
                out_preview = _truncate_cli_output(out_txt, max_lines=14, max_chars=1000)
                first_ln = next((ln.strip() for ln in out_txt.splitlines() if ln.strip()), "")[:72]
                summary = first_ln or ("完成" if ok else f"退出码 {it.get('exit_code')}")
                emit(
                    {
                        "type": "tool_end",
                        "call_id": cid,
                        "tool": low_type,
                        "label": active_tools[cid],
                        "ok": ok,
                        "summary": summary,
                        "output": out_preview,
                    }
                )
                mark = "✓" if ok else "✗"
                _emit_log_lines(emit, f"  {mark} {summary}", with_ts=False)
        elif kind == "turn.completed":
            completed, usage = True, ev.get("usage") or {}
        elif kind in ("turn.failed", "error"):
            error = str(ev.get("error") or ev.get("message") or kind)
            _emit_log_lines(emit, f"[{name}:error] {error[:240]}")
        elif kind == "step_update":
            step = ev.get("step_update", {})
            st_type = step.get("step_type")
            if st_type == "agent_response":
                delta_txt = str(step.get("text_delta") or "")
                if delta_txt:
                    reply += delta_txt
                    streamed_delta = True
                    emit({"type": "delta", "content": delta_txt})
            elif st_type == "tool":
                t_info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
                t_name = str(t_info.get("name") or step.get("tool_name") or "tool").strip()
                t_params = t_info.get("parameters") if isinstance(t_info.get("parameters"), dict) else {}
                step_idx = step.get("step_index")
                if step_idx is None:
                    tool_seq += 1
                    step_idx = tool_seq
                cid = f"agy_step_{step_idx}_{t_name}"
                state = str(step.get("state") or "").upper()
                if state == "ACTIVE":
                    label = _format_agy_tool_label(t_name, t_params)
                    cli_ln, detail_txt = _format_agy_tool_cli_start(t_name, t_params)
                    emit({"type": "phase", "label": "agy · " + t_name})
                    if cid not in active_tools:
                        active_tools[cid] = label
                        emit(
                            {
                                "type": "tool_start",
                                "call_id": cid,
                                "tool": t_name,
                                "label": label,
                                "detail": detail_txt,
                            }
                        )
                        _emit_log_lines(emit, cli_ln)
                elif state in ("DONE", "COMPLETED", "ERROR", "FAILED", "CANCELLED"):
                    ok = state in ("DONE", "COMPLETED")
                    if cid not in active_tools:
                        label = _format_agy_tool_label(t_name, t_params)
                        cli_ln, detail_txt = _format_agy_tool_cli_start(t_name, t_params)
                        active_tools[cid] = label
                        emit(
                            {
                                "type": "tool_start",
                                "call_id": cid,
                                "tool": t_name,
                                "label": label,
                                "detail": detail_txt,
                            }
                        )
                        _emit_log_lines(emit, cli_ln)
                    dur_val = step.get("duration_seconds") or t_info.get("duration_seconds")
                    dur_sec = float(dur_val) if isinstance(dur_val, (int, float)) else None
                    summary = _summarize_agy_tool_result(t_name, t_info, dur_sec, ok)
                    raw_out = str(t_info.get("output") or t_info.get("error") or "").strip()
                    out_preview = _truncate_cli_output(raw_out, max_lines=14, max_chars=1000)
                    emit(
                        {
                            "type": "tool_end",
                            "call_id": cid,
                            "tool": t_name,
                            "label": active_tools[cid],
                            "ok": ok,
                            "summary": summary,
                            "output": out_preview,
                        }
                    )
                    mark = "✓" if ok else "✗"
                    _emit_log_lines(emit, f"  {mark} {summary}", with_ts=False)
        elif kind == "init":
            model = ev.get("init", {}).get("model") or model
            session = ev.get("conversation_id") or session
            _emit_log_lines(
                emit,
                f"[agy] 会话启动 · model={model} · session={(session or '-')[:8]}",
            )
        elif kind == "result":
            result = ev.get("result") or {}
            if isinstance(result, dict):
                session = (
                    result.get("conversation_id") or ev.get("conversation_id") or session
                )
                resp_txt = result.get("response")
                if resp_txt and not reply:
                    reply = str(resp_txt)
                    if not streamed_delta:
                        emit({"type": "delta", "content": reply})
                        streamed_delta = True
                elif resp_txt:
                    reply = str(resp_txt)
                completed = str(result.get("status", "")).upper() in (
                    "SUCCESS",
                    "OK",
                    "COMPLETED",
                    "DONE",
                )
                usage = result.get("usage") or {}

    incoming = int(usage.get("input_tokens") or estimate_tokens_from_text(prompt))
    outgoing = int(usage.get("output_tokens") or estimate_tokens_from_text(reply))
    if usage or reply:
        record_token_usage(
            username=username,
            project_dir=str(project),
            task_type=module + "_agent",
            model_tier="pro",
            provider_id=engine,
            model_name=model,
            prompt_tokens=incoming,
            completion_tokens=outgoing,
            cached_tokens=int(
                usage.get("cached_input_tokens") or usage.get("cache_read_tokens") or 0
            ),
            thinking_tokens=int(usage.get("thinking_tokens") or 0),
            engine_type=engine,
            session_id=session,
            user_prompt=message,
            latency_ms=int((time.monotonic() - start) * 1000),
            role=role,
            weight_multiplier_override=cfg.get("weight_multiplier"),
            cache_discount_override=cfg.get("cache_discount"),
        )
    if rc != 0 or not completed or error:
        raise ValueError(f"{name} 未完成当前任务（退出码 {rc}）。{error[:300]}")
    return reply.strip()
