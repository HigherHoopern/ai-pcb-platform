#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 持久化数据访问层 (渐进式生产架构：SQLite WAL 开箱即用 + PostgreSQL 迁移兼容层)

统一管理以下商业化与工程核心数据表：
  1. user_subscriptions  — 账号订阅等级 (standard/pro)、已付费激活标志、唯一手机号绑定、1B 加权等效 Token 额度与超额钱包
  2. model_weights       — 分模型 Token 加权系数与缓存折扣表（管理员可动态调整，防海外模型成本倒挂）
  3. token_usage_ledger  — 不可篡改账本（同时记录原始 prompt/completion/cached tokens 与加权等效 weighted_tokens）
  4. billing_transactions — 订阅续费、钱包充值、超额扣费与支付渠道 Webhook 流水
  5. tianbo_fab_orders   — 天博科技每月 5 次免费打板订单、超规补差价明细、审单状态与物流单号
  6. eda_bridge_sessions — 嘉立创 EDA CLI (V4.1.60+) / Run API Gateway (V3.x) / 云端回退执行审计记录
"""

import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Dict, Any, Iterator, Optional

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB_PATH = os.path.join(PLATFORM_ROOT, "config", "turbopcb.db")

_INIT_LOCK = threading.Lock()
_INITIALIZED_PATHS: set[str] = set()

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS user_subscriptions (
    username TEXT PRIMARY KEY,
    plan_tier TEXT NOT NULL DEFAULT 'standard',
    status TEXT NOT NULL DEFAULT 'active',
    billing_cycle TEXT NOT NULL DEFAULT 'monthly',
    paid_activated INTEGER NOT NULL DEFAULT 1,
    phone_number TEXT NOT NULL DEFAULT '',
    included_tokens INTEGER NOT NULL DEFAULT 1000000000,
    bonus_tokens INTEGER NOT NULL DEFAULT 0,
    used_tokens_cycle INTEGER NOT NULL DEFAULT 0,
    raw_tokens_cycle INTEGER NOT NULL DEFAULT 0,
    overage_tokens_cycle INTEGER NOT NULL DEFAULT 0,
    overage_enabled INTEGER NOT NULL DEFAULT 1,
    wallet_balance_cny REAL NOT NULL DEFAULT 0.0,
    cycle_start TEXT NOT NULL,
    cycle_end TEXT NOT NULL,
    preferred_model_id TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_weights (
    model_id TEXT PRIMARY KEY,
    model_tier TEXT NOT NULL DEFAULT 'standard',
    weight_multiplier REAL NOT NULL DEFAULT 1.0,
    cache_discount REAL NOT NULL DEFAULT 0.2,
    overage_rate_per_1m_cny REAL NOT NULL DEFAULT 8.0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS token_usage_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    project_dir TEXT NOT NULL DEFAULT '',
    task_type TEXT NOT NULL DEFAULT 'general',
    plan_tier TEXT NOT NULL DEFAULT 'standard',
    model_tier TEXT NOT NULL DEFAULT 'standard',
    provider_id TEXT NOT NULL DEFAULT '',
    model_name TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    thinking_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    weight_multiplier REAL NOT NULL DEFAULT 1.0,
    weighted_tokens INTEGER NOT NULL DEFAULT 0,
    included_charged_tokens INTEGER NOT NULL DEFAULT 0,
    overage_charged_tokens INTEGER NOT NULL DEFAULT 0,
    overage_cost_cny REAL NOT NULL DEFAULT 0.0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    user_prompt TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    engine_type TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ledger_user_time
    ON token_usage_ledger (username, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ledger_created_user
    ON token_usage_ledger (created_at DESC, username);

CREATE TABLE IF NOT EXISTS billing_transactions (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    tx_type TEXT NOT NULL,
    amount_cny REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'CNY',
    status TEXT NOT NULL DEFAULT 'completed',
    payment_channel TEXT NOT NULL DEFAULT 'manual_admin',
    external_ref TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tx_user_time
    ON billing_transactions (username, created_at DESC);

CREATE TABLE IF NOT EXISTS tianbo_fab_orders (
    order_id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    billing_month TEXT NOT NULL,
    project_name TEXT NOT NULL,
    project_dir TEXT NOT NULL,
    layers INTEGER NOT NULL DEFAULT 2,
    width_mm REAL NOT NULL DEFAULT 60.0,
    height_mm REAL NOT NULL DEFAULT 40.0,
    thickness_mm REAL NOT NULL DEFAULT 1.6,
    copper_oz TEXT NOT NULL DEFAULT '1oz',
    solder_mask TEXT NOT NULL DEFAULT 'Green',
    surface_finish TEXT NOT NULL DEFAULT 'ENIG',
    quantity INTEGER NOT NULL DEFAULT 5,
    is_free_quota INTEGER NOT NULL DEFAULT 1,
    price_cny REAL NOT NULL DEFAULT 0.0,
    surcharge_cny REAL NOT NULL DEFAULT 0.0,
    surcharge_breakdown_json TEXT NOT NULL DEFAULT '[]',
    quote_mode TEXT NOT NULL DEFAULT 'free_instant',
    gerber_path TEXT NOT NULL DEFAULT '',
    bom_path TEXT NOT NULL DEFAULT '',
    cpl_path TEXT NOT NULL DEFAULT '',
    drc_violations INTEGER NOT NULL DEFAULT 0,
    drc_unconnected INTEGER NOT NULL DEFAULT 0,
    shipping_contact TEXT NOT NULL DEFAULT '',
    shipping_phone TEXT NOT NULL DEFAULT '',
    shipping_address TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'submitted',
    tracking_number TEXT NOT NULL DEFAULT '',
    external_erp_id TEXT NOT NULL DEFAULT '',
    review_comment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fab_user_month
    ON tianbo_fab_orders (username, billing_month);

CREATE TABLE IF NOT EXISTS tier_model_configs (
    plan_tier TEXT PRIMARY KEY,
    provider_name TEXT NOT NULL DEFAULT '',
    api_protocol TEXT NOT NULL DEFAULT 'openai',
    base_url TEXT NOT NULL DEFAULT '',
    api_key TEXT NOT NULL DEFAULT '',
    model_name TEXT NOT NULL DEFAULT '',
    fallback_base_url TEXT NOT NULL DEFAULT '',
    fallback_api_key TEXT NOT NULL DEFAULT '',
    fallback_model_name TEXT NOT NULL DEFAULT '',
    weight_multiplier REAL NOT NULL DEFAULT 1.0,
    cache_discount REAL NOT NULL DEFAULT 0.2,
    temperature REAL NOT NULL DEFAULT 0.2,
    max_tokens INTEGER NOT NULL DEFAULT 4096,
    thinking_level TEXT NOT NULL DEFAULT '',
    design_engine TEXT NOT NULL DEFAULT 'llm_api',
    agy_model TEXT NOT NULL DEFAULT '',
    agy_effort TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eda_bridge_sessions (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    project_dir TEXT NOT NULL,
    stage TEXT NOT NULL,
    execution_mode TEXT NOT NULL,
    status TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bridge_user_time
    ON eda_bridge_sessions (username, created_at DESC);
"""

# 幂等渐进式列迁移：老库升级时自动补齐新增列，零数据丢失
_MIGRATIONS = [
    ("user_subscriptions", "paid_activated", "INTEGER NOT NULL DEFAULT 1"),
    ("user_subscriptions", "phone_number", "TEXT NOT NULL DEFAULT ''"),
    ("user_subscriptions", "bonus_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("user_subscriptions", "raw_tokens_cycle", "INTEGER NOT NULL DEFAULT 0"),
    ("token_usage_ledger", "cached_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("token_usage_ledger", "thinking_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("token_usage_ledger", "weight_multiplier", "REAL NOT NULL DEFAULT 1.0"),
    ("token_usage_ledger", "weighted_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("token_usage_ledger", "user_prompt", "TEXT NOT NULL DEFAULT ''"),
    ("token_usage_ledger", "session_id", "TEXT NOT NULL DEFAULT ''"),
    ("token_usage_ledger", "engine_type", "TEXT NOT NULL DEFAULT ''"),
    ("tianbo_fab_orders", "surcharge_cny", "REAL NOT NULL DEFAULT 0.0"),
    ("tianbo_fab_orders", "surcharge_breakdown_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("tianbo_fab_orders", "quote_mode", "TEXT NOT NULL DEFAULT 'free_instant'"),
    ("tier_model_configs", "thinking_level", "TEXT NOT NULL DEFAULT ''"),
    ("tier_model_configs", "design_engine", "TEXT NOT NULL DEFAULT 'llm_api'"),
    ("tier_model_configs", "agy_model", "TEXT NOT NULL DEFAULT ''"),
    ("tier_model_configs", "agy_effort", "TEXT NOT NULL DEFAULT ''"),
]


def get_db_path() -> str:
    env_path = os.environ.get("TURBOPCB_DB_PATH", "").strip()
    return os.path.abspath(env_path) if env_path else DEFAULT_DB_PATH


def get_db_backend_info() -> Dict[str, Any]:
    dsn = os.environ.get("TURBOPCB_DATABASE_URL", "").strip()
    return {
        "active_engine": "sqlite_wal",
        "sqlite_path": get_db_path(),
        "postgres_dsn_configured": dsn.startswith(("postgres://", "postgresql://")),
        "migration_ready": True,
    }


def _apply_column_migrations(conn: sqlite3.Connection) -> None:
    for table, col, col_def in _MIGRATIONS:
        existing_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")


def ensure_db_initialized(db_path: Optional[str] = None) -> str:
    target = os.path.abspath(db_path) if db_path else get_db_path()
    if target in _INITIALIZED_PATHS and os.path.isfile(target):
        return target
    with _INIT_LOCK:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        conn = sqlite3.connect(target, timeout=30.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.executescript(SCHEMA_SQL)
            _apply_column_migrations(conn)
            conn.commit()
            _INITIALIZED_PATHS.add(target)
        finally:
            conn.close()
    return target


@contextmanager
def db_session(db_path: Optional[str] = None) -> Iterator[sqlite3.Connection]:
    target = ensure_db_initialized(db_path)
    conn = sqlite3.connect(target, timeout=30.0, isolation_level="IMMEDIATE")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
