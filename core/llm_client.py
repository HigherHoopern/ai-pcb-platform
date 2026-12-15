#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 多模型统一调用客户端、多 Key 故障切换与加权 1 Billion Token 计量引擎

核心特性：
  1. 分级模型路由 + 多 Key 池容灾：
     - 标准版 (standard)：DeepSeek / Kimi / Qwen 国内直连
     - 专业版 (pro)     ：Google Gemini / Anthropic Claude Opus 经由海外中转或 OpenRouter 路由，支持多 Key 自动故障切换
  2. 多协议支持：
     - OpenAI 兼容协议 (含 `prompt_tokens_details.cached_tokens` 缓存命中采集)
     - Anthropic 原生 `/v1/messages` 协议 (含 `cache_read_input_tokens` 缓存命中采集)
     - Google Gemini 原生 `google-genai` SDK 协议 (含 `cached_content_token_count` 缓存命中与思考 Token 采集)
  3. 分模型加权 1 Billion Token 实时计量与超额拦截
"""

import os
import sys
import json
import time
import urllib.request
import urllib.error
from typing import Dict, Any, Optional, Tuple, List, Iterator

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLATFORM_ROOT not in sys.path:
    sys.path.insert(0, PLATFORM_ROOT)

from core.config_manager import resolve_llm_config
from core.billing_engine import (
    check_llm_quota_and_access,
    record_token_usage,
    estimate_tokens_from_text,
    QuotaExceededError,
    PlanUpgradeRequiredError,
)


def _clean_llm_output(content: str) -> str:
    if not content:
        return ""
    if "</think>" in content:
        content = content.split("</think>", 1)[-1]
    return content.strip()


class _StreamThinkFilter:
    """流式过滤推理模型偶发输出的 <think>...</think> 思考标签，正常文本零延迟直出。"""

    def __init__(self) -> None:
        self._state = "start"  # start | in_think | trim_after | pass
        self._buf = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        if self._state == "pass":
            return chunk
        self._buf += chunk
        out = ""
        while self._buf:
            if self._state == "start":
                stripped = self._buf.lstrip()
                if not stripped:
                    # 仅前导空白，若太长则直接透传
                    if len(self._buf) > 16:
                        out += self._buf
                        self._buf = ""
                        self._state = "pass"
                    break
                if "<think>".startswith(stripped):
                    if stripped == "<think>":
                        self._buf = ""
                        self._state = "in_think"
                    break
                if stripped.startswith("<think>"):
                    self._buf = stripped[len("<think>"):]
                    self._state = "in_think"
                    continue
                out += self._buf
                self._buf = ""
                self._state = "pass"
            elif self._state == "in_think":
                idx = self._buf.find("</think>")
                if idx >= 0:
                    self._buf = self._buf[idx + len("</think>"):]
                    self._state = "trim_after"
                    continue
                # 仅保留末尾 8 个字符以匹配跨 chunk 的 </think>
                if len(self._buf) > 8:
                    self._buf = self._buf[-8:]
                break
            elif self._state == "trim_after":
                trimmed = self._buf.lstrip("\r\n ")
                if not trimmed:
                    self._buf = ""
                    break
                out += trimmed
                self._buf = ""
                self._state = "pass"
            else:
                out += self._buf
                self._buf = ""
        return out

    def flush(self) -> str:
        if self._state == "start" and self._buf:
            rem = self._buf
            self._buf = ""
            self._state = "pass"
            return rem
        self._buf = ""
        return ""


def _normalize_chat_messages(
    prompt: str,
    messages: Optional[List[Dict[str, str]]] = None,
    merge_consecutive: bool = False,
) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if messages:
        for m in messages:
            role = str(m.get("role") or "").strip().lower()
            content = str(m.get("content") or "").strip()
            if role not in ("user", "assistant") or not content:
                continue
            out.append({"role": role, "content": content})
    prompt_clean = (prompt or "").strip()
    if prompt_clean:
        if not out or out[-1]["role"] != "user" or out[-1]["content"] != prompt_clean:
            out.append({"role": "user", "content": prompt_clean})
    if not out:
        out.append({"role": "user", "content": prompt or ""})

    if merge_consecutive:
        # Anthropic / 部分严格接口要求首条为 user 且相邻角色不重复
        while out and out[0]["role"] != "user":
            out.pop(0)
        merged: List[Dict[str, str]] = []
        for item in out:
            if merged and merged[-1]["role"] == item["role"]:
                merged[-1]["content"] += "\n\n" + item["content"]
            else:
                merged.append(dict(item))
        if not merged:
            merged = [{"role": "user", "content": prompt or "你好"}]
        return merged
    return out


def _infer_model_tier(cfg: Dict[str, Any]) -> str:
    explicit = str(cfg.get("model_tier") or "").strip().lower()
    if explicit in ("standard", "pro"):
        return explicit
    pid = str(cfg.get("provider_id") or "").lower()
    mname = str(cfg.get("model_name") or "").lower()
    if pid in ("gemini", "anthropic", "openai", "anthropic_compat") or any(
        k in mname for k in ("gemini", "opus", "claude", "gpt-4", "gpt-5", "o3")
    ):
        return "pro"
    return "standard"


def _resolve_active_user() -> Tuple[str, str]:
    try:
        from core.user_auth import get_current_user_ctx
        u = get_current_user_ctx()
        if u and u.get("username"):
            return str(u["username"]).lower(), str(u.get("role") or "user")
    except Exception:
        pass
    return "admin", "admin"


def _is_default_gemini_url(base_url: str) -> bool:
    low = (base_url or "").strip().lower().rstrip("/")
    if not low:
        return True
    for suffix in ("/v1beta", "/v1alpha", "/v1"):
        if low.endswith(suffix):
            low = low[: -len(suffix)].rstrip("/")
    return low in (
        "https://generativelanguage.googleapis.com",
        "http://generativelanguage.googleapis.com",
    )


def _normalize_gemini_model_id(model_name: str) -> str:
    m = (model_name or "").strip()
    if m.lower().startswith("google/"):
        m = m.split("/", 1)[1].strip()
    if m.lower().startswith("models/"):
        m = m.split("/", 1)[1].strip()
    if m.lower() in ("gemini-4-neo", "gemini4-neo"):
        return "gemini-4-neon"
    return m or "gemini-4-neon"


def _normalize_thinking_level_str(val: Any) -> str:
    raw = str(val or "").strip().lower()
    return raw if raw in ("minimal", "low", "medium", "high", "xhigh") else ""


def _build_gemini_thinking_config(thinking_level: str) -> Any:
    lvl = _normalize_thinking_level_str(thinking_level)
    if not lvl:
        return None
    from google.genai import types

    enum_val = getattr(types.ThinkingLevel, lvl.upper(), None)
    if enum_val is None:
        return None
    return types.ThinkingConfig(thinking_level=enum_val)


def _resolve_gemini_fallback_key() -> str:
    try:
        from core.model_router import _resolve_gemini_env_keys
        keys = _resolve_gemini_env_keys()
        if keys:
            return keys[0]
    except Exception:
        pass
    return ""


def _build_gemini_client(api_key: str, base_url: str):
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise RuntimeError(
            "未安装 google-genai SDK，无法使用 Google Gemini 原生协议。请运行 pip install google-genai。"
        ) from exc

    http_kwargs: Dict[str, Any] = {"timeout": 240_000}
    if base_url and not _is_default_gemini_url(base_url):
        http_kwargs["base_url"] = base_url.rstrip("/")
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(**http_kwargs))


def _build_gemini_contents(
    prompt: str,
    messages: Optional[List[Dict[str, str]]] = None,
) -> List[Any]:
    from google.genai import types

    chat_msgs = _normalize_chat_messages(prompt, messages, merge_consecutive=True)
    contents: List[Any] = []
    for m in chat_msgs:
        role = "model" if m["role"] == "assistant" else "user"
        contents.append(types.Content(role=role, parts=[types.Part.from_text(text=m["content"])]))
    return contents


def _extract_gemini_usage(usage_meta: Any) -> Tuple[int, int, int]:
    if usage_meta is None:
        return 0, 0, 0
    p_tok = int(getattr(usage_meta, "prompt_token_count", 0) or 0)
    cand_tok = int(getattr(usage_meta, "candidates_token_count", 0) or 0)
    thoughts_tok = int(getattr(usage_meta, "thoughts_token_count", 0) or 0)
    c_tok = cand_tok + thoughts_tok
    cached_tok = int(getattr(usage_meta, "cached_content_token_count", 0) or 0)
    return p_tok, c_tok, cached_tok


def _effective_gemini_max_tokens(model_name: str, max_tokens: int, thinking_level: str = "") -> int:
    """Gemini 思考模型的 max_output_tokens 包含内部推理 token，按思考强度留足空间防止正文截断为空。"""
    lvl = _normalize_thinking_level_str(thinking_level)
    if lvl == "xhigh":
        return max(max_tokens, 8192)
    if lvl == "high":
        return max(max_tokens, 4096)
    if lvl == "medium":
        return max(max_tokens, 2048)
    low = (model_name or "").lower()
    if any(tag in low for tag in ("gemini-4", "gemini-3", "gemini-2.5", "thinking")) and max_tokens < 1024:
        return 1024
    return max_tokens


def _call_gemini_native(
    base_url: str,
    api_key: str,
    model_name: str,
    prompt: str,
    system_prompt: Optional[str],
    temperature: float,
    max_tokens: int,
    json_mode: bool = False,
    messages: Optional[List[Dict[str, str]]] = None,
    thinking_level: str = "",
) -> Tuple[str, int, int, int]:
    from google.genai import types

    clean_model = _normalize_gemini_model_id(model_name)
    eff_thinking = _normalize_thinking_level_str(thinking_level)
    client = _build_gemini_client(api_key=api_key, base_url=base_url)
    contents = _build_gemini_contents(prompt, messages)
    cfg_kwargs: Dict[str, Any] = {
        "max_output_tokens": _effective_gemini_max_tokens(clean_model, max_tokens, eff_thinking),
    }
    if not eff_thinking:
        cfg_kwargs["temperature"] = temperature
    thinking_cfg = _build_gemini_thinking_config(eff_thinking)
    if thinking_cfg is not None:
        cfg_kwargs["thinking_config"] = thinking_cfg
    if system_prompt:
        cfg_kwargs["system_instruction"] = system_prompt
    if json_mode:
        cfg_kwargs["response_mime_type"] = "application/json"

    resp = client.models.generate_content(
        model=clean_model,
        contents=contents,
        config=types.GenerateContentConfig(**cfg_kwargs),
    )
    content = _clean_llm_output(resp.text or "")
    p_tok, c_tok, cached_tok = _extract_gemini_usage(getattr(resp, "usage_metadata", None))
    return content, p_tok, c_tok, cached_tok


def _stream_gemini_native(
    base_url: str,
    api_key: str,
    model_name: str,
    prompt: str,
    system_prompt: Optional[str],
    temperature: float,
    max_tokens: int,
    messages: Optional[List[Dict[str, str]]] = None,
    thinking_level: str = "",
) -> Iterator[Tuple[str, Any]]:
    from google.genai import types

    clean_model = _normalize_gemini_model_id(model_name)
    eff_thinking = _normalize_thinking_level_str(thinking_level)
    client = _build_gemini_client(api_key=api_key, base_url=base_url)
    contents = _build_gemini_contents(prompt, messages)
    cfg_kwargs: Dict[str, Any] = {
        "max_output_tokens": _effective_gemini_max_tokens(clean_model, max_tokens, eff_thinking),
    }
    if not eff_thinking:
        cfg_kwargs["temperature"] = temperature
    thinking_cfg = _build_gemini_thinking_config(eff_thinking)
    if thinking_cfg is not None:
        cfg_kwargs["thinking_config"] = thinking_cfg
    if system_prompt:
        cfg_kwargs["system_instruction"] = system_prompt

    p_tok, c_tok, cached_tok = 0, 0, 0
    think_filter = _StreamThinkFilter()

    stream = client.models.generate_content_stream(
        model=clean_model,
        contents=contents,
        config=types.GenerateContentConfig(**cfg_kwargs),
    )
    for chunk in stream:
        um = getattr(chunk, "usage_metadata", None)
        if um is not None:
            np_tok, nc_tok, ncached = _extract_gemini_usage(um)
            if np_tok:
                p_tok = np_tok
            if nc_tok:
                c_tok = nc_tok
            if ncached:
                cached_tok = ncached
        piece = getattr(chunk, "text", None)
        if piece:
            clean = think_filter.feed(str(piece))
            if clean:
                yield ("delta", clean)

    tail = think_filter.flush()
    if tail:
        yield ("delta", tail)
    yield ("usage", (p_tok, c_tok, cached_tok))


def _call_anthropic_native(
    base_url: str,
    api_key: str,
    model_name: str,
    prompt: str,
    system_prompt: Optional[str],
    temperature: float,
    max_tokens: int,
    messages: Optional[List[Dict[str, str]]] = None,
) -> Tuple[str, int, int, int]:
    url = f"{base_url.rstrip('/')}/messages"
    chat_msgs = _normalize_chat_messages(prompt, messages, merge_consecutive=True)
    payload: Dict[str, Any] = {
        "model": model_name,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "messages": chat_msgs,
    }
    if system_prompt:
        payload["system"] = system_prompt

    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "User-Agent": "TurboPCB-Cloud/1.0",
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf8"), headers=headers)
    with urllib.request.urlopen(req, timeout=240) as resp:
        data = json.loads(resp.read().decode("utf8"))
        blocks = data.get("content") or []
        text_parts = [b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
        content = _clean_llm_output("\n".join(text_parts))
        usage = data.get("usage") or {}
        p_tok = int(usage.get("input_tokens") or 0)
        c_tok = int(usage.get("output_tokens") or 0)
        cached_tok = int(usage.get("cache_read_input_tokens") or 0)
        return content, p_tok, c_tok, cached_tok


def _stream_anthropic_native(
    base_url: str,
    api_key: str,
    model_name: str,
    prompt: str,
    system_prompt: Optional[str],
    temperature: float,
    max_tokens: int,
    messages: Optional[List[Dict[str, str]]] = None,
) -> Iterator[Tuple[str, Any]]:
    url = f"{base_url.rstrip('/')}/messages"
    chat_msgs = _normalize_chat_messages(prompt, messages, merge_consecutive=True)
    payload: Dict[str, Any] = {
        "model": model_name,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "messages": chat_msgs,
        "stream": True,
    }
    if system_prompt:
        payload["system"] = system_prompt

    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "User-Agent": "TurboPCB-Cloud/1.0",
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf8"), headers=headers)
    p_tok, c_tok, cached_tok = 0, 0, 0
    think_filter = _StreamThinkFilter()

    with urllib.request.urlopen(req, timeout=240) as resp:
        while True:
            raw_line = resp.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf8", errors="ignore").strip()
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if not data_str or data_str == "[DONE]":
                continue
            try:
                evt = json.loads(data_str)
            except Exception:
                continue
            etype = evt.get("type")
            if etype == "message_start":
                u = (evt.get("message") or {}).get("usage") or {}
                p_tok = int(u.get("input_tokens") or p_tok)
                cached_tok = int(u.get("cache_read_input_tokens") or cached_tok)
            elif etype == "content_block_delta":
                delta = evt.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    clean = think_filter.feed(str(delta["text"]))
                    if clean:
                        yield ("delta", clean)
            elif etype == "message_delta":
                u = evt.get("usage") or {}
                c_tok = int(u.get("output_tokens") or c_tok)

    tail = think_filter.flush()
    if tail:
        yield ("delta", tail)
    yield ("usage", (p_tok, c_tok, cached_tok))


def _call_openai_compat(
    base_url: str,
    api_key: str,
    model_name: str,
    prompt: str,
    system_prompt: Optional[str],
    temperature: float,
    max_tokens: int,
    json_mode: bool,
    enable_thinking: bool,
    is_local: bool,
    messages: Optional[List[Dict[str, str]]] = None,
) -> Tuple[str, int, int, int]:
    req_messages: List[Dict[str, str]] = []
    if system_prompt:
        req_messages.append({"role": "system", "content": system_prompt})
    req_messages.extend(_normalize_chat_messages(prompt, messages, merge_consecutive=False))

    payload: Dict[str, Any] = {
        "model": model_name,
        "messages": req_messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }

    if "qwen3" in model_name.lower() or is_local:
        payload["chat_template_kwargs"] = {"enable_thinking": enable_thinking}

    if json_mode and not is_local:
        payload["response_format"] = {"type": "json_object"}

    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "TurboPCB-Cloud/1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf8"), headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if is_local else urllib.request.build_opener()

    try:
        with opener.open(req, timeout=240) as resp:
            data = json.loads(resp.read().decode("utf8"))
    except urllib.error.HTTPError as e:
        err_msg = e.read().decode("utf8", errors="ignore")
        if e.code == 400 and ("response_format" in err_msg or "chat_template_kwargs" in err_msg):
            payload.pop("response_format", None)
            payload.pop("chat_template_kwargs", None)
            req_retry = urllib.request.Request(url, data=json.dumps(payload).encode("utf8"), headers=headers)
            with opener.open(req_retry, timeout=240) as resp2:
                data = json.loads(resp2.read().decode("utf8"))
        else:
            raise RuntimeError(f"LLM API 报错 ({e.code}) [{model_name} @ {base_url}]: {err_msg[:300]}")

    content = _clean_llm_output(data["choices"][0]["message"]["content"])
    usage = data.get("usage") or {}
    p_tok = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    c_tok = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached_tok = int(details.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or 0)
    return content, p_tok, c_tok, cached_tok


def _stream_openai_compat(
    base_url: str,
    api_key: str,
    model_name: str,
    prompt: str,
    system_prompt: Optional[str],
    temperature: float,
    max_tokens: int,
    enable_thinking: bool,
    is_local: bool,
    messages: Optional[List[Dict[str, str]]] = None,
) -> Iterator[Tuple[str, Any]]:
    req_messages: List[Dict[str, str]] = []
    if system_prompt:
        req_messages.append({"role": "system", "content": system_prompt})
    req_messages.extend(_normalize_chat_messages(prompt, messages, merge_consecutive=False))

    payload: Dict[str, Any] = {
        "model": model_name,
        "messages": req_messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if "qwen3" in model_name.lower() or is_local:
        payload["chat_template_kwargs"] = {"enable_thinking": enable_thinking}

    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "User-Agent": "TurboPCB-Cloud/1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if is_local else urllib.request.build_opener()

    def _open_stream(body: Dict[str, Any]):
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf8"), headers=headers)
        return opener.open(req, timeout=240)

    try:
        resp = _open_stream(payload)
    except urllib.error.HTTPError as e:
        err_msg = e.read().decode("utf8", errors="ignore")
        if e.code == 400 and (
            "stream_options" in err_msg
            or "chat_template_kwargs" in err_msg
            or "response_format" in err_msg
        ):
            payload.pop("stream_options", None)
            payload.pop("chat_template_kwargs", None)
            resp = _open_stream(payload)
        else:
            raise RuntimeError(f"LLM API 报错 ({e.code}) [{model_name} @ {base_url}]: {err_msg[:300]}")

    p_tok, c_tok, cached_tok = 0, 0, 0
    think_filter = _StreamThinkFilter()

    try:
        with resp:
            while True:
                raw_line = resp.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf8", errors="ignore").strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    evt = json.loads(data_str)
                except Exception:
                    continue
                usage = evt.get("usage")
                if isinstance(usage, dict):
                    p_tok = int(usage.get("prompt_tokens") or usage.get("input_tokens") or p_tok)
                    c_tok = int(usage.get("completion_tokens") or usage.get("output_tokens") or c_tok)
                    details = usage.get("prompt_tokens_details") or {}
                    cached_tok = int(details.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or cached_tok)
                choices = evt.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    delta = choices[0].get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        clean = think_filter.feed(str(piece))
                        if clean:
                            yield ("delta", clean)
    finally:
        pass

    tail = think_filter.flush()
    if tail:
        yield ("delta", tail)
    yield ("usage", (p_tok, c_tok, cached_tok))


def call_llm_with_usage(
    prompt: str,
    system_prompt: Optional[str] = None,
    json_mode: bool = False,
    temperature: Optional[float] = None,
    max_tokens: int = 4096,
    task_type: str = "req_distill",
    override_config: Optional[Dict[str, Any]] = None,
    enable_thinking: bool = False,
    model_id: str = "",
    project_dir: str = "",
    username: Optional[str] = None,
    role: Optional[str] = None,
    messages: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """调用分级 LLM（支持多 Key 故障切换）并原子写入分模型加权 1 Billion Token 账本"""
    eff_user, eff_role = _resolve_active_user()
    if username:
        eff_user = username.strip().lower()
    if role:
        eff_role = role

    if not override_config:
        from core.model_router import resolve_model_for_user
        cfg = resolve_model_for_user(
            username=eff_user,
            requested_model_id=model_id,
            task_type=task_type,
            role=eff_role,
            check_quota=False,
        )
    else:
        cfg = resolve_llm_config(task_type=task_type, override=override_config)

    model_tier = _infer_model_tier(cfg)
    catalog_id = str(cfg.get("catalog_model_id") or cfg.get("model_name") or "deepseek-chat")
    hist_txt = "\n".join(str(m.get("content") or "") for m in (messages or []))
    est_in = estimate_tokens_from_text((system_prompt or "") + "\n" + hist_txt + "\n" + (prompt or ""))

    check_llm_quota_and_access(
        username=eff_user,
        requested_model_tier=model_tier,
        estimated_tokens=est_in + min(max_tokens, 2048),
        role=eff_role,
        model_name=catalog_id,
    )

    temp = temperature if temperature is not None else float(cfg.get("temperature", 0.2))
    candidates: List[Dict[str, Any]] = list(cfg.get("candidate_routes") or [])
    if not candidates:
        burl_raw = str(cfg.get("base_url") or "http://100.113.144.63:8012/v1").rstrip("/")
        burl_low = burl_raw.lower()
        inferred_proto = (
            "anthropic"
            if "api.anthropic.com" in burl_low
            else ("gemini" if ("generativelanguage.googleapis.com" in burl_low and "/openai" not in burl_low) else "openai")
        )
        candidates = [{
            "provider_id": cfg.get("provider_id", "custom"),
            "provider_name": cfg.get("provider_name", cfg.get("provider_id", "custom")),
            "route_label": "direct",
            "base_url": burl_raw,
            "api_key": cfg.get("api_key", ""),
            "model_name": cfg.get("model_name", "deepseek-chat"),
            "api_protocol": str(cfg.get("api_protocol") or inferred_proto).lower(),
            "thinking_level": _normalize_thinking_level_str(cfg.get("thinking_level")),
        }]

    last_error: Optional[Exception] = None
    used_route = candidates[0]
    content, p_tok, c_tok, cached_tok = "", 0, 0, 0
    t0 = time.time()

    for route in candidates:
        used_route = route
        base_url = str(route.get("base_url") or "").rstrip("/")
        api_key = str(route.get("api_key") or "")
        model_name = str(route.get("model_name") or "deepseek-chat")
        protocol = str(route.get("api_protocol") or "openai").lower()
        thinking_level = _normalize_thinking_level_str(route.get("thinking_level"))
        if protocol == "gemini" and not api_key:
            api_key = _resolve_gemini_fallback_key()
        is_local = any(h in base_url for h in ("127.0.0.1", "localhost", "100.", "192.168.", "10.", "172."))
        if not api_key and not is_local:
            last_error = ValueError(
                f"当前服务商 [{route.get('provider_name', route.get('provider_id'))}] 未配置云端 API Key！"
                "请联系管理员在管理后台配置对应模型密钥。"
            )
            continue
        try:
            if protocol == "anthropic":
                content, p_tok, c_tok, cached_tok = _call_anthropic_native(
                    base_url=base_url,
                    api_key=api_key,
                    model_name=model_name,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temp,
                    max_tokens=max_tokens,
                    messages=messages,
                )
            elif protocol == "gemini":
                content, p_tok, c_tok, cached_tok = _call_gemini_native(
                    base_url=base_url,
                    api_key=api_key,
                    model_name=model_name,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temp,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                    messages=messages,
                    thinking_level=thinking_level,
                )
            else:
                content, p_tok, c_tok, cached_tok = _call_openai_compat(
                    base_url=base_url,
                    api_key=api_key,
                    model_name=model_name,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temp,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                    enable_thinking=enable_thinking,
                    is_local=is_local,
                    messages=messages,
                )
            last_error = None
            break
        except (QuotaExceededError, PlanUpgradeRequiredError):
            raise
        except Exception as e:
            last_error = e
            continue

    if last_error is not None:
        if isinstance(last_error, ValueError):
            raise last_error
        raise RuntimeError(f"调用 LLM 失败（已尝试 {len(candidates)} 条路由）: {last_error}")

    latency_ms = int((time.time() - t0) * 1000)
    if p_tok <= 0:
        p_tok = est_in
    if c_tok <= 0:
        c_tok = estimate_tokens_from_text(content)

    eff_user_prompt = (prompt or "").strip()
    if not eff_user_prompt and messages:
        for m_item in reversed(messages):
            if isinstance(m_item, dict) and m_item.get("role") == "user":
                mc = m_item.get("content")
                if isinstance(mc, str) and mc.strip():
                    eff_user_prompt = mc.strip()
                    break

    billing_res = record_token_usage(
        username=eff_user,
        project_dir=project_dir,
        task_type=task_type,
        model_tier=model_tier,
        provider_id=str(used_route.get("provider_id") or "custom"),
        model_name=catalog_id,
        prompt_tokens=p_tok,
        completion_tokens=c_tok,
        cached_tokens=cached_tok,
        latency_ms=latency_ms,
        role=eff_role,
        user_prompt=eff_user_prompt,
        engine_type="direct_api",
        weight_multiplier_override=cfg.get("weight_multiplier"),
        cache_discount_override=cfg.get("cache_discount"),
    )

    return {
        "text": content,
        "model_name": str(used_route.get("model_name") or catalog_id),
        "catalog_model_id": catalog_id,
        "provider_id": used_route.get("provider_id"),
        "route_label": used_route.get("route_label", "direct"),
        "model_tier": model_tier,
        "latency_ms": latency_ms,
        "usage": {
            "prompt_tokens": p_tok,
            "completion_tokens": c_tok,
            "cached_tokens": cached_tok,
            "total_tokens": p_tok + c_tok,
            "weight_multiplier": billing_res.get("weight_multiplier", 1.0),
            "weighted_tokens": billing_res.get("weighted_tokens", p_tok + c_tok),
            "overage_tokens": billing_res.get("overage_charged_tokens", 0),
            "overage_cost_cny": billing_res.get("overage_cost_cny", 0.0),
        },
        "subscription": billing_res.get("subscription"),
    }


def stream_llm_with_usage(
    prompt: str,
    system_prompt: Optional[str] = None,
    temperature: Optional[float] = None,
    max_tokens: int = 1200,
    task_type: str = "pcb_copilot",
    override_config: Optional[Dict[str, Any]] = None,
    enable_thinking: bool = False,
    model_id: str = "",
    project_dir: str = "",
    username: Optional[str] = None,
    role: Optional[str] = None,
    messages: Optional[List[Dict[str, str]]] = None,
) -> Iterator[Dict[str, Any]]:
    """真流式调用分级 LLM（支持多 Key 故障切换、实时 delta 输出与结束后精确计量）。"""
    eff_user, eff_role = _resolve_active_user()
    if username:
        eff_user = username.strip().lower()
    if role:
        eff_role = role

    if not override_config:
        from core.model_router import resolve_model_for_user
        cfg = resolve_model_for_user(
            username=eff_user,
            requested_model_id=model_id,
            task_type=task_type,
            role=eff_role,
            check_quota=False,
        )
    else:
        cfg = resolve_llm_config(task_type=task_type, override=override_config)

    model_tier = _infer_model_tier(cfg)
    catalog_id = str(cfg.get("catalog_model_id") or cfg.get("model_name") or "deepseek-chat")
    hist_txt = "\n".join(str(m.get("content") or "") for m in (messages or []))
    est_in = estimate_tokens_from_text((system_prompt or "") + "\n" + hist_txt + "\n" + (prompt or ""))

    try:
        check_llm_quota_and_access(
            username=eff_user,
            requested_model_tier=model_tier,
            estimated_tokens=est_in + min(max_tokens, 2048),
            role=eff_role,
            model_name=catalog_id,
        )
    except QuotaExceededError as qe:
        yield {"type": "error", "error": str(qe), "error_code": "QUOTA_EXCEEDED", "status_code": 402}
        return
    except PlanUpgradeRequiredError as pe:
        yield {"type": "error", "error": str(pe), "error_code": "PLAN_UPGRADE_REQUIRED", "status_code": 403}
        return

    temp = temperature if temperature is not None else float(cfg.get("temperature", 0.2))
    candidates: List[Dict[str, Any]] = list(cfg.get("candidate_routes") or [])
    if not candidates:
        burl_raw = str(cfg.get("base_url") or "http://100.113.144.63:8012/v1").rstrip("/")
        burl_low = burl_raw.lower()
        inferred_proto = (
            "anthropic"
            if "api.anthropic.com" in burl_low
            else ("gemini" if ("generativelanguage.googleapis.com" in burl_low and "/openai" not in burl_low) else "openai")
        )
        candidates = [{
            "provider_id": cfg.get("provider_id", "custom"),
            "provider_name": cfg.get("provider_name", cfg.get("provider_id", "custom")),
            "route_label": "direct",
            "base_url": burl_raw,
            "api_key": cfg.get("api_key", ""),
            "model_name": cfg.get("model_name", "deepseek-chat"),
            "api_protocol": str(cfg.get("api_protocol") or inferred_proto).lower(),
            "thinking_level": _normalize_thinking_level_str(cfg.get("thinking_level")),
        }]

    last_error: Optional[Exception] = None
    used_route = candidates[0]
    chunks: List[str] = []
    p_tok, c_tok, cached_tok = 0, 0, 0
    t0 = time.time()
    succeeded = False

    for route in candidates:
        used_route = route
        base_url = str(route.get("base_url") or "").rstrip("/")
        api_key = str(route.get("api_key") or "")
        model_name = str(route.get("model_name") or "deepseek-chat")
        protocol = str(route.get("api_protocol") or "openai").lower()
        thinking_level = _normalize_thinking_level_str(route.get("thinking_level"))
        if protocol == "gemini" and not api_key:
            api_key = _resolve_gemini_fallback_key()
        is_local = any(h in base_url for h in ("127.0.0.1", "localhost", "100.", "192.168.", "10.", "172."))
        if not api_key and not is_local:
            last_error = ValueError(
                f"当前服务商 [{route.get('provider_name', route.get('provider_id'))}] 未配置云端 API Key！"
                "请联系管理员在管理后台配置对应模型密钥。"
            )
            continue

        emitted_any = False
        try:
            if protocol == "anthropic":
                gen = _stream_anthropic_native(
                    base_url=base_url,
                    api_key=api_key,
                    model_name=model_name,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temp,
                    max_tokens=max_tokens,
                    messages=messages,
                )
            elif protocol == "gemini":
                gen = _stream_gemini_native(
                    base_url=base_url,
                    api_key=api_key,
                    model_name=model_name,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temp,
                    max_tokens=max_tokens,
                    messages=messages,
                    thinking_level=thinking_level,
                )
            else:
                gen = _stream_openai_compat(
                    base_url=base_url,
                    api_key=api_key,
                    model_name=model_name,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temp,
                    max_tokens=max_tokens,
                    enable_thinking=enable_thinking,
                    is_local=is_local,
                    messages=messages,
                )
            for kind, val in gen:
                if kind == "delta" and val:
                    emitted_any = True
                    chunks.append(val)
                    yield {"type": "delta", "text": val}
                elif kind == "usage":
                    p_tok, c_tok, cached_tok = val
            last_error = None
            succeeded = True
            break
        except Exception as e:
            last_error = e
            if emitted_any:
                # 已经输出部分内容，不再切换重试以免拼接混乱
                break
            continue

    if not succeeded:
        yield {
            "type": "error",
            "error": str(last_error) if last_error else "模型流式调用失败",
            "error_code": "LLM_STREAM_ERROR",
            "status_code": 502,
        }
        return

    full_text = "".join(chunks).strip()
    latency_ms = int((time.time() - t0) * 1000)
    if p_tok <= 0:
        p_tok = est_in
    if c_tok <= 0:
        c_tok = estimate_tokens_from_text(full_text)

    eff_user_prompt = (prompt or "").strip()
    if not eff_user_prompt and messages:
        for m_item in reversed(messages):
            if isinstance(m_item, dict) and m_item.get("role") == "user":
                mc = m_item.get("content")
                if isinstance(mc, str) and mc.strip():
                    eff_user_prompt = mc.strip()
                    break

    billing_res = record_token_usage(
        username=eff_user,
        project_dir=project_dir,
        task_type=task_type,
        model_tier=model_tier,
        provider_id=str(used_route.get("provider_id") or "custom"),
        model_name=catalog_id,
        prompt_tokens=p_tok,
        completion_tokens=c_tok,
        cached_tokens=cached_tok,
        latency_ms=latency_ms,
        role=eff_role,
        user_prompt=eff_user_prompt,
        engine_type="direct_api",
        weight_multiplier_override=cfg.get("weight_multiplier"),
        cache_discount_override=cfg.get("cache_discount"),
    )

    yield {
        "type": "done",
        "text": full_text,
        "model_name": str(used_route.get("model_name") or catalog_id),
        "catalog_model_id": catalog_id,
        "provider_id": used_route.get("provider_id"),
        "route_label": used_route.get("route_label", "direct"),
        "model_tier": model_tier,
        "latency_ms": latency_ms,
        "usage": {
            "prompt_tokens": p_tok,
            "completion_tokens": c_tok,
            "cached_tokens": cached_tok,
            "total_tokens": p_tok + c_tok,
            "weight_multiplier": billing_res.get("weight_multiplier", 1.0),
            "weighted_tokens": billing_res.get("weighted_tokens", p_tok + c_tok),
            "overage_tokens": billing_res.get("overage_charged_tokens", 0),
            "overage_cost_cny": billing_res.get("overage_cost_cny", 0.0),
        },
        "subscription": billing_res.get("subscription"),
    }


def call_llm(
    prompt: str,
    system_prompt: Optional[str] = None,
    json_mode: bool = False,
    temperature: Optional[float] = None,
    max_tokens: int = 4096,
    task_type: str = "req_distill",
    override_config: Optional[Dict[str, Any]] = None,
    enable_thinking: bool = False,
    model_id: str = "",
    project_dir: str = "",
) -> str:
    res = call_llm_with_usage(
        prompt=prompt,
        system_prompt=system_prompt,
        json_mode=json_mode,
        temperature=temperature,
        max_tokens=max_tokens,
        task_type=task_type,
        override_config=override_config,
        enable_thinking=enable_thinking,
        model_id=model_id,
        project_dir=project_dir,
    )
    return res["text"]


def call_llm_text(
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.2,
    max_tokens: int = 1200,
    task_type: str = "req_distill",
    override_config: Optional[Dict[str, Any]] = None,
    model_id: str = "",
    project_dir: str = "",
    messages: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    try:
        res = call_llm_with_usage(
            prompt=user_prompt,
            system_prompt=system_prompt,
            json_mode=False,
            temperature=temperature,
            max_tokens=max_tokens,
            task_type=task_type,
            override_config=override_config,
            model_id=model_id,
            project_dir=project_dir,
            messages=messages,
        )
        return {"success": True, **res}
    except QuotaExceededError as qe:
        return {"success": False, "error": str(qe), "error_code": "QUOTA_EXCEEDED", "status_code": 402, "text": ""}
    except PlanUpgradeRequiredError as pe:
        return {"success": False, "error": str(pe), "error_code": "PLAN_UPGRADE_REQUIRED", "status_code": 403, "text": ""}
    except Exception as e:
        return {"success": False, "error": str(e), "text": ""}


def test_llm_connection(override_config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    eff_override = dict(override_config) if isinstance(override_config, dict) else override_config
    if isinstance(eff_override, dict) and str(eff_override.get("api_protocol") or "").strip().lower() == "gemini":
        if not str(eff_override.get("base_url") or "").strip():
            eff_override["base_url"] = "https://generativelanguage.googleapis.com"
        if eff_override.get("model_name"):
            from core.model_router import _split_gemini_model_and_thinking
            m_clean, t_clean = _split_gemini_model_and_thinking(
                str(eff_override["model_name"]),
                eff_override.get("thinking_level", ""),
            )
            eff_override["model_name"] = m_clean
            eff_override["thinking_level"] = t_clean
    cfg = resolve_llm_config(task_type="req_distill", override=eff_override)
    t0 = time.time()
    try:
        res = call_llm_with_usage(
            prompt="请仅回复一句话：TurboPCB 云端 AI 引擎连接正常。",
            system_prompt="你是 TurboPCB 通用电路板设计平台 AI 助手。",
            json_mode=False,
            temperature=0.1,
            max_tokens=64,
            override_config=cfg,
            task_type="connection_test",
        )
        latency_ms = int((time.time() - t0) * 1000)
        return {
            "success": True,
            "provider_id": cfg.get("provider_id"),
            "provider_name": cfg.get("provider_name"),
            "model_name": cfg.get("model_name"),
            "thinking_level": cfg.get("thinking_level", ""),
            "base_url": cfg.get("base_url"),
            "latency_ms": latency_ms,
            "reply": res["text"],
            "usage": res["usage"],
        }
    except Exception as e:
        latency_ms = int((time.time() - t0) * 1000)
        return {
            "success": False,
            "provider_id": cfg.get("provider_id"),
            "provider_name": cfg.get("provider_name"),
            "model_name": cfg.get("model_name"),
            "base_url": cfg.get("base_url"),
            "latency_ms": latency_ms,
            "error": str(e),
        }
