#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定制版维吉尔本机 Antigravity CLI (`agy`) 订阅通道底层封装

核心职责：
  1. 以**零历史隔离新会话**（无 `--resume`）调用本机 `agy` 订阅通道，用于：
     - 防线 0：解析用户对 Q01~Q05 的自由文本微调意见为结构化 JSON
     - 防线 1：多模态视觉精读渲染后的芯片手册 PNG，抽取强类型 `ChipPinContract` JSON
     - 防线 4：独立无历史偏见对抗审校（Independent Schematic Critic，`gemini-4-neon-xhigh`），产出强类型 `CriticReport` JSON
  2. 完全不消耗 Google AI Studio 预付费 API Key，直接走本机 `agy` 订阅额度
  3. 绝不触碰或干扰专业版 (`pro`) 的 `docs/agy_sessions.json` 会话状态
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from typing import Any, Dict, List, Optional

from core.antigravity_virgil import _build_agy_env, probe_antigravity_cli

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def resolve_custom_agy_model(role: str = "assembler", thinking_level: Optional[str] = None) -> str:
    """将定制版工位角色与思考深度映射为 `agy` 原生模型 ID（默认 `gemini-4-neon-xhigh`）。"""
    env_agy = os.environ.get("TURBOPCB_CUSTOM_AGY_MODEL", "").strip()
    if env_agy:
        return env_agy

    lvl = (thinking_level or os.environ.get("TURBOPCB_CUSTOM_THINKING_LEVEL") or "").strip().lower()
    if not lvl:
        lvl_map = {
            "vision": "high",
            "assembler": "xhigh",
            "critic": "medium",
            "pi_worker": "high",
            "fast": "low",
        }
        lvl = lvl_map.get(str(role or "assembler").strip().lower(), "xhigh")

    if lvl not in ("low", "medium", "high", "xhigh"):
        lvl = "xhigh"
    return f"gemini-4-neon-{lvl}"


def _extract_json_block(raw_text: str) -> Dict[str, Any]:
    txt = (raw_text or "").strip()
    if not txt:
        raise ValueError("agy 返回正文为空")
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", txt, re.S)
    if m:
        return json.loads(m.group(1).strip())
    i0, i1 = txt.find("{"), txt.rfind("}")
    if i0 != -1 and i1 > i0:
        return json.loads(txt[i0 : i1 + 1])
    raise ValueError(f"未能从 agy 回复中解析 JSON：{txt[:200]}")


def invoke_custom_structured_json(prompt, project_dir, role="critic", thinking_level=None, timeout_sec=240, images=()):
    from core.virgil_custom.model_api import invoke_custom_json
    from core.virgil_custom.config import resolve_custom_role_llm_config

    try:
        parsed = invoke_custom_json(prompt, project_dir=project_dir, role=role, images=images, timeout=timeout_sec)
        return {"success": True, "model_used": resolve_custom_role_llm_config(role)["model_name"], "parsed": parsed}
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def invoke_agy_structured_json(
    prompt: str,
    project_dir: str,
    role: str = "critic",
    thinking_level: Optional[str] = None,
    timeout_sec: int = 240,
) -> Dict[str, Any]:
    """
    以**全新零历史隔离进程**启动本机 `agy` 订阅通道并解析强类型 JSON 响应。
    若 `prompt` 指向工程目录内渲染好的 PNG 图（如防线 1 PinMap 抽取），`agy` 可通过自身 `read_file` 直接看图。
    """
    probe = probe_antigravity_cli(refresh=False)
    exe = probe.get("path") or ""
    if not probe.get("installed") or not exe:
        return {"success": False, "error": "本机未检测到 `agy` CLI，无法走订阅通道。"}

    agy_model = resolve_custom_agy_model(role=role, thinking_level=thinking_level)
    eff_cwd = project_dir if (project_dir and os.path.isdir(project_dir)) else PLATFORM_ROOT
    cmd: List[str] = [
        exe,
        "-p", prompt,
        "--output-format", "stream-json",
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
        "--print-timeout", f"{int(timeout_sec)}s",
        "--model", agy_model,
    ]
    env = _build_agy_env()
    t0 = time.time()
    reply_parts: List[str] = []
    result_fallback = ""
    usage_dict: Dict[str, Any] = {}
    proc: Optional[subprocess.Popen] = None

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=eff_cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if time.time() - t0 > timeout_sec + 30:
                proc.kill()
                return {
                    "success": False,
                    "model_used": agy_model,
                    "elapsed_sec": round(time.time() - t0, 2),
                    "error": f"agy 结构化调用超时 ({timeout_sec}s)",
                }
            line = raw_line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                evt = json.loads(line)
            except Exception:
                continue
            ev_type = str(evt.get("event") or evt.get("type") or "")
            if ev_type == "step_update":
                su = evt.get("step_update") if isinstance(evt.get("step_update"), dict) else {}
                if str(su.get("step_type") or "").lower() == "agent_response":
                    delta = str(su.get("text_delta") or "")
                    if delta:
                        reply_parts.append(delta)
            elif ev_type == "result":
                res_obj = evt.get("result") if isinstance(evt.get("result"), dict) else {}
                if isinstance(res_obj.get("usage"), dict):
                    usage_dict = dict(res_obj["usage"])
                resp_txt = str(res_obj.get("response") or "").strip()
                if resp_txt:
                    result_fallback = resp_txt

        rc = proc.wait(timeout=15)
        stderr_txt = (proc.stderr.read() if proc.stderr else "").strip()
        raw_text = "".join(reply_parts).strip() or result_fallback
        if not raw_text and rc != 0:
            return {
                "success": False,
                "model_used": agy_model,
                "elapsed_sec": round(time.time() - t0, 2),
                "error": f"agy 退出码 {rc}: {stderr_txt[:300]}",
            }
        parsed = _extract_json_block(raw_text)
        return {
            "success": True,
            "model_used": agy_model,
            "elapsed_sec": round(time.time() - t0, 2),
            "usage": usage_dict,
            "raw_text": raw_text,
            "parsed": parsed,
        }
    except Exception as exc:
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        return {
            "success": False,
            "model_used": agy_model,
            "elapsed_sec": round(time.time() - t0, 2),
            "error": f"agy 结构化调用异常: {exc}",
        }
