#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio LangGraph 模型路由与 1B Token 计费适配层

职责：
  1. 复用 core.model_router.resolve_model_for_user（标准版/专业版隔离、管理后台配置、主备路由）
  2. 复用 core.billing_engine.check_llm_quota_and_access 与 record_token_usage，
     通过 LangChain BaseCallbackHandler 自动对 Agent 循环内的每一次 LLM 调用原子记账
  3. 自动区分 OpenAI 兼容协议（含本地/内网 vLLM Qwen3 免代理 + enable_thinking=False）、Anthropic 原生协议与 Google Gemini 原生协议
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.outputs import LLMResult
from langchain_openai import ChatOpenAI

from core.billing_engine import (
    PlanUpgradeRequiredError,
    QuotaExceededError,
    check_llm_quota_and_access,
    estimate_tokens_from_text,
    format_token_count,
    record_token_usage,
)
from core.config_manager import resolve_llm_config
from core.llm_client import (
    _effective_gemini_max_tokens,
    _infer_model_tier,
    _is_default_gemini_url,
    _normalize_gemini_model_id,
    _normalize_thinking_level_str,
    _resolve_active_user,
    _resolve_gemini_fallback_key,
)

try:
    from langchain_anthropic import ChatAnthropic
except Exception:
    ChatAnthropic = None  # type: ignore[assignment]

try:
    from langchain_google_genai import ChatGoogleGenerativeAI
except Exception:
    ChatGoogleGenerativeAI = None  # type: ignore[assignment]


class TurboPcbBillingCallback(BaseCallbackHandler):
    """捕获 LangGraph 中每次模型调用的真实 Token 消耗并写入Vulcan Studio 账本。"""

    def __init__(
        self,
        username: str,
        role: str,
        project_dir: str,
        task_type: str,
        model_tier: str,
        provider_id: str,
        catalog_model_id: str,
        weight_multiplier: Optional[float] = None,
        cache_discount: Optional[float] = None,
        user_prompt: str = "",
        session_id: str = "",
        engine_type: str = "langgraph",
    ) -> None:
        super().__init__()
        self.username = username
        self.role = role
        self.project_dir = project_dir
        self.task_type = task_type
        self.model_tier = model_tier
        self.provider_id = provider_id
        self.catalog_model_id = catalog_model_id
        self.weight_multiplier = weight_multiplier
        self.cache_discount = cache_discount
        self.user_prompt = (user_prompt or "").strip()[:4000]
        self.session_id = (session_id or "").strip()[:128]
        self.engine_type = (engine_type or "langgraph").strip()[:64]
        self._start_ts: float = time.time()
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.total_cached_tokens = 0
        self.total_thinking_tokens = 0
        self.total_weighted_tokens = 0
        self.total_latency_ms = 0
        self.effective_weight_multiplier = float(weight_multiplier or 1.0)
        self.llm_calls = 0

    def on_chat_model_start(self, serialized: Dict[str, Any], messages: List[List[Any]], **kwargs: Any) -> None:
        self._start_ts = time.time()

    def on_llm_start(self, serialized: Dict[str, Any], prompts: List[str], **kwargs: Any) -> None:
        self._start_ts = time.time()

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        latency_ms = max(1, int((time.time() - self._start_ts) * 1000))
        p_tok = 0
        c_tok = 0
        cached_tok = 0
        think_tok = 0
        fallback_text = ""

        # 1. 优先从 AIMessage.usage_metadata 提取（LangChain 1.x 标准字段）
        for gen_list in response.generations or []:
            for gen in gen_list or []:
                msg = getattr(gen, "message", None)
                if msg is not None:
                    um = getattr(msg, "usage_metadata", None) or {}
                    if isinstance(um, dict) and (um.get("input_tokens") or um.get("output_tokens")):
                        p_tok += int(um.get("input_tokens") or 0)
                        c_tok += int(um.get("output_tokens") or 0)
                        in_det = um.get("input_token_details") or {}
                        if isinstance(in_det, dict):
                            cached_tok += int(in_det.get("cache_read") or 0)
                        out_det = um.get("output_token_details") or {}
                        if isinstance(out_det, dict):
                            think_tok += int(out_det.get("reasoning") or out_det.get("thinking") or 0)
                    txt = getattr(msg, "content", "")
                    if isinstance(txt, str):
                        fallback_text += txt
                elif getattr(gen, "text", None):
                    fallback_text += str(gen.text)

        # 2. 其次兼容 llm_output.token_usage
        if p_tok == 0 and c_tok == 0 and isinstance(response.llm_output, dict):
            tu = response.llm_output.get("token_usage") or response.llm_output.get("usage") or {}
            if isinstance(tu, dict):
                p_tok = int(tu.get("prompt_tokens") or tu.get("input_tokens") or 0)
                c_tok = int(tu.get("completion_tokens") or tu.get("output_tokens") or 0)
                det = tu.get("prompt_tokens_details") or {}
                if isinstance(det, dict):
                    cached_tok = int(det.get("cached_tokens") or 0)
                out_det = tu.get("completion_tokens_details") or {}
                if isinstance(out_det, dict):
                    think_tok = int(out_det.get("reasoning_tokens") or 0)

        # 3. 兜底估算
        if p_tok <= 0 and c_tok <= 0:
            c_tok = max(8, estimate_tokens_from_text(fallback_text))
            p_tok = max(64, c_tok * 2)

        self.llm_calls += 1
        self.total_prompt_tokens += p_tok
        self.total_completion_tokens += c_tok
        self.total_cached_tokens += cached_tok
        self.total_thinking_tokens += think_tok
        self.total_latency_ms += latency_ms

        try:
            res = record_token_usage(
                username=self.username,
                project_dir=self.project_dir,
                task_type=self.task_type,
                model_tier=self.model_tier,
                provider_id=self.provider_id,
                model_name=self.catalog_model_id,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                cached_tokens=cached_tok,
                thinking_tokens=think_tok,
                latency_ms=latency_ms,
                role=self.role,
                user_prompt=self.user_prompt,
                session_id=self.session_id,
                engine_type=self.engine_type,
                weight_multiplier_override=self.weight_multiplier,
                cache_discount_override=self.cache_discount,
            ) or {}
            self.total_weighted_tokens += int(res.get("weighted_tokens") or (p_tok + c_tok))
            if res.get("weight_multiplier") is not None:
                self.effective_weight_multiplier = float(res["weight_multiplier"])
        except Exception:
            # 记账异常不阻断主对话返回
            self.total_weighted_tokens += p_tok + c_tok

    def get_turn_usage_summary(self) -> Dict[str, Any]:
        """汇总本轮 Agent 多步 LLM 调用的累计 Token 消耗，供前端单条消息展示。"""
        raw_total = self.total_prompt_tokens + self.total_completion_tokens
        weighted = self.total_weighted_tokens if self.total_weighted_tokens > 0 else raw_total
        return {
            "prompt_tokens": self.total_prompt_tokens,
            "completion_tokens": self.total_completion_tokens,
            "cached_tokens": self.total_cached_tokens,
            "thinking_tokens": self.total_thinking_tokens,
            "total_tokens": raw_total,
            "total_tokens_display": format_token_count(raw_total),
            "weighted_tokens": weighted,
            "weighted_tokens_display": format_token_count(weighted),
            "weight_multiplier": self.effective_weight_multiplier,
            "latency_ms": self.total_latency_ms,
            "llm_calls": self.llm_calls,
            "engine_type": self.engine_type,
        }


def _is_local_or_intranet(base_url: str) -> bool:
    return any(h in base_url for h in ("127.0.0.1", "localhost", "100.", "192.168.", "10.", "172."))


def _build_single_route_model(
    route: Dict[str, Any],
    temperature: float,
    max_tokens: int,
) -> BaseChatModel:
    base_url = str(route.get("base_url") or "").rstrip("/")
    api_key = str(route.get("api_key") or "")
    model_name = str(route.get("model_name") or "Qwen3.8-27B")
    protocol = str(route.get("api_protocol") or "openai").lower()
    is_local = _is_local_or_intranet(base_url)

    if protocol == "anthropic" and ChatAnthropic is not None:
        kwargs: Dict[str, Any] = {
            "model": model_name,
            "api_key": api_key,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "streaming": True,
            "timeout": 180.0,
        }
        if base_url:
            kwargs["base_url"] = base_url
        return ChatAnthropic(**kwargs)

    if protocol == "gemini":
        if ChatGoogleGenerativeAI is None:
            raise RuntimeError("未安装 langchain-google-genai，无法启用 Google Gemini 原生智能体引擎。")
        eff_key = api_key or _resolve_gemini_fallback_key()
        clean_model = _normalize_gemini_model_id(model_name)
        thinking_level = _normalize_thinking_level_str(route.get("thinking_level"))
        gemini_kwargs: Dict[str, Any] = {
            "model": clean_model,
            "google_api_key": eff_key,
            "max_output_tokens": _effective_gemini_max_tokens(clean_model, max_tokens, thinking_level),
            "timeout": 180.0,
            "max_retries": 1,
        }
        if thinking_level:
            gemini_kwargs["reasoning_effort"] = thinking_level
        else:
            gemini_kwargs["temperature"] = temperature
        if base_url and not _is_default_gemini_url(base_url):
            gemini_kwargs["base_url"] = base_url
        return ChatGoogleGenerativeAI(**gemini_kwargs)

    extra_body: Optional[Dict[str, Any]] = None
    if "qwen3" in model_name.lower() or is_local:
        extra_body = {"chat_template_kwargs": {"enable_thinking": False}}

    http_client = httpx.Client(trust_env=False, timeout=180.0) if is_local else None
    openai_kwargs: Dict[str, Any] = {
        "model": model_name,
        "api_key": api_key or "EMPTY",
        "base_url": base_url,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "streaming": True,
        "stream_usage": True,
        "timeout": 180.0,
        "max_retries": 1,
    }
    if extra_body:
        openai_kwargs["extra_body"] = extra_body
    if http_client is not None:
        openai_kwargs["http_client"] = http_client

    return ChatOpenAI(**openai_kwargs)


def build_agent_chat_model(
    project_dir: str = "",
    task_type: str = "pcb_agent",
    temperature: Optional[float] = None,
    max_tokens: int = 2048,
    override_config: Optional[Dict[str, Any]] = None,
    model_id: str = "",
    username: Optional[str] = None,
    role: Optional[str] = None,
    user_prompt: str = "",
    session_id: str = "",
) -> Tuple[BaseChatModel, Dict[str, Any], TurboPcbBillingCallback]:
    """按用户订阅等级构建带容灾与自动计费的 LangGraph ChatModel。

    若额度不足或版本受限，直接抛出 QuotaExceededError / PlanUpgradeRequiredError。
    """
    eff_user, eff_role = _resolve_active_user()
    if username:
        eff_user = username.strip().lower()
    if role:
        eff_role = role

    custom_api = bool(override_config and override_config.get("plan_tier") == "custom")
    if not override_config:
        from core.model_router import resolve_model_for_user

        cfg = resolve_model_for_user(
            username=eff_user,
            requested_model_id=model_id,
            task_type=task_type,
            role=eff_role,
            check_quota=False,
        )
    elif custom_api:
        cfg = override_config
    else:
        cfg = resolve_llm_config(task_type=task_type, override=override_config)

    model_tier = _infer_model_tier(cfg)
    catalog_id = str(cfg.get("catalog_model_id") or cfg.get("model_name") or "Qwen3.8-27B")

    # 预检配额与版本权限
    check_llm_quota_and_access(
        username=eff_user,
        requested_model_tier="standard" if custom_api else model_tier,
        estimated_tokens=min(max_tokens, 2048) + 512,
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
        candidates = [
            {
                "provider_id": cfg.get("provider_id", "custom"),
                "provider_name": cfg.get("provider_name", cfg.get("provider_id", "custom")),
                "route_label": "direct",
                "base_url": burl_raw,
                "api_key": cfg.get("api_key", ""),
                "model_name": cfg.get("model_name", "Qwen3.8-27B"),
                "api_protocol": str(cfg.get("api_protocol") or inferred_proto).lower(),
                "thinking_level": _normalize_thinking_level_str(cfg.get("thinking_level")),
            }
        ]

    viable_routes: List[Dict[str, Any]] = []
    for r in candidates:
        burl = str(r.get("base_url") or "").rstrip("/")
        akey = str(r.get("api_key") or "")
        proto = str(r.get("api_protocol") or "openai").lower()
        if proto == "gemini":
            if not burl:
                burl = "https://generativelanguage.googleapis.com"
            if not akey:
                akey = _resolve_gemini_fallback_key()
            r = dict(r, base_url=burl, api_key=akey)
        if not burl:
            continue
        if not akey and not _is_local_or_intranet(burl):
            continue
        viable_routes.append(r)

    if not viable_routes:
        raise ValueError("当前版本模型未配置可用接口地址或 API Key，请联系管理员在管理后台检查配置。")

    primary_route = viable_routes[0]
    if custom_api:
        from core.virgil_custom.model_api import build_custom_chat_model
        chat_model = build_custom_chat_model(cfg)
    else:
        chat_model = _build_single_route_model(primary_route, temperature=temp, max_tokens=max_tokens)

    # 保留备选路由供容灾（注意 bind_tools 需在调用侧对每个候选单独绑定，故把备选路由元信息一并返回）
    billing_cb = TurboPcbBillingCallback(
        username=eff_user,
        role=eff_role,
        project_dir=project_dir,
        task_type=task_type,
        model_tier=model_tier,
        provider_id=str(primary_route.get("provider_id") or "custom"),
        catalog_model_id=catalog_id,
        weight_multiplier=cfg.get("weight_multiplier"),
        cache_discount=cfg.get("cache_discount"),
        user_prompt=user_prompt,
        session_id=session_id,
        engine_type="langgraph",
    )

    meta = {
        "username": eff_user,
        "role": eff_role,
        "model_tier": model_tier,
        "catalog_model_id": catalog_id,
        "provider_id": primary_route.get("provider_id"),
        "route_label": primary_route.get("route_label", "direct"),
        "viable_routes": viable_routes,
        "temperature": temp,
        "max_tokens": max_tokens,
    }
    return chat_model, meta, billing_cb


def build_bound_tool_model(
    chat_model: BaseChatModel,
    tools: List[Any],
    meta: Dict[str, Any],
) -> Any:
    """为 ChatModel 绑定工具，并在存在备选路由时同时挂载容灾回退。"""
    primary_bound = chat_model.bind_tools(tools)
    viable = meta.get("viable_routes") or []
    if len(viable) > 1:
        fallbacks = []
        for route in viable[1:]:
            try:
                fb_model = _build_single_route_model(
                    route,
                    temperature=float(meta.get("temperature", 0.2)),
                    max_tokens=int(meta.get("max_tokens", 2048)),
                )
                fallbacks.append(fb_model.bind_tools(tools))
            except Exception:
                continue
        if fallbacks:
            return primary_bound.with_fallbacks(fallbacks)
    return primary_bound
