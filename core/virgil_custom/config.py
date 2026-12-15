#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定制版维吉尔的管理后台配置与工位模型 API 路由。"""

from __future__ import annotations

import glob
import re
import os
import shutil
import subprocess
from functools import wraps
from contextvars import ContextVar, copy_context
from urllib.parse import urlsplit
from typing import Any, Dict, List

from core.turbopcb_db import db_session

DEFAULT_CUSTOM_MODEL = "gpt-6.2-astra"
GEMINI_MODEL = "gemini-4-neon"
# The API protocol is independently editable for gateways and compatible models.
CUSTOM_PROVIDERS = {
    "openai": {"label": "OpenAI", "api_protocol": "openai", "base_url": "https://api.openai.com/v1"},
    "google": {"label": "Google Gemini", "api_protocol": "gemini", "base_url": "https://generativelanguage.googleapis.com"},
    "anthropic": {"label": "Anthropic Claude", "api_protocol": "anthropic", "base_url": "https://api.anthropic.com"},
    "deepseek": {"label": "DeepSeek", "api_protocol": "openai", "base_url": "https://api.deepseek.com"},
}
PI_PROTOCOLS = {"openai": "openai-completions", "openai_responses": "openai-responses",
                "gemini": "google-generative-ai", "anthropic": "anthropic-messages"}
THINKING_LEVELS = ("", "low", "medium", "high", "xhigh")
_turn_route = ContextVar("virgil_custom_api_route", default=None)

# 各工位的上下文预算与采样参数，模型和推理强度由版本配置统一决定。
CUSTOM_ROLE_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "vision": {
        "label": "手册 PDF 视觉抽取与 3D 审图",
        "temperature": 0.1,
        "max_tokens": 8192,
    },
    "assembler": {
        "label": "黄金积木综合与 Schematic IR 装配",
        "temperature": 0.15,
        "max_tokens": 8192,
    },
    "critic": {
        "label": "独立无历史偏见对抗审校 (Critic)",
        "temperature": 0.1,
        "max_tokens": 6144,
    },
    "pi_worker": {
        "label": "pi CLI 精修与 C 语言嵌入式工位",
        "temperature": 0.15,
        "max_tokens": 8192,
    },
    "fast": {
        "label": "意图分类与互动摘要",
        "temperature": 0.2,
        "max_tokens": 4096,
    },
}

_PI_PROBE_CACHE: Dict[str, Any] = {}


def normalize_custom_model_name(model_name: str) -> str:
    """Resolve familiar Gemini display names and legacy aliases to API IDs."""
    raw = str(model_name or "").strip()
    if raw.lower().startswith("google/"):
        raw = raw.split("/", 1)[1].strip()
    if raw.lower().startswith("models/"):
        raw = raw.split("/", 1)[1].strip()
    low = raw.lower()
    if " " in low:
        from core.model_router import GEMINI_PRESET_MODELS
        for preset in GEMINI_PRESET_MODELS:
            label = preset["label"].partition("（")[0]
            if low in (label.lower(), preset["label"].lower()):
                return preset["id"]
    if low in ("gemini-4-neo", "gemini4-neo", "gemini-4-neon"):
        return GEMINI_MODEL
    return raw or DEFAULT_CUSTOM_MODEL


def _find_pi_cli_bin() -> str:
    cand = shutil.which("pi")
    if cand and os.path.isfile(cand):
        return cand
    nvm_hits = sorted(glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin/pi")), reverse=True)
    for p in nvm_hits:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    for p in ("/usr/local/bin/pi", "/opt/homebrew/bin/pi", os.path.expanduser("~/.npm-global/bin/pi")):
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return ""


def probe_pi_cli(refresh: bool = False) -> Dict[str, Any]:
    """探测本机 `pi` CLI 可用性与版本号。"""
    if _PI_PROBE_CACHE and not refresh:
        return dict(_PI_PROBE_CACHE)
    bin_path = _find_pi_cli_bin()
    info: Dict[str, Any] = {
        "installed": False,
        "bin_path": bin_path,
        "version": "",
    }
    if bin_path:
        try:
            proc = subprocess.run([bin_path, "--version"], capture_output=True, text=True, timeout=5)
            ver = (proc.stdout or proc.stderr or "").strip().splitlines()[0].strip() if (proc.stdout or proc.stderr) else ""
            if proc.returncode == 0:
                info["installed"] = True
                info["version"] = ver
        except Exception:
            pass
    _PI_PROBE_CACHE.clear()
    _PI_PROBE_CACHE.update(info)
    return dict(info)


def _resolve_gemini_credentials_readonly() -> Dict[str, Any]:
    """只读读取 Gemini 网关地址与 API Key（优先专属 env，其次 `.env`，最后只读参考 pro 配置，绝不改写）。"""
    from core.config_manager import _load_dotenv_dict

    env_map = _load_dotenv_dict()

    def _get(k: str) -> str:
        return (os.environ.get(k) or env_map.get(k) or "").strip()

    base_url = _get("TURBOPCB_CUSTOM_GEMINI_BASE_URL") or _get("GEMINI_BASE_URL") or "https://generativelanguage.googleapis.com"
    keys: List[str] = []
    for ek in ("TURBOPCB_CUSTOM_GEMINI_API_KEY", "GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        raw = _get(ek)
        if raw:
            for item in raw.split(","):
                s = item.strip()
                if s and s not in keys:
                    keys.append(s)

    # 若环境变量未显式设置，只读复用 pro 通道中管理员已配置的 Gemini 密钥与代理地址（不修改 pro 任何数据）
    if not keys:
        try:
            from core.model_router import get_tier_model_config

            pro_cfg = get_tier_model_config("pro")
            if str(pro_cfg.get("api_protocol") or "").lower() == "gemini":
                p_url = str(pro_cfg.get("base_url") or "").strip()
                if p_url:
                    base_url = p_url
                p_keys = str(pro_cfg.get("api_key") or "").strip()
                for item in p_keys.split(","):
                    s = item.strip()
                    if s and s.upper() != "EMPTY" and s not in keys:
                        keys.append(s)
        except Exception:
            pass

    return {
        "base_url": base_url.rstrip("/"),
        "api_keys": keys,
        "api_key": keys[0] if keys else "",
    }


def _read_custom_route() -> dict:
    from core.config_manager import _load_dotenv_dict

    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM tier_model_configs WHERE plan_tier='custom'"
        ).fetchone()
    row = dict(row) if row else {}
    engine = row.get("design_engine", os.getenv("TURBOPCB_CUSTOM_CHANNEL", "openai"))
    # Old subscriptions stored their CLI launcher instead of an API provider.
    legacy = engine != "llm_api"
    if legacy:
        provider = "google" if engine in ("agy", "agy_cli", "auto", "subscription", "gemini_api", "langgraph") else "openai"
    else:
        provider = row["provider_name"]
    preset = CUSTOM_PROVIDERS[provider]
    protocol = preset["api_protocol"] if legacy else row["api_protocol"]
    env_file = _load_dotenv_dict()
    env_prefix = "OPENAI" if provider == "openai" else provider.upper()
    def setting(name):
        return (os.getenv(name) or env_file.get(name) or "").strip()
    env_url = setting(env_prefix + "_BASE_URL") or preset["base_url"]
    env_key = setting(env_prefix + "_API_KEY")
    if provider == "google":
        google = _resolve_gemini_credentials_readonly()
        env_url, env_key = google["base_url"], google["api_key"]
    url = (row.get("base_url") or env_url).rstrip("/")
    key = row.get("api_key") or (env_key if url == env_url.rstrip("/") else "")
    return {
        "provider": provider, "api_protocol": protocol, "base_url": url, "api_key": key,
        "api_key_source": "saved" if row.get("api_key") else ("server" if key else "none"),
        "updated_at": row.get("updated_at") or "",
        "model_name": row.get("model_name") or os.getenv("TURBOPCB_CUSTOM_MODEL") or (GEMINI_MODEL if provider == "google" else DEFAULT_CUSTOM_MODEL),
        "thinking_level": row.get("thinking_level", os.getenv("TURBOPCB_CUSTOM_THINKING_LEVEL", "xhigh")),
    }


def get_custom_model_route() -> dict:
    route = _read_custom_route()
    key = route.pop("api_key")
    return {**route, "has_api_key": bool(key)}


def custom_model_turn(func):
    """Keep all LangGraph nodes and pi jobs on the same route across SSE yields."""
    @wraps(func)
    def stream(*args, **kwargs):
        ctx = copy_context()
        route = _read_custom_route()
        if not route["api_key"]:
            yield {"type": "error", "error": "定制版尚未配置所选服务商的 API Key，请联系管理员。", "status_code": 400}
            return
        ctx.run(_turn_route.set, route)
        events = func(*args, **kwargs)
        try:
            while True:
                event = ctx.run(next, events, None)
                if event is None:
                    return
                yield event
        finally:
            ctx.run(events.close)
    return stream


def _custom_base_url(value) -> str:
    url = str(value or "").strip().rstrip("/")
    try:
        parsed = urlsplit(url)
        _ = parsed.port
        if parsed.scheme in ("http", "https") and parsed.hostname and not (parsed.username or parsed.password or parsed.query or parsed.fragment):
            return url
    except ValueError:
        pass
    return ""


def list_custom_gemini_models(data: Dict[str, Any]) -> Dict[str, Any]:
    from core.model_router import fetch_gemini_models
    from core.virgil_custom.model_api import google_endpoint

    url = _custom_base_url(data.get("base_url"))
    if not url:
        return {"success": False, "error": "请填写有效的 Gemini API 地址"}
    key = str(data.get("api_key") or "").strip()
    if not key:
        saved = _read_custom_route()
        if saved["provider"] == "google" and saved["base_url"] == url:
            key = saved["api_key"]
    if not key:
        return {"success": False, "error": "请先在表单中填写此地址的 Google API Key"}
    try:
        return {"success": True, "models": fetch_gemini_models(key, *google_endpoint(url))}
    except Exception as exc:
        status = getattr(exc, "code", None)
        suffix = f"（{status}）" if isinstance(status, int) else ""
        return {"success": False, "error": f"读取 Gemini 模型列表失败{suffix}，请检查密钥、API 地址和网络。"}


def save_custom_model_route(data: Dict[str, Any]) -> Dict[str, Any]:
    provider = str(data.get("provider") or "").strip()
    protocol = str(data.get("api_protocol") or "").strip()
    model = str(data.get("model_name") or "").strip()
    effort = str(data.get("thinking_level") or "").strip()
    if provider not in CUSTOM_PROVIDERS or protocol not in PI_PROTOCOLS or effort not in THINKING_LEVELS:
        return {"success": False, "error": "请选择有效的服务商、API 协议和推理强度"}
    if provider == "google" and " " in model:
        model = normalize_custom_model_name(model)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}", model):
        return {"success": False, "error": "请输入服务商的模型 ID（不含空格），或从模型列表中选择。"}
    url = _custom_base_url(data.get("base_url"))
    if not url:
        return {"success": False, "error": "请填写有效的 HTTP(S) API 地址"}
    key = str(data.get("api_key") or "").strip()
    with db_session() as conn:
        conn.execute(
            """INSERT INTO tier_model_configs (plan_tier, design_engine, provider_name, api_protocol, base_url,
                    api_key, model_name, thinking_level, updated_at)
               VALUES ('custom','llm_api',?,?,?,?,?,?,CURRENT_TIMESTAMP)
               ON CONFLICT(plan_tier) DO UPDATE SET design_engine='llm_api',
               api_key=CASE WHEN excluded.api_key='' AND provider_name=excluded.provider_name AND base_url=excluded.base_url
                       THEN api_key ELSE excluded.api_key END,
               provider_name=excluded.provider_name, api_protocol=excluded.api_protocol, base_url=excluded.base_url,
               model_name=excluded.model_name, thinking_level=excluded.thinking_level, updated_at=excluded.updated_at""",
            (provider, protocol, url, key, model, effort),
        )
    return {"success": True, "custom": get_custom_model_route()}


def resolve_custom_role_llm_config(role: str = "assembler") -> Dict[str, Any]:
    role = role if role in CUSTOM_ROLE_DEFAULTS else "assembler"
    route = _turn_route.get() or _read_custom_route()
    defaults = CUSTOM_ROLE_DEFAULTS[role]
    return {**route, "provider_id": route["provider"], "provider_name": CUSTOM_PROVIDERS[route["provider"]]["label"],
            "channel": "llm_api", "role": role, "role_label": defaults["label"],
            "max_tokens": defaults["max_tokens"], "temperature": defaults["temperature"],
            "ready": bool(route["api_key"])}


def get_custom_virgil_status() -> Dict[str, Any]:
    """返回定制版维吉尔整体运行态体检摘要（供前端与 `/api/virgil/custom/status` 展示）。"""
    from core.virgil_custom.datasheet_contract import count_cached_chip_contracts
    from core.virgil_custom.golden_blocks import list_golden_blocks

    pi_info = probe_pi_cli(refresh=False)
    role_summary: Dict[str, Any] = {}
    any_ready = False
    for r_key in CUSTOM_ROLE_DEFAULTS:
        cfg = resolve_custom_role_llm_config(r_key)
        any_ready = any_ready or bool(cfg["ready"])
        role_summary[r_key] = {
            "label": cfg["role_label"],
            "channel": cfg["channel"],
            "model_name": cfg["model_name"],
            "provider": cfg["provider"],
            "thinking_level": cfg["thinking_level"],
            "api_protocol": cfg["api_protocol"],
            "ready": cfg["ready"],
        }

    return {
        "success": True,
        "edition": "virgil_custom",
        "channel": "llm_api",
        "default_model": role_summary["assembler"]["model_name"],
        "ready": any_ready,
        "gemini_ready": role_summary["assembler"]["api_protocol"] == "gemini" and any_ready,
        "pi_cli": pi_info,
        "golden_blocks_count": len(list_golden_blocks()),
        "cached_chip_contracts_count": count_cached_chip_contracts(),
        "defense_zero_enabled": True,
        "roles": role_summary,
        "standard_pro_untouched": True,
    }
