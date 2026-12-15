#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 账号订阅、分模型加权 1 Billion Token 计量与超额按量计费引擎 (Billing & Metering Engine)

核心商用规则（已对齐需求评审）：
  1. 双版本订阅体系：
     - 标准版 (standard)：DeepSeek / Kimi / Qwen 等国内旗舰模型（1.0x 基准权重），含 1 Billion 标准等效 Token 周期额度 + 天博每月 5 次免费打板
     - 专业版 (pro)     ：Google Gemini / Anthropic Claude Opus 海外顶级模型 + 全部国内模型，含 1 Billion 标准等效 Token 周期额度 + 天博每月 5 次免费打板
  2. 分模型加权等效 1 Billion Token 计量（防专业版海外模型成本倒挂）：
     - 账本同时透明记录原始 Token (`prompt_tokens` / `completion_tokens` / `cached_tokens`) 与加权等效 Token (`weighted_tokens`)
     - 默认权重：DeepSeek/Kimi/Qwen = 1.0x；Gemini 2.5/3 Pro = 4.0x~5.0x；Claude Sonnet = 6.0x；Claude Opus = 12.0x；缓存命中 Token 享 0.2x 折扣
     - 管理员可在后台动态调整任意模型的权重系数与超额单价，无需重启或发版
     - 周期内累计等效消耗 ≤ 1,000,000,000 (1 Billion) Token：计入套餐额度 (¥0)
     - 超出 1 Billion 后：自动切换至超额按量付费（按加权等效超额 Token × 基准单价 ¥8/百万等效 Token，从超额钱包实时扣减）
  3. 防多号薅羊毛与实名手机绑定：
     - 支持账号绑定唯一手机号（全局唯一校验，禁止一机多号刷天博免费打板）与已付费激活标记 (`paid_activated`)
"""

import os
import re
import hmac
import time
import uuid
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.turbopcb_db import PLATFORM_ROOT, db_session

INCLUDED_TOKENS_PER_CYCLE = 1_000_000_000  # 1 Billion 标准等效 Token
BASE_OVERAGE_RATE_PER_1M_WEIGHTED_CNY = 8.0  # 超出 1B 等效额度后统一按 ¥8 / 百万等效 Token 计费
DEFAULT_CACHE_DISCOUNT = 0.2

# 默认分模型加权系数表（可由管理员在 model_weights 表中动态覆盖）
DEFAULT_MODEL_WEIGHTS: Dict[str, Dict[str, Any]] = {
    "deepseek-chat": {"model_tier": "standard", "weight_multiplier": 1.0, "cache_discount": 0.2, "overage_rate_per_1m_cny": 8.0},
    "deepseek-reasoner": {"model_tier": "standard", "weight_multiplier": 1.5, "cache_discount": 0.2, "overage_rate_per_1m_cny": 12.0},
    "kimi-k2": {"model_tier": "standard", "weight_multiplier": 1.0, "cache_discount": 0.2, "overage_rate_per_1m_cny": 8.0},
    "qwen3-max": {"model_tier": "standard", "weight_multiplier": 1.0, "cache_discount": 0.2, "overage_rate_per_1m_cny": 8.0},
    "qwen3-coder-plus": {"model_tier": "standard", "weight_multiplier": 1.0, "cache_discount": 0.2, "overage_rate_per_1m_cny": 8.0},
    "gemini-2.5-pro": {"model_tier": "pro", "weight_multiplier": 4.0, "cache_discount": 0.2, "overage_rate_per_1m_cny": 32.0},
    "gemini-3-pro": {"model_tier": "pro", "weight_multiplier": 5.0, "cache_discount": 0.2, "overage_rate_per_1m_cny": 40.0},
    "claude-sonnet-4-6": {"model_tier": "pro", "weight_multiplier": 6.0, "cache_discount": 0.2, "overage_rate_per_1m_cny": 48.0},
    "claude-opus-4-6": {"model_tier": "pro", "weight_multiplier": 12.0, "cache_discount": 0.2, "overage_rate_per_1m_cny": 96.0},
}

PLAN_CATALOG: Dict[str, Dict[str, Any]] = {
    "standard": {
        "tier": "standard",
        "name": "Vulcan Studio 标准版",
        "badge": "Standard",
        "tagline": "国内旗舰大模型驱动，高性价比完成 1~6 层通用 PCB 设计",
        "monthly_price_cny": 199.0,
        "yearly_price_cny": 1990.0,
        "included_tokens": INCLUDED_TOKENS_PER_CYCLE,
        "overage_rate_standard_per_1m_cny": BASE_OVERAGE_RATE_PER_1M_WEIGHTED_CNY,
        "overage_rate_pro_per_1m_cny": 35.0,
        "max_layers": 6,
        "free_fab_quota_monthly": 5,
        "allowed_model_tiers": ["standard"],
        "models_summary": "标准版智能电路设计引擎",
        "highlights": [
            "支持 1 / 2 / 4 / 6 层板嘉立创标准叠层与阻抗设计",
            "标准版智能 AI 引擎自动完成原理图与布局布线",
            "每周期含 1 Billion 标准等效 Token，超额按 ¥8/百万透明计费",
            "支持嘉立创 EDA 专业版 CLI 自动画原理图及布局布线",
            "绑定手机号即享天博科技每月 5 次常规规格免费打板",
        ],
    },
    "pro": {
        "tier": "pro",
        "name": "Vulcan Studio 专业版",
        "badge": "Pro",
        "tagline": "专业版旗舰推理引擎，攻克复杂 4~6 层高速板",
        "monthly_price_cny": 599.0,
        "yearly_price_cny": 5990.0,
        "included_tokens": INCLUDED_TOKENS_PER_CYCLE,
        "overage_rate_standard_per_1m_cny": BASE_OVERAGE_RATE_PER_1M_WEIGHTED_CNY,
        "overage_rate_pro_per_1m_cny": 35.0,
        "max_layers": 6,
        "free_fab_quota_monthly": 5,
        "allowed_model_tiers": ["standard", "pro"],
        "models_summary": "专业版旗舰推理引擎",
        "highlights": [
            "支持 1 / 2 / 4 / 6 层复杂高速板、差分等长与阻抗规划",
            "专属专业版旗舰 AI 推理引擎与复杂架构审校",
            "每周期含 1 Billion 标准等效 Token（支持管理员追加额外配额）",
            "嘉立创 EDA CLI 多轮自动布局布线与 0-DRC 自愈",
            "天博科技每月 5 次免费打板（专业版优先工程审单通道）",
        ],
    },
}

PHONE_REGEX = re.compile(r"^\+?[0-9]{7,15}$")


class QuotaExceededError(RuntimeError):
    """超出 1 Billion 标准等效 Token 额度且钱包余额不足或未开启超额按量付费"""

    def __init__(self, message: str, status_code: int = 402, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.status_code = status_code
        self.details = details or {}


class PlanUpgradeRequiredError(PermissionError):
    """当前订阅等级无权调用指定模型（如标准版请求调用专业版海外模型）"""

    def __init__(self, message: str, status_code: int = 403, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.status_code = status_code
        self.details = details or {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cycle_bounds(billing_cycle: str = "monthly", now: Optional[datetime] = None) -> tuple[str, str]:
    dt = now or datetime.now(timezone.utc)
    days = 365 if billing_cycle == "yearly" else 30
    end_dt = dt + timedelta(days=days)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def format_token_count(tokens: int) -> str:
    t = int(tokens or 0)
    if t >= 1_000_000_000:
        return f"{t / 1_000_000_000:.3f}B"
    if t >= 1_000_000:
        return f"{t / 1_000_000:.2f}M"
    if t >= 1_000:
        return f"{t / 1_000:.1f}K"
    return str(t)


def estimate_tokens_from_text(text: str) -> int:
    if not text:
        return 0
    return max(1, int(len(text) / 2.5))


def _normalize_model_weight_key(model_name: str) -> str:
    low = (model_name or "").strip().lower()
    if low in DEFAULT_MODEL_WEIGHTS:
        return low
    for key in DEFAULT_MODEL_WEIGHTS:
        if key in low:
            return key
    if "opus" in low:
        return "claude-opus-4-6"
    if "sonnet" in low:
        return "claude-sonnet-4-6"
    if "gemini-3" in low:
        return "gemini-3-pro"
    if "gemini" in low:
        return "gemini-2.5-pro"
    if "reasoner" in low or "r1" in low:
        return "deepseek-reasoner"
    if "kimi" in low or "moonshot" in low:
        return "kimi-k2"
    if "qwen" in low:
        return "qwen3-max"
    return "deepseek-chat"


def get_model_weight_config(model_name: str, model_tier: str = "standard") -> Dict[str, Any]:
    """查询指定模型的实时加权系数与缓存折扣（优先读取管理员在数据库中配置的动态权重）"""
    norm_key = _normalize_model_weight_key(model_name)
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM model_weights WHERE model_id = ? OR model_id = ?",
            ((model_name or "").strip().lower(), norm_key),
        ).fetchone()
        if row:
            return {
                "model_id": row["model_id"],
                "model_tier": row["model_tier"],
                "weight_multiplier": float(row["weight_multiplier"]),
                "cache_discount": float(row["cache_discount"]),
                "overage_rate_per_1m_cny": float(row["overage_rate_per_1m_cny"]),
            }
    default_cfg = DEFAULT_MODEL_WEIGHTS.get(norm_key)
    if default_cfg:
        return {"model_id": norm_key, **default_cfg}
    mult = 5.0 if str(model_tier).lower() == "pro" else 1.0
    return {
        "model_id": norm_key,
        "model_tier": "pro" if mult > 1.5 else "standard",
        "weight_multiplier": mult,
        "cache_discount": DEFAULT_CACHE_DISCOUNT,
        "overage_rate_per_1m_cny": round(BASE_OVERAGE_RATE_PER_1M_WEIGHTED_CNY * mult, 2),
    }


def list_model_weights() -> List[Dict[str, Any]]:
    """返回全量模型权重配置（合并默认值与管理员自定义覆盖值）"""
    overrides: Dict[str, Dict[str, Any]] = {}
    with db_session() as conn:
        for r in conn.execute("SELECT * FROM model_weights").fetchall():
            overrides[r["model_id"]] = dict(r)
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for mid, base in DEFAULT_MODEL_WEIGHTS.items():
        seen.add(mid)
        if mid in overrides:
            out.append(overrides[mid])
        else:
            out.append({"model_id": mid, **base, "updated_at": ""})
    for mid, ov in overrides.items():
        if mid not in seen:
            out.append(ov)
    return out


def set_model_weight(
    model_id: str,
    weight_multiplier: float,
    cache_discount: float = DEFAULT_CACHE_DISCOUNT,
    model_tier: Optional[str] = None,
) -> Dict[str, Any]:
    mid = (model_id or "").strip().lower()
    if not mid:
        return {"success": False, "error": "model_id 不能为空"}
    mult = round(max(0.1, min(100.0, float(weight_multiplier))), 2)
    c_disc = round(max(0.05, min(1.0, float(cache_discount))), 2)
    base = DEFAULT_MODEL_WEIGHTS.get(mid, {})
    tier = model_tier if model_tier in ("standard", "pro") else base.get("model_tier", "pro" if mult > 2.0 else "standard")
    overage_rate = round(BASE_OVERAGE_RATE_PER_1M_WEIGHTED_CNY * mult, 2)
    now_str = _now_iso()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO model_weights (model_id, model_tier, weight_multiplier, cache_discount, overage_rate_per_1m_cny, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(model_id) DO UPDATE SET
                model_tier = excluded.model_tier,
                weight_multiplier = excluded.weight_multiplier,
                cache_discount = excluded.cache_discount,
                overage_rate_per_1m_cny = excluded.overage_rate_per_1m_cny,
                updated_at = excluded.updated_at
            """,
            (mid, tier, mult, c_disc, overage_rate, now_str),
        )
    return {
        "success": True,
        "weight": {
            "model_id": mid,
            "model_tier": tier,
            "weight_multiplier": mult,
            "cache_discount": c_disc,
            "overage_rate_per_1m_cny": overage_rate,
            "updated_at": now_str,
        },
        "message": f"已更新模型 `{mid}` 权重为 {mult}x（缓存命中 {c_disc}x）",
    }


def compute_weighted_tokens(
    prompt_tokens: int,
    completion_tokens: int,
    cached_tokens: int,
    weight_multiplier: float,
    cache_discount: float = DEFAULT_CACHE_DISCOUNT,
) -> int:
    """计算计入 1 Billion 标准等效池的加权 Token 数量"""
    p = max(0, int(prompt_tokens or 0))
    c = max(0, int(completion_tokens or 0))
    cached = max(0, min(p, int(cached_tokens or 0)))
    uncached_p = p - cached
    raw_effective = (uncached_p + c) * float(weight_multiplier) + cached * float(weight_multiplier) * float(cache_discount)
    return max(0, int(round(raw_effective)))


def _mask_phone(phone: str) -> str:
    p = (phone or "").strip()
    if len(p) >= 7:
        return f"{p[:3]}****{p[-4:]}"
    return p


def _row_to_sub_dict(row) -> Dict[str, Any]:
    d = dict(row)
    tier = d.get("plan_tier") if d.get("plan_tier") in PLAN_CATALOG else "standard"
    plan = PLAN_CATALOG[tier]
    base_included = int(d["included_tokens"])
    bonus = max(0, int(d.get("bonus_tokens") or 0))
    included = base_included + bonus
    used = int(d.get("used_tokens_cycle") or 0)
    raw_used = int(d.get("raw_tokens_cycle") or 0)
    overage = int(d.get("overage_tokens_cycle") or 0)
    remaining_included = max(0, included - used)
    pct = round(min(100.0, (used / included) * 100.0), 4) if included > 0 else 100.0
    if used >= included:
        alert_level = "overage"
    elif pct >= 95.0:
        alert_level = "warn_95"
    elif pct >= 80.0:
        alert_level = "warn_80"
    else:
        alert_level = "ok"

    phone = str(d.get("phone_number") or "").strip()
    return {
        "username": d["username"],
        "plan_tier": tier,
        "plan_name": plan["name"],
        "plan_badge": plan["badge"],
        "status": d.get("status", "active"),
        "billing_cycle": d.get("billing_cycle", "monthly"),
        "paid_activated": bool(d.get("paid_activated", 1)),
        "phone_bound": bool(phone),
        "phone_number": phone,
        "phone_masked": _mask_phone(phone),
        "base_included_tokens": base_included,
        "base_included_display": format_token_count(base_included),
        "bonus_tokens": bonus,
        "bonus_tokens_display": format_token_count(bonus),
        "included_tokens": included,
        "included_tokens_display": format_token_count(included),
        "used_tokens_cycle": used,
        "used_tokens_display": format_token_count(used),
        "raw_tokens_cycle": raw_used,
        "raw_tokens_display": format_token_count(raw_used),
        "remaining_included_tokens": remaining_included,
        "remaining_included_display": format_token_count(remaining_included),
        "overage_tokens_cycle": overage,
        "overage_tokens_display": format_token_count(overage),
        "usage_percent": pct,
        "alert_level": alert_level,
        "overage_enabled": bool(d.get("overage_enabled", 1)),
        "wallet_balance_cny": round(float(d.get("wallet_balance_cny") or 0.0), 4),
        "overage_rate_standard_per_1m_cny": BASE_OVERAGE_RATE_PER_1M_WEIGHTED_CNY,
        "overage_rate_pro_per_1m_cny": plan["overage_rate_pro_per_1m_cny"],
        "allowed_model_tiers": list(plan["allowed_model_tiers"]),
        "max_layers": int(plan["max_layers"]),
        "free_fab_quota_monthly": int(plan["free_fab_quota_monthly"]),
        "cycle_start": d.get("cycle_start", ""),
        "cycle_end": d.get("cycle_end", ""),
        "preferred_model_id": d.get("preferred_model_id", ""),
        "updated_at": d.get("updated_at", ""),
    }


def get_or_create_subscription(
    username: str,
    role: str = "user",
    default_tier: Optional[str] = None,
    paid_activated: Optional[bool] = None,
    phone_number: str = "",
) -> Dict[str, Any]:
    uname = (username or "admin").strip().lower()
    now_dt = datetime.now(timezone.utc)
    now_str = _now_iso()

    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM user_subscriptions WHERE username = ?",
            (uname,),
        ).fetchone()

        if row is None:
            tier = default_tier if default_tier in PLAN_CATALOG else ("pro" if role == "admin" else "standard")
            cycle_start, cycle_end = _cycle_bounds("monthly", now_dt)
            init_balance = 500.0 if role == "admin" else 0.0
            init_paid = 1 if (role == "admin" or paid_activated is None or paid_activated) else 0
            init_phone = (phone_number or ("13800000000" if role == "admin" else "")).strip()
            conn.execute(
                """
                INSERT INTO user_subscriptions (
                    username, plan_tier, status, billing_cycle, paid_activated, phone_number,
                    included_tokens, used_tokens_cycle, raw_tokens_cycle, overage_tokens_cycle,
                    overage_enabled, wallet_balance_cny, cycle_start, cycle_end,
                    preferred_model_id, updated_at
                ) VALUES (?, ?, 'active', 'monthly', ?, ?, ?, 0, 0, 0, 1, ?, ?, ?, '', ?)
                """,
                (uname, tier, init_paid, init_phone, INCLUDED_TOKENS_PER_CYCLE, init_balance, cycle_start, cycle_end, now_str),
            )
            row = conn.execute(
                "SELECT * FROM user_subscriptions WHERE username = ?",
                (uname,),
            ).fetchone()
        else:
            try:
                end_dt = datetime.strptime(row["cycle_end"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                if row["status"] == "active" and now_dt > end_dt:
                    new_start, new_end = _cycle_bounds(row["billing_cycle"] or "monthly", now_dt)
                    conn.execute(
                        """
                        UPDATE user_subscriptions
                        SET used_tokens_cycle = 0,
                            raw_tokens_cycle = 0,
                            overage_tokens_cycle = 0,
                            cycle_start = ?,
                            cycle_end = ?,
                            updated_at = ?
                        WHERE username = ?
                        """,
                        (new_start, new_end, now_str, uname),
                    )
                    row = conn.execute(
                        "SELECT * FROM user_subscriptions WHERE username = ?",
                        (uname,),
                    ).fetchone()
            except Exception:
                pass

        return _row_to_sub_dict(row)


def admin_set_user_phone(username: str, phone_number: str, role: str = "user") -> Dict[str, Any]:
    """管理员直接设置或清空用户绑定手机号（保持唯一性校验）"""
    uname = (username or "").strip().lower()
    raw = str(phone_number or "").strip()
    get_or_create_subscription(uname, role=role)
    now_str = _now_iso()
    if not raw:
        with db_session() as conn:
            conn.execute(
                "UPDATE user_subscriptions SET phone_number = '', updated_at = ? WHERE username = ?",
                (now_str, uname),
            )
            row = conn.execute("SELECT * FROM user_subscriptions WHERE username = ?", (uname,)).fetchone()
        return {"success": True, "subscription": _row_to_sub_dict(row)}

    cleaned = re.sub(r"[\s\-()]+", "", raw)
    if not PHONE_REGEX.match(cleaned):
        return {"success": False, "error": "手机号格式无效，请输入 7~15 位数字"}

    with db_session() as conn:
        conflict = conn.execute(
            "SELECT username FROM user_subscriptions WHERE phone_number = ? AND username != ?",
            (cleaned, uname),
        ).fetchone()
        if conflict:
            return {"success": False, "error": f"手机号已被用户 `{conflict['username']}` 绑定"}
        conn.execute(
            "UPDATE user_subscriptions SET phone_number = ?, updated_at = ? WHERE username = ?",
            (cleaned, now_str, uname),
        )
        row = conn.execute("SELECT * FROM user_subscriptions WHERE username = ?", (uname,)).fetchone()
    return {"success": True, "subscription": _row_to_sub_dict(row)}


def adjust_user_bonus_tokens(
    username: str,
    delta_tokens: Optional[int] = None,
    set_bonus_tokens: Optional[int] = None,
    reset_cycle_usage: bool = False,
    note: str = "",
    role: str = "user",
    set_total_tokens: Optional[int] = None,
) -> Dict[str, Any]:
    """调整周期总额度或额外配额，并在同一事务中记录流水。"""
    uname = (username or "").strip().lower()
    if not uname:
        return {"success": False, "error": "请指定用户名"}
    if set_total_tokens is not None and (set_total_tokens < 0 or set_bonus_tokens is not None or delta_tokens is not None):
        return {"success": False, "error": "总额度须为非负整数，请单独设定"}

    get_or_create_subscription(uname, role=role)
    now_str = _now_iso()

    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM user_subscriptions WHERE username = ?", (uname,)).fetchone()
        prev_bonus = max(0, int(row["bonus_tokens"] or 0))
        base = int(row["included_tokens"])
        if set_total_tokens is not None:
            base = min(INCLUDED_TOKENS_PER_CYCLE, set_total_tokens)
            new_bonus = set_total_tokens - base
        elif set_bonus_tokens is not None:
            new_bonus = max(0, int(set_bonus_tokens))
        else:
            new_bonus = max(0, prev_bonus + int(delta_tokens or 0))
        applied_delta = new_bonus - prev_bonus
        if base + new_bonus > (1 << 53) - 1:
            return {"success": False, "error": "额度超出可精确表示的 Token 数量"}

        if reset_cycle_usage:
            conn.execute(
                """
                UPDATE user_subscriptions
                SET included_tokens = ?, bonus_tokens = ?,
                    used_tokens_cycle = 0,
                    raw_tokens_cycle = 0,
                    overage_tokens_cycle = 0,
                    updated_at = ?
                WHERE username = ?
                """,
                (base, new_bonus, now_str, uname),
            )
        else:
            conn.execute(
                "UPDATE user_subscriptions SET included_tokens = ?, bonus_tokens = ?, updated_at = ? WHERE username = ?",
                (base, new_bonus, now_str, uname),
            )

        desc_parts = []
        if set_total_tokens is not None:
            desc_parts.append(f"周期 Token 总额度调整为 {set_total_tokens:,}")
        elif set_bonus_tokens is not None:
            desc_parts.append(f"额外 Token 配额调整为 {format_token_count(new_bonus)}")
        elif applied_delta != 0:
            sign = "+" if applied_delta > 0 else "-"
            desc_parts.append(f"额外 Token 配额 {sign}{format_token_count(abs(applied_delta))}")
        if reset_cycle_usage:
            desc_parts.append("重置本周期已用额度")
        tx_note = note.strip() or ("；".join(desc_parts) if desc_parts else "管理员调整配额")

        conn.execute(
            """
            INSERT INTO billing_transactions (
                id, username, tx_type, amount_cny, currency, status,
                payment_channel, external_ref, note, created_at
            ) VALUES (?, ?, 'quota_grant', 0.0, 'CNY', 'completed', 'manual_admin', '', ?, ?)
            """,
            (f"QTA-{uuid.uuid4().hex[:12].upper()}", uname, tx_note, now_str),
        )
        updated = conn.execute("SELECT * FROM user_subscriptions WHERE username = ?", (uname,)).fetchone()

    sub_dict = _row_to_sub_dict(updated)
    return {
        "success": True,
        "message": f"已更新 `{uname}` Token 配额（总额 {sub_dict['included_tokens_display']}，含额外配额 {sub_dict['bonus_tokens_display']}）",
        "subscription": sub_dict,
    }


def bind_user_phone(username: str, phone_number: str, role: str = "user") -> Dict[str, Any]:
    """为账号绑定唯一手机号（防多账号重复白嫖天博科技每月 5 次免费打板）"""
    uname = (username or "").strip().lower()
    cleaned = re.sub(r"[\s\-()]+", "", str(phone_number or "").strip())
    if not PHONE_REGEX.match(cleaned):
        return {"success": False, "error": "手机号格式无效，请输入 7~15 位数字（如 13800138000）"}

    get_or_create_subscription(uname, role=role)
    now_str = _now_iso()
    with db_session() as conn:
        conflict = conn.execute(
            "SELECT username FROM user_subscriptions WHERE phone_number = ? AND username != ?",
            (cleaned, uname),
        ).fetchone()
        if conflict:
            return {
                "success": False,
                "error": "该手机号已绑定其他Vulcan Studio账号，为保障天博科技每月 5 次免费打板权益公平性，每个手机号仅限绑定 1 个账号。",
            }
        conn.execute(
            "UPDATE user_subscriptions SET phone_number = ?, updated_at = ? WHERE username = ?",
            (cleaned, now_str, uname),
        )
        row = conn.execute("SELECT * FROM user_subscriptions WHERE username = ?", (uname,)).fetchone()
    return {
        "success": True,
        "message": f"手机号 {_mask_phone(cleaned)} 绑定成功！已解锁天博科技每月 5 次免费打板风控校验。",
        "subscription": _row_to_sub_dict(row),
    }


def check_llm_quota_and_access(
    username: str,
    requested_model_tier: str = "standard",
    estimated_tokens: int = 2000,
    role: str = "user",
    model_name: str = "",
) -> Dict[str, Any]:
    """在每次调用 LLM 前进行强鉴权与分模型加权 1 Billion Token 额度预检"""
    sub = get_or_create_subscription(username, role=role)
    if sub["status"] != "active":
        raise QuotaExceededError(
            f"账号 `{sub['username']}` 当前订阅状态为 `{sub['status']}`，请续费订阅后再继续使用 AI 设计引擎。",
            status_code=402,
            details={"subscription": sub},
        )

    req_tier = "pro" if str(requested_model_tier).strip().lower() == "pro" else "standard"
    if req_tier == "pro" and "pro" not in sub["allowed_model_tiers"] and role != "admin":
        raise PlanUpgradeRequiredError(
            "当前账号为「Vulcan Studio 标准版」，仅支持调用标准版引擎。"
            "请升级至「Vulcan Studio 专业版」以解锁专业版旗舰引擎。",
            status_code=403,
            details={"current_tier": sub["plan_tier"], "required_tier": "pro"},
        )

    if sub["used_tokens_cycle"] >= sub["included_tokens"]:
        if not sub["overage_enabled"]:
            raise QuotaExceededError(
                f"本周期 {sub['included_tokens_display']} 标准等效 Token 套餐额度已用尽，"
                "且您关闭了超额按量付费。请前往「订阅与计费中心」开启超额付费或充值余额。",
                status_code=402,
                details={"subscription": sub},
            )
        wcfg = get_model_weight_config(model_name, req_tier)
        est_weighted = max(1, int(round(max(1, estimated_tokens) * wcfg["weight_multiplier"])))
        min_needed = round(max(0.001, (est_weighted / 1_000_000.0) * BASE_OVERAGE_RATE_PER_1M_WEIGHTED_CNY), 4)
        if sub["wallet_balance_cny"] < min_needed:
            raise QuotaExceededError(
                f"本周期 {sub['included_tokens_display']} 等效 Token 套餐额度已用尽（已消耗 {sub['used_tokens_display']} 等效 Token），"
                f"当前超额计费钱包余额为 ¥{sub['wallet_balance_cny']:.2f}，不足以支付后续超额调用费用。"
                "请先充值超额额度后再继续设计。",
                status_code=402,
                details={"subscription": sub, "required_min_cny": min_needed},
            )

    return sub


def record_token_usage(
    username: str,
    project_dir: str,
    task_type: str,
    model_tier: str,
    provider_id: str,
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    latency_ms: int = 0,
    role: str = "user",
    cached_tokens: int = 0,
    thinking_tokens: int = 0,
    user_prompt: str = "",
    session_id: str = "",
    engine_type: str = "",
    weight_multiplier_override: Optional[float] = None,
    cache_discount_override: Optional[float] = None,
) -> Dict[str, Any]:
    """原子记录本次 LLM/CLI 调用消耗：计算分模型加权等效 Token（含缓存 0.2x 折扣），同时落库用户提问原文与会话信息"""
    uname = (username or "admin").strip().lower()
    sub_before = get_or_create_subscription(uname, role=role)
    p_tok = max(0, int(prompt_tokens or 0))
    c_tok = max(0, int(completion_tokens or 0))
    cached_tok = max(0, min(p_tok, int(cached_tokens or 0)))
    think_tok = max(0, int(thinking_tokens or 0))
    clean_prompt = str(user_prompt or "").strip()[:4000]
    clean_sid = str(session_id or "").strip()[:128]
    clean_engine = str(engine_type or provider_id or "").strip()[:64]
    raw_total = p_tok + c_tok
    if raw_total <= 0:
        return {
            "recorded": False,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cached_tokens": 0,
            "thinking_tokens": 0,
            "total_tokens": 0,
            "total_tokens_display": "0",
            "weighted_tokens": 0,
            "weighted_tokens_display": "0",
            "weight_multiplier": 1.0,
            "overage_tokens": 0,
            "overage_cost_cny": 0.0,
            "latency_ms": int(latency_ms or 0),
            "engine_type": clean_engine,
            "session_id": clean_sid,
            "subscription": sub_before,
        }

    m_tier = "pro" if str(model_tier).strip().lower() == "pro" else "standard"
    wcfg = get_model_weight_config(model_name, m_tier)
    weight_mult = float(weight_multiplier_override) if weight_multiplier_override is not None else float(wcfg["weight_multiplier"])
    cache_disc = float(cache_discount_override) if cache_discount_override is not None else float(wcfg["cache_discount"])
    weighted_tok = compute_weighted_tokens(p_tok, c_tok, cached_tok, weight_mult, cache_disc)
    now_str = _now_iso()

    with db_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM user_subscriptions WHERE username = ?",
            (uname,),
        ).fetchone()
        included_cap = int(row["included_tokens"]) + max(0, int(row["bonus_tokens"] or 0))
        prev_used = int(row["used_tokens_cycle"] or 0)
        prev_raw = int(row["raw_tokens_cycle"] or 0)
        prev_overage = int(row["overage_tokens_cycle"] or 0)
        prev_wallet = float(row["wallet_balance_cny"] or 0.0)
        plan_tier = row["plan_tier"] if row["plan_tier"] in PLAN_CATALOG else "standard"

        remaining_before = max(0, included_cap - prev_used)
        included_charged = min(weighted_tok, remaining_before)
        overage_charged = max(0, weighted_tok - included_charged)

        # 超额部分按加权等效 Token 统一以基准单价 ¥8 / 百万等效 Token 计费（等价于原模型单价 = ¥8 × 权重）
        overage_cost = round((overage_charged / 1_000_000.0) * BASE_OVERAGE_RATE_PER_1M_WEIGHTED_CNY, 6) if overage_charged > 0 else 0.0
        new_used = prev_used + weighted_tok
        new_raw = prev_raw + raw_total
        new_overage = prev_overage + overage_charged
        new_wallet = round(max(0.0, prev_wallet - overage_cost), 4)

        conn.execute(
            """
            UPDATE user_subscriptions
            SET used_tokens_cycle = ?,
                raw_tokens_cycle = ?,
                overage_tokens_cycle = ?,
                wallet_balance_cny = ?,
                updated_at = ?
            WHERE username = ?
            """,
            (new_used, new_raw, new_overage, new_wallet, now_str, uname),
        )

        conn.execute(
            """
            INSERT INTO token_usage_ledger (
                username, project_dir, task_type, plan_tier, model_tier,
                provider_id, model_name, prompt_tokens, completion_tokens,
                cached_tokens, thinking_tokens, total_tokens, weight_multiplier, weighted_tokens,
                included_charged_tokens, overage_charged_tokens,
                overage_cost_cny, latency_ms, user_prompt, session_id, engine_type, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uname,
                project_dir or "",
                task_type or "general",
                plan_tier,
                m_tier,
                provider_id or "",
                model_name or "",
                p_tok,
                c_tok,
                cached_tok,
                think_tok,
                raw_total,
                weight_mult,
                weighted_tok,
                included_charged,
                overage_charged,
                overage_cost,
                int(latency_ms or 0),
                clean_prompt,
                clean_sid,
                clean_engine,
                now_str,
            ),
        )

        if overage_cost > 0:
            conn.execute(
                """
                INSERT INTO billing_transactions (
                    id, username, tx_type, amount_cny, currency, status,
                    payment_channel, external_ref, note, created_at
                ) VALUES (?, ?, 'overage_charge', ?, 'CNY', 'completed', 'wallet', '', ?, ?)
                """,
                (
                    f"TX-{uuid.uuid4().hex[:12].upper()}",
                    uname,
                    -round(overage_cost, 4),
                    f"超额调用计费 ({model_name} ×{weight_mult}, +{overage_charged:,} 等效 tokens)",
                    now_str,
                ),
            )

        updated_row = conn.execute(
            "SELECT * FROM user_subscriptions WHERE username = ?",
            (uname,),
        ).fetchone()

    return {
        "recorded": True,
        "prompt_tokens": p_tok,
        "completion_tokens": c_tok,
        "cached_tokens": cached_tok,
        "thinking_tokens": think_tok,
        "total_tokens": raw_total,
        "total_tokens_display": format_token_count(raw_total),
        "weight_multiplier": weight_mult,
        "weighted_tokens": weighted_tok,
        "weighted_tokens_display": format_token_count(weighted_tok),
        "included_charged_tokens": included_charged,
        "overage_charged_tokens": overage_charged,
        "overage_cost_cny": overage_cost,
        "latency_ms": int(latency_ms or 0),
        "engine_type": clean_engine,
        "session_id": clean_sid,
        "subscription": _row_to_sub_dict(updated_row),
    }


def change_subscription_plan(
    username: str,
    plan_tier: str,
    billing_cycle: str = "monthly",
    payment_channel: str = "manual_admin",
    external_ref: str = "",
    note: str = "",
    reset_cycle_usage: bool = False,
    role: str = "user",
) -> Dict[str, Any]:
    uname = (username or "").strip().lower()
    tier = str(plan_tier or "standard").strip().lower()
    if tier not in PLAN_CATALOG:
        return {"success": False, "error": f"不支持的订阅套餐：{plan_tier}（仅支持 standard / pro）"}

    cycle = "yearly" if str(billing_cycle).strip().lower() == "yearly" else "monthly"
    plan = PLAN_CATALOG[tier]
    price_cny = plan["yearly_price_cny"] if cycle == "yearly" else plan["monthly_price_cny"]

    get_or_create_subscription(uname, role=role)
    now_str = _now_iso()
    cycle_start, cycle_end = _cycle_bounds(cycle)

    with db_session() as conn:
        if reset_cycle_usage:
            conn.execute(
                """
                UPDATE user_subscriptions
                SET plan_tier = ?,
                    status = 'active',
                    paid_activated = 1,
                    billing_cycle = ?,
                    used_tokens_cycle = 0,
                    raw_tokens_cycle = 0,
                    overage_tokens_cycle = 0,
                    cycle_start = ?,
                    cycle_end = ?,
                    updated_at = ?
                WHERE username = ?
                """,
                (tier, cycle, cycle_start, cycle_end, now_str, uname),
            )
        else:
            conn.execute(
                """
                UPDATE user_subscriptions
                SET plan_tier = ?,
                    status = 'active',
                    paid_activated = 1,
                    billing_cycle = ?,
                    cycle_start = ?,
                    cycle_end = ?,
                    updated_at = ?
                WHERE username = ?
                """,
                (tier, cycle, cycle_start, cycle_end, now_str, uname),
            )

        tx_id = f"SUB-{uuid.uuid4().hex[:12].upper()}"
        conn.execute(
            """
            INSERT INTO billing_transactions (
                id, username, tx_type, amount_cny, currency, status,
                payment_channel, external_ref, note, created_at
            ) VALUES (?, ?, 'subscription', ?, 'CNY', 'completed', ?, ?, ?, ?)
            """,
            (
                tx_id,
                uname,
                price_cny,
                payment_channel or "manual_admin",
                external_ref or "",
                note or f"开通/切换 {plan['name']} ({'年付' if cycle == 'yearly' else '月付'})",
                now_str,
            ),
        )
        row = conn.execute(
            "SELECT * FROM user_subscriptions WHERE username = ?",
            (uname,),
        ).fetchone()

    return {
        "success": True,
        "transaction_id": tx_id,
        "message": f"已将账号 `{uname}` 订阅激活为 {plan['name']}（含 1 Billion 标准等效 Token + 天博每月 5 次免费打板）",
        "subscription": _row_to_sub_dict(row),
    }


def recharge_wallet(
    username: str,
    amount_cny: float,
    payment_channel: str = "manual_admin",
    external_ref: str = "",
    note: str = "",
    role: str = "user",
) -> Dict[str, Any]:
    uname = (username or "").strip().lower()
    amt = round(float(amount_cny or 0.0), 2)
    if amt <= 0 or amt > 100_000:
        return {"success": False, "error": "充值金额必须在 ¥0.01 ~ ¥100,000 之间"}

    get_or_create_subscription(uname, role=role)
    now_str = _now_iso()

    with db_session() as conn:
        conn.execute(
            """
            UPDATE user_subscriptions
            SET wallet_balance_cny = ROUND(wallet_balance_cny + ?, 4),
                overage_enabled = 1,
                updated_at = ?
            WHERE username = ?
            """,
            (amt, now_str, uname),
        )
        tx_id = f"TOP-{uuid.uuid4().hex[:12].upper()}"
        conn.execute(
            """
            INSERT INTO billing_transactions (
                id, username, tx_type, amount_cny, currency, status,
                payment_channel, external_ref, note, created_at
            ) VALUES (?, ?, 'recharge', ?, 'CNY', 'completed', ?, ?, ?, ?)
            """,
            (
                tx_id,
                uname,
                amt,
                payment_channel or "manual_admin",
                external_ref or "",
                note or f"超额 Token 计费钱包充值 ¥{amt:.2f}",
                now_str,
            ),
        )
        row = conn.execute(
            "SELECT * FROM user_subscriptions WHERE username = ?",
            (uname,),
        ).fetchone()

    return {
        "success": True,
        "transaction_id": tx_id,
        "message": f"已成功充值 ¥{amt:.2f} 至超额计费钱包",
        "subscription": _row_to_sub_dict(row),
    }


def update_subscription_preferences(
    username: str,
    overage_enabled: Optional[bool] = None,
    preferred_model_id: Optional[str] = None,
    role: str = "user",
) -> Dict[str, Any]:
    uname = (username or "").strip().lower()
    get_or_create_subscription(uname, role=role)
    now_str = _now_iso()

    with db_session() as conn:
        if overage_enabled is not None:
            conn.execute(
                "UPDATE user_subscriptions SET overage_enabled = ?, updated_at = ? WHERE username = ?",
                (1 if overage_enabled else 0, now_str, uname),
            )
        if preferred_model_id is not None:
            conn.execute(
                "UPDATE user_subscriptions SET preferred_model_id = ?, updated_at = ? WHERE username = ?",
                (str(preferred_model_id).strip(), now_str, uname),
            )
        row = conn.execute(
            "SELECT * FROM user_subscriptions WHERE username = ?",
            (uname,),
        ).fetchone()
    return {"success": True, "subscription": _row_to_sub_dict(row)}


def get_account_billing_overview(username: str, role: str = "user", limit: int = 30) -> Dict[str, Any]:
    uname = (username or "admin").strip().lower()
    sub = get_or_create_subscription(uname, role=role)

    with db_session() as conn:
        ledger_rows = conn.execute(
            """
            SELECT * FROM token_usage_ledger
            WHERE username = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (uname, max(1, min(200, int(limit or 30)))),
        ).fetchall()

        tx_rows = conn.execute(
            """
            SELECT * FROM billing_transactions
            WHERE username = ?
            ORDER BY created_at DESC
            LIMIT 30
            """,
            (uname,),
        ).fetchall()

        model_stats_rows = conn.execute(
            """
            SELECT model_name, model_tier,
                   COUNT(*) AS calls,
                   SUM(total_tokens) AS raw_tokens,
                   SUM(weighted_tokens) AS weighted_tokens,
                   SUM(overage_cost_cny) AS overage_cost_cny
            FROM token_usage_ledger
            WHERE username = ?
            GROUP BY model_name, model_tier
            ORDER BY weighted_tokens DESC
            """,
            (uname,),
        ).fetchall()

    is_admin = (role == "admin")
    recent_usage_out = []
    for r in ledger_rows:
        item = dict(r)
        if not is_admin:
            item["model_name"] = "专业版引擎" if item.get("model_tier") == "pro" else "标准版引擎"
            item["provider_id"] = ""
        recent_usage_out.append(item)

    recent_tx_out = []
    for r in tx_rows:
        item = dict(r)
        if not is_admin and item.get("tx_type") == "overage_charge":
            item["note"] = "超额 Token 计费"
        recent_tx_out.append(item)

    sub_out = dict(sub)
    if not is_admin:
        sub_out.pop("phone_number", None)
        sub_out["preferred_model_id"] = ""

    return {
        "success": True,
        "subscription": sub_out,
        "plans": list(PLAN_CATALOG.values()),
        "model_weights": list_model_weights() if is_admin else [],
        "model_breakdown": [
            {
                "model_name": (r["model_name"] if is_admin else ("专业版引擎" if r["model_tier"] == "pro" else "标准版引擎")),
                "model_tier": r["model_tier"],
                "calls": int(r["calls"] or 0),
                "total_tokens": int(r["raw_tokens"] or 0),
                "weighted_tokens": int(r["weighted_tokens"] or 0),
                "total_tokens_display": format_token_count(int(r["raw_tokens"] or 0)),
                "weighted_tokens_display": format_token_count(int(r["weighted_tokens"] or 0)),
                "overage_cost_cny": round(float(r["overage_cost_cny"] or 0.0), 4),
            }
            for r in model_stats_rows
        ],
        "recent_usage": recent_usage_out,
        "recent_transactions": recent_tx_out,
    }


def list_all_subscriptions_admin() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM user_subscriptions ORDER BY updated_at DESC"
        ).fetchall()
    return [_row_to_sub_dict(r) for r in rows]


def _utc_iso_to_cn_date_time(iso_str: str) -> tuple[str, str]:
    """将 UTC ISO 时间戳转为东八区 (UTC+8) 日期与完整时间字符串。"""
    s = str(iso_str or "").strip()
    if not s:
        return "", ""
    try:
        dt = datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc) + timedelta(hours=8)
        return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return s[:10], s[:19].replace("T", " ")


def _normalize_project_label(project_dir: str) -> str:
    """从工程绝对/相对路径中提取规范工程名，空路径归入 `(未关联工程)`。"""
    p = str(project_dir or "").strip().rstrip("/\\")
    if not p:
        return "(未关联工程)"
    return os.path.basename(p) or p


def admin_get_user_project_usage(username: str, inventory: Dict[str, str]) -> Dict[str, Any]:
    """按账号和完整工程路径汇总全部历史，工作区清单补齐零用量工程。"""
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT COALESCE(project_dir, '') AS project_dir,
                   date(created_at, '+8 hours') AS day,
                   SUM(total_tokens) AS raw,
                   SUM(CASE WHEN weighted_tokens > 0 THEN weighted_tokens ELSE total_tokens END) AS weighted
            FROM token_usage_ledger
            WHERE username = ?
            GROUP BY project_dir, day
            ORDER BY day DESC
            """,
            (username,),
        ).fetchall()

    # 旧账本可能使用相对路径或在目录末尾带分隔符。
    daily_by_path: Dict[str, Dict[str, List[int]]] = {path: {} for path in inventory}
    for row in rows:
        path = str(row["project_dir"]).strip().removeprefix("virtual://")
        if path:
            if path.startswith("workspaces/"):
                path = os.path.join(PLATFORM_ROOT, path)
            path = os.path.normpath(path)
        day_totals = daily_by_path.setdefault(path, {}).setdefault(row["day"], [0, 0])
        day_totals[0] += row["raw"]
        day_totals[1] += row["weighted"]

    projects = []
    unassigned = None
    for path, days in daily_by_path.items():
        usage = {
            "project_dir": path,
            "project_name": inventory.get(path) or _normalize_project_label(path),
            "in_workspace": path in inventory,
            "total_tokens": sum(raw for raw, _ in days.values()),
            "weighted_tokens": sum(weighted for _, weighted in days.values()),
            "daily": [
                {"date": day, "total_tokens": raw, "weighted_tokens": weighted}
                for day, (raw, weighted) in days.items()
            ],
        }
        if path:
            projects.append(usage)
        else:
            unassigned = usage
    projects.sort(key=lambda p: (not p["in_workspace"], -p["total_tokens"], p["project_name"], p["project_dir"]))
    return {"username": username, "projects": projects, "unassigned": unassigned}


def _sql_project_filter(project: str) -> tuple[str, List[Any]]:
    """构造按工程名精确匹配 `project_dir` 末尾目录名或全路径的 SQL 条件。"""
    proj = str(project or "").strip()
    if not proj:
        return "", []
    if proj in ("(未关联工程)", "__none__"):
        return "(project_dir IS NULL OR TRIM(project_dir) = '')", []
    clean = proj.rstrip("/\\")
    return "(project_dir = ? OR project_dir LIKE ? OR project_dir LIKE ?)", [
        clean,
        f"%/{clean}",
        f"%\\{clean}",
    ]


def admin_get_daily_token_usage(
    days: int = 30,
    username: str = "",
    project: str = "",
) -> Dict[str, Any]:
    """超级管理员统计：按东八区自然日汇总每用户/每工程每日 Token 消耗，以及每工程历史累计消耗与排行。"""
    eff_days = max(1, min(int(days or 30), 365))
    uname = (username or "").strip().lower()
    proj_filter = (project or "").strip()
    now_cn = datetime.now(timezone.utc) + timedelta(hours=8)
    today_cn = now_cn.strftime("%Y-%m-%d")
    cutoff_cn = (now_cn - timedelta(days=eff_days - 1)).strftime("%Y-%m-%d")
    cutoff_utc = (datetime.now(timezone.utc) - timedelta(days=eff_days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    where_period_parts = ["created_at >= ?"]
    period_params: List[Any] = [cutoff_utc]
    where_all_parts: List[str] = []
    all_params: List[Any] = []

    if uname:
        where_period_parts.append("username = ?")
        period_params.append(uname)
        where_all_parts.append("username = ?")
        all_params.append(uname)

    proj_sql, proj_params = _sql_project_filter(proj_filter)
    if proj_sql:
        where_period_parts.append(proj_sql)
        period_params.extend(proj_params)
        where_all_parts.append(proj_sql)
        all_params.extend(proj_params)

    where_period_sql = " AND ".join(where_period_parts)
    where_all_sql = ("WHERE " + " AND ".join(where_all_parts)) if where_all_parts else ""

    with db_session() as conn:
        daily_raw = conn.execute(
            f"""
            SELECT
                date(created_at, '+8 hours') AS day_cn,
                username,
                MAX(plan_tier) AS plan_tier,
                COUNT(*) AS requests,
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(thinking_tokens), 0) AS thinking_tokens,
                COALESCE(SUM(total_tokens), 0) AS total_tokens,
                COALESCE(SUM(CASE WHEN weighted_tokens > 0 THEN weighted_tokens ELSE total_tokens END), 0) AS weighted_tokens,
                COALESCE(SUM(overage_cost_cny), 0.0) AS overage_cost_cny
            FROM token_usage_ledger
            WHERE {where_period_sql}
            GROUP BY day_cn, username
            ORDER BY day_cn DESC, weighted_tokens DESC, username ASC
            """,
            tuple(period_params),
        ).fetchall()

        user_totals_raw = conn.execute(
            f"""
            SELECT
                username,
                MAX(plan_tier) AS plan_tier,
                COUNT(*) AS requests,
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(thinking_tokens), 0) AS thinking_tokens,
                COALESCE(SUM(total_tokens), 0) AS total_tokens,
                COALESCE(SUM(CASE WHEN weighted_tokens > 0 THEN weighted_tokens ELSE total_tokens END), 0) AS weighted_tokens,
                COALESCE(SUM(overage_cost_cny), 0.0) AS overage_cost_cny,
                MAX(created_at) AS last_active_at
            FROM token_usage_ledger
            WHERE {where_period_sql}
            GROUP BY username
            ORDER BY weighted_tokens DESC
            """,
            tuple(period_params),
        ).fetchall()

        # 按工程与自然日拉取全量账本汇总（用于精确计算各工程每日消耗、截至当日累计消耗与历史总累计消耗）
        proj_day_all_raw = conn.execute(
            f"""
            SELECT
                date(created_at, '+8 hours') AS day_cn,
                COALESCE(project_dir, '') AS project_dir,
                GROUP_CONCAT(DISTINCT username) AS users_csv,
                COUNT(*) AS requests,
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(thinking_tokens), 0) AS thinking_tokens,
                COALESCE(SUM(total_tokens), 0) AS total_tokens,
                COALESCE(SUM(CASE WHEN weighted_tokens > 0 THEN weighted_tokens ELSE total_tokens END), 0) AS weighted_tokens,
                COALESCE(SUM(overage_cost_cny), 0.0) AS overage_cost_cny,
                MIN(created_at) AS first_active_at,
                MAX(created_at) AS last_active_at
            FROM token_usage_ledger
            {where_all_sql}
            GROUP BY day_cn, COALESCE(project_dir, '')
            ORDER BY day_cn ASC
            """,
            tuple(all_params),
        ).fetchall()

        all_users_raw = conn.execute(
            "SELECT DISTINCT username FROM token_usage_ledger ORDER BY username ASC"
        ).fetchall()

        all_projects_raw = conn.execute(
            "SELECT DISTINCT COALESCE(project_dir, '') AS project_dir FROM token_usage_ledger"
        ).fetchall()

    daily_rows: List[Dict[str, Any]] = []
    today_raw_tok = 0
    today_weighted_tok = 0
    today_reqs = 0
    period_raw_tok = 0
    period_weighted_tok = 0
    period_reqs = 0
    period_overage = 0.0

    for r in daily_raw:
        raw_t = int(r["total_tokens"] or 0)
        w_t = int(r["weighted_tokens"] or 0)
        reqs = int(r["requests"] or 0)
        cost = round(float(r["overage_cost_cny"] or 0.0), 4)
        period_raw_tok += raw_t
        period_weighted_tok += w_t
        period_reqs += reqs
        period_overage += cost
        if str(r["day_cn"] or "") == today_cn:
            today_raw_tok += raw_t
            today_weighted_tok += w_t
            today_reqs += reqs
        daily_rows.append(
            {
                "date": str(r["day_cn"] or ""),
                "username": str(r["username"] or ""),
                "plan_tier": str(r["plan_tier"] or "standard"),
                "requests": reqs,
                "prompt_tokens": int(r["prompt_tokens"] or 0),
                "completion_tokens": int(r["completion_tokens"] or 0),
                "cached_tokens": int(r["cached_tokens"] or 0),
                "thinking_tokens": int(r["thinking_tokens"] or 0),
                "total_tokens": raw_t,
                "total_tokens_display": format_token_count(raw_t),
                "weighted_tokens": w_t,
                "weighted_tokens_display": format_token_count(w_t),
                "overage_cost_cny": cost,
            }
        )

    user_totals: List[Dict[str, Any]] = []
    for u in user_totals_raw:
        raw_t = int(u["total_tokens"] or 0)
        w_t = int(u["weighted_tokens"] or 0)
        _, last_cn = _utc_iso_to_cn_date_time(str(u["last_active_at"] or ""))
        user_totals.append(
            {
                "username": str(u["username"] or ""),
                "plan_tier": str(u["plan_tier"] or "standard"),
                "requests": int(u["requests"] or 0),
                "prompt_tokens": int(u["prompt_tokens"] or 0),
                "completion_tokens": int(u["completion_tokens"] or 0),
                "cached_tokens": int(u["cached_tokens"] or 0),
                "thinking_tokens": int(u["thinking_tokens"] or 0),
                "total_tokens": raw_t,
                "total_tokens_display": format_token_count(raw_t),
                "weighted_tokens": w_t,
                "weighted_tokens_display": format_token_count(w_t),
                "overage_cost_cny": round(float(u["overage_cost_cny"] or 0.0), 4),
                "last_active_at": last_cn,
            }
        )

    # 聚合每个工程的每日消耗与历史累计消耗
    proj_day_merged: Dict[tuple[str, str], Dict[str, Any]] = {}
    proj_agg: Dict[str, Dict[str, Any]] = {}
    all_time_reqs = 0
    all_time_raw_tok = 0
    all_time_weighted_tok = 0
    all_time_overage = 0.0

    for r in proj_day_all_raw:
        day_cn = str(r["day_cn"] or "")
        pdir = str(r["project_dir"] or "").strip()
        pname = _normalize_project_label(pdir)
        users_set = {u.strip() for u in str(r["users_csv"] or "").split(",") if u.strip()}
        reqs = int(r["requests"] or 0)
        p_t = int(r["prompt_tokens"] or 0)
        c_t = int(r["completion_tokens"] or 0)
        ca_t = int(r["cached_tokens"] or 0)
        th_t = int(r["thinking_tokens"] or 0)
        raw_t = int(r["total_tokens"] or 0)
        w_t = int(r["weighted_tokens"] or 0)
        cost = float(r["overage_cost_cny"] or 0.0)
        first_at = str(r["first_active_at"] or "")
        last_at = str(r["last_active_at"] or "")

        all_time_reqs += reqs
        all_time_raw_tok += raw_t
        all_time_weighted_tok += w_t
        all_time_overage += cost

        dk = (day_cn, pname)
        if dk not in proj_day_merged:
            proj_day_merged[dk] = {
                "date": day_cn,
                "project_name": pname,
                "project_dir": pdir,
                "users_set": set(users_set),
                "requests": reqs,
                "prompt_tokens": p_t,
                "completion_tokens": c_t,
                "cached_tokens": ca_t,
                "thinking_tokens": th_t,
                "total_tokens": raw_t,
                "weighted_tokens": w_t,
                "overage_cost_cny": cost,
            }
        else:
            drec = proj_day_merged[dk]
            if not drec["project_dir"] and pdir:
                drec["project_dir"] = pdir
            drec["users_set"].update(users_set)
            drec["requests"] += reqs
            drec["prompt_tokens"] += p_t
            drec["completion_tokens"] += c_t
            drec["cached_tokens"] += ca_t
            drec["thinking_tokens"] += th_t
            drec["total_tokens"] += raw_t
            drec["weighted_tokens"] += w_t
            drec["overage_cost_cny"] += cost

        if pname not in proj_agg:
            proj_agg[pname] = {
                "project_name": pname,
                "project_dir": pdir,
                "users_set": set(users_set),
                "days_set": {day_cn} if day_cn else set(),
                "period_active": False,
                "today_requests": 0,
                "today_total_tokens": 0,
                "today_weighted_tokens": 0,
                "period_requests": 0,
                "period_total_tokens": 0,
                "period_weighted_tokens": 0,
                "cumulative_requests": 0,
                "cumulative_prompt_tokens": 0,
                "cumulative_completion_tokens": 0,
                "cumulative_cached_tokens": 0,
                "cumulative_thinking_tokens": 0,
                "cumulative_total_tokens": 0,
                "cumulative_weighted_tokens": 0,
                "cumulative_overage_cny": 0.0,
                "first_active_raw": first_at,
                "last_active_raw": last_at,
            }
        pa = proj_agg[pname]
        if not pa["project_dir"] and pdir:
            pa["project_dir"] = pdir
        pa["users_set"].update(users_set)
        if day_cn:
            pa["days_set"].add(day_cn)
        pa["cumulative_requests"] += reqs
        pa["cumulative_prompt_tokens"] += p_t
        pa["cumulative_completion_tokens"] += c_t
        pa["cumulative_cached_tokens"] += ca_t
        pa["cumulative_thinking_tokens"] += th_t
        pa["cumulative_total_tokens"] += raw_t
        pa["cumulative_weighted_tokens"] += w_t
        pa["cumulative_overage_cny"] += cost
        if first_at and (not pa["first_active_raw"] or first_at < pa["first_active_raw"]):
            pa["first_active_raw"] = first_at
        if last_at and (not pa["last_active_raw"] or last_at > pa["last_active_raw"]):
            pa["last_active_raw"] = last_at
        if day_cn == today_cn:
            pa["today_requests"] += reqs
            pa["today_total_tokens"] += raw_t
            pa["today_weighted_tokens"] += w_t
        if day_cn >= cutoff_cn:
            pa["period_active"] = True
            pa["period_requests"] += reqs
            pa["period_total_tokens"] += raw_t
            pa["period_weighted_tokens"] += w_t

    # 按时间正序计算每个工程截至每一天的累计消耗 (running cumulative)，再筛选当前周期倒序输出
    running_by_proj: Dict[str, tuple[int, int]] = {}
    project_daily_rows: List[Dict[str, Any]] = []
    for (day_cn, pname) in sorted(proj_day_merged.keys(), key=lambda x: (x[0], x[1])):
        drec = proj_day_merged[(day_cn, pname)]
        prev_raw, prev_w = running_by_proj.get(pname, (0, 0))
        run_raw = prev_raw + drec["total_tokens"]
        run_w = prev_w + drec["weighted_tokens"]
        running_by_proj[pname] = (run_raw, run_w)

        if day_cn >= cutoff_cn:
            pa = proj_agg[pname]
            project_daily_rows.append(
                {
                    "date": day_cn,
                    "project_name": pname,
                    "project_dir": drec["project_dir"],
                    "users": sorted(drec["users_set"]),
                    "requests": drec["requests"],
                    "prompt_tokens": drec["prompt_tokens"],
                    "completion_tokens": drec["completion_tokens"],
                    "cached_tokens": drec["cached_tokens"],
                    "thinking_tokens": drec["thinking_tokens"],
                    "total_tokens": drec["total_tokens"],
                    "total_tokens_display": format_token_count(drec["total_tokens"]),
                    "weighted_tokens": drec["weighted_tokens"],
                    "weighted_tokens_display": format_token_count(drec["weighted_tokens"]),
                    "overage_cost_cny": round(drec["overage_cost_cny"], 4),
                    "running_total_tokens": run_raw,
                    "running_total_tokens_display": format_token_count(run_raw),
                    "running_weighted_tokens": run_w,
                    "running_weighted_tokens_display": format_token_count(run_w),
                    "project_cumulative_total_tokens": pa["cumulative_total_tokens"],
                    "project_cumulative_total_tokens_display": format_token_count(pa["cumulative_total_tokens"]),
                    "project_cumulative_weighted_tokens": pa["cumulative_weighted_tokens"],
                    "project_cumulative_weighted_tokens_display": format_token_count(pa["cumulative_weighted_tokens"]),
                }
            )
    project_daily_rows.sort(key=lambda x: (x["date"], x["weighted_tokens"], x["project_name"]), reverse=True)

    project_totals: List[Dict[str, Any]] = []
    for pa in proj_agg.values():
        _, first_cn = _utc_iso_to_cn_date_time(pa["first_active_raw"])
        _, last_cn = _utc_iso_to_cn_date_time(pa["last_active_raw"])
        users_sorted = sorted(pa["users_set"])
        project_totals.append(
            {
                "project_name": pa["project_name"],
                "project_dir": pa["project_dir"],
                "users": users_sorted,
                "user_count": len(users_sorted),
                "active_days": len(pa["days_set"]),
                "today_requests": pa["today_requests"],
                "today_total_tokens": pa["today_total_tokens"],
                "today_total_tokens_display": format_token_count(pa["today_total_tokens"]),
                "today_weighted_tokens": pa["today_weighted_tokens"],
                "today_weighted_tokens_display": format_token_count(pa["today_weighted_tokens"]),
                "period_requests": pa["period_requests"],
                "period_total_tokens": pa["period_total_tokens"],
                "period_total_tokens_display": format_token_count(pa["period_total_tokens"]),
                "period_weighted_tokens": pa["period_weighted_tokens"],
                "period_weighted_tokens_display": format_token_count(pa["period_weighted_tokens"]),
                "cumulative_requests": pa["cumulative_requests"],
                "cumulative_prompt_tokens": pa["cumulative_prompt_tokens"],
                "cumulative_completion_tokens": pa["cumulative_completion_tokens"],
                "cumulative_cached_tokens": pa["cumulative_cached_tokens"],
                "cumulative_thinking_tokens": pa["cumulative_thinking_tokens"],
                "cumulative_total_tokens": pa["cumulative_total_tokens"],
                "cumulative_total_tokens_display": format_token_count(pa["cumulative_total_tokens"]),
                "cumulative_weighted_tokens": pa["cumulative_weighted_tokens"],
                "cumulative_weighted_tokens_display": format_token_count(pa["cumulative_weighted_tokens"]),
                "cumulative_overage_cny": round(pa["cumulative_overage_cny"], 4),
                "first_active_at": first_cn,
                "last_active_at": last_cn,
            }
        )
    project_totals.sort(key=lambda x: (x["cumulative_weighted_tokens"], x["cumulative_total_tokens"]), reverse=True)

    all_project_names = sorted(
        {_normalize_project_label(str(r["project_dir"] or "")) for r in all_projects_raw},
        key=lambda s: (s == "(未关联工程)", s.lower()),
    )

    return {
        "days": eff_days,
        "today_date": today_cn,
        "summary": {
            "today_date": today_cn,
            "today_requests": today_reqs,
            "today_raw_tokens": today_raw_tok,
            "today_raw_tokens_display": format_token_count(today_raw_tok),
            "today_weighted_tokens": today_weighted_tok,
            "today_weighted_tokens_display": format_token_count(today_weighted_tok),
            "period_requests": period_reqs,
            "period_raw_tokens": period_raw_tok,
            "period_raw_tokens_display": format_token_count(period_raw_tok),
            "period_weighted_tokens": period_weighted_tok,
            "period_weighted_tokens_display": format_token_count(period_weighted_tok),
            "period_overage_cny": round(period_overage, 4),
            "active_users": len(user_totals),
            "active_projects": sum(1 for pa in proj_agg.values() if pa["period_active"]),
            "total_projects": len(project_totals),
            "all_time_requests": all_time_reqs,
            "all_time_raw_tokens": all_time_raw_tok,
            "all_time_raw_tokens_display": format_token_count(all_time_raw_tok),
            "all_time_weighted_tokens": all_time_weighted_tok,
            "all_time_weighted_tokens_display": format_token_count(all_time_weighted_tok),
            "all_time_overage_cny": round(all_time_overage, 4),
        },
        "daily_rows": daily_rows,
        "user_totals": user_totals,
        "project_daily_rows": project_daily_rows,
        "project_totals": project_totals,
        "users": [str(r["username"]) for r in all_users_raw if r["username"]],
        "projects": all_project_names,
    }


def admin_list_token_usage_logs(
    limit: int = 100,
    offset: int = 0,
    username: str = "",
    date_str: str = "",
    query: str = "",
    project: str = "",
) -> Dict[str, Any]:
    """超级管理员查询每一次模型/CLI 请求的完整消耗明细与用户提问原文（支持按用户/工程/日期/关键词过滤）。"""
    lim = max(1, min(int(limit or 100), 500))
    off = max(0, int(offset or 0))
    uname = (username or "").strip().lower()
    day_f = (date_str or "").strip()
    q = (query or "").strip()
    proj_f = (project or "").strip()

    where_parts: List[str] = []
    params: List[Any] = []
    if uname:
        where_parts.append("username = ?")
        params.append(uname)
    if day_f:
        where_parts.append("date(created_at, '+8 hours') = ?")
        params.append(day_f)
    proj_sql, proj_params = _sql_project_filter(proj_f)
    if proj_sql:
        where_parts.append(proj_sql)
        params.extend(proj_params)
    if q:
        like_pat = f"%{q}%"
        where_parts.append("(user_prompt LIKE ? OR username LIKE ? OR model_name LIKE ? OR project_dir LIKE ? OR engine_type LIKE ?)")
        params.extend([like_pat, like_pat, like_pat, like_pat, like_pat])

    where_sql = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""

    with db_session() as conn:
        total_cnt = int(
            conn.execute(f"SELECT COUNT(*) AS c FROM token_usage_ledger {where_sql}", tuple(params)).fetchone()["c"]
        )
        rows = conn.execute(
            f"""
            SELECT * FROM token_usage_ledger
            {where_sql}
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, lim, off),
        ).fetchall()

    items: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        raw_t = int(d.get("total_tokens") or 0)
        w_t = int(d.get("weighted_tokens") or raw_t)
        date_cn, time_cn = _utc_iso_to_cn_date_time(str(d.get("created_at") or ""))
        pdir = str(d.get("project_dir") or "")
        pname = os.path.basename(pdir.rstrip("/\\")) if pdir else ""
        items.append(
            {
                "id": int(d["id"]),
                "username": str(d.get("username") or ""),
                "plan_tier": str(d.get("plan_tier") or "standard"),
                "model_tier": str(d.get("model_tier") or "standard"),
                "engine_type": str(d.get("engine_type") or d.get("provider_id") or ""),
                "provider_id": str(d.get("provider_id") or ""),
                "model_name": str(d.get("model_name") or ""),
                "task_type": str(d.get("task_type") or ""),
                "project_dir": pdir,
                "project_name": pname,
                "user_prompt": str(d.get("user_prompt") or ""),
                "session_id": str(d.get("session_id") or ""),
                "prompt_tokens": int(d.get("prompt_tokens") or 0),
                "completion_tokens": int(d.get("completion_tokens") or 0),
                "cached_tokens": int(d.get("cached_tokens") or 0),
                "thinking_tokens": int(d.get("thinking_tokens") or 0),
                "total_tokens": raw_t,
                "total_tokens_display": format_token_count(raw_t),
                "weight_multiplier": float(d.get("weight_multiplier") or 1.0),
                "weighted_tokens": w_t,
                "weighted_tokens_display": format_token_count(w_t),
                "overage_cost_cny": round(float(d.get("overage_cost_cny") or 0.0), 4),
                "latency_ms": int(d.get("latency_ms") or 0),
                "created_at": str(d.get("created_at") or ""),
                "date_cn": date_cn,
                "time_cn": time_cn,
            }
        )

    return {
        "total_count": total_cnt,
        "limit": lim,
        "offset": off,
        "items": items,
    }


class PaymentGatewayAdapter:
    """标准第三方支付适配器（预留微信支付 / 支付宝 / Stripe 统一下单与 Webhook 签名校验）"""

    SUPPORTED_CHANNELS = ("wechat_pay", "alipay", "stripe", "manual_admin")

    @staticmethod
    def verify_webhook_signature(raw_body: bytes, provided_sig: str) -> bool:
        secret = os.environ.get("TURBOPCB_PAYMENT_WEBHOOK_SECRET", "").strip()
        if not secret:
            return False
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, (provided_sig or "").strip())

    @classmethod
    def create_checkout_intent(
        cls,
        username: str,
        intent_type: str,
        channel: str,
        plan_tier: str = "pro",
        billing_cycle: str = "monthly",
        amount_cny: float = 0.0,
    ) -> Dict[str, Any]:
        ch = channel if channel in cls.SUPPORTED_CHANNELS else "wechat_pay"
        if intent_type == "subscription":
            plan = PLAN_CATALOG.get(plan_tier, PLAN_CATALOG["standard"])
            amount = plan["yearly_price_cny"] if billing_cycle == "yearly" else plan["monthly_price_cny"]
        else:
            amount = round(max(1.0, float(amount_cny or 50.0)), 2)

        order_no = f"PAY-{int(time.time())}-{uuid.uuid4().hex[:8].upper()}"
        return {
            "success": True,
            "order_no": order_no,
            "username": username,
            "intent_type": intent_type,
            "channel": ch,
            "amount_cny": amount,
            "currency": "CNY",
            "mode": "sandbox_adapter" if not os.environ.get("TURBOPCB_PAYMENT_MERCHANT_ID") else "live",
            "webhook_endpoint": "/api/billing/webhook/payment",
            "message": (
                "已生成支付单据（当前为标准适配器沙箱模式，可直接确认模拟支付或由管理员开通；"
                "生产环境配置 TURBOPCB_PAYMENT_MERCHANT_ID 与回调密钥即可无缝切换真实微信/支付宝/Stripe）。"
            ),
        }
