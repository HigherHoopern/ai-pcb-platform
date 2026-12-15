#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 分级大模型路由与高可用多 Key 池容灾引擎 (Standard 国内模型 vs Pro 海外聚合中转)

核心能力（对齐评审决策 #4 与 #5）：
  1. 分级访问控制：
     - 标准版 (standard)：DeepSeek / Kimi / Qwen 等国内旗舰模型直连官方 API
     - 专业版 (pro)     ：Google Gemini / Anthropic Claude Opus 经由海外私有中转 (`TURBOPCB_OVERSEAS_PROXY_URL`) 或 OpenRouter 统一网关路由
  2. 多 Key 轮询池 (Multi-Key Pool)：
     - 支持在环境变量中用逗号配置多个 API Key（如 `DEEPSEEK_API_KEYS=sk-1,sk-2`、`OPENROUTER_API_KEYS=sk-or-1,sk-or-2`）
     - 线程安全轮询分发并构建候选路由链 (`candidate_routes`)，在遭遇 429 限流或 5xx 故障时自动无缝切换下一个 Key 或备用中转网关
  3. 透明权重透出：
     - 每个模型自动关联 `billing_engine.get_model_weight_config`，向前端展示扣减权重（如 1.0x / 4.0x / 12.0x）与缓存命中折扣 (0.2x)
"""

import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.config_manager import load_settings, _load_dotenv_dict
from core.turbopcb_db import db_session
from core.billing_engine import (
    get_or_create_subscription,
    check_llm_quota_and_access,
    get_model_weight_config,
    PlanUpgradeRequiredError,
)

_POOL_LOCK = threading.Lock()
_POOL_COUNTERS: Dict[str, int] = {}
_GEMINI_MODELS_CACHE: Dict[str, Any] = {"ts": 0.0, "models": None}

VALID_THINKING_LEVELS = ("", "minimal", "low", "medium", "high", "xhigh")

GEMINI_PRESET_MODELS: List[Dict[str, str]] = [
    {"id": "gemini-4-neon", "label": "Gemini 4 Neon（推荐旗舰）"},
    {"id": "gemini-4-carbon", "label": "Gemini 4 Carbon"},
    {"id": "gemini-4-argon", "label": "Gemini 4 Argon"},
    {"id": "gemini-4-hydrogen", "label": "Gemini 4 Hydrogen"},
    {"id": "gemini-3.8-flash", "label": "Gemini 3.8 Flash"},
    {"id": "gemini-3.7-flash", "label": "Gemini 3.7 Flash"},
    {"id": "gemini-3.6-flash", "label": "Gemini 3.6 Flash"},
    {"id": "gemini-3.5-flash", "label": "Gemini 3.5 Flash"},
    {"id": "gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash Lite"},
    {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro（旧账号兼容）"},
    {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash（旧账号兼容）"},
]

# The professional subscription CLI is independent of the legacy API settings.
PRO_CODEX_DISPLAY_NAME = "GPT-6.3-Astra"
PRO_CODEX_MODEL = PRO_CODEX_DISPLAY_NAME.lower()
PRO_CODEX_EFFORT = "xhigh"

DEFAULT_TIER_MODEL_CONFIGS: Dict[str, Dict[str, Any]] = {
    "standard": {
        "plan_tier": "standard",
        "provider_name": "标准版模型引擎",
        "api_protocol": "openai",
        "base_url": "http://100.113.144.63:8012/v1",
        "api_key": "EMPTY",
        "model_name": "Qwen3.8-27B",
        "thinking_level": "",
        "design_engine": "codex_cli",
        "agy_model": "",
        "agy_effort": "",
        "fallback_base_url": "",
        "fallback_api_key": "",
        "fallback_model_name": "",
        "weight_multiplier": 1.0,
        "cache_discount": 0.2,
        "temperature": 0.2,
        "max_tokens": 4096,
        "notes": "",
    },
    "pro": {
        "plan_tier": "pro",
        "provider_name": "专业版维吉尔",
        "api_protocol": "gemini",
        "base_url": "https://generativelanguage.googleapis.com",
        "api_key": "",
        "model_name": "gemini-4-neon",
        "thinking_level": "xhigh",
        "design_engine": "codex_cli",
        "agy_model": "",
        "agy_effort": "",
        "fallback_base_url": "http://100.113.144.63:8012/v1",
        "fallback_api_key": "EMPTY",
        "fallback_model_name": "Qwen3.8-27B",
        "weight_multiplier": 4.0,
        "cache_discount": 0.2,
        "temperature": 0.2,
        "max_tokens": 8192,
        "notes": "",
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_local_url(url: str) -> bool:
    low = (url or "").lower()
    return any(h in low for h in ("127.0.0.1", "localhost", "100.", "192.168.", "10.", "172."))


def _ensure_tier_model_configs_seeded(conn) -> None:
    # Only migrate the legacy factory route. A chosen Antigravity model/effort is retained.
    conn.execute("""UPDATE tier_model_configs SET design_engine='codex_cli', provider_name='专业版维吉尔'
                    WHERE plan_tier='pro' AND (design_engine NOT IN ('antigravity_cli','codex_cli')
                    OR (provider_name='专业版旗舰引擎 (Google Gemini)' AND model_name='gemini-4-neon'
                    AND design_engine='antigravity_cli' AND COALESCE(agy_model,'')='' AND COALESCE(agy_effort,'')=''))""")
    now_str = _now_iso()
    for tier, cfg in DEFAULT_TIER_MODEL_CONFIGS.items():
        row = conn.execute(
            "SELECT plan_tier FROM tier_model_configs WHERE plan_tier = ?",
            (tier,),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO tier_model_configs (
                    plan_tier, provider_name, api_protocol, base_url, api_key, model_name,
                    fallback_base_url, fallback_api_key, fallback_model_name,
                    weight_multiplier, cache_discount, temperature, max_tokens, thinking_level,
                    design_engine, agy_model, agy_effort, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tier,
                    cfg["provider_name"],
                    cfg["api_protocol"],
                    cfg["base_url"],
                    cfg["api_key"],
                    cfg["model_name"],
                    cfg["fallback_base_url"],
                    cfg["fallback_api_key"],
                    cfg["fallback_model_name"],
                    float(cfg["weight_multiplier"]),
                    float(cfg["cache_discount"]),
                    float(cfg["temperature"]),
                    int(cfg["max_tokens"]),
                    str(cfg.get("thinking_level") or ""),
                    str(cfg.get("design_engine") or "llm_api"),
                    str(cfg.get("agy_model") or ""),
                    str(cfg.get("agy_effort") or ""),
                    cfg["notes"],
                    now_str,
                ),
            )


def get_tier_model_configs() -> Dict[str, Dict[str, Any]]:
    """仅限超级管理员读取：获取标准版与专业版后台模型配置"""
    with db_session() as conn:
        _ensure_tier_model_configs_seeded(conn)
        rows = conn.execute("SELECT * FROM tier_model_configs WHERE plan_tier IN ('standard','pro')").fetchall()
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        out[d["plan_tier"]] = d
    for tier, default_cfg in DEFAULT_TIER_MODEL_CONFIGS.items():
        if tier not in out:
            out[tier] = dict(default_cfg, updated_at="")
    out["pro"]["codex"] = {
        "model_name": PRO_CODEX_MODEL,
        "display_name": PRO_CODEX_DISPLAY_NAME,
        "effort": PRO_CODEX_EFFORT,
    }
    return out


def get_tier_model_config(plan_tier: str) -> Dict[str, Any]:
    tier = "pro" if str(plan_tier or "").strip().lower() == "pro" else "standard"
    return get_tier_model_configs().get(tier, dict(DEFAULT_TIER_MODEL_CONFIGS[tier]))


def _resolve_gemini_env_keys() -> List[str]:
    """从进程环境变量或项目根目录 .env 读取 Gemini API Key 池（支持多 Key 逗号分隔）。"""
    dotenv = _load_dotenv_dict()
    for name in ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEYS", "GOOGLE_API_KEY"):
        val = (os.environ.get(name) or dotenv.get(name) or "").strip()
        if val:
            keys = _split_key_pool(val)
            if keys:
                return keys
    return []


def _normalize_thinking_level(val: Any) -> str:
    raw = str(val or "").strip().lower()
    if raw in ("", "default", "auto", "none", "unspecified"):
        return ""
    if raw in ("minimal", "low", "medium", "high", "xhigh"):
        return raw
    return ""


def _normalize_gemini_model_name(model_name: str) -> str:
    m = (model_name or "").strip()
    if m.lower().startswith("google/"):
        m = m.split("/", 1)[1].strip()
    if m.lower().startswith("models/"):
        m = m.split("/", 1)[1].strip()
    return m or "gemini-4-neon"


def _split_gemini_model_and_thinking(model_name: str, thinking_level: Any = "") -> tuple[str, str]:
    """支持常规分离配置，也兼容管理员直接输入 'gemini-4-neon xhigh' / 'gemini-4-neon:xhigh' 简写。"""
    m = _normalize_gemini_model_name(model_name)
    lvl = _normalize_thinking_level(thinking_level)
    for sep in (" ", ":"):
        if sep in m:
            head, tail = m.rsplit(sep, 1)
            parsed_lvl = _normalize_thinking_level(tail)
            if parsed_lvl and head.strip():
                m = head.strip()
                if not lvl:
                    lvl = parsed_lvl
                break
    return m, lvl


def fetch_gemini_models(api_key: str, base_url: str = "https://generativelanguage.googleapis.com",
                        api_version: str = "v1beta") -> List[Dict[str, str]]:
    """List text-generation models from this endpoint using only the supplied credentials."""
    from google import genai
    from google.genai import types

    options = types.HttpOptions(base_url=base_url, api_version=api_version, timeout=8_000,
                                client_args={"follow_redirects": False})
    models = {}
    with genai.Client(vertexai=False, api_key=api_key, http_options=options) as client:
        for model in client.models.list():
            name = model.name or ""
            if "gemini" not in name.lower() or "generateContent" not in (model.supported_actions or []):
                continue
            mid = _normalize_gemini_model_name(name)
            if "image" not in mid.lower() and "nano-banana" not in mid.lower():
                models[mid] = {"id": mid, "label": model.display_name or mid}
    ordered = []
    for preset in GEMINI_PRESET_MODELS:
        if preset["id"] in models:
            ordered.append(models.pop(preset["id"]))
    return ordered + list(models.values())


def list_available_gemini_models(refresh: bool = False) -> List[Dict[str, str]]:
    """返回管理后台可选的 Gemini 模型清单（内置推荐 + 在线拉取当前 Key 可用模型，带 5 分钟缓存）。"""
    import time as _t

    now_ts = _t.time()
    if not refresh and _GEMINI_MODELS_CACHE["models"] is not None and (now_ts - float(_GEMINI_MODELS_CACHE["ts"])) < 300:
        return list(_GEMINI_MODELS_CACHE["models"])

    keys = _resolve_gemini_env_keys()
    if keys:
        try:
            live = fetch_gemini_models(keys[0])
            if live:
                labels = {item["id"]: item["label"] for item in GEMINI_PRESET_MODELS}
                ordered = [{**item, "label": labels.get(item["id"], item["label"])} for item in live]
                _GEMINI_MODELS_CACHE.update(ts=now_ts, models=ordered)
                return list(ordered)
        except Exception:
            pass

    fallback = list(GEMINI_PRESET_MODELS)
    _GEMINI_MODELS_CACHE["ts"] = now_ts
    _GEMINI_MODELS_CACHE["models"] = fallback
    return fallback


def save_tier_model_config(plan_tier: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """仅限超级管理员保存标准版或专业版的独立底层模型配置（前端普通用户不可见）"""
    tier = str(plan_tier or "").strip().lower()
    if tier not in ("standard", "pro"):
        return {"success": False, "error": "仅支持配置 standard（标准版）或 pro（专业版）"}

    if tier == "pro":
        engine = payload.get("design_engine")
        if engine not in ("codex_cli", "antigravity_cli"):
            return {"success": False, "error": "请选择 Codex CLI 或 Antigravity CLI"}
        effort = str(payload.get("agy_effort") or "").lower()
        if effort not in ("", "low", "medium", "high", "xhigh", "max"):
            return {"success": False, "error": "无效的推理强度"}
        with db_session() as conn:
            _ensure_tier_model_configs_seeded(conn)
            conn.execute("""UPDATE tier_model_configs SET provider_name=?, design_engine=?, agy_model=?,
                            agy_effort=?, updated_at=? WHERE plan_tier='pro'""",
                         ("专业版维吉尔", engine, str(payload.get("agy_model") or "").strip(), effort, _now_iso()))
        return {"success": True, "message": "专业版执行引擎已保存", "configs": get_tier_model_configs()}

    protocol = str(payload.get("api_protocol") or "openai").strip().lower()
    if protocol not in ("openai", "anthropic", "gemini"):
        protocol = "openai"

    base_url = str(payload.get("base_url") or "").strip().rstrip("/")
    if not base_url and protocol == "gemini":
        base_url = "https://generativelanguage.googleapis.com"
    model_name = str(payload.get("model_name") or "").strip()
    existing = get_tier_model_config(tier)
    thinking_level = _normalize_thinking_level(
        payload.get("thinking_level") if "thinking_level" in payload else existing.get("thinking_level", "")
    )
    if protocol == "gemini" and model_name:
        model_name, thinking_level = _split_gemini_model_and_thinking(model_name, thinking_level)
    if not base_url:
        return {"success": False, "error": "API Base URL 不能为空"}
    if not model_name:
        return {"success": False, "error": "模型名称不能为空"}

    provider_name = str(payload.get("provider_name") or existing.get("provider_name") or "").strip() or (
        "专业版旗舰引擎" if tier == "pro" else "标准版模型引擎"
    )
    api_key = str(payload.get("api_key") if "api_key" in payload else existing.get("api_key", "")).strip()
    fb_url = str(payload.get("fallback_base_url") if "fallback_base_url" in payload else existing.get("fallback_base_url", "")).strip().rstrip("/")
    fb_key = str(payload.get("fallback_api_key") if "fallback_api_key" in payload else existing.get("fallback_api_key", "")).strip()
    fb_model = str(payload.get("fallback_model_name") if "fallback_model_name" in payload else existing.get("fallback_model_name", "")).strip()
    weight_mult = round(max(0.1, min(100.0, float(payload.get("weight_multiplier", existing.get("weight_multiplier", 1.0))))), 2)
    cache_disc = round(max(0.05, min(1.0, float(payload.get("cache_discount", existing.get("cache_discount", 0.2))))), 2)
    temp = round(max(0.0, min(2.0, float(payload.get("temperature", existing.get("temperature", 0.2))))), 2)
    max_tok = max(256, min(131072, int(payload.get("max_tokens", existing.get("max_tokens", 4096)) or 4096)))
    raw_engine = str(payload.get("design_engine") if "design_engine" in payload else existing.get("design_engine", "llm_api")).strip().lower()
    design_engine = raw_engine if raw_engine in ("llm_api", "antigravity_cli", "codex_cli", "claude_cli") else "llm_api"
    agy_model = str(payload.get("agy_model") if "agy_model" in payload else existing.get("agy_model", "")).strip()
    raw_effort = str(payload.get("agy_effort") if "agy_effort" in payload else existing.get("agy_effort", "")).strip().lower()
    agy_effort = raw_effort if raw_effort in ("", "low", "medium", "high", "xhigh", "max") else ""
    notes = str(payload.get("notes") if "notes" in payload else existing.get("notes", "")).strip()
    now_str = _now_iso()

    with db_session() as conn:
        _ensure_tier_model_configs_seeded(conn)
        conn.execute(
            """
            INSERT INTO tier_model_configs (
                plan_tier, provider_name, api_protocol, base_url, api_key, model_name,
                fallback_base_url, fallback_api_key, fallback_model_name,
                weight_multiplier, cache_discount, temperature, max_tokens, thinking_level,
                design_engine, agy_model, agy_effort, notes, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(plan_tier) DO UPDATE SET
                provider_name = excluded.provider_name,
                api_protocol = excluded.api_protocol,
                base_url = excluded.base_url,
                api_key = excluded.api_key,
                model_name = excluded.model_name,
                fallback_base_url = excluded.fallback_base_url,
                fallback_api_key = excluded.fallback_api_key,
                fallback_model_name = excluded.fallback_model_name,
                weight_multiplier = excluded.weight_multiplier,
                cache_discount = excluded.cache_discount,
                temperature = excluded.temperature,
                max_tokens = excluded.max_tokens,
                thinking_level = excluded.thinking_level,
                design_engine = excluded.design_engine,
                agy_model = excluded.agy_model,
                agy_effort = excluded.agy_effort,
                notes = excluded.notes,
                updated_at = excluded.updated_at
            """,
            (
                tier,
                provider_name,
                protocol,
                base_url,
                api_key,
                model_name,
                fb_url,
                fb_key,
                fb_model,
                weight_mult,
                cache_disc,
                temp,
                max_tok,
                thinking_level,
                design_engine,
                agy_model,
                agy_effort,
                notes,
                now_str,
            ),
        )
        row = conn.execute("SELECT * FROM tier_model_configs WHERE plan_tier = ?", (tier,)).fetchone()

    saved = dict(row)
    return {
        "success": True,
        "message": f"已保存{'专业版' if tier == 'pro' else '标准版'}模型配置",
        "config": saved,
        "configs": get_tier_model_configs(),
    }


def build_tier_candidate_routes(tier_cfg: Dict[str, Any], plan_tier: str) -> List[Dict[str, Any]]:
    """根据管理后台为 standard/pro 配置的模型构建主路由 + 备用故障切换链"""
    routes: List[Dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def _push(url: str, key: str, model: str, proto: str, label: str, pname: str, thinking_level: str = "") -> None:
        u = (url or "").strip().rstrip("/")
        m = (model or "").strip()
        if not u or not m:
            return
        k = (key or "").strip()
        if not k and _is_local_url(u):
            k = "EMPTY"
        eff_proto = proto if proto in ("openai", "anthropic", "gemini") else "openai"
        eff_thinking = _normalize_thinking_level(thinking_level)
        if eff_proto == "gemini":
            m, eff_thinking = _split_gemini_model_and_thinking(m, eff_thinking)
        sig = (u, k, m)
        if sig in seen:
            return
        seen.add(sig)
        routes.append({
            "provider_id": f"tier_{plan_tier}",
            "provider_name": pname,
            "route_label": label,
            "base_url": u,
            "api_key": k,
            "model_name": m,
            "api_protocol": eff_proto,
            "thinking_level": eff_thinking,
        })

    base_url = str(tier_cfg.get("base_url") or "").strip()
    model_name = str(tier_cfg.get("model_name") or "").strip()
    proto = str(tier_cfg.get("api_protocol") or "openai").strip().lower()
    thinking_lvl = _normalize_thinking_level(tier_cfg.get("thinking_level"))
    if proto == "gemini" and not base_url:
        base_url = "https://generativelanguage.googleapis.com"
    pname = str(tier_cfg.get("provider_name") or ("专业版引擎" if plan_tier == "pro" else "标准版引擎"))
    keys = _split_key_pool(str(tier_cfg.get("api_key") or ""))
    if not keys and proto == "gemini":
        keys = _resolve_gemini_env_keys()

    if base_url and model_name:
        if keys:
            for k in keys:
                _push(base_url, k, model_name, proto, f"tier_{plan_tier}_primary", pname, thinking_lvl)
        elif _is_local_url(base_url):
            _push(base_url, "EMPTY", model_name, proto, f"tier_{plan_tier}_primary", pname, thinking_lvl)

    fb_url = str(tier_cfg.get("fallback_base_url") or "").strip()
    fb_model = str(tier_cfg.get("fallback_model_name") or "").strip()
    fb_keys = _split_key_pool(str(tier_cfg.get("fallback_api_key") or ""))
    if fb_url and fb_model:
        fb_low = fb_url.lower()
        if "api.anthropic.com" in fb_low:
            fb_proto = "anthropic"
        elif "generativelanguage.googleapis.com" in fb_low and "/openai" not in fb_low:
            fb_proto = "gemini"
        else:
            fb_proto = "openai"
        if not fb_keys and fb_proto == "gemini":
            fb_keys = _resolve_gemini_env_keys()
        if fb_keys:
            for k in fb_keys:
                _push(fb_url, k, fb_model, fb_proto, f"tier_{plan_tier}_fallback", pname)
        elif _is_local_url(fb_url):
            _push(fb_url, "EMPTY", fb_model, fb_proto, f"tier_{plan_tier}_fallback", pname)

    # 若当前版本（如专业版）尚未填写云端 Key，自动回退到标准版配置或系统默认服务商
    if not routes and plan_tier == "pro":
        std_cfg = get_tier_model_config("standard")
        std_url = str(std_cfg.get("base_url") or "").strip()
        std_model = str(std_cfg.get("model_name") or "").strip()
        std_keys = _split_key_pool(str(std_cfg.get("api_key") or ""))
        if std_url and std_model:
            if std_keys:
                for k in std_keys:
                    _push(std_url, k, std_model, str(std_cfg.get("api_protocol") or "openai"), "standard_tier_fallback", pname)
            elif _is_local_url(std_url):
                _push(std_url, "EMPTY", std_model, str(std_cfg.get("api_protocol") or "openai"), "standard_tier_fallback", pname)

    if not routes:
        settings = load_settings()
        providers = (settings.get("llm") or {}).get("providers") or {}
        active_pid = (settings.get("llm") or {}).get("active_provider", "ollama")
        act_cfg = providers.get(active_pid) or {}
        if act_cfg.get("base_url"):
            _push(
                str(act_cfg["base_url"]),
                str(act_cfg.get("api_key") or "EMPTY"),
                str(act_cfg.get("default_model") or "Qwen3.8-27B"),
                "openai",
                "active_provider_fallback",
                pname,
            )
        else:
            _push(base_url, "", model_name or "Qwen3.8-27B", proto, "unconfigured_tier", pname)

    # 仅在主路由多 Key 池内做轮询负载均衡，严禁把备用故障路由轮换到主路由之前
    primary_label = f"tier_{plan_tier}_primary"
    primary_routes = [r for r in routes if r.get("route_label") == primary_label]
    fallback_routes = [r for r in routes if r.get("route_label") != primary_label]
    if len(primary_routes) > 1:
        primary_routes = _rotate_pool(f"tier:{plan_tier}:primary", primary_routes)
    if len(fallback_routes) > 1:
        fallback_routes = _rotate_pool(f"tier:{plan_tier}:fallback", fallback_routes)
    return primary_routes + fallback_routes

MODEL_CATALOG: List[Dict[str, Any]] = [
    # =========================================================================
    # 标准版 (Standard) — 国内旗舰模型直连矩阵 (1.0x ~ 1.5x)
    # =========================================================================
    {
        "id": "deepseek-chat",
        "label": "DeepSeek-V3.2 (通用 PCB 设计主力)",
        "vendor": "DeepSeek 深度求索",
        "region": "cn",
        "tier": "standard",
        "provider_id": "deepseek",
        "api_protocol": "openai",
        "model_name": "deepseek-chat",
        "default_base_url": "https://api.deepseek.com/v1",
        "env_key_names": ["DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY", "LLM_API_KEY"],
        "recommended_for": ["通用电路 IR 生成", "原理图网表规划", "日常对话改板"],
        "context_window": "128K",
    },
    {
        "id": "deepseek-reasoner",
        "label": "DeepSeek-R1 (深度电路与阻抗推理)",
        "vendor": "DeepSeek 深度求索",
        "region": "cn",
        "tier": "standard",
        "provider_id": "deepseek",
        "api_protocol": "openai",
        "model_name": "deepseek-reasoner",
        "default_base_url": "https://api.deepseek.com/v1",
        "env_key_names": ["DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY", "LLM_API_KEY"],
        "recommended_for": ["电源拓扑计算", "DRC/ERC 冲突诊断", "4~6层叠层分析"],
        "context_window": "128K",
    },
    {
        "id": "kimi-k2",
        "label": "Kimi K2 (长文档 Datasheet 解析)",
        "vendor": "Moonshot 月之暗面",
        "region": "cn",
        "tier": "standard",
        "provider_id": "kimi",
        "api_protocol": "openai",
        "model_name": "kimi-k2-0905-preview",
        "default_base_url": "https://api.moonshot.cn/v1",
        "env_key_names": ["MOONSHOT_API_KEYS", "MOONSHOT_API_KEY", "KIMI_API_KEY", "LLM_API_KEY"],
        "recommended_for": ["多份 PDF/Excel 芯片手册提炼", "长上下文引脚核对"],
        "context_window": "256K",
    },
    {
        "id": "qwen3-max",
        "label": "Qwen3-Max (通义千问全能架构师)",
        "vendor": "Alibaba Cloud 通义千问",
        "region": "cn",
        "tier": "standard",
        "provider_id": "qwen",
        "api_protocol": "openai",
        "model_name": "qwen3-max",
        "default_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "env_key_names": ["DASHSCOPE_API_KEYS", "DASHSCOPE_API_KEY", "QWEN_API_KEY", "LLM_API_KEY"],
        "recommended_for": ["通用原理图 IR 综合", "立创基础库 BOM 优化"],
        "context_window": "128K",
    },
    {
        "id": "qwen3-coder-plus",
        "label": "Qwen3-Coder-Plus (嘉立创 EDA CLI 脚本专精)",
        "vendor": "Alibaba Cloud 通义千问",
        "region": "cn",
        "tier": "standard",
        "provider_id": "qwen",
        "api_protocol": "openai",
        "model_name": "qwen3-coder-plus",
        "default_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "env_key_names": ["DASHSCOPE_API_KEYS", "DASHSCOPE_API_KEY", "QWEN_API_KEY", "LLM_API_KEY"],
        "recommended_for": ["生成 lceda-pro eda.* JS 脚本", "布局约束代码化"],
        "context_window": "128K",
    },
    # =========================================================================
    # 专业版 (Pro) — 海外顶级模型矩阵 (经由海外私有中转 / OpenRouter 多 Key 池容灾)
    # =========================================================================
    {
        "id": "gemini-2.5-pro",
        "label": "Google Gemini 2.5 Pro (超长手册与 6 层高速板)",
        "vendor": "Google DeepMind",
        "region": "global",
        "tier": "pro",
        "provider_id": "gemini",
        "api_protocol": "openai",
        "model_name": "google/gemini-2.5-pro",
        "native_model_name": "gemini-2.5-pro",
        "default_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "openrouter_base_url": "https://openrouter.ai/api/v1",
        "env_key_names": ["GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"],
        "recommended_for": ["整本芯片数据手册多模态解析", "6 层高速阻抗与等长布线规划"],
        "context_window": "1M",
    },
    {
        "id": "gemini-3-pro",
        "label": "Google Gemini 3 Pro (旗舰架构推理)",
        "vendor": "Google DeepMind",
        "region": "global",
        "tier": "pro",
        "provider_id": "gemini",
        "api_protocol": "openai",
        "model_name": "google/gemini-3-pro-preview",
        "native_model_name": "gemini-3-pro-preview",
        "default_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "openrouter_base_url": "https://openrouter.ai/api/v1",
        "env_key_names": ["GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"],
        "recommended_for": ["复杂系统级原理图架构", "高频 EMC 与电源完整性优化"],
        "context_window": "1M",
    },
    {
        "id": "claude-opus-4-6",
        "label": "Claude Opus 4.6 (顶级 EDA 工具编排与自愈)",
        "vendor": "Anthropic",
        "region": "global",
        "tier": "pro",
        "provider_id": "anthropic",
        "api_protocol": "anthropic",
        "model_name": "claude-opus-4-6",
        "openrouter_model_name": "anthropic/claude-opus-4.6",
        "default_base_url": "https://api.anthropic.com/v1",
        "openrouter_base_url": "https://openrouter.ai/api/v1",
        "env_key_names": ["ANTHROPIC_API_KEYS", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"],
        "recommended_for": ["复杂原理图精细审校", "嘉立创 CLI 多步自主布线与 0-DRC 自愈"],
        "context_window": "200K",
    },
    {
        "id": "claude-sonnet-4-6",
        "label": "Claude Sonnet 4.6 (高速精准硬件协同)",
        "vendor": "Anthropic",
        "region": "global",
        "tier": "pro",
        "provider_id": "anthropic",
        "api_protocol": "anthropic",
        "model_name": "claude-sonnet-4-6",
        "openrouter_model_name": "anthropic/claude-sonnet-4.6",
        "default_base_url": "https://api.anthropic.com/v1",
        "openrouter_base_url": "https://openrouter.ai/api/v1",
        "env_key_names": ["ANTHROPIC_API_KEYS", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"],
        "recommended_for": ["快速多轮交互改板", "精准脚本生成与原理图连线"],
        "context_window": "200K",
    },
]

MODEL_BY_ID: Dict[str, Dict[str, Any]] = {m["id"]: m for m in MODEL_CATALOG}

DEFAULT_MODEL_FOR_TIER = {
    "standard": "deepseek-chat",
    "pro": "claude-opus-4-6",
}


def get_model_meta(model_id: str) -> Optional[Dict[str, Any]]:
    mid = (model_id or "").strip().lower()
    if mid in MODEL_BY_ID:
        return MODEL_BY_ID[mid]
    for m in MODEL_CATALOG:
        if m["model_name"].lower() == mid:
            return m
    return None


def _split_key_pool(raw_val: str) -> List[str]:
    return [k.strip() for k in re.split(r"[,;\n]+", raw_val or "") if k.strip()] if raw_val else []


import re


def _rotate_pool(pool_id: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """线程安全轮询排序，使多 Key 池均衡分摊并发压力，且保留全部候选以支持故障切换"""
    if len(items) <= 1:
        return items
    with _POOL_LOCK:
        idx = _POOL_COUNTERS.get(pool_id, 0) % len(items)
        _POOL_COUNTERS[pool_id] = idx + 1
    return items[idx:] + items[:idx]


def list_available_models(user_tier: str = "standard", is_admin: bool = False) -> List[Dict[str, Any]]:
    """返回完整分级模型目录（附带实时加权折算系数与缓存折扣）"""
    effective_tier = "pro" if (is_admin or str(user_tier).lower() == "pro") else "standard"
    out: List[Dict[str, Any]] = []
    for m in MODEL_CATALOG:
        locked = (m["tier"] == "pro") and (effective_tier != "pro")
        wcfg = get_model_weight_config(m["id"], m["tier"])
        out.append({
            "id": m["id"],
            "label": m["label"],
            "vendor": m["vendor"],
            "region": m["region"],
            "tier": m["tier"],
            "provider_id": m["provider_id"],
            "model_name": m["model_name"],
            "recommended_for": m["recommended_for"],
            "context_window": m["context_window"],
            "weight_multiplier": wcfg["weight_multiplier"],
            "cache_discount": wcfg["cache_discount"],
            "locked": locked,
            "accessible": not locked,
        })
    return out


def build_candidate_routes(model_meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    """为指定模型构建多 Key 池 + 海外中转网关容灾候选链"""
    settings = load_settings()
    providers = (settings.get("llm") or {}).get("providers") or {}
    dotenv = _load_dotenv_dict()
    pid = model_meta["provider_id"]
    p_cfg = providers.get(pid) or {}
    overseas_proxy = (dotenv.get("TURBOPCB_OVERSEAS_PROXY_URL") or os.environ.get("TURBOPCB_OVERSEAS_PROXY_URL") or "").strip().rstrip("/")
    overseas_key = (dotenv.get("TURBOPCB_OVERSEAS_PROXY_KEY") or os.environ.get("TURBOPCB_OVERSEAS_PROXY_KEY") or "").strip()

    routes: List[Dict[str, Any]] = []
    seen_sig: set[tuple[str, str, str]] = set()

    def _add_route(base_url: str, api_key: str, model_name: str, protocol: str, route_label: str) -> None:
        sig = (base_url.rstrip("/"), api_key[:12], model_name)
        if sig in seen_sig:
            return
        seen_sig.add(sig)
        routes.append({
            "provider_id": pid,
            "provider_name": model_meta["vendor"],
            "route_label": route_label,
            "base_url": base_url.rstrip("/"),
            "api_key": api_key,
            "model_name": model_name,
            "api_protocol": protocol,
        })

    # 1. 专业版优先检查私有海外聚合中转网关（国内云主机调用海外模型最优路径）
    if model_meta["tier"] == "pro" and overseas_proxy:
        for k in (_split_key_pool(overseas_key) or [""]):
            if k:
                _add_route(
                    overseas_proxy,
                    k,
                    model_meta.get("openrouter_model_name", model_meta["model_name"]),
                    "openai",
                    "private_overseas_proxy",
                )

    # 2. 管理员配置中心 settings.json 中的厂商直连配置（支持逗号多 Key）
    cfg_keys = _split_key_pool(str(p_cfg.get("api_key") or ""))
    if cfg_keys:
        base_u = str(p_cfg.get("base_url") or model_meta["default_base_url"]).strip()
        for k in cfg_keys:
            _add_route(base_u, k, model_meta.get("native_model_name", model_meta["model_name"]), model_meta.get("api_protocol", "openai"), "settings_provider")

    # 3. 环境变量多 Key 池（先直连厂商 Key 池，再回退 OpenRouter 聚合网关 Key 池）
    for env_name in model_meta.get("env_key_names", []):
        raw_val = (dotenv.get(env_name) or os.environ.get(env_name) or "").strip()
        for k in _split_key_pool(raw_val):
            if "OPENROUTER" in env_name and model_meta.get("openrouter_base_url"):
                _add_route(
                    model_meta["openrouter_base_url"],
                    k,
                    model_meta.get("openrouter_model_name", model_meta["model_name"]),
                    "openai",
                    "openrouter_gateway",
                )
            elif env_name.startswith(("GEMINI", "GOOGLE")) and model_meta.get("native_model_name"):
                _add_route(model_meta["default_base_url"], k, model_meta["native_model_name"], "openai", "gemini_native")
            else:
                _add_route(model_meta["default_base_url"], k, model_meta["model_name"], model_meta.get("api_protocol", "openai"), f"env_{env_name.lower()}")

    # 4. 专业版检查 settings.json 中的 OpenRouter 统一网关
    if model_meta["tier"] == "pro":
        or_cfg = providers.get("anthropic_compat") or providers.get("openrouter") or {}
        for k in _split_key_pool(str(or_cfg.get("api_key") or "")):
            _add_route(
                str(or_cfg.get("base_url") or model_meta.get("openrouter_base_url") or model_meta["default_base_url"]),
                k,
                model_meta.get("openrouter_model_name", model_meta["model_name"]),
                "openai",
                "settings_openrouter",
            )

    # 5. 若仍无任何云端 Key，检查本地/私有已激活服务商作为最后兜底
    if not routes:
        active_pid = (settings.get("llm") or {}).get("active_provider", "ollama")
        act_cfg = providers.get(active_pid) or {}
        if act_cfg.get("base_url") and (act_cfg.get("api_key") or active_pid == "ollama"):
            _add_route(
                str(act_cfg["base_url"]),
                str(act_cfg.get("api_key") or "EMPTY"),
                str(act_cfg.get("default_model") or model_meta["model_name"]),
                "openai",
                "active_provider_fallback",
            )
        else:
            _add_route(
                model_meta["default_base_url"],
                "",
                model_meta["model_name"],
                model_meta.get("api_protocol", "openai"),
                "unconfigured_default",
            )

    return _rotate_pool(model_meta["id"], routes)


def resolve_model_for_user(
    username: str,
    requested_model_id: str = "",
    task_type: str = "pcb_design",
    role: str = "user",
    check_quota: bool = True,
) -> Dict[str, Any]:
    """根据用户订阅等级解析并鉴权目标模型。
    - 当 requested_model_id 为空（常规用户流程）：完全按照超级管理员在管理后台为 standard / pro 配置的模型路由，前端不可感知也不可覆盖。
    - 当显式传入 requested_model_id（测试或内部定向调用）：校验版本权限并构建目录候选路由链。
    """
    sub = get_or_create_subscription(username, role=role)
    req_mid = (requested_model_id or "").strip()

    if not req_mid or req_mid.lower() in ("standard", "pro"):
        if req_mid.lower() in ("standard", "pro"):
            plan_tier = req_mid.lower()
            if plan_tier == "pro" and "pro" not in sub["allowed_model_tiers"] and role != "admin":
                raise PlanUpgradeRequiredError(
                    "「专业版引擎」属于「TurboPCB 专业版」专属权限，当前标准版订阅无权调用。"
                )
        else:
            plan_tier = "pro" if sub["plan_tier"] == "pro" else "standard"
        tier_cfg = get_tier_model_config(plan_tier)
        if check_quota:
            check_llm_quota_and_access(
                username=sub["username"],
                requested_model_tier=plan_tier,
                role=role,
                model_name=str(tier_cfg.get("model_name") or ""),
            )
        candidates = build_tier_candidate_routes(tier_cfg, plan_tier)
        primary = candidates[0]
        return {
            **primary,
            "candidate_routes": candidates,
            "catalog_model_id": primary["model_name"],
            "model_label": "专业版引擎" if plan_tier == "pro" else "标准版引擎",
            "model_tier": plan_tier,
            "weight_multiplier": float(tier_cfg.get("weight_multiplier") or (4.0 if plan_tier == "pro" else 1.0)),
            "cache_discount": float(tier_cfg.get("cache_discount") or 0.2),
            "plan_tier": plan_tier,
            "username": sub["username"],
            "task_type": task_type,
            "temperature": float(tier_cfg.get("temperature") if tier_cfg.get("temperature") is not None else 0.2),
            "max_tokens": int(tier_cfg.get("max_tokens") or 4096),
            "design_engine": str(tier_cfg.get("design_engine") or "llm_api").strip().lower(),
            "agy_model": str(tier_cfg.get("agy_model") or "").strip(),
            "agy_effort": str(tier_cfg.get("agy_effort") or "").strip().lower(),
        }

    meta = get_model_meta(req_mid)
    if meta is None:
        low = req_mid.lower()
        inferred_tier = "pro" if any(k in low for k in ("gemini", "opus", "claude", "gpt-5", "o3")) else "standard"
        if inferred_tier == "pro" and "pro" not in sub["allowed_model_tiers"] and role != "admin":
            raise PlanUpgradeRequiredError(
                f"模型 `{req_mid}` 属于「TurboPCB 专业版」模型，当前标准版订阅无权调用。"
            )
        fallback_id = DEFAULT_MODEL_FOR_TIER.get(sub["plan_tier"], "deepseek-chat")
        meta = MODEL_BY_ID[fallback_id]

    if check_quota:
        check_llm_quota_and_access(
            username=sub["username"],
            requested_model_tier=meta["tier"],
            role=role,
            model_name=meta["id"],
        )

    candidates = build_candidate_routes(meta)
    primary = candidates[0]
    wcfg = get_model_weight_config(meta["id"], meta["tier"])
    return {
        **primary,
        "candidate_routes": candidates,
        "catalog_model_id": meta["id"],
        "model_label": meta["label"],
        "model_tier": meta["tier"],
        "weight_multiplier": wcfg["weight_multiplier"],
        "cache_discount": wcfg["cache_discount"],
        "plan_tier": sub["plan_tier"],
        "username": sub["username"],
        "task_type": task_type,
        "temperature": 0.15 if task_type in ("req_distill", "pinmux_review", "drc_heal", "schematic_ir") else 0.25,
    }
