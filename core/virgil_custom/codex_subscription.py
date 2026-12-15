"""Non-interactive equivalent of the local codex-gpt subscription launcher."""
import json
import os
import shutil
import subprocess
from typing import Optional


def subscription_binary() -> str:
    # Some installations provide an executable wrapper, others a zsh function.
    local = os.path.expanduser("~/.local/bin/codex")
    return shutil.which("codex-gpt") or shutil.which("codex") or (local if os.access(local, os.X_OK) else "")


def subscription_env() -> dict:
    env = os.environ.copy()
    env.pop("OPENAI_API_KEY", None)
    env["CODEX_HOME"] = os.path.expanduser("~/.codex-chatgpt")
    return env


def subscription_command(exe, model, effort, prompt, session="", sandbox="workspace-write", ephemeral=False, images=()):
    cmd = [exe, "exec", "-s", sandbox]
    if session:
        cmd.append("resume")
    cmd.extend(["--json", "--skip-git-repo-check", "-m", model, "-c", f"model_reasoning_effort={json.dumps(effort)}"])
    if ephemeral:
        cmd.append("--ephemeral")
    for image in images:
        cmd.extend(["--image", image])
    if session:
        cmd.append(session)
    cmd.extend(["--", prompt])
    return cmd


def subscription_event(event: dict) -> Optional[dict]:
    """Map Codex JSONL to the custom orchestrator's session, tool, reply and usage events."""
    kind = event.get("type")
    if kind == "thread.started":
        return {"event": "init", "conversation_id": event.get("thread_id")}
    if kind == "turn.completed":
        usage = event.get("usage") or {}
        return {"event": "result", "result": {"usage": {**usage, "cache_read_tokens": usage.get("cached_input_tokens", 0)}}}
    if kind in ("error", "turn.failed"):
        message = event.get("message") or (event.get("error") or {}).get("message")
        return {"event": "cli_error", "message": message or "Codex 调用失败"}
    item = event.get("item") or {}
    if kind == "item.completed" and item.get("type") == "agent_message":
        return {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": item.get("text", "")}}
    if kind in ("item.started", "item.completed") and item.get("type") in ("command_execution", "file_change", "mcp_tool_call"):
        state = "ACTIVE" if kind == "item.started" else "DONE"
        if item.get("status") == "failed" or item.get("exit_code") not in (None, 0):
            state = "FAILED"
        return {"event": "step_update", "step_update": {
            "step_type": "tool", "state": state, "step_index": item.get("id"),
            "tool_name": item.get("tool") or item["type"],
            "tool_info": {"parameters": {"command": item.get("command", "")}},
        }}
    return None


def run_subscription_task(prompt, project_dir, config, timeout, *, images=(), sandbox="read-only", task_role="fast"):
    exe = subscription_binary()
    if not exe:
        raise RuntimeError("找不到 codex-gpt 或 codex 可执行文件")
    model = config["model_name"]
    cmd = subscription_command(exe, model, config["thinking_level"], "-", sandbox=sandbox, ephemeral=True, images=images)
    result = subprocess.run(cmd, cwd=project_dir or None, env=subscription_env(), input=prompt,
                            capture_output=True, text=True, timeout=timeout)
    messages = []
    error = ""
    usage = None
    for line in result.stdout.splitlines():
        if not line.startswith("{"):
            continue
        event = subscription_event(json.loads(line)) or {}
        if event.get("event") == "cli_error":
            error = event["message"]
        if event.get("event") == "result":
            usage = event["result"]["usage"]
        delta = event.get("step_update", {}).get("text_delta")
        if delta:
            messages.append(delta)
    if result.returncode or usage is None or not messages:
        raise RuntimeError(error or result.stderr.strip()[-300:] or "codex-gpt 未完成本次调用")
    from core.billing_engine import record_token_usage
    from core.user_auth import get_current_user_ctx
    user = get_current_user_ctx() or {}
    record_token_usage(
        username=user.get("username") or os.environ.get("VULCAN_CUSTOM_BILLING_USER") or "admin",
        role=user.get("role", "user"), project_dir=project_dir, model_tier="pro",
        provider_id="codex_gpt", engine_type="virgil_custom_codex", model_name=model,
        task_type=f"virgil_custom_{task_role}", prompt_tokens=usage.get("input_tokens", 0),
        completion_tokens=usage.get("output_tokens", 0), cached_tokens=usage.get("cache_read_tokens", 0),
    )
    return {"model_used": model, "raw_text": "\n".join(messages), "usage": usage}
