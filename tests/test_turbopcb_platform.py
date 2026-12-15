#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 全功能商用端到端自动化测试套件 (v1.1)

覆盖全部 7 项核心产品与商用风控需求：
  1. 6层板及其以下硬约束与 1/2/4/6 层嘉立创叠层规划
  2. 标准版 (DeepSeek/Kimi/Qwen) vs 专业版 (Gemini/Claude Opus) 模型分级鉴权 + 多 Key 池容灾路由
  3. 分模型加权 1 Billion Token 计量（1x vs 12x Opus + 0.2x 缓存折扣 + 管理员动态调权 + 402 超额拦截）
  4. 通用电路中间表示 (Schematic IR: 器件/LCSC/阻抗网类/ERC 预检) + 嘉立创 V4.1+ CLI / V3.x API Gateway 双协议桥接
  5. 天博科技每月 5 次免费打板防刷风控（唯一手机号绑定防多号白嫖、第 6 次拦截、超规透明补差价、取消退额与审单流转）
  6. 渐进式存储抽象与零源码泄露纯前端安全审计
"""

import os
import sys
import json
import uuid
import pytest

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLATFORM_ROOT not in sys.path:
    sys.path.insert(0, PLATFORM_ROOT)


from core import user_auth


@pytest.fixture()
def isolated_env(monkeypatch, tmp_path):
    """为每个测试隔离独立的 SQLite 账本数据库"""
    db_file = str(tmp_path / "turbopcb_test.db")
    monkeypatch.setenv("TURBOPCB_DB_PATH", db_file)
    from core.turbopcb_db import ensure_db_initialized
    ensure_db_initialized(db_file)
    return {"db_file": db_file, "tmp_path": tmp_path}


def test_stackup_1_to_6_layers_and_rejection():
    from core.stackup_engine import (
        validate_layer_count,
        recommend_stackup,
        get_stackup_template,
        list_stackup_templates,
    )

    for valid in (1, 2, 4, 6):
        ok, norm, _ = validate_layer_count(valid)
        assert ok is True
        assert norm == valid

    ok8, _, msg8 = validate_layer_count(8)
    assert ok8 is False
    assert "6 层" in msg8

    ok3, snapped3, _ = validate_layer_count(3)
    assert ok3 is False
    assert snapped3 == 4

    tpl6 = get_stackup_template(6)
    assert tpl6["layers"] == 6
    assert len(tpl6["layer_map"]) == 6
    assert tpl6["impedance_supported"] is True

    rec = recommend_stackup(
        {"project_summary": "RK3566 Linux BGA DDR4 工业视觉板", "peripherals": ["MIPI", "RGMII", "HDMI"]},
        [],
    )
    assert rec["recommended_stackup"]["layers"] == 6
    assert len(list_stackup_templates()) >= 6


def test_tiered_model_access_and_multi_key_failover_pool(isolated_env, monkeypatch):
    from core.billing_engine import (
        get_or_create_subscription,
        change_subscription_plan,
        PlanUpgradeRequiredError,
    )
    from core.model_router import list_available_models, resolve_model_for_user

    monkeypatch.setenv("DEEPSEEK_API_KEYS", "sk-ds-key-A,sk-ds-key-B")
    monkeypatch.setenv("TURBOPCB_OVERSEAS_PROXY_URL", "https://hk-proxy.turbopcb.test/v1")
    monkeypatch.setenv("TURBOPCB_OVERSEAS_PROXY_KEY", "sk-proxy-1")
    monkeypatch.setenv("OPENROUTER_API_KEYS", "sk-or-fallback-1,sk-or-fallback-2")

    uname = f"std_user_{uuid.uuid4().hex[:6]}"
    sub = get_or_create_subscription(uname, role="user", default_tier="standard")
    assert sub["plan_tier"] == "standard"

    # 标准版多 Key 轮询池
    cfg1 = resolve_model_for_user(uname, "deepseek-chat", role="user")
    cfg2 = resolve_model_for_user(uname, "deepseek-chat", role="user")
    assert len(cfg1["candidate_routes"]) >= 2
    assert cfg1["api_key"] != cfg2["api_key"]

    # 标准版请求 Gemini / Claude Opus 必须被拦截
    for pro_mid in ("gemini-2.5-pro", "claude-opus-4-6"):
        with pytest.raises(PlanUpgradeRequiredError):
            resolve_model_for_user(uname, pro_mid, role="user")

    catalog_std = list_available_models(user_tier="standard", is_admin=False)
    opus_entry = next(m for m in catalog_std if m["id"] == "claude-opus-4-6")
    assert opus_entry["locked"] is True
    assert opus_entry["weight_multiplier"] == 12.0

    # 升级专业版后验证私有海外中转 + OpenRouter 多 Key 容灾链
    up = change_subscription_plan(uname, "pro", billing_cycle="monthly")
    assert up["success"] is True
    cfg_opus = resolve_model_for_user(uname, "claude-opus-4-6", role="user")
    assert cfg_opus["model_tier"] == "pro"
    route_labels = [r["route_label"] for r in cfg_opus["candidate_routes"]]
    assert "private_overseas_proxy" in route_labels
    assert "openrouter_gateway" in route_labels


def test_weighted_one_billion_token_metering_cache_discount_and_admin_tuning(isolated_env):
    from core.billing_engine import (
        INCLUDED_TOKENS_PER_CYCLE,
        get_or_create_subscription,
        record_token_usage,
        check_llm_quota_and_access,
        recharge_wallet,
        set_model_weight,
        QuotaExceededError,
    )

    uname = f"meter_user_{uuid.uuid4().hex[:6]}"
    get_or_create_subscription(uname, role="user", default_tier="pro")

    # 1. Claude Opus 默认 12x 权重 + 缓存命中 0.2x 折扣测试：
    #    prompt=100,000 (其中 cached=50,000, uncached=50,000), completion=10,000
    #    weighted = (50,000 + 10,000) * 12.0 + 50,000 * 12.0 * 0.2 = 720,000 + 120,000 = 840,000
    r_opus = record_token_usage(
        username=uname,
        project_dir="",
        task_type="schematic_ir",
        model_tier="pro",
        provider_id="anthropic",
        model_name="claude-opus-4-6",
        prompt_tokens=100_000,
        completion_tokens=10_000,
        cached_tokens=50_000,
    )
    assert r_opus["total_tokens"] == 110_000
    assert r_opus["weight_multiplier"] == 12.0
    assert r_opus["weighted_tokens"] == 840_000
    assert r_opus["overage_cost_cny"] == 0.0

    # 2. 管理员动态调整模型权重 (例如将 gemini-2.5-pro 调为 3.0x)
    w_upd = set_model_weight("gemini-2.5-pro", weight_multiplier=3.0, cache_discount=0.2)
    assert w_upd["success"] is True
    r_gem = record_token_usage(
        username=uname,
        project_dir="",
        task_type="review",
        model_tier="pro",
        provider_id="gemini",
        model_name="gemini-2.5-pro",
        prompt_tokens=10_000,
        completion_tokens=10_000,
    )
    assert r_gem["weight_multiplier"] == 3.0
    assert r_gem["weighted_tokens"] == 60_000

    # 3. 跨越 1 Billion 标准等效额度：当前已用 900,000，再消耗 DeepSeek (1x) 999,090,000 -> 剩 10,000
    record_token_usage(
        username=uname,
        project_dir="",
        task_type="bulk",
        model_tier="standard",
        provider_id="deepseek",
        model_name="deepseek-chat",
        prompt_tokens=600_000_000,
        completion_tokens=399_090_000,
    )
    recharge_wallet(uname, 100.0, payment_channel="wechat_pay")

    # 再消耗 1,010,000 (1x): 10,000 走套餐内，1,000,000 走超额计费 (¥8.00)
    r_cross = record_token_usage(
        username=uname,
        project_dir="",
        task_type="place_route",
        model_tier="standard",
        provider_id="deepseek",
        model_name="deepseek-chat",
        prompt_tokens=510_000,
        completion_tokens=500_000,
    )
    assert r_cross["included_charged_tokens"] == 10_000
    assert r_cross["overage_charged_tokens"] == 1_000_000
    assert abs(r_cross["overage_cost_cny"] - 8.0) < 1e-4
    assert r_cross["subscription"]["used_tokens_cycle"] == INCLUDED_TOKENS_PER_CYCLE + 1_000_000
    assert abs(r_cross["subscription"]["wallet_balance_cny"] - 92.0) < 1e-3

    # 4. 超额且钱包为 0 时阻断返回 402
    uname_zero = f"zero_wallet_{uuid.uuid4().hex[:6]}"
    get_or_create_subscription(uname_zero, role="user", default_tier="standard")
    record_token_usage(
        username=uname_zero,
        project_dir="",
        task_type="bulk",
        model_tier="standard",
        provider_id="qwen",
        model_name="qwen3-max",
        prompt_tokens=INCLUDED_TOKENS_PER_CYCLE,
        completion_tokens=100,
    )
    with pytest.raises(QuotaExceededError) as exc_info:
        check_llm_quota_and_access(uname_zero, requested_model_tier="standard", estimated_tokens=5000)
    assert exc_info.value.status_code == 402


def test_tianbo_anti_abuse_phone_binding_quota_and_surcharge(isolated_env, tmp_path):
    from core.billing_engine import bind_user_phone
    from core.tianbo_fab import (
        calculate_tianbo_surcharge,
        get_monthly_fab_quota,
        submit_tianbo_fab_order,
        cancel_fab_order,
        admin_update_fab_order_status,
    )

    # 1. 验证常规免费基准 vs 超规透明差价核算
    q_free = calculate_tianbo_surcharge(layers=4, width_mm=80, height_mm=60, thickness_mm=1.6, copper_oz="1oz", quantity=5)
    assert q_free["is_fully_free"] is True
    assert q_free["surcharge_cny"] == 0.0
    assert q_free["quote_mode"] == "free_instant"

    q_over = calculate_tianbo_surcharge(layers=4, width_mm=120, height_mm=110, thickness_mm=2.0, copper_oz="2oz", quantity=10)
    assert q_over["is_fully_free"] is False
    assert q_over["surcharge_cny"] == 45.0 + 25.0 + 60.0 + 30.0  # 160.0
    assert q_over["quote_mode"] == "surcharge_auto"

    # 创建测试工程
    proj_dir = str(tmp_path / "demo_4layer_board")
    hw_out = os.path.join(proj_dir, "hardware", "out")
    os.makedirs(hw_out, exist_ok=True)
    with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf8") as f:
        json.dump(
            {
                "project_name": "Demo-4L-Ctrl",
                "mechanical": {"width_mm": 60, "height_mm": 40, "thickness_mm": 1.6, "layers": 4},
                "mcu": {"model": "STM32G030F6P6", "package": "TSSOP-20"},
            },
            f,
        )
    with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf8") as f:
        json.dump([], f)
    with open(os.path.join(hw_out, "Demo_4L_Ctrl_JLCPCB_Gerber.zip"), "wb") as f:
        f.write(b"PK\x05\x06" + b"\x00" * 18)
    with open(os.path.join(hw_out, "drc.json"), "w", encoding="utf8") as f:
        json.dump({"violations": [], "unconnected_items": []}, f)

    base_payload = {
        "layers": 4,
        "thickness_mm": 1.6,
        "solder_mask": "Green",
        "surface_finish": "ENIG",
        "quantity": 5,
        "shipping_contact": "张工",
        "shipping_phone": "13900139001",
        "shipping_address": "深圳市南山区科技园天博研发大厦 8F",
    }

    # 2. 防薅羊毛验证：未绑定手机号的普通用户必须先绑定手机号
    uname_a = f"fab_user_a_{uuid.uuid4().hex[:6]}"
    uname_b = f"fab_user_b_{uuid.uuid4().hex[:6]}"
    r_unverified = submit_tianbo_fab_order(uname_a, proj_dir, base_payload, role="user")
    assert r_unverified["success"] is False
    assert r_unverified.get("phone_required") is True

    # 绑定唯一手机号成功；第二个账号试图绑定相同手机号必须被拒绝！
    phone = f"139{str(uuid.uuid4().int)[:8]}"
    assert bind_user_phone(uname_a, phone)["success"] is True
    conflict = bind_user_phone(uname_b, phone)
    assert conflict["success"] is False

    # 3. 绑定手机后连续提交 5 次免费打板成功，第 6 次拦截，取消退还额度
    created_ids = []
    for i in range(5):
        res = submit_tianbo_fab_order(uname_a, proj_dir, {**base_payload, "notes": f"Rev {i+1}"}, role="user")
        assert res["success"] is True, res
        assert res["order"]["price_cny"] == 0.0
        assert res["quota"]["remaining_count"] == 4 - i
        created_ids.append(res["order"]["order_id"])

    r6 = submit_tianbo_fab_order(uname_a, proj_dir, base_payload, role="user")
    assert r6["success"] is False
    assert r6.get("quota_exhausted") is True

    can_res = cancel_fab_order(uname_a, created_ids[-1])
    assert can_res["success"] is True
    assert can_res["quota"]["remaining_count"] == 1
    assert get_monthly_fab_quota(uname_a)["remaining_count"] == 1

    upd = admin_update_fab_order_status(created_ids[0], "shipped", tracking_number="SF9988776655")
    assert upd["success"] is True
    assert upd["order"]["tracking_number"] == "SF9988776655"


def test_generic_schematic_ir_and_4layer_place_route(isolated_env, tmp_path):
    from core.jlc_eda_cli import (
        run_jlc_schematic_stage,
        confirm_schematic_lock,
        run_jlc_place_route_stage,
    )

    proj_dir = str(tmp_path / "turbopcb_rs485_4l_test")
    os.makedirs(os.path.join(proj_dir, "hardware", "out"), exist_ok=True)
    with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf8") as f:
        json.dump(
            {
                "project_name": "TurboPCB_RS485_4L",
                "project_summary": "通用 4 层工业 RS485 与 CAN 总线控制板",
                "mechanical": {"width_mm": 65.0, "height_mm": 45.0, "thickness_mm": 1.6, "layers": 4},
                "mcu": {"model": "STM32G030F6P6", "package": "TSSOP-20"},
                "power": {"input_source": "USB Type-C 5V", "operating_voltage": "3.3V"},
            },
            f,
            ensure_ascii=False,
        )
    with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf8") as f:
        json.dump(
            [
                {"pin": "PA0", "net_name": "LED_STATUS", "function": "GPIO_Output", "description": "状态灯"},
                {"pin": "PA2", "net_name": "RS485_DI", "function": "USART_TX", "description": "RS485 发送"},
            ],
            f,
            ensure_ascii=False,
        )

    # Stage A: 通用电路 IR + 嘉立创原理图生成（自动扩展 MAX485 RS485 器件与 100Ω 差分网络类）
    sch_res = run_jlc_schematic_stage(
        proj_dir,
        username="admin",
        user_requirements="需要隔离型 RS485 总线接口和 CAN总线通信，4 层板设计",
    )
    assert sch_res["success"] is True
    assert os.path.isfile(sch_res["schematic_ir_path"])
    assert os.path.isfile(sch_res["jlc_schematic_script"])
    ir = sch_res["schematic_ir"]
    assert any("MAX485" in c["value"] for c in ir["components"])
    assert any(n["name"] == "RS485_A" and n["impedance_ohm"] == 100 for n in ir["nets"])

    # Gate 2: 锁定原理图
    lock_res = confirm_schematic_lock(proj_dir, username="admin", locked=True)
    assert lock_res["success"] is True

    # Stage B: 4 层板 AI 自动布局布线
    pr_res = run_jlc_place_route_stage(proj_dir, username="admin", layers=4, stackup_code="4L-JLC7628")
    assert pr_res["success"] is True
    assert pr_res["stackup"]["layers"] == 4
    with open(pr_res["pcb_path"], "r", encoding="utf8") as pf:
        pcb_txt = pf.read()
    assert '"In1.Cu"' in pcb_txt
    assert '"In2.Cu"' in pcb_txt


def test_fastapi_endpoints_dual_bridge_wss_and_quote(isolated_env):
    from fastapi.testclient import TestClient
    from web.server import app
    from core.user_auth import admin_delete_user

    client = TestClient(app)

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["platform"] == "TurboPCB"
    assert r_health.json()["database"]["active_engine"] == "sqlite_wal"
    assert r_health.json()["storage"]["backend"] == "local"

    uname = f"tp_e2e_{uuid.uuid4().hex[:6]}"
    try:
        r_reg = client.post(
            "/api/auth/register",
            json={"username": uname, "password": "Password123!", "display_name": "测试工程师", "plan_tier": "standard"},
        )
        assert r_reg.status_code == 200
        tok = r_reg.json()["token"]
        headers = {"X-Vulcan-Token": tok}

        # 绑定唯一手机号 API
        r_phone = client.post("/api/auth/bind_phone", json={"phone_number": f"137{str(uuid.uuid4().int)[:8]}"}, headers=headers)
        assert r_phone.status_code == 200

        # 天博实时超规差价试算 API
        r_quote = client.post(
            "/api/tianbo/quote",
            json={"layers": 6, "width_mm": 90, "height_mm": 80, "thickness_mm": 1.6, "copper_oz": "1oz", "quantity": 5},
            headers=headers,
        )
        assert r_quote.status_code == 200
        assert r_quote.json()["quote"]["is_fully_free"] is True

        # 桌面端 V3.x Run API Gateway 双协议 WSS 桥接测试
        with client.websocket_connect(f"/api/eda/bridge/ws?token={tok}&os=macos") as ws:
            welcome = ws.receive_json()
            assert welcome["type"] == "bridge_welcome"
            ws.send_json({
                "type": "heartbeat",
                "metadata": {
                    "bridge_protocol": "api_gateway",
                    "lceda_cli_ready": False,
                    "api_gateway_ready": True,
                    "api_gateway_url": "http://127.0.0.1:18666",
                    "lceda_version": "3.2.175",
                    "os": "macos",
                },
            })
            ack = ws.receive_json()
            assert ack["type"] == "heartbeat_ack"
            st = client.get("/api/eda/jlc/status", headers=headers).json()
            assert st["active_mode"] == "desktop_api_gateway"
            assert st["desktop_bridge"]["api_gateway_ready"] is True
    finally:
        admin_delete_user(uname, delete_workspace=True)


def test_admin_user_lifecycle_and_custom_cycle_allowance(isolated_env):
    from pathlib import Path
    from fastapi.testclient import TestClient
    from web.server import app
    from core.billing_engine import QuotaExceededError, check_llm_quota_and_access, record_token_usage

    admin = TestClient(app)
    admin.headers["X-Vulcan-Token"] = user_auth.issue_auth_token(user_auth._load_users_db()["admin"])
    member = TestClient(app)
    username = f"lifecycle_{uuid.uuid4().hex[:8]}"
    credentials = {"username": username, "password": "first-password"}
    created = admin.post("/api/admin/users/create", json={**credentials, "bonus_tokens": 12_345}).json()
    assert created["user"]["bonus_tokens"] == 12_345
    assert member.post("/api/auth/login", json=credentials).json()["success"]
    quota_url = "/api/admin/billing/adjust_tokens"
    for url in (quota_url, "/api/admin/users/create", "/api/admin/users/delete", "/api/admin/users/reset_password"):
        assert member.post(url, json={"username": username}).status_code == 403

    def set_quota(**amounts):
        return admin.post(quota_url, json={"username": username, **amounts}).json()["subscription"]

    assert set_quota(set_total_tokens=37)["included_tokens"] == 37
    assert set_quota(delta_tokens=4)["included_tokens"] == 41
    updated = admin.post("/api/admin/users/update", json={
        "username": username, "display_name": "测试", "max_projects": 3, "plan_tier": "pro",
    }).json()["user"]
    assert (updated["included_tokens"], updated["bonus_tokens"], updated["max_projects"]) == (41, 4, 3)
    assert set_quota(set_total_tokens=0)["included_tokens"] == 0
    with pytest.raises(QuotaExceededError):
        check_llm_quota_and_access(username)
    usage = record_token_usage(username, "", "quota-check", "standard", "local", "test",
                               prompt_tokens=7, completion_tokens=0, weight_multiplier_override=1)
    assert usage["included_charged_tokens"] == 0 and usage["overage_charged_tokens"] == 7
    assert set_quota(set_total_tokens=1_000_000_013)["used_tokens_cycle"] == 7
    assert member.get("/api/auth/me").json()["user"]["bonus_tokens"] == 13

    reset = admin.post("/api/admin/users/reset_password", json={"username": username, "new_password": "second-password"})
    assert reset.json()["success"]
    assert not member.get("/api/auth/me").json()["authenticated"]
    assert member.post("/api/auth/login", json=credentials).status_code == 401
    credentials["password"] = "second-password"
    assert member.post("/api/auth/login", json=credentials).json()["success"]

    workspace = Path(user_auth.USERS_WORKSPACES_ROOT, username)
    example = workspace / "sample.txt"
    example.write_text("retained", encoding="utf-8")
    assert admin.post("/api/admin/users/delete", json={"username": username}).json()["success"]
    assert example.read_text(encoding="utf-8") == "retained"
    assert not member.get("/api/auth/me").json()["authenticated"]
    assert admin.post(quota_url, json={"username": username, "delta_tokens": 1}).status_code == 404
    assert not any(u["username"] == username for u in admin.get("/api/admin/users").json()["users"])
    assert not member.post("/api/auth/register", json=credentials).json()["success"]
    assert not admin.post("/api/admin/users/delete", json={"username": "admin"}).json()["success"]


def test_admin_tier_models_hidden_from_users_and_user_quota_management(isolated_env):
    from fastapi.testclient import TestClient
    from web.server import app
    from core.user_auth import admin_delete_user, issue_auth_token, _load_users_db
    from core.model_router import resolve_model_for_user
    from core.billing_engine import record_token_usage, INCLUDED_TOKENS_PER_CYCLE

    client = TestClient(app)
    admin_rec = _load_users_db()["admin"]
    admin_headers = {"X-Vulcan-Token": issue_auth_token(admin_rec)}

    std_user = f"tp_std_{uuid.uuid4().hex[:6]}"
    pro_user = f"tp_pro_{uuid.uuid4().hex[:6]}"
    try:
        # 1. 超级管理员分别为标准版与专业版配置不同底层模型
        r_std_cfg = client.post(
            "/api/admin/tier_models",
            headers=admin_headers,
            json={
                "plan_tier": "standard",
                "provider_name": "标准版专用节点",
                "api_protocol": "openai",
                "base_url": "http://100.113.144.63:8012/v1",
                "api_key": "EMPTY",
                "model_name": "Qwen3.8-27B",
                "weight_multiplier": 1.0,
                "temperature": 0.15,
            },
        )
        assert r_std_cfg.status_code == 200 and r_std_cfg.json()["success"] is True

        r_pro_cfg = client.post(
            "/api/admin/tier_models",
            headers=admin_headers,
            json={
                "plan_tier": "pro",
                "provider_name": "专业版海外节点",
                "api_protocol": "openai",
                "base_url": "https://pro-gateway.turbopcb.test/v1",
                "api_key": "sk-pro-secret-1,sk-pro-secret-2",
                "model_name": "anthropic/claude-opus-4.6",
                "weight_multiplier": 6.0,
                "temperature": 0.25,
            },
        )
        assert r_pro_cfg.status_code == 200 and r_pro_cfg.json()["success"] is True

        # 2. 超级管理员创建标准版与专业版用户（含初始额外 Token 配额与手机号）
        r_c1 = client.post(
            "/api/admin/users/create",
            headers=admin_headers,
            json={
                "username": std_user,
                "password": "Password123!",
                "display_name": "标准工程师",
                "plan_tier": "standard",
                "role": "user",
                "bonus_tokens": 500_000_000,
                "wallet_balance_cny": 50.0,
            },
        )
        assert r_c1.status_code == 200 and r_c1.json()["success"] is True
        assert r_c1.json()["user"]["bonus_tokens"] == 500_000_000
        assert r_c1.json()["user"]["included_tokens"] == INCLUDED_TOKENS_PER_CYCLE + 500_000_000

        r_c2 = client.post(
            "/api/admin/users/create",
            headers=admin_headers,
            json={
                "username": pro_user,
                "password": "Password123!",
                "display_name": "专业工程师",
                "plan_tier": "pro",
                "role": "user",
            },
        )
        assert r_c2.status_code == 200 and r_c2.json()["success"] is True

        # 3. 隐式按版本自动路由：标准版 -> Qwen3.8-27B，专业版 -> claude-opus-4.6
        route_std = resolve_model_for_user(std_user, requested_model_id="", role="user")
        assert route_std["model_name"] == "Qwen3.8-27B"
        assert route_std["base_url"] == "http://100.113.144.63:8012/v1"
        assert route_std["weight_multiplier"] == 1.0

        route_pro = resolve_model_for_user(pro_user, requested_model_id="", role="user")
        assert route_pro["model_name"] == "anthropic/claude-opus-4.6"
        assert route_pro["base_url"] == "https://pro-gateway.turbopcb.test/v1"
        assert route_pro["weight_multiplier"] == 6.0

        # 4. 校验额外 Token 配额真实生效：消耗 1.2B 等效 Token 在 1.5B (1B+500M) 内不产生超额费用
        usage_res = record_token_usage(
            username=std_user,
            project_dir="/tmp/demo",
            task_type="pcb_copilot",
            model_tier="standard",
            provider_id="tier_standard",
            model_name="Qwen3.8-27B",
            prompt_tokens=600_000_000,
            completion_tokens=600_000_000,
            role="user",
            weight_multiplier_override=1.0,
        )
        assert usage_res["overage_charged_tokens"] == 0
        assert usage_res["overage_cost_cny"] == 0.0
        assert usage_res["subscription"]["remaining_included_tokens"] == 300_000_000

        # 5. 普通用户不可查看/修改后台模型，也不可手动选择模型，且账本中不泄露底层模型名
        std_tok = client.post("/api/auth/login", json={"username": std_user, "password": "Password123!"}).json()["token"]
        std_headers = {"X-Vulcan-Token": std_tok}

        assert client.get("/api/admin/tier_models", headers=std_headers).status_code == 403
        assert client.post("/api/admin/tier_models", headers=std_headers, json={"plan_tier": "standard"}).status_code == 403
        assert client.post("/api/admin/users/update", headers=std_headers, json={"username": std_user}).status_code == 403
        assert client.post("/api/admin/billing/adjust_tokens", headers=std_headers, json={"username": std_user}).status_code == 403
        assert client.post("/api/models/select", headers=std_headers, json={"model_id": "deepseek-chat"}).status_code == 403

        ov_std = client.get("/api/billing/overview", headers=std_headers).json()
        assert ov_std["models"] == []
        assert ov_std["model_weights"] == []
        assert "Qwen3.8-27B" not in json.dumps(ov_std)
        assert "claude-opus-4.6" not in json.dumps(ov_std)
        assert "100.113.144.63" not in json.dumps(ov_std)
        assert ov_std["recent_usage"][0]["model_name"] == "标准版引擎"

        # 6. 超级管理员修改用户信息（昵称、手机号、升级专业版、追加额外配额 + 重置周期用量）
        new_phone = f"136{str(uuid.uuid4().int)[:8]}"
        r_upd = client.post(
            "/api/admin/users/update",
            headers=admin_headers,
            json={
                "username": std_user,
                "display_name": "高级架构师",
                "phone_number": new_phone,
                "plan_tier": "pro",
                "delta_bonus_tokens": 1_000_000_000,
                "reset_cycle_usage": True,
                "note": "VIP 升级与配额扩容",
            },
        )
        assert r_upd.status_code == 200 and r_upd.json()["success"] is True
        upd_u = r_upd.json()["user"]
        assert upd_u["display_name"] == "高级架构师"
        assert upd_u["phone_number"] == new_phone
        assert upd_u["plan_tier"] == "pro"
        assert upd_u["bonus_tokens"] == 1_500_000_000
        assert upd_u["included_tokens"] == INCLUDED_TOKENS_PER_CYCLE + 1_500_000_000
        assert upd_u["used_tokens_cycle"] == 0

        # 升级后同一用户自动路由到专业版模型
        route_after_upgrade = resolve_model_for_user(std_user, requested_model_id="", role="user")
        assert route_after_upgrade["model_name"] == "anthropic/claude-opus-4.6"

        # 7. 独立 /admin 管理后台页面与天博打板审单权限隔离验证
        r_admin_page = client.get("/admin")
        assert r_admin_page.status_code == 200
        assert "Vulcan Studio 管理后台" in r_admin_page.text

        assert client.get("/api/admin/tianbo/orders", headers=std_headers).status_code == 403
        r_admin_fab = client.get("/api/admin/tianbo/orders", headers=admin_headers)
        assert r_admin_fab.status_code == 200
        assert r_admin_fab.json()["success"] is True
        assert isinstance(r_admin_fab.json()["orders"], list)
    finally:
        admin_delete_user(std_user, delete_workspace=True)
        admin_delete_user(pro_user, delete_workspace=True)


def test_virgil_greeting_no_side_effects_and_sse_streaming(isolated_env, monkeypatch):
    """验收：LangGraph 维吉尔智能体沙箱安全、纯问候零副作用、参考资料+Skill联合工具调用、HITL 审批挂起与恢复闭环。"""
    import shutil
    from fastapi.testclient import TestClient
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, BaseMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from web.server import app
    from core.llm_client import _StreamThinkFilter
    from core.pcb_agent_tools import build_pcb_agent_tools
    import core.pcb_agent_graph as pag
    from core.user_auth import issue_auth_token, _load_users_db

    # 1. _StreamThinkFilter 跨 chunk 过滤 <think>...</think>，且正常文本零延迟直出
    flt = _StreamThinkFilter()
    assert flt.feed("<thi") == ""
    assert flt.feed("nk>思考内容</thi") == ""
    assert flt.feed("nk>\n\n你好！") == "你好！"
    assert flt.feed("有什么可以帮您？") == "有什么可以帮您？"
    assert flt.flush() == ""

    flt_plain = _StreamThinkFilter()
    assert flt_plain.feed("你好") == "你好"
    assert flt_plain.feed("，我是维吉尔") == "，我是维吉尔"

    # 2. 创建带参考资料的隔离测试工程
    proj_dir = os.path.join(PLATFORM_ROOT, "workspaces", f"pytest_virgil_{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(proj_dir, "hardware", "out"), exist_ok=True)
    os.makedirs(os.path.join(proj_dir, "docs", "requirements"), exist_ok=True)

    try:
        with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf8") as f:
            json.dump(
                {
                    "project_name": "PyTest-Virgil",
                    "mechanical": {"width_mm": 80, "height_mm": 50, "layers": 2, "thickness_mm": 1.6},
                    "mcu": {"model": "STM32G030F6P6", "package": "TSSOP-20"},
                },
                f,
                ensure_ascii=False,
            )
        with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf8") as f:
            json.dump([], f)
        with open(os.path.join(proj_dir, "docs", "requirements", "py32_spec.md"), "w", encoding="utf8") as f:
            f.write("# PY32F032K18U7TR 参考规格\n封装：QFN-32\n供电：3.3V\n接口：I2C1(PB6/PB7), SWD(PA13/PA14)\n")

        # 3. 沙箱路径穿越安全校验
        tools_map = {t.name: t for t in build_pcb_agent_tools(proj_dir, username="admin", role="admin")}
        trav_doc = json.loads(tools_map["read_project_doc"].invoke({"rel_path": "../../config/settings.json"}))
        assert "安全拦截" in trav_doc.get("error", "")
        trav_skill = json.loads(
            tools_map["read_skill_section"].invoke({"skill_name": "pcb-design-skill", "file_or_keyword": "../../.env"})
        )
        assert "安全拦截" in trav_skill.get("error", "")

        # 验证真实 Skill 与参考文档读取有效
        docs_list = json.loads(tools_map["list_project_docs"].invoke({}))
        assert docs_list["doc_count"] >= 1
        assert any("py32_spec.md" in d["rel_path"] for d in docs_list["docs"])
        skills_list = json.loads(tools_map["list_pcb_skills"].invoke({}))
        assert any(s["skill_name"] == "pcb-design-skill" for s in skills_list["enabled_skills"])

        # 4. 构造可控脚本化 FakeChatModel，驱动 LangGraph 全流程（问候直答 + 工具循环 + HITL 中断 + 确认恢复构建）
        scripted_responses: list[AIMessage] = [
            # Turn 1: Hello -> casual_reply
            AIMessage(content="你好！我是维吉尔，可以帮你读资料、查技能规范并设计 PCB。"),
            # Turn 2 Step 1: 读目录参考资料 + 查 Skill 列表
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "tc_1", "name": "list_project_docs", "args": {}},
                    {"id": "tc_2", "name": "list_pcb_skills", "args": {}},
                ],
            ),
            # Turn 2 Step 2: 精读参考规格 + 查阅 pcb-design-skill/cheatsheet.md
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "tc_3", "name": "read_project_doc", "args": {"rel_path": "docs/requirements/py32_spec.md", "start_page": 1, "end_page": 1}},
                    {"id": "tc_4", "name": "read_skill_section", "args": {"skill_name": "pcb-design-skill", "file_or_keyword": "cheatsheet.md"}},
                ],
            ),
            # Turn 2 Step 3: 提交结构化设计提案 -> 触发 LangGraph interrupt
            AIMessage(
                content="已核实参考文档与技能规范，请确认下方设计方案：",
                tool_calls=[
                    {
                        "id": "tc_5",
                        "name": "propose_pcb_design_plan",
                        "args": {
                            "title": "PY32F032 4层控制板方案",
                            "summary": "依据目录 py32_spec.md 与 pcb-design-skill 规划 4 层板",
                            "mcu_model": "PY32F032K18U7TR",
                            "mcu_package": "QFN-32",
                            "layers": 4,
                            "width_mm": 75.0,
                            "height_mm": 45.0,
                            "pinout": [
                                {"pin": "PA13", "net_name": "SWDIO", "function": "SYS_SWDIO", "description": "SWD"},
                                {"pin": "PA14", "net_name": "SWCLK", "function": "SYS_SWCLK", "description": "SWD"},
                                {"pin": "PB6", "net_name": "I2C1_SCL", "function": "I2C_SCL", "description": "I2C"},
                                {"pin": "PB7", "net_name": "I2C1_SDA", "function": "I2C_SDA", "description": "I2C"},
                            ],
                            "skill_rules_applied": ["4层板 JLC7628 阻抗叠层", "过孔 0.3/0.6mm 基础工艺"],
                            "run_place_and_route": True,
                        },
                    }
                ],
            ),
            # Turn 2 Resume 完成后 final_summary
            AIMessage(content="已完成 **PY32F032K18U7TR (QFN-32)** 4 层板原理图、嘉立创脚本与 DRC 验收。"),
        ]

        class ScriptedAgentModel(BaseChatModel):
            @property
            def _llm_type(self) -> str:
                return "scripted_test"

            def bind_tools(self, tools, **kwargs):
                return self

            def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
                msg = scripted_responses.pop(0) if scripted_responses else AIMessage(content="done")
                return ChatResult(generations=[ChatGeneration(message=msg)])

        fake_model = ScriptedAgentModel()
        jlc_calls = []

        monkeypatch.setattr(
            pag,
            "build_agent_chat_model",
            lambda **kw: (fake_model, {"viable_routes": []}, None),
        )
        monkeypatch.setattr(
            pag,
            "run_jlc_schematic_stage",
            lambda **kw: jlc_calls.append("schematic") or {"success": True, "execution_mode": "cloud_fallback", "components_count": 12, "live_dispatched": False, "message": "IR & 嘉立创原理图已生成"},
        )
        monkeypatch.setattr(
            pag,
            "run_jlc_place_route_stage",
            lambda **kw: jlc_calls.append("place_route") or {"success": True, "execution_mode": "cloud_fallback", "message": "4层板布线与生产包已生成"},
        )

        # 该测试验证 LangGraph 直连 API + HITL 审批闭环，显式将专业版切换为 llm_api
        from core.model_router import get_tier_model_config, save_tier_model_config

        pro_cur = get_tier_model_config("pro")
        save_tier_model_config("pro", {**pro_cur, "design_engine": "llm_api"})

        client = TestClient(app)
        admin_rec = _load_users_db()["admin"]
        headers = {"X-Vulcan-Token": issue_auth_token(admin_rec)}

        # 5. 第 1 轮：纯问候 "Hello" -> 不调用任何工具、不改文件
        r1 = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={"project_dir": proj_dir, "message": "Hello", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r1.status_code == 200
        assert "text/event-stream" in r1.headers.get("content-type", "")
        evts1 = [json.loads(l[5:].strip()) for l in r1.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        done1 = next(e for e in evts1 if e.get("type") == "done")
        assert done1["actions_taken"] == []
        assert done1["tool_trace"] == []
        assert "维吉尔" in done1["reply"]
        assert jlc_calls == []

        # 6. 第 2 轮：要求读资料+调用 Skill 设计 4 层板 -> 应执行 5 次工具调用并在人工审批门控挂起
        r2 = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={"project_dir": proj_dir, "message": "请读参考资料并按 pcb-design-skill 设计 4 层板", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r2.status_code == 200
        evts2 = [json.loads(l[5:].strip()) for l in r2.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        tool_starts = [e["tool"] for e in evts2 if e.get("type") == "tool_start"]
        assert "list_project_docs" in tool_starts
        assert "read_project_doc" in tool_starts
        assert "read_skill_section" in tool_starts
        assert "propose_pcb_design_plan" in tool_starts

        approval_evt = next(e for e in evts2 if e.get("type") == "approval_required")
        assert approval_evt["proposal"]["mcu_model"] == "PY32F032K18U7TR"
        assert approval_evt["proposal"]["layers"] == 4
        # 确认前 spec.json 绝不能被提前改写！
        with open(os.path.join(proj_dir, "spec.json"), "r", encoding="utf8") as f:
            assert json.load(f)["mcu"]["model"] == "STM32G030F6P6"

        # 刷新页面恢复检查：GET /api/copilot/pending 应能还原挂起提案
        r_pend = client.get(f"/api/copilot/pending?project_dir={proj_dir}", headers=headers)
        assert r_pend.status_code == 200
        assert r_pend.json()["pending"]["proposal"]["mcu_model"] == "PY32F032K18U7TR"

        # 7. 用户点击「确认并生成 PCB」-> POST /api/copilot/chat/resume 从 SQLite Checkpoint 续跑并完成落板
        r3 = client.post(
            "/api/copilot/chat/resume",
            headers=headers,
            json={"project_dir": proj_dir, "approved": True},
        )
        assert r3.status_code == 200
        evts3 = [json.loads(l[5:].strip()) for l in r3.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        done3 = next(e for e in evts3 if e.get("type") == "done")
        assert "PY32F032K18U7TR" in done3["reply"]
        assert jlc_calls == ["schematic", "place_route"]
        with open(os.path.join(proj_dir, "spec.json"), "r", encoding="utf8") as f:
            updated_spec = json.load(f)
            assert updated_spec["mcu"]["model"] == "PY32F032K18U7TR"
            assert updated_spec["mcu"]["package"] == "QFN-32"
            assert updated_spec["mechanical"]["layers"] == 4
        assert done3["snapshot_id"] != ""

        # 完成后 pending 应清空
        r_pend_after = client.get(f"/api/copilot/pending?project_dir={proj_dir}", headers=headers)
        assert r_pend_after.json()["pending"] is None
    finally:
        shutil.rmtree(proj_dir, ignore_errors=True)


def test_pro_tier_gemini_native_protocol_and_env_key(isolated_env, monkeypatch):
    """验证专业版 Google Gemini 默认 gpt-6.2-astra xhigh、后台切换型号与 thinking_level、.env 自动读 Key 与 LangGraph 适配"""
    from fastapi.testclient import TestClient
    from core.model_router import get_tier_model_config, save_tier_model_config, resolve_model_for_user
    from core.agent_llm_adapter import build_agent_chat_model
    import core.llm_client as lc
    from core.user_auth import _load_users_db, issue_auth_token
    from web.server import app

    monkeypatch.setenv("GEMINI_API_KEY", "unit-test-gemini-key-placeholder")

    # 1. 新库默认专业版即预配为 gemini-4-neon + xhigh
    default_pro = get_tier_model_config("pro")
    assert default_pro["api_protocol"] == "gemini"
    assert default_pro["model_name"] == "gemini-4-neon"
    assert default_pro["thinking_level"] == "xhigh"

    # 2. 管理员可自由切换其他 Gemini 型号与 thinking_level（如 medium/high/xhigh）
    mid_res = save_tier_model_config(
        "pro",
        {
            "provider_name": "Google Gemini 专业版引擎",
            "api_protocol": "gemini",
            "base_url": "",
            "api_key": "",
            "model_name": "gemini-4-carbon",
            "thinking_level": "medium",
            "fallback_base_url": "http://100.113.144.63:8012/v1",
            "fallback_api_key": "EMPTY",
            "fallback_model_name": "Qwen3.8-27B",
            "weight_multiplier": 4.0,
        },
    )
    assert mid_res["success"] is True
    assert mid_res["config"]["model_name"] == "gemini-4-carbon"
    assert mid_res["config"]["thinking_level"] == "medium"

    # 3. 支持切回 gemini-4-neon + xhigh（含内联简写 "google/gemini-4-neon xhigh" 自动拆分）
    saved_res = save_tier_model_config(
        "pro",
        {
            "provider_name": "Google Gemini 专业版引擎",
            "api_protocol": "gemini",
            "base_url": "",
            "api_key": "",
            "model_name": "google/gemini-4-neon xhigh",
            "thinking_level": "",
            "fallback_base_url": "http://100.113.144.63:8012/v1",
            "fallback_api_key": "EMPTY",
            "fallback_model_name": "Qwen3.8-27B",
            "weight_multiplier": 4.0,
        },
    )
    assert saved_res["success"] is True
    cfg = saved_res["config"]
    assert cfg["api_protocol"] == "gemini"
    assert cfg["base_url"] == "https://generativelanguage.googleapis.com"
    assert cfg["model_name"] == "gemini-4-neon"
    assert cfg["thinking_level"] == "xhigh"
    assert cfg["api_key"] == ""

    # 管理后台接口应透出 env_status.gemini_key_set=True、可选型号清单与思考模式，且不泄露真实密钥
    client = TestClient(app)
    admin_rec = _load_users_db()["admin"]
    headers = {"X-Vulcan-Token": issue_auth_token(admin_rec)}
    r_cfg = client.get("/api/admin/tier_models", headers=headers)
    assert r_cfg.status_code == 200
    body = r_cfg.json()
    assert body["env_status"]["gemini_key_set"] is True
    assert any(m["id"] == "gemini-4-neon" for m in body["gemini_models"])
    lvls = {t["value"] for t in body["thinking_levels"]}
    assert {"medium", "high", "xhigh"}.issubset(lvls)
    assert "unit-test-gemini-key-placeholder" not in r_cfg.text

    # 路由应自动从 .env 注入主路由 Key 与 thinking_level，并挂载备用路由
    resolved = resolve_model_for_user(username="admin", requested_model_id="pro", role="admin")
    routes = resolved["candidate_routes"]
    assert len(routes) >= 2
    assert routes[0]["api_protocol"] == "gemini"
    assert routes[0]["model_name"] == "gemini-4-neon"
    assert routes[0]["thinking_level"] == "xhigh"
    assert routes[0]["api_key"] == "unit-test-gemini-key-placeholder"
    assert routes[1]["route_label"] == "tier_pro_fallback"

    # LangGraph 适配层应构建 ChatGoogleGenerativeAI 并注入 reasoning_effort='xhigh'
    cm, meta, _cb = build_agent_chat_model(model_id="pro", username="admin", role="admin")
    assert type(cm).__name__ == "ChatGoogleGenerativeAI"
    assert getattr(cm, "reasoning_effort", None) == "xhigh"
    assert len(meta["viable_routes"]) >= 2

    # 模拟原生非流式与流式调用分发（验证 thinking_level 透传）
    captured_calls = []

    def _fake_gemini_call(**kw):
        captured_calls.append(("sync", kw["model_name"], kw["thinking_level"], kw["api_key"]))
        return "Gemini 原生响应正常", 42, 18, 10

    def _fake_gemini_stream(**kw):
        captured_calls.append(("stream", kw["model_name"], kw["thinking_level"], kw["api_key"]))
        yield ("delta", "Gemini ")
        yield ("delta", "流式正常")
        yield ("usage", (30, 12, 5))

    monkeypatch.setattr(lc, "_call_gemini_native", _fake_gemini_call)
    monkeypatch.setattr(lc, "_stream_gemini_native", _fake_gemini_stream)

    sync_res = lc.call_llm_with_usage(prompt="测试", model_id="pro", username="admin", role="admin")
    assert sync_res["text"] == "Gemini 原生响应正常"
    assert sync_res["usage"]["prompt_tokens"] == 42
    assert sync_res["usage"]["cached_tokens"] == 10

    stream_evts = list(lc.stream_llm_with_usage(prompt="流式测试", model_id="pro", username="admin", role="admin"))
    done_ev = next(e for e in stream_evts if e["type"] == "done")
    assert done_ev["text"] == "Gemini 流式正常"
    assert done_ev["usage"]["completion_tokens"] == 12
    assert captured_calls == [
        ("sync", "gemini-4-neon", "xhigh", "unit-test-gemini-key-placeholder"),
        ("stream", "gemini-4-neon", "xhigh", "unit-test-gemini-key-placeholder"),
    ]


def test_virgil_context_budget_compaction_and_400_recovery():
    """验证 32K 模型（如 Qwen3.8-27B）遇到多步并行大文档返回时自动分级压缩与损坏轮次修复，绝不爆 32768 上下文"""
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from core.pcb_agent_graph import (
        _estimate_message_tokens,
        _is_context_length_error,
        _resolve_context_token_budget,
        _trim_messages_for_llm,
    )

    assert _resolve_context_token_budget(
        {"viable_routes": [{"api_protocol": "openai", "model_name": "Qwen3.8-27B", "base_url": "http://100.113.144.63:8012/v1"}]}
    ) <= 18_000
    assert _resolve_context_token_budget(
        {"viable_routes": [{"api_protocol": "gemini", "model_name": "gemini-3.8-flash", "base_url": "https://generativelanguage.googleapis.com"}]}
    ) >= 40_000

    big_chunk = ("引脚定义 PA0-PA15 VCC GND I2C1_SCL I2C1_SDA 封装 QFN-32 4层板阻抗 50欧姆\n") * 120  # ~5500 chars
    # 模拟 2 轮共 10 个超长 ToolMessage（~55,000 chars，超过 32K 上下文）+ 上次异常中断后紧跟新 HumanMessage
    msgs = [
        HumanMessage(content="请阅读 6306 手册并设计 PCB"),
        AIMessage(
            content="",
            tool_calls=[{"id": f"c1_{i}", "name": "read_project_doc", "args": {"start_page": i}} for i in range(5)],
        ),
        *[ToolMessage(content=big_chunk, tool_call_id=f"c1_{i}", name="read_project_doc") for i in range(5)],
        AIMessage(
            content="",
            tool_calls=[{"id": f"c2_{i}", "name": "read_skill_section", "args": {"skill_name": "pcb-design-skill"}} for i in range(5)],
        ),
        *[ToolMessage(content=big_chunk, tool_call_id=f"c2_{i}", name="read_skill_section") for i in range(5)],
        HumanMessage(content="继续给出方案"),
    ]

    orig_toks = sum(_estimate_message_tokens(m) for m in msgs)
    assert orig_toks > 30_000

    trimmed = _trim_messages_for_llm(msgs, max_tail=24, token_budget=16_500)
    final_toks = sum(_estimate_message_tokens(m) for m in trimmed)
    assert final_toks <= 16_500
    # 确认异常中断遗留的 ToolMessage 后不会直接裸接 HumanMessage
    for a, b in zip(trimmed, trimmed[1:]):
        assert not (isinstance(a, ToolMessage) and isinstance(b, HumanMessage))
    # 确认 400 上下文超长错误识别准确
    assert _is_context_length_error(
        RuntimeError("Error code: 400 - This model's maximum context length is 32768 tokens")
    )

    # 模拟单轮连续 5 步 × 5 个并行工具（共 30 条消息 > max_tail=24）：
    # 首条必须是 HumanMessage，且绝不出现 AIMessage(tool_calls) 开头触发 Gemini 400 INVALID_ARGUMENT
    deep_turn = [
        HumanMessage(content="你好"),
        AIMessage(content="你好！"),
        HumanMessage(content="请设计 SW6306V 4层板"),
        HumanMessage(content="请设计 SW6306V 4层板"),  # 重复重发
    ]
    for step in range(5):
        deep_turn.append(
            AIMessage(
                content="",
                tool_calls=[{"id": f"s{step}_{k}", "name": "read_project_doc", "args": {"start_page": k + 1}} for k in range(5)],
            )
        )
        for k in range(5):
            deep_turn.append(ToolMessage(content=f"page {step}-{k}", tool_call_id=f"s{step}_{k}", name="read_project_doc"))

    gemini_trimmed = _trim_messages_for_llm(deep_turn, max_tail=24, token_budget=48_000)
    assert isinstance(gemini_trimmed[0], HumanMessage), f"首条消息必须是 HumanMessage，实际为 {type(gemini_trimmed[0])}"
    for prev_m, cur_m in zip(gemini_trimmed, gemini_trimmed[1:]):
        # 绝不能出现纯文本 AIMessage 直接接 AIMessage(tool_calls)
        if isinstance(cur_m, AIMessage) and getattr(cur_m, "tool_calls", None):
            assert isinstance(prev_m, (HumanMessage, ToolMessage))
        assert not (isinstance(prev_m, HumanMessage) and isinstance(cur_m, HumanMessage))


def test_pro_tier_antigravity_cli_routing_preserves_gemini_config(isolated_env, monkeypatch):
    """验证专业版默认接入本地 Antigravity CLI 流式设计，且完整保留 Gemini (gemini-4-neon xhigh) 配置"""
    import shutil
    import uuid
    from fastapi.testclient import TestClient
    import core.antigravity_virgil as av
    from core.copilot_engine import clear_copilot_history
    from core.model_router import get_tier_model_config, resolve_model_for_user, save_tier_model_config
    from core.turbopcb_db import db_session
    from core.user_auth import _load_users_db, issue_auth_token
    from web.server import app

    monkeypatch.setenv("GEMINI_API_KEY", "unit-test-gemini-key-placeholder")

    # 1. 新初始化库中，专业版默认启用 antigravity_cli，同时完整保留 gemini-4-neon + xhigh 配置
    pro_cfg = get_tier_model_config("pro")
    assert pro_cfg["design_engine"] == "antigravity_cli"
    assert pro_cfg["api_protocol"] == "gemini"
    assert pro_cfg["model_name"] == "gemini-4-neon"
    assert pro_cfg["thinking_level"] == "xhigh"

    std_cfg = get_tier_model_config("standard")
    assert std_cfg["design_engine"] == "codex_cli"

    # 2. 模拟本机已安装 agy，验证 /api/admin/tier_models 返回探针与配置，并可独立测试 agy
    fake_probe = {
        "installed": True,
        "path": "/mock/bin/agy",
        "version": "1.2.3-test",
        "models": [
            {"id": "gemini-4-neon-xhigh", "label": "Neon (Extra High)"},
            {"id": "claude-opus-5-5-high", "label": "Claude Opus 5.5 (High)"},
        ],
    }
    monkeypatch.setattr(av, "probe_antigravity_cli", lambda refresh=False: dict(fake_probe))
    monkeypatch.setattr(
        av,
        "test_antigravity_cli_connection",
        lambda agy_model="", agy_effort="": {
            "success": True,
            "provider": "Antigravity CLI (本地)",
            "model_name": agy_model or "gemini-4-neon-xhigh",
            "latency_ms": 120,
            "reply": "Antigravity CLI 连接正常。",
        },
    )

    client = TestClient(app)
    admin_rec = _load_users_db()["admin"]
    headers = {"X-Vulcan-Token": issue_auth_token(admin_rec)}

    r_get = client.get("/api/admin/tier_models", headers=headers)
    assert r_get.status_code == 200
    body = r_get.json()
    assert body["antigravity_cli"]["installed"] is True
    assert body["configs"]["pro"]["design_engine"] == "antigravity_cli"
    assert body["configs"]["pro"]["api_protocol"] == "gemini"
    assert body["configs"]["pro"]["model_name"] == "gemini-4-neon"
    assert body["configs"]["pro"]["thinking_level"] == "xhigh"

    # 3. 管理员保存 agy_model / agy_effort 后，Gemini API 配置丝毫不受影响
    r_save = client.post(
        "/api/admin/tier_models",
        headers=headers,
        json={
            **body["configs"]["pro"],
            "design_engine": "antigravity_cli",
            "agy_model": "gemini-4-neon-xhigh",
            "agy_effort": "xhigh",
        },
    )
    assert r_save.status_code == 200
    saved_pro = r_save.json()["config"]
    assert saved_pro["design_engine"] == "antigravity_cli"
    assert saved_pro["agy_model"] == "gemini-4-neon-xhigh"
    assert saved_pro["agy_effort"] == "xhigh"
    assert saved_pro["api_protocol"] == "gemini"
    assert saved_pro["model_name"] == "gemini-4-neon"
    assert saved_pro["thinking_level"] == "xhigh"

    # 4. 独立测试 Antigravity CLI 连通性接口
    r_test = client.post(
        "/api/admin/tier_models/test",
        headers=headers,
        json={"plan_tier": "pro", "test_target": "antigravity_cli", "agy_model": "gemini-4-neon-xhigh", "agy_effort": "xhigh"},
    )
    assert r_test.status_code == 200
    assert r_test.json()["success"] is True
    assert r_test.json()["model_name"] == "gemini-4-neon-xhigh"

    # 5. 流式调用 /api/copilot/chat/stream -> 验证真实路由到 Antigravity CLI、多轮 --resume 与计费记账
    proj_dir = os.path.join(PLATFORM_ROOT, "workspaces", f"pytest_agy_{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(proj_dir, "hardware", "out"), exist_ok=True)
    os.makedirs(os.path.join(proj_dir, "docs", "requirements"), exist_ok=True)
    with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf8") as f:
        json.dump(
            {
                "project_name": "AgyProRouteTest",
                "mechanical": {"width_mm": 80, "height_mm": 50, "layers": 4, "thickness_mm": 1.6},
                "mcu": {"model": "STM32G030F6P6", "package": "TSSOP-20"},
            },
            f,
            ensure_ascii=False,
        )
    with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf8") as f:
        json.dump([], f)
    captured_cmds: list[list[str]] = []

    def fake_execute_stream(cmd, project_dir, env):
        captured_cmds.append(list(cmd))
        turn_no = len(captured_cmds)
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "init",
                "conversation_id": "conv-agy-001",
                "init": {"model": "gemini-4-neon-xhigh"},
            },
        }
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-agy-001",
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "view_file",
                    "tool_info": {"name": "view_file", "parameters": {"AbsolutePath": os.path.join(project_dir, "spec.json")}},
                },
            },
        }
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-agy-001",
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "view_file",
                    "duration_seconds": 0.25,
                    "tool_info": {"name": "view_file", "output": "OK"},
                },
            },
        }
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-agy-001",
                    "step_index": 3,
                    "state": "ACTIVE",
                    "step_type": "agent_response",
                    "text_delta": f"第{turn_no}轮由 Antigravity CLI 专业版完成 PCB 分析。",
                },
            },
        }
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "result",
                "result": {
                    "conversation_id": "conv-agy-001",
                    "status": "SUCCESS",
                    "response": f"第{turn_no}轮由 Antigravity CLI 专业版完成 PCB 分析。",
                    "usage": {"input_tokens": 1200, "output_tokens": 300, "thinking_tokens": 200, "cache_read_tokens": 400},
                },
            },
        }
        yield {"_kind": "process_exit", "returncode": 0, "non_json_tail": []}

    monkeypatch.setattr(av, "_execute_agy_stream_once", fake_execute_stream)
    try:
        # Turn 1: 新建会话（不含 --resume），传递 --model 和 --effort
        r1 = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={"project_dir": proj_dir, "message": "请帮我评估当前 4 层板叠层与电源方案", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r1.status_code == 200
        evts1 = [json.loads(l[5:].strip()) for l in r1.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        assert any(e.get("type") == "tool_start" and e.get("tool") == "view_file" for e in evts1)
        assert any(e.get("type") == "tool_end" and e.get("ok") is True for e in evts1)
        done1 = next(e for e in evts1 if e.get("type") == "done")
        assert done1["engine_type"] == "antigravity_cli"
        assert done1["agy_conversation_id"] == "conv-agy-001"
        assert "Antigravity CLI" in done1["reply"]
        assert "--resume" not in captured_cmds[0]
        assert "--model" in captured_cmds[0] and "gemini-4-neon-xhigh" in captured_cmds[0]
        assert "--effort" in captured_cmds[0] and "xhigh" in captured_cmds[0]

        # Turn 2: 自动携带 --resume conv-agy-001 延续上下文
        r2 = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={"project_dir": proj_dir, "message": "继续细化去耦电容布局", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r2.status_code == 200
        assert "--resume" in captured_cmds[1]
        idx_res = captured_cmds[1].index("--resume")
        assert captured_cmds[1][idx_res + 1] == "conv-agy-001"

        # 计费账本已记入 antigravity_cli 调用消耗
        with db_session() as conn:
            row = conn.execute(
                "SELECT provider_id, model_name, prompt_tokens, completion_tokens, cached_tokens FROM token_usage_ledger WHERE provider_id = 'antigravity_cli' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            assert row is not None
            assert row["model_name"] == "gemini-4-neon-xhigh"
            assert row["prompt_tokens"] == 1200
            assert row["completion_tokens"] == 500
            assert row["cached_tokens"] == 400

        # 清空对话历史同步清空 agy 会话 ID
        clear_copilot_history(proj_dir, module="pcb", username="admin")
        assert av.get_agy_conversation_id(proj_dir, "admin") == ""

        # 切回 llm_api 后，resolve_model_for_user 依然完整保留 gemini-4-neon xhigh 路由
        save_tier_model_config("pro", {**saved_pro, "design_engine": "llm_api"})
        resolved_back = resolve_model_for_user("admin", role="admin", check_quota=False)
        assert resolved_back["design_engine"] == "llm_api"
        assert resolved_back["api_protocol"] == "gemini"
        assert resolved_back["model_name"] == "gemini-4-neon"
        assert resolved_back["thinking_level"] == "xhigh"
    finally:
        shutil.rmtree(proj_dir, ignore_errors=True)


def test_langgraph_visual_pdf_custom_ir_and_zoned_pcb_pipeline(isolated_env, monkeypatch):
    """验证 PDF 多模态视觉识图、完整 Custom Schematic IR 驱动落板、模块化分区布局、动态步数预算与 Antigravity 闭环提示词"""
    import shutil
    import uuid
    import fitz
    from fastapi.testclient import TestClient
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    import core.pcb_agent_graph as pag
    from core.antigravity_virgil import _build_agy_virgil_prompt
    from core.autorouter import extract_existing_pcb_placements, synthesize_or_update_real_pcb
    from core.jlc_eda_cli import run_jlc_schematic_stage
    from core.model_router import get_tier_model_config, save_tier_model_config
    from core.pcb_agent_tools import build_pcb_agent_tools
    from core.schematic_ir import load_schematic_ir
    from core.user_auth import _load_users_db, issue_auth_token
    from web.server import app

    # 1. 验证动态步数与上下文预算：Gemini 4 Neon 24 步 / 96K，本地 32K 模型 12 步 / <=18K
    gemini_meta = {"viable_routes": [{"api_protocol": "gemini", "model_name": "gemini-4-neon", "base_url": "https://generativelanguage.googleapis.com"}]}
    qwen_meta = {"viable_routes": [{"api_protocol": "openai", "model_name": "Qwen3.8-27B", "base_url": "http://100.113.144.63:8012/v1"}]}
    assert pag._resolve_context_token_budget(gemini_meta) >= 90_000
    assert pag._resolve_max_tool_steps(gemini_meta) == 24
    assert pag._model_supports_vision(gemini_meta) is True
    assert pag._resolve_context_token_budget(qwen_meta) <= 18_000
    assert pag._resolve_max_tool_steps(qwen_meta) == 12
    assert pag._model_supports_vision(qwen_meta) is False

    # 2. 创建带真实多页含矢量电路图 PDF 的测试工程
    proj_dir = os.path.join(PLATFORM_ROOT, "workspaces", f"pytest_ir_vis_{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(proj_dir, "hardware", "out"), exist_ok=True)
    os.makedirs(os.path.join(proj_dir, "docs", "requirements"), exist_ok=True)

    try:
        spec_init = {
            "project_name": "SW6306V_FastCharge",
            "mechanical": {"width_mm": 80, "height_mm": 50, "layers": 4, "thickness_mm": 1.6},
            "mcu": {"model": "SW6306V", "package": "QFN-40"},
        }
        with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf8") as f:
            json.dump(spec_init, f, ensure_ascii=False)
        with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf8") as f:
            json.dump([], f)

        # 生成含矢量矩形电路图框的 2 页 PDF（用于验证图形页自动识别与 PNG 视觉渲染）
        pdf_path = os.path.join(proj_dir, "docs", "requirements", "sw6306_demo.pdf")
        pdf_doc = fitz.open()
        p1 = pdf_doc.new_page(width=400, height=300)
        p1.insert_text((30, 40), "SW6306V 100W Buck-Boost Datasheet\nTypical Application Schematic")
        for i in range(45):
            p1.draw_line((20 + i * 4, 80), (20 + i * 4, 140))
        p2 = pdf_doc.new_page(width=400, height=300)
        p2.insert_text((30, 40), "Pinout QFN-40: VBUS, SW1, SW2, VBAT, NTC, SDA, SCL")
        pdf_doc.save(pdf_path)
        pdf_doc.close()

        # 验证 Antigravity CLI 首轮提示词包含 5 步嘉立创实操闭环与完整工具指引
        agy_prompt = _build_agy_virgil_prompt(proj_dir, "请按手册设计 SW6306V 4层板", eda_mode="jlc", is_resume=False)
        assert "render_pdf_pages_to_png" in agy_prompt
        assert "search_lcsc_devices_live" in agy_prompt
        assert "build_custom_schematic_ir" in agy_prompt
        assert "sw6306_demo.pdf (2页 PDF)" in agy_prompt

        # 3. 验证 read_project_doc 自动标注图形页建议视觉精读，且 inspect_pdf_page_visual 渲染真实 PNG
        tools_map = {t.name: t for t in build_pcb_agent_tools(proj_dir, username="admin", role="admin")}
        doc_out = json.loads(tools_map["read_project_doc"].invoke({"rel_path": "docs/requirements/sw6306_demo.pdf", "start_page": 1, "end_page": 2}))
        assert 1 in doc_out.get("visual_recommended_pages", [])
        assert "inspect_pdf_page_visual" in doc_out["content"]

        vis_out = json.loads(
            tools_map["inspect_pdf_page_visual"].invoke(
                {"rel_path": "docs/requirements/sw6306_demo.pdf", "pages": [1], "dpi": 120, "focus": "典型应用电路"}
            )
        )
        assert vis_out["ok"] is True
        assert len(vis_out["__virgil_visual_pages__"]) == 1
        assert os.path.isfile(vis_out["__virgil_visual_pages__"][0]["png_path"])

        # 屏蔽测试期间向本机打开的嘉立创桌面窗口下发实时脚本（保持单测 100% 离线隔离）
        import core.jlc_eda_cli as jlc_mod

        monkeypatch.setattr(
            jlc_mod,
            "_dispatch_to_live_eda_if_available",
            lambda username, stage, script_js, script_path: {
                "live_dispatched": False,
                "execution_mode": "cloud_fallback",
                "rpc_result": {},
            },
        )

        # 验证扩展后的 LCSC 检索可命中功率器件（SW6306 / 4.7uH / AO3400）
        lcsc_res = json.loads(tools_map["search_lcsc_parts"].invoke({"query": "sw6306 4.7uh ao3400", "limit": 8}))
        lcsc_ids = {m["lcsc_part"] for m in lcsc_res["matches"]}
        assert "C9900105803" in lcsc_ids
        assert "C167220" in lcsc_ids

        # 4. 驱动 LangGraph (Gemini 视觉 + 完整 ir_components 提案 -> 批准落板)，验证多模态图像真实送入模型且保留全部功率器件
        pro_cur = get_tier_model_config("pro")
        save_tier_model_config("pro", {**pro_cur, "design_engine": "llm_api"})

        custom_ir_comps = [
            {"designator": "J1", "value": "USB-C-16P", "package": "USB-C-SMD-16P", "lcsc_part": "C2765186", "library_type": "Basic", "zone": "edge_left", "pins": {"1": "GND", "2": "VBUS", "3": "CC1", "4": "CC2"}},
            {"designator": "U1", "value": "SW6306V", "package": "QFN-60", "lcsc_part": "C9900105803", "library_type": "Extended", "zone": "center_mcu", "pins": {"1": "VBUS", "2": "SW1", "3": "SW2", "4": "VBAT", "5": "NTC", "6": "GND"}},
            {"designator": "L1", "value": "4.7uH 10A", "package": "0805", "lcsc_part": "C167220", "library_type": "Basic", "zone": "power_stage", "pins": {"1": "SW1", "2": "SW2"}},
            {"designator": "Q1", "value": "AO3400A", "package": "SOT-23", "lcsc_part": "C20917", "library_type": "Basic", "zone": "power_stage", "pins": {"1": "HDRV", "2": "VBUS", "3": "SW1"}},
            {"designator": "R_CS", "value": "10mR 1%", "package": "1206", "lcsc_part": "C114308", "library_type": "Basic", "zone": "power_stage", "pins": {"1": "SW2", "2": "VBAT"}},
            {"designator": "R_NTC", "value": "10k NTC", "package": "0603", "lcsc_part": "C13564", "library_type": "Basic", "zone": "analog_sense", "pins": {"1": "NTC", "2": "GND"}},
            {"designator": "C1", "value": "22uF", "package": "0805", "lcsc_part": "C45783", "library_type": "Basic", "zone": "power_stage", "pins": {"1": "VBUS", "2": "GND"}},
            {"designator": "C2", "value": "100nF", "package": "0603", "lcsc_part": "C14663", "library_type": "Basic", "zone": "mcu_decouple", "pins": {"1": "+3V3", "2": "GND"}},
        ]

        seen_image_in_llm = []
        scripted_msgs = [
            AIMessage(
                content="",
                tool_calls=[{"id": "v1", "name": "inspect_pdf_page_visual", "args": {"rel_path": "docs/requirements/sw6306_demo.pdf", "pages": [1], "dpi": 120}}],
            ),
            AIMessage(
                content="已看懂典型应用原理图，现提交完整功率级 + 主控工程 IR 提案：",
                tool_calls=[
                    {
                        "id": "p1",
                        "name": "propose_pcb_design_plan",
                        "args": {
                            "title": "SW6306V 4层 Buck-Boost 快充板",
                            "summary": "基于视觉精读手册第 1 页典型应用图构建完整功率级 + 检测电路",
                            "mcu_model": "SW6306V",
                            "mcu_package": "QFN-40",
                            "layers": 4,
                            "width_mm": 80.0,
                            "height_mm": 50.0,
                            "ir_components": custom_ir_comps,
                            "run_place_and_route": False,
                        },
                    }
                ],
            ),
            AIMessage(content="已完成 SW6306V 完整工程电路 IR 与原理图生成。"),
        ]

        class VisionCheckModel(BaseChatModel):
            @property
            def _llm_type(self) -> str:
                return "vision_test"

            def bind_tools(self, tools, **kwargs):
                return self

            def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
                for m in messages:
                    if isinstance(m, HumanMessage) and isinstance(m.content, list):
                        if any(isinstance(b, dict) and b.get("type") == "image_url" and str(b["image_url"]["url"]).startswith("data:image/png;base64,") for b in m.content):
                            seen_image_in_llm.append(True)
                msg = scripted_msgs.pop(0) if scripted_msgs else AIMessage(content="done")
                return ChatResult(generations=[ChatGeneration(message=msg)])

        monkeypatch.setattr(pag, "build_agent_chat_model", lambda **kw: (VisionCheckModel(), gemini_meta, None))

        client = TestClient(app)
        admin_rec = _load_users_db()["admin"]
        headers = {"X-Vulcan-Token": issue_auth_token(admin_rec)}

        r_stream = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={"project_dir": proj_dir, "message": "请看懂 sw6306_demo.pdf 电路图并设计 4 层板", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r_stream.status_code == 200
        assert seen_image_in_llm, "Gemini 视觉模型必须收到 inspect_pdf_page_visual 渲染的 base64 图像"

        # 批准提案 -> 真实落盘 custom_ir 并执行 run_jlc_schematic_stage(preserve_custom_ir=True)
        r_res = client.post("/api/copilot/chat/resume", headers=headers, json={"project_dir": proj_dir, "approved": True})
        assert r_res.status_code == 200

        saved_ir = load_schematic_ir(proj_dir)
        assert saved_ir is not None
        assert saved_ir.get("custom_ir") is True
        saved_refs = {c["designator"] for c in saved_ir["components"]}
        assert {"J1", "U1", "L1", "Q1", "R_CS", "R_NTC", "C1", "C2"}.issubset(saved_refs)
        # 确认高电流功率网络归类为 power_high_current (0.80mm)
        net_by_name = {n["name"]: n for n in saved_ir["nets"]}
        assert net_by_name["SW1"]["net_class"] == "power_high_current"
        assert net_by_name["SW1"]["trace_width_mm"] >= 0.80

        # 再次调用 run_jlc_schematic_stage(preserve_custom_ir=True) 绝不覆盖 custom_ir
        sch_again = run_jlc_schematic_stage(proj_dir, username="admin", preserve_custom_ir=True)
        assert sch_again["success"] is True
        assert sch_again["components_count"] == len(custom_ir_comps)

        # 5. 验证 synthesize_or_update_real_pcb 直接用 custom_ir 全部器件落板并完成模块化分区布局
        pcb_res = synthesize_or_update_real_pcb(
            project_dir=proj_dir,
            spec=spec_init,
            pinout=[],
            preserve_existing_placement=False,
            run_autoroute=False,
            overwrite_sch=False,
        )
        assert pcb_res["success"] is True
        placed = extract_existing_pcb_placements(pcb_res["pcb_path"])
        assert {"L1", "Q1", "R_CS", "R_NTC"}.issubset(set(placed.keys()))
        # 验证 power_stage (L1/Q1/R_CS) 位于左上功率区，而 analog_sense (R_NTC) 远离功率开关区位于右下安静区
        assert placed["L1"]["x"] < placed["R_NTC"]["x"]
        assert placed["L1"]["y"] < placed["R_NTC"]["y"]

        # 6. 验证纯文本模型回退时 _strip_stale_images 自动剥离所有 image_url
        stripped = pag._strip_stale_images(
            [HumanMessage(content=[{"type": "text", "text": "看图"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}])],
            allow_vision=False,
        )
        assert isinstance(stripped[0].content, str)
        assert "data:image/png" not in stripped[0].content
    finally:
        shutil.rmtree(proj_dir, ignore_errors=True)


def test_standard_tier_codex_and_claude_cli_local_model_routing(isolated_env, monkeypatch):
    """验证标准版默认使用 Codex CLI、可切换 Claude Code CLI (--bare) 驱动本地模型，支持多轮续聊、代理绕过与计费"""
    import shutil
    import uuid
    from fastapi.testclient import TestClient

    import core.local_cli_virgil as lcv
    from core.copilot_engine import clear_copilot_history
    from core.model_router import get_tier_model_config
    from core.turbopcb_db import db_session
    from core.user_auth import _load_users_db, admin_delete_user, create_user_account, issue_auth_token
    from web.server import app

    # 1. 新初始化库中，标准版默认 design_engine = codex_cli，底层 Qwen3.8-27B 配置完整保留
    std_cfg = get_tier_model_config("standard")
    assert std_cfg["design_engine"] == "codex_cli"
    assert std_cfg["model_name"] == "Qwen3.8-27B"

    # 验证内网地址构建环境变量时自动绕过代理，且 Claude 剥离 /v1
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:7890")
    env_claude = lcv._build_local_cli_env("/mock/bin/claude", "claude_cli", "http://100.113.144.63:8012/v1", "EMPTY")
    assert env_claude["ANTHROPIC_BASE_URL"] == "http://100.113.144.63:8012"
    assert "HTTP_PROXY" not in env_claude and "ALL_PROXY" not in env_claude
    assert "100.113.144.63" in env_claude["NO_PROXY"]
    assert "100.64.0.0/10" in env_claude["NO_PROXY"]

    fake_probes = {
        "antigravity_cli": {"installed": True, "path": "/mock/bin/agy", "version": "1.5.25", "models": []},
        "codex_cli": {"installed": True, "path": "/mock/bin/codex", "version": "codex-cli 0.171.0"},
        "claude_cli": {"installed": True, "path": "/mock/bin/claude", "version": "2.1.251 (Claude Code)"},
    }
    monkeypatch.setattr(lcv, "probe_local_cli_engines", lambda refresh=False: dict(fake_probes))
    monkeypatch.setattr(
        lcv,
        "test_local_cli_connection",
        lambda engine, base_url, api_key, model_name: {
            "success": True,
            "provider": f"{engine} -> local",
            "model_name": model_name,
            "latency_ms": 88,
            "reply": f"{engine} 连接正常。",
        },
    )

    client = TestClient(app)
    admin_rec = _load_users_db()["admin"]
    admin_headers = {"X-Vulcan-Token": issue_auth_token(admin_rec)}

    # 创建临时标准版普通用户（测试结束自动清理，不污染 users.json）
    tmp_uname = f"std_cli_{uuid.uuid4().hex[:6]}"
    u_res = create_user_account(tmp_uname, "Pass1234!", display_name="标准版测试员", role="user")
    assert u_res.get("success") is True
    std_user_rec = _load_users_db()[tmp_uname]
    std_headers = {"X-Vulcan-Token": issue_auth_token(std_user_rec)}

    # 2. 校验 /api/admin/tier_models 返回三套 CLI 探针，并可测试 codex_cli / claude_cli
    r_get = client.get("/api/admin/tier_models", headers=admin_headers)
    assert r_get.status_code == 200
    g_body = r_get.json()
    assert g_body["cli_engines"]["codex_cli"]["installed"] is True
    assert g_body["cli_engines"]["claude_cli"]["installed"] is True
    assert g_body["configs"]["standard"]["design_engine"] == "codex_cli"

    for tgt in ("codex_cli", "claude_cli"):
        r_t = client.post(
            "/api/admin/tier_models/test",
            headers=admin_headers,
            json={"plan_tier": "standard", "test_target": tgt},
        )
        assert r_t.status_code == 200
        assert r_t.json()["success"] is True
        assert r_t.json()["model_name"] == "Qwen3.8-27B"

    # 3. 测试标准版用户在 codex_cli 模式下流式对话、工具轨迹、多轮 resume 与计费（工程放在该租户合法工作区下）
    user_ws_root = os.path.join(user_auth.USERS_WORKSPACES_ROOT, tmp_uname)
    proj_dir = os.path.join(user_ws_root, f"pytest_std_cli_{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(proj_dir, "hardware", "out"), exist_ok=True)
    os.makedirs(os.path.join(proj_dir, "docs", "requirements"), exist_ok=True)
    with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf8") as f:
        json.dump({"project_name": "StdCliBoard", "mechanical": {"width_mm": 60, "height_mm": 40, "layers": 2}, "mcu": {"model": "STM32G030F6P6"}}, f)
    with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf8") as f:
        json.dump([], f)

    captured_calls: list[dict] = []

    def fake_cli_stream(cmd, cwd, env):
        captured_calls.append({"cmd": list(cmd), "env": dict(env)})
        if "codex" in cmd[0]:
            yield {"_kind": "cli_event", "payload": {"type": "thread.started", "thread_id": "codex-tid-101"}}
            yield {"_kind": "cli_event", "payload": {"type": "item.started", "item": {"id": "it1", "type": "command_execution", "command": "/bin/zsh -lc 'cat spec.json'"}}}
            yield {"_kind": "cli_event", "payload": {"type": "item.completed", "item": {"id": "it1", "type": "command_execution", "command": "/bin/zsh -lc 'cat spec.json'", "aggregated_output": "StdCliBoard", "exit_code": 0}}}
            yield {"_kind": "cli_event", "payload": {"type": "item.completed", "item": {"id": "it2", "type": "agent_message", "text": "<think>内部思考</think>由 Codex CLI 驱动本地 Qwen3.8-27B 完成检查。"}}}
            yield {"_kind": "cli_event", "payload": {"type": "turn.completed", "usage": {"input_tokens": 1500, "cached_input_tokens": 300, "output_tokens": 120, "reasoning_output_tokens": 30}}}
            yield {"_kind": "process_exit", "returncode": 0, "non_json_tail": []}
        else:
            yield {"_kind": "cli_event", "payload": {"type": "system", "subtype": "init", "session_id": "claude-sid-202", "model": "Qwen3.8-27B"}}
            yield {"_kind": "cli_event", "payload": {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "tool_use", "id": "tu1", "name": "Read"}}}}
            yield {"_kind": "cli_event", "payload": {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "tu1", "name": "Read", "input": {"file_path": "spec.json"}}]}}}
            yield {"_kind": "cli_event", "payload": {"type": "user", "message": {"content": [{"tool_use_id": "tu1", "type": "tool_result", "content": "StdCliBoard", "is_error": False}]}}}
            yield {"_kind": "cli_event", "payload": {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "由 Claude Code CLI (--bare) 驱动本地模型完成检查。"}}}}
            yield {"_kind": "cli_event", "payload": {"type": "result", "subtype": "success", "session_id": "claude-sid-202", "result": "由 Claude Code CLI (--bare) 驱动本地模型完成检查。", "usage": {"input_tokens": 1100, "cache_read_input_tokens": 0, "output_tokens": 90}}}
            yield {"_kind": "process_exit", "returncode": 0, "non_json_tail": []}

    monkeypatch.setattr(lcv, "_execute_cli_stream_once", fake_cli_stream)

    try:
        # Codex Turn 1 + Turn 2 (resume)
        r1 = client.post(
            "/api/copilot/chat/stream",
            headers=std_headers,
            json={"project_dir": proj_dir, "message": "检查当前 2 层板规格", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r1.status_code == 200
        ev1 = [json.loads(l[5:].strip()) for l in r1.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        done1 = next(e for e in ev1 if e.get("type") == "done")
        assert done1["engine_type"] == "codex_cli"
        assert done1["cli_session_id"] == "codex-tid-101"
        assert "<think>" not in done1["reply"] and "Codex CLI" in done1["reply"]
        assert any(e.get("type") == "tool_start" for e in ev1) and any(e.get("type") == "tool_end" for e in ev1)

        r2 = client.post(
            "/api/copilot/chat/stream",
            headers=std_headers,
            json={"project_dir": proj_dir, "message": "继续建议电源滤波方案", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r2.status_code == 200
        assert "resume" in captured_calls[1]["cmd"] and "codex-tid-101" in captured_calls[1]["cmd"]

        # 管理员在后台将标准版切换为 claude_cli，不丢失本地 Qwen3.8-27B 配置
        r_sw = client.post(
            "/api/admin/tier_models",
            headers=admin_headers,
            json={**g_body["configs"]["standard"], "design_engine": "claude_cli"},
        )
        assert r_sw.status_code == 200
        assert r_sw.json()["config"]["design_engine"] == "claude_cli"
        assert r_sw.json()["config"]["model_name"] == "Qwen3.8-27B"

        # Claude Code Turn 1 + Turn 2 (resume)
        r3 = client.post(
            "/api/copilot/chat/stream",
            headers=std_headers,
            json={"project_dir": proj_dir, "message": "用 Claude CLI 检查工程", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r3.status_code == 200
        ev3 = [json.loads(l[5:].strip()) for l in r3.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        done3 = next(e for e in ev3 if e.get("type") == "done")
        assert done3["engine_type"] == "claude_cli"
        assert done3["cli_session_id"] == "claude-sid-202"
        assert "--bare" in captured_calls[2]["cmd"]
        assert "Claude Code CLI" in done3["reply"]

        r4 = client.post(
            "/api/copilot/chat/stream",
            headers=std_headers,
            json={"project_dir": proj_dir, "message": "继续", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r4.status_code == 200
        assert "--resume" in captured_calls[3]["cmd"] and "claude-sid-202" in captured_calls[3]["cmd"]

        # 校验账本记录了 codex_cli 与 claude_cli 消耗
        with db_session() as conn:
            provs = {
                r["provider_id"]
                for r in conn.execute("SELECT DISTINCT provider_id FROM token_usage_ledger WHERE username = ?", (tmp_uname,)).fetchall()
            }
            assert {"codex_cli", "claude_cli"}.issubset(provs)

        # 清空对话历史同步清除 Codex/Claude 会话 ID
        clear_copilot_history(proj_dir, module="pcb", username=tmp_uname)
        assert lcv.get_cli_session_id(proj_dir, tmp_uname, "codex_cli") == ""
        assert lcv.get_cli_session_id(proj_dir, tmp_uname, "claude_cli") == ""
    finally:
        shutil.rmtree(proj_dir, ignore_errors=True)
        shutil.rmtree(user_ws_root, ignore_errors=True)
        admin_delete_user(tmp_uname, delete_workspace=True)


def test_daily_token_usage_prompt_logging_and_cli_live_log(isolated_env, monkeypatch):
    """验证：
    1. 维吉尔专业版 (`antigravity_cli`) 实时流式产出 `cli_log` 事件（init/思考/命令与输出/完成），
       并在 `done` 与 `copilot_history.json` 中落盘 `cli_log` 与单次 `token_usage`（含 session_reused 标记）。
    2. 同一工程第二轮对话复用同一个 `conversation_id`（`session_reused=True`）。
    3. 每次请求都会在 `token_usage_ledger` 中记录 `user_prompt`、`thinking_tokens`、`session_id`、`engine_type`。
    4. 管理后台 `/api/admin/usage/daily` 与 `/api/admin/usage/requests` 按用户×自然日准确统计，
       完整返回用户提问原文并支持检索与日期筛选；普通用户访问返回 403。
    5. `TurboPcbBillingCallback` 也能记录 `user_prompt` 并返回 `get_turn_usage_summary()`。
    """
    import uuid
    import shutil
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    import core.antigravity_virgil as av
    from core.agent_llm_adapter import TurboPcbBillingCallback
    from core.billing_engine import change_subscription_plan
    from core.copilot_engine import get_copilot_history
    from core.user_auth import _load_users_db, admin_delete_user, create_user_account, issue_auth_token
    from web.server import app

    client = TestClient(app)
    admin_rec = _load_users_db()["admin"]
    admin_headers = {"X-Vulcan-Token": issue_auth_token(admin_rec)}

    tmp_uname = f"usage_u_{uuid.uuid4().hex[:6]}"
    created = create_user_account(tmp_uname, "UsagePass123!", display_name="账单测试用户", role="user")
    assert created.get("success") is True
    change_subscription_plan(tmp_uname, "pro", billing_cycle="monthly", note="pytest pro usage")
    user_rec = _load_users_db()[tmp_uname]
    user_headers = {"X-Vulcan-Token": issue_auth_token(user_rec)}

    monkeypatch.setattr(
        av,
        "probe_antigravity_cli",
        lambda refresh=False: {
            "installed": True,
            "path": "/usr/local/bin/agy",
            "version": "1.5.25",
            "models": [{"id": "gemini-4-neon-xhigh", "label": "Neon (Extra High)"}],
            "error": "",
        },
    )

    user_ws_root = os.path.join(user_auth.USERS_WORKSPACES_ROOT, tmp_uname)
    proj_dir = os.path.join(user_ws_root, f"pytest_agy_usage_{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(proj_dir, "hardware", "out"), exist_ok=True)
    with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf8") as f:
        json.dump({"project_name": "UsageBoard", "mechanical": {"width_mm": 80, "height_mm": 50, "layers": 4}}, f)
    with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf8") as f:
        json.dump([], f)

    def fake_agy_stream(cmd, cwd, env):
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "init",
                "conversation_id": "agy-conv-usage-001",
                "init": {"model": "gemini-4-neon-xhigh", "cwd": cwd},
            },
        }
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "duration_seconds": 3.4,
                    "usage": {"input_tokens": 2000, "output_tokens": 50, "thinking_tokens": 420},
                },
            },
        }
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "ls -la hardware", "toolSummary": "Check hardware files"},
                    },
                },
            },
        }
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "duration_seconds": 0.4,
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "ls -la hardware"},
                        "output": "out/\nschematic_ir.json",
                    },
                },
            },
        }
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "ACTIVE",
                    "step_type": "agent_response",
                    "text_delta": "已完成 4 层板电源分区与阻抗核对。",
                },
            },
        }
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "result",
                "result": {
                    "conversation_id": "agy-conv-usage-001",
                    "status": "SUCCESS",
                    "duration_seconds": 5.2,
                    "response": "已完成 4 层板电源分区与阻抗核对。",
                    "usage": {
                        "input_tokens": 6000,
                        "output_tokens": 350,
                        "thinking_tokens": 420,
                        "cache_read_tokens": 1200,
                    },
                },
            },
        }
        yield {"_kind": "process_exit", "returncode": 0, "non_json_tail": []}

    monkeypatch.setattr(av, "_execute_agy_stream_once", fake_agy_stream)

    try:
        prompt_1 = "请帮我检查 4 层板 USB PD 与 SW6306V 功率回路设计"
        r1 = client.post(
            "/api/copilot/chat/stream",
            headers=user_headers,
            json={"project_dir": proj_dir, "message": prompt_1, "module": "pcb", "eda_mode": "jlc"},
        )
        assert r1.status_code == 200
        ev1 = [json.loads(l[5:].strip()) for l in r1.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        cli_lines = [e["line"] for e in ev1 if e.get("type") == "cli_log"]
        assert any("[agy]" in ln and "新建会话" in ln for ln in cli_lines)
        assert any("[思考]" in ln and "thinking" in ln for ln in cli_lines)
        assert any("$ ls -la hardware" in ln for ln in cli_lines)
        assert any("schematic_ir.json" in ln for ln in cli_lines)
        assert any("[完成]" in ln for ln in cli_lines)

        done1 = next(e for e in ev1 if e.get("type") == "done")
        assert done1["session_reused"] is False
        assert done1["cli_log"] and "$ ls -la hardware" in done1["cli_log"]
        tu1 = done1["token_usage"]
        assert tu1["prompt_tokens"] == 6000
        assert tu1["completion_tokens"] == 770  # 350 output + 420 thinking
        assert tu1["thinking_tokens"] == 420
        assert tu1["cached_tokens"] == 1200
        assert tu1["total_tokens"] == 6770
        assert tu1["weighted_tokens"] > 0
        assert tu1["session_reused"] is False

        # 第 2 轮复用同一 agy session
        prompt_2 = "把 VBUS 走线宽度加粗到 1.5mm"
        r2 = client.post(
            "/api/copilot/chat/stream",
            headers=user_headers,
            json={"project_dir": proj_dir, "message": prompt_2, "module": "pcb", "eda_mode": "jlc"},
        )
        assert r2.status_code == 200
        ev2 = [json.loads(l[5:].strip()) for l in r2.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        assert any("续聊同一会话" in e.get("line", "") for e in ev2 if e.get("type") == "cli_log")
        done2 = next(e for e in ev2 if e.get("type") == "done")
        assert done2["session_reused"] is True
        assert done2["token_usage"]["session_reused"] is True

        # 校验历史落盘包含 cli_log 与 token_usage
        hist = get_copilot_history(proj_dir)
        asst_msgs = [m for m in hist["pcb"] if m.get("role") == "assistant"]
        assert len(asst_msgs) == 2
        assert asst_msgs[0]["token_usage"]["total_tokens"] == 6770
        assert "$ ls -la hardware" in asst_msgs[0]["cli_log"]

        # 校验 TurboPcbBillingCallback 记录 user_prompt 与汇总
        cb = TurboPcbBillingCallback(
            username=tmp_uname,
            role="user",
            project_dir=proj_dir,
            task_type="pcb_agent",
            model_tier="pro",
            provider_id="google_gemini",
            catalog_model_id="gemini-4-neon",
            user_prompt="LangGraph 回调测试提问内容",
            session_id="lg-sess-99",
            engine_type="langgraph",
        )
        fake_msg = SimpleNamespace(
            content="回复",
            usage_metadata={
                "input_tokens": 500,
                "output_tokens": 120,
                "input_token_details": {"cache_read": 100},
                "output_token_details": {"reasoning": 40},
            },
        )
        fake_resp = SimpleNamespace(generations=[[SimpleNamespace(message=fake_msg)]], llm_output={})
        cb.on_llm_end(fake_resp)
        cb_sum = cb.get_turn_usage_summary()
        assert cb_sum["total_tokens"] == 620
        assert cb_sum["thinking_tokens"] == 40
        assert cb_sum["cached_tokens"] == 100
        assert cb_sum["llm_calls"] == 1

        # 校验非管理员访问被拒绝 403
        assert client.get("/api/admin/usage/daily", headers=user_headers).status_code == 403
        assert client.get("/api/admin/usage/requests", headers=user_headers).status_code == 403

        # 校验管理员按日统计接口
        r_daily = client.get(f"/api/admin/usage/daily?days=7&username={tmp_uname}", headers=admin_headers)
        assert r_daily.status_code == 200
        d_body = r_daily.json()
        assert d_body["success"] is True
        assert d_body["summary"]["today_requests"] == 3
        assert d_body["summary"]["today_raw_tokens"] == 6770 * 2 + 620
        assert len(d_body["daily_rows"]) == 1
        row0 = d_body["daily_rows"][0]
        assert row0["username"] == tmp_uname
        assert row0["requests"] == 3
        assert row0["thinking_tokens"] == 420 * 2 + 40

        # 校验管理员每次请求与提问原文查询接口（含关键词搜索）
        r_reqs = client.get(f"/api/admin/usage/requests?username={tmp_uname}", headers=admin_headers)
        assert r_reqs.status_code == 200
        req_body = r_reqs.json()
        assert req_body["total_count"] == 3
        prompts_logged = {it["user_prompt"] for it in req_body["items"]}
        assert {prompt_1, prompt_2, "LangGraph 回调测试提问内容"} == prompts_logged

        r_search = client.get(
            f"/api/admin/usage/requests?username={tmp_uname}&q=SW6306V",
            headers=admin_headers,
        )
        assert r_search.status_code == 200
        s_items = r_search.json()["items"]
        assert len(s_items) == 1
        assert s_items[0]["user_prompt"] == prompt_1
        assert s_items[0]["session_id"] == "agy-conv-usage-001"
        assert s_items[0]["engine_type"] == "antigravity_cli"
    finally:
        shutil.rmtree(proj_dir, ignore_errors=True)
        shutil.rmtree(user_ws_root, ignore_errors=True)
        admin_delete_user(tmp_uname, delete_workspace=True)


def test_virgil_multi_session_archive_switch_restore_and_delete(isolated_env, monkeypatch):
    """验证维吉尔多会话归档、清空后一键恢复原对话（含消息与 agy --resume 上下文）、新建切换及永久删除。"""
    import uuid
    import shutil
    from fastapi.testclient import TestClient
    import core.antigravity_virgil as av
    from core.billing_engine import change_subscription_plan
    from core.user_auth import _load_users_db, admin_delete_user, create_user_account, issue_auth_token
    from web.server import app

    client = TestClient(app)
    tmp_uname = f"sess_u_{uuid.uuid4().hex[:6]}"
    created = create_user_account(tmp_uname, "SessPass123!", display_name="会话测试用户", role="user")
    assert created.get("success") is True
    change_subscription_plan(tmp_uname, "pro", billing_cycle="monthly", note="pytest sessions")
    user_rec = _load_users_db()[tmp_uname]
    headers = {"X-Vulcan-Token": issue_auth_token(user_rec)}

    monkeypatch.setattr(
        av,
        "probe_antigravity_cli",
        lambda refresh=False: {
            "installed": True,
            "path": "/usr/local/bin/agy",
            "version": "1.5.25",
            "models": [{"id": "gemini-4-neon-xhigh", "label": "Neon (Extra High)"}],
            "error": "",
        },
    )

    user_ws_root = os.path.join(user_auth.USERS_WORKSPACES_ROOT, tmp_uname)
    proj_dir = os.path.join(user_ws_root, f"pytest_sessions_{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(proj_dir, "hardware", "out"), exist_ok=True)
    with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf8") as f:
        json.dump({"project_name": "SessionBoard", "mechanical": {"width_mm": 60, "height_mm": 40, "layers": 4}}, f)
    with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf8") as f:
        json.dump([], f)

    captured_cmds: list[list[str]] = []
    conv_seq = ["agy-sess-ALPHA", "agy-sess-BETA", "agy-sess-ALPHA"]

    def fake_agy_stream(cmd, cwd, env):
        captured_cmds.append(list(cmd))
        idx = min(len(captured_cmds) - 1, len(conv_seq) - 1)
        cid = conv_seq[idx]
        yield {"_kind": "agy_event", "payload": {"event": "init", "conversation_id": cid, "init": {"model": "gemini-4-neon-xhigh"}}}
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "result",
                "result": {
                    "conversation_id": cid,
                    "status": "SUCCESS",
                    "duration_seconds": 1.2,
                    "response": f"来自会话 {cid} 的回复。",
                    "usage": {"input_tokens": 1000, "output_tokens": 100, "thinking_tokens": 50, "cache_read_tokens": 0},
                },
            },
        }
        yield {"_kind": "process_exit", "returncode": 0, "non_json_tail": []}

    monkeypatch.setattr(av, "_execute_agy_stream_once", fake_agy_stream)

    try:
        # 1. 第 1 个会话发一条消息 -> 自动归档到历史会话
        r1 = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={"project_dir": proj_dir, "message": "第一个话题：评估 USB-C PD 供电方案", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r1.status_code == 200
        assert av.get_agy_conversation_id(proj_dir, tmp_uname) == "agy-sess-ALPHA"

        r_list1 = client.get(f"/api/copilot/sessions?project_dir={proj_dir}", headers=headers)
        assert r_list1.status_code == 200
        s1_list = r_list1.json()["sessions"]
        assert len(s1_list) == 1
        sess_a_id = s1_list[0]["id"]
        assert "第一个话题" in s1_list[0]["title"]
        assert s1_list[0]["has_cli_session"] is True

        # 2. 点击「清空对话」 -> 画面清空 & live agy_conversation_id 归零，但原会话仍保存在历史列表！
        r_clear = client.post("/api/copilot/clear", headers=headers, json={"project_dir": proj_dir})
        assert r_clear.status_code == 200
        assert r_clear.json()["history"]["pcb"] == []
        assert av.get_agy_conversation_id(proj_dir, tmp_uname) == ""
        sess_ids_after_clear = [s["id"] for s in r_clear.json()["sessions"]]
        assert sess_a_id in sess_ids_after_clear

        # 3. 在新会话中发消息 -> 启动全新的 agy-sess-BETA（不携带 --resume）
        r2 = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={"project_dir": proj_dir, "message": "第二个话题：检查晶振布局", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r2.status_code == 200
        assert "--resume" not in captured_cmds[1]
        assert av.get_agy_conversation_id(proj_dir, tmp_uname) == "agy-sess-BETA"

        r_list2 = client.get(f"/api/copilot/sessions?project_dir={proj_dir}", headers=headers)
        s2_list = r_list2.json()["sessions"]
        assert len(s2_list) == 2
        sess_b_id = next(s["id"] for s in s2_list if s["id"] != sess_a_id)

        # 4. 切换恢复回第 1 个会话 -> 恢复聊天记录 + 恢复 agy-sess-ALPHA -> 下一条消息自动 --resume agy-sess-ALPHA！
        r_sw = client.post(
            "/api/copilot/sessions/switch",
            headers=headers,
            json={"project_dir": proj_dir, "session_id": sess_a_id},
        )
        assert r_sw.status_code == 200
        sw_body = r_sw.json()
        assert sw_body["success"] is True
        assert len(sw_body["history"]["pcb"]) == 2
        assert "第一个话题" in sw_body["history"]["pcb"][0]["content"]
        assert av.get_agy_conversation_id(proj_dir, tmp_uname) == "agy-sess-ALPHA"

        r3 = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={"project_dir": proj_dir, "message": "继续补充 TVS 防护", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r3.status_code == 200
        assert "--resume" in captured_cmds[2] and "agy-sess-ALPHA" in captured_cmds[2]
        ev3 = [json.loads(l[5:].strip()) for l in r3.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        done3 = next(e for e in ev3 if e.get("type") == "done")
        assert done3["session_reused"] is True

        # 5. 删除第 2 个会话 -> 仅保留第 1 个会话；再删除第 1 个会话 -> 干净归零
        r_del_b = client.post(
            "/api/copilot/sessions/delete",
            headers=headers,
            json={"project_dir": proj_dir, "session_id": sess_b_id},
        )
        assert r_del_b.status_code == 200
        assert [s["id"] for s in r_del_b.json()["sessions"]] == [sess_a_id]

        r_del_a = client.post(
            "/api/copilot/sessions/delete",
            headers=headers,
            json={"project_dir": proj_dir, "session_id": sess_a_id},
        )
        assert r_del_a.status_code == 200
        assert r_del_a.json()["sessions"] == []
        assert r_del_a.json()["history"]["pcb"] == []
        assert av.get_agy_conversation_id(proj_dir, tmp_uname) == ""

        # 6. 验证 --resume 续聊时 agy 累计 usage 仅按本轮增量计费 + print_timeout 保留会话并追加续跑提示
        assert "3600s" in av._build_agy_command("/usr/local/bin/agy", "hi")
        cum_turns = [
            {"in": 10000, "out": 500, "think": 200, "cache": 4000, "timeout": False},
            {"in": 14000, "out": 800, "think": 350, "cache": 6500, "timeout": True},
        ]
        turn_i = {"n": 0}

        def fake_cum_stream(cmd, cwd, env):
            cfg_t = cum_turns[turn_i["n"]]
            turn_i["n"] += 1
            yield {"_kind": "agy_event", "payload": {"event": "init", "conversation_id": "agy-cum-1", "init": {"model": "gemini-4-neon-xhigh"}}}
            if cfg_t["timeout"]:
                yield {"_kind": "raw_line", "line": 'AGY_ERROR: {"reason":"print_timeout","status":"DEADLINE_EXCEEDED"}'}
            yield {
                "_kind": "agy_event",
                "payload": {
                    "event": "result",
                    "result": {
                        "conversation_id": "agy-cum-1",
                        "status": "DEADLINE_EXCEEDED" if cfg_t["timeout"] else "SUCCESS",
                        "duration_seconds": 36000.0 if cfg_t["timeout"] else 12.0,
                        "response": "阶段性进度已保存。",
                        "usage": {
                            "input_tokens": cfg_t["in"],
                            "output_tokens": cfg_t["out"],
                            "thinking_tokens": cfg_t["think"],
                            "cache_read_tokens": cfg_t["cache"],
                        },
                    },
                },
            }
            yield {"_kind": "process_exit", "returncode": 1 if cfg_t["timeout"] else 0, "non_json_tail": []}

        monkeypatch.setattr(av, "_execute_agy_stream_once", fake_cum_stream)

        rt1 = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={"project_dir": proj_dir, "message": "第一轮", "module": "pcb", "eda_mode": "jlc"},
        )
        ev_t1 = [json.loads(l[5:].strip()) for l in rt1.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        done_t1 = next(e for e in ev_t1 if e.get("type") == "done")
        assert done_t1["token_usage"]["prompt_tokens"] == 10000
        assert done_t1["token_usage"]["thinking_tokens"] == 200

        rt2 = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={"project_dir": proj_dir, "message": "第二轮", "module": "pcb", "eda_mode": "jlc"},
        )
        ev_t2 = [json.loads(l[5:].strip()) for l in rt2.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        done_t2 = next(e for e in ev_t2 if e.get("type") == "done")
        # 必须只按增量计费 (14000-10000=4000, 800-500=300, 350-200=150, 6500-4000=2500)，不重复计入第一轮！
        assert done_t2["token_usage"]["prompt_tokens"] == 4000
        assert done_t2["token_usage"]["thinking_tokens"] == 150
        assert done_t2["token_usage"]["completion_tokens"] == 450
        assert done_t2["token_usage"]["cached_tokens"] == 2500
        assert "继续" in done_t2["reply"] and "时间上限" in done_t2["reply"]
        assert av.get_agy_conversation_id(proj_dir, tmp_uname) == "agy-cum-1"
    finally:
        shutil.rmtree(proj_dir, ignore_errors=True)
        shutil.rmtree(user_ws_root, ignore_errors=True)
        admin_delete_user(tmp_uname, delete_workspace=True)


def test_native_lceda_direct_drive_prompts_and_drc_parsers(tmp_path):
    """验证原生嘉立创 CLI 直驱提示词（首轮 + 续聊双注入禁 KiCad 与手写布线器）、DRC/ERC 标准化解析与防重叠布局"""
    from core.antigravity_virgil import _build_agy_virgil_prompt
    from core.local_cli_virgil import _build_local_cli_system_brief
    from core.autorouter import run_freerouting_on_dsn
    from core.jlc_eda_cli import (
        _normalize_lceda_erc,
        _normalize_lceda_pcb_drc,
        _compute_zone_pcb_placements_mil,
        _estimate_footprint_mil,
    )

    assert callable(run_freerouting_on_dsn)

    proj_dir = str(tmp_path / "demo_6306")
    os.makedirs(os.path.join(proj_dir, "hardware"), exist_ok=True)
    os.makedirs(os.path.join(proj_dir, "docs"), exist_ok=True)

    first_prompt = _build_agy_virgil_prompt(proj_dir, "请帮我画一块 4 层快充板", is_resume=False)
    resume_prompt = _build_agy_virgil_prompt(proj_dir, "继续", is_resume=True)
    std_brief = _build_local_cli_system_brief(proj_dir, eda_mode="jlc")

    for label, txt in (("agy_first", first_prompt), ("agy_resume", resume_prompt), ("local_cli", std_brief)):
        assert "run_lceda_native_freerouting" in txt or "run_freerouting_autoroute" in txt, f"{label} missing freerouting rule"
        assert "KiCad" in txt and ("严禁" in txt or "禁止" in txt), f"{label} missing no-KiCad rule"
        assert ".eprj3" in txt, f"{label} missing native .eprj3 target"
        assert "简体中文" in txt, f"{label} missing Simplified Chinese output rule"

    # 验证 187 器件大板原理图自动分页规划（每页严格落在图框内且零重叠）
    from core.jlc_eda_cli import _plan_native_schematic_layout

    big_comps = [
        {"designator": f"U{i}", "lcsc_part": "C54431807", "zone": "center_mcu", "pins": {str(p): f"N{p}" for p in range(1, 33)}}
        for i in range(1, 5)
    ] + [
        {"designator": f"R{i}", "lcsc_part": "C21190", "zone": "power_stage" if i % 2 == 0 else "periph_right", "pins": {"1": "VCC", "2": "GND"}}
        for i in range(1, 184)
    ]
    pg_cnt, planned_big = _plan_native_schematic_layout(big_comps)
    assert pg_cnt >= 8
    assert len(planned_big) == 187
    for item in planned_big:
        assert 100 <= item["x"] <= 1040 and 100 <= item["y"] <= 720

    # 验证原生 ERC 标准化
    erc_norm = _normalize_lceda_erc(
        [
            {"type": "error", "ruleType": "PIN_CONFLICT", "message": "电源引脚冲突"},
            {"type": "warn", "ruleType": "ONENETNAME", "message": "重复网络名"},
        ],
        "demo.eprj3",
    )
    assert erc_norm["source"] == "lceda_pro_native"
    assert erc_norm["error_count"] == 1
    assert erc_norm["warning_count"] == 1

    # 验证原生 IPCB_DrcResult / IPCB_DrcViolation 标准化
    drc_norm = _normalize_lceda_pcb_drc(
        {
            "state": "failed",
            "totalCount": 2,
            "violations": [
                {
                    "errorType": "Safe Spacing",
                    "ruleName": "copperThickness1oz",
                    "explanation": "Pad to Pad clearance < 5mil",
                    "obj1": "U1.1",
                    "obj2": "C1.2",
                    "position": {"x": 2000, "y": 2000},
                    "layerIds": [1],
                },
                {
                    "errorType": "Unconnected",
                    "ruleName": "Common",
                    "explanation": "Net LED_A ratline open",
                    "obj1": "R1.2",
                    "obj2": "D1.2",
                    "position": {"x": 2100, "y": 2050},
                    "layerIds": [1],
                },
            ],
        }
    )
    assert drc_norm["source"] == "lceda_pro_native"
    assert drc_norm["violations_count"] == 1
    assert drc_norm["unconnected_count"] == 1
    assert drc_norm["violations"][0]["type"] == "Safe Spacing"
    assert "U1.1 <-> C1.2" in drc_norm["violations"][0]["description"]

    # 验证紧凑板 40x30mm 碰撞盒零重叠布局
    comps = [
        {"designator": "U1", "package": "SOT-223", "zone": "power_reg"},
        {"designator": "C1", "package": "0805", "zone": "power_reg"},
        {"designator": "C2", "package": "0805", "zone": "power_reg"},
        {"designator": "C3", "package": "0603", "zone": "power_reg"},
        {"designator": "R1", "package": "0603", "zone": "periph_right"},
        {"designator": "D1", "package": "0603", "zone": "periph_right"},
    ]
    placed = _compute_zone_pcb_placements_mil(comps, width_mm=40.0, height_mm=30.0)
    assert len(placed) == 6
    boxes_by_layer = {1: [], 2: []}
    for c in comps:
        p = placed[c["designator"]]
        bw, bh = _estimate_footprint_mil(c)
        box = (p["x"] - bw / 2.0 + 1.0, p["y"] - bh / 2.0 + 1.0, p["x"] + bw / 2.0 - 1.0, p["y"] + bh / 2.0 - 1.0)
        for ob in boxes_by_layer[p["layer"]]:
            assert (box[2] <= ob[0] or box[0] >= ob[2] or box[3] <= ob[1] or box[1] >= ob[3]), f"Overlap detected: {c['designator']}"
        boxes_by_layer[p["layer"]].append(box)

    # 验证内置精选规范库已去 KiCad、去假下载数/星标与占位外链
    from core.skill_marketplace import MARKETPLACE_CATALOG, list_all_skills_and_marketplace

    cat_ids = {item["id"] for item in MARKETPLACE_CATALOG}
    assert "lceda-pro-high-speed-emc" in cat_ids
    assert "kicad-10-high-speed-emc" not in cat_ids
    for item in MARKETPLACE_CATALOG:
        assert "downloads" not in item and "stars" not in item
        assert item.get("source_url", "") == ""
        assert item.get("source_site") == "平台内置精选"
        blob = json.dumps(item, ensure_ascii=False).lower()
        assert "kicad" not in blob and "edge.cuts" not in blob
    reg = list_all_skills_and_marketplace()
    assert any(m["id"] == "lceda-pro-high-speed-emc" for m in reg["marketplace"])
    # 验证 YAML 块标量 (>-) 摘要解析不再输出字面量 ">-"
    for inst_sk in reg["installed"]:
        assert inst_sk.get("summary") not in (">-", ">", "|-", "|")
        if inst_sk["id"] == "pcb-design-instruction":
            assert "PCB" in (inst_sk.get("summary") or "")

    # 验证纯原生 .eprj3 工程（零 .kicad_* 文件）在详情、BOM、DFM、导出、2D 预览与全量体检中全链路通畅
    import shutil
    import uuid
    from core.project_manager import get_project_details, run_full_verification_audit
    from core.scaffold_generator import export_easyeda_pro_package, export_production_package, render_project_2d_svg

    pure_dir = os.path.join(PLATFORM_ROOT, "workspaces", f"pytest_pure_eprj3_{uuid.uuid4().hex[:6]}")
    try:
        os.makedirs(os.path.join(pure_dir, "hardware", "jlc_eda", "PureBoard"), exist_ok=True)
        os.makedirs(os.path.join(pure_dir, "hardware", "out"), exist_ok=True)
        with open(os.path.join(pure_dir, "spec.json"), "w", encoding="utf8") as f:
            json.dump({"project_name": "PureBoard", "mechanical": {"width_mm": 60, "height_mm": 40, "layers": 4}}, f)
        with open(os.path.join(pure_dir, "pinout.json"), "w", encoding="utf8") as f:
            json.dump([{"pin": "PA13", "net_name": "SWDIO", "function": "SWD"}], f)
        with open(os.path.join(pure_dir, "hardware", "jlc_eda", "PureBoard", "PureBoard.eprj3"), "w", encoding="utf8") as f:
            json.dump({"name": "PureBoard"}, f)
        with open(os.path.join(pure_dir, "hardware", "out", "erc.json"), "w", encoding="utf8") as f:
            json.dump({"source": "lceda_pro_native", "error_count": 0, "warning_count": 0, "sheets": [{"path": "/", "violations": []}]}, f)
        with open(os.path.join(pure_dir, "hardware", "out", "drc.json"), "w", encoding="utf8") as f:
            json.dump({"source": "lceda_pro_native", "violations_count": 0, "unconnected_count": 0, "violations": [], "unconnected_items": []}, f)
        with open(os.path.join(pure_dir, "hardware", "out", "render_2d_pcb.svg"), "w", encoding="utf8") as f:
            f.write("<svg></svg>")
        with open(os.path.join(pure_dir, "hardware", "out", "render_2d_sch.svg"), "w", encoding="utf8") as f:
            f.write("<svg></svg>")
        with open(os.path.join(pure_dir, "hardware", "out", "PureBoard_JLCPCB_Gerber.zip"), "wb") as f:
            f.write(b"PK\x03\x04" + b"0" * 64)
        with open(os.path.join(pure_dir, "hardware", "out", "PureBoard_JLC_BOM.csv"), "w", encoding="utf-8-sig") as f:
            f.write("Comment,Designator,Footprint,LCSC Part #,Quantity\n100nF,\"C1,C2,C3\",0603,C14663,3\n10k,R1,0603,C25804,1\n")
        with open(os.path.join(pure_dir, "hardware", "out", "PureBoard_JLC_CPL.csv"), "w", encoding="utf8") as f:
            f.write("Designator,Mid X,Mid Y,Layer,Rotation\nR1,10mm,10mm,Top,0\n")

        det = get_project_details(pure_dir)
        hw_d = det["hardware"]
        assert hw_d["primary_eprj3"].endswith("PureBoard.eprj3")
        assert hw_d["primary_pcb"].endswith("PureBoard.eprj3")
        assert hw_d["primary_sch"].endswith("PureBoard.eprj3")
        assert len(hw_d["bom_rows"]) == 2
        assert hw_d["jlc_dfm"]["total_parts"] == 4
        assert hw_d["drc"]["violations_count"] == 0

        ez_res = export_easyeda_pro_package(pure_dir)
        assert ez_res["success"] is True and ez_res["project_format"] == "eprj3"
        prod_res = export_production_package(pure_dir)
        assert prod_res["success"] is True and prod_res["gerber_zip"].endswith(".zip")
        svg_res = render_project_2d_svg(pure_dir)
        assert svg_res["success"] is True

        # 全程不得反向生成任何 .kicad_* 文件
        assert not [fn for fn in os.listdir(os.path.join(pure_dir, "hardware")) if ".kicad_" in fn]

        audit_res = run_full_verification_audit(project_dir=pure_dir, run_live_tools=False)
        assert audit_res["success"] is True
        dim2 = audit_res["audit"]["dimensions"]["kicad_drc"]
        assert dim2["score"] == 100 and dim2["status"] == "pass"
    finally:
        shutil.rmtree(pure_dir, ignore_errors=True)


def test_native_eprj3_drc_bom_bundle_and_remediation_safety(monkeypatch):
    """全面回归：纯 .eprj3 下 /api/verify/drc、安全版 BOM 基础库优化/编辑、全套交付包、体检工具链判定、自动矫正与快照/文件分类。"""
    import csv
    import shutil
    import uuid
    import zipfile
    from fastapi.testclient import TestClient
    from web.server import app
    from core.user_auth import issue_auth_token
    from core.project_manager import (
        export_all_in_one_bundle,
        run_full_verification_audit,
        auto_correct_project_issues,
        _classify_file_preview_kind,
    )
    from core.scaffold_generator import optimize_bom_to_jlc_basic, update_bom_lcsc_item
    from core.copilot_engine import _capture_workspace_snapshot
    import core.jlc_eda_cli as jlc_cli

    pure_dir = os.path.join(PLATFORM_ROOT, "workspaces", f"pytest_eprj3_full_{uuid.uuid4().hex[:6]}")
    try:
        os.makedirs(os.path.join(pure_dir, "hardware", "jlc_eda", "PowerBoard", "sch", "Schematic1"), exist_ok=True)
        os.makedirs(os.path.join(pure_dir, "hardware", "jlc_eda", "PowerBoard", "pcb"), exist_ok=True)
        os.makedirs(os.path.join(pure_dir, "hardware", "out"), exist_ok=True)

        with open(os.path.join(pure_dir, "spec.json"), "w", encoding="utf8") as f:
            json.dump({"project_name": "PowerBoard", "mechanical": {"width_mm": 80, "height_mm": 50, "layers": 4}}, f)
        with open(os.path.join(pure_dir, "pinout.json"), "w", encoding="utf8") as f:
            json.dump([{"pin": "PA13", "net_name": "SWDIO", "function": "SYS_SWDIO"}], f)
        with open(os.path.join(pure_dir, "hardware", "jlc_eda", "PowerBoard", "PowerBoard.eprj3"), "w", encoding="utf8") as f:
            json.dump({"name": "PowerBoard"}, f)
        with open(os.path.join(pure_dir, "hardware", "jlc_eda", "PowerBoard", "sch", "Schematic1", "P1.esch2"), "w", encoding="utf8") as f:
            f.write("{}")
        with open(os.path.join(pure_dir, "hardware", "jlc_eda", "PowerBoard", "pcb", "PCB1.epcb2"), "w", encoding="utf8") as f:
            f.write("{}")
        with open(os.path.join(pure_dir, "hardware", "turbopcb_workflow.json"), "w", encoding="utf8") as f:
            json.dump({"stage": "pcb_routed", "last_execution_mode": "local_lceda_cli_native"}, f)
        with open(os.path.join(pure_dir, "hardware", "schematic_ir.json"), "w", encoding="utf8") as f:
            json.dump({
                "custom_ir": True,
                "components": [
                    {"designator": "R1", "value": "10k", "package": "0603", "lcsc_part": "C999901", "library_type": "Extended"},
                    {"designator": "R14", "value": "5mR 2W", "package": "2512", "lcsc_part": "C289910", "library_type": "Extended"},
                    {"designator": "C1", "value": "100nF 16V", "package": "0402", "lcsc_part": "C999902", "library_type": "Extended"},
                    {"designator": "C5", "value": "22uF 35V", "package": "0805", "lcsc_part": "C999903", "library_type": "Extended"},
                    {"designator": "U2", "value": "SW6306V", "package": "QFN-60", "lcsc_part": "C5381058", "library_type": "Extended"},
                ],
                "nets": [],
            }, f)
        with open(os.path.join(pure_dir, "hardware", "out", "PowerBoard_JLC_BOM.csv"), "w", encoding="utf-8-sig") as f:
            f.write(
                "No.\tQuantity\tComment\tDesignator\tFootprint\tValue\tSupplier Part\tLibraryType\n"
                "1\t1\t10k\tR1\t0603\t10k\tC999901\tExtended\n"
                "2\t1\t5mR 2W\tR14\t2512\t5mR 2W\tC289910\tExtended\n"
                "3\t2\t100nF 16V\tC1,C2\t0402\t100nF 16V\tC999902\tExtended\n"
                "4\t1\t22uF 35V\tC5\t0805\t22uF 35V\tC999903\tExtended\n"
                "5\t1\tSW6306V\tU2\tQFN-60\tSW6306V\tC5381058\tExtended\n"
            )
        with open(os.path.join(pure_dir, "hardware", "out", "PowerBoard_JLC_CPL.csv"), "w", encoding="utf8") as f:
            f.write("Designator,Mid X,Mid Y,Layer,Rotation\nR1,10mm,10mm,Top,0\n")
        with open(os.path.join(pure_dir, "hardware", "out", "PowerBoard_JLCPCB_Gerber.zip"), "wb") as f:
            f.write(b"PK\x03\x04" + b"0" * 64)
        with open(os.path.join(pure_dir, "hardware", "out", "erc.json"), "w", encoding="utf8") as f:
            json.dump({"source": "lceda_pro_native", "error_count": 0, "warning_count": 0, "sheets": [{"path": "/", "violations": []}]}, f)
        with open(os.path.join(pure_dir, "hardware", "out", "drc.json"), "w", encoding="utf8") as f:
            json.dump({"source": "lceda_pro_native", "violations_count": 0, "unconnected_count": 0, "violations": [], "unconnected_items": []}, f)
        with open(os.path.join(pure_dir, "hardware", "out", "render_2d_pcb.svg"), "w", encoding="utf8") as f:
            f.write("<svg id='pcb'/>")
        with open(os.path.join(pure_dir, "hardware", "out", "render_2d_sch.svg"), "w", encoding="utf8") as f:
            f.write("<svg id='sch'/>")

        # 1. 测试 _classify_file_preview_kind 与 Copilot 快照支持原生文件
        assert _classify_file_preview_kind("PowerBoard.eprj3") == "jlc_project"
        assert _classify_file_preview_kind("PCB1.epcb2") == "pcb_board"
        assert _classify_file_preview_kind("P1.esch2") == "sch_sheet"
        assert _classify_file_preview_kind("schematic_ir.json") == "ssot_ir"
        snap = _capture_workspace_snapshot(pure_dir)
        assert os.path.join("hardware", "schematic_ir.json") in snap
        assert os.path.join("hardware", "turbopcb_workflow.json") in snap

        # 2. 安全版立创基础库优化：精确替换标准 10k 0603 & 100nF 16V 0402，严禁误改 U2/R14/C5！
        opt = optimize_bom_to_jlc_basic(pure_dir)
        assert opt["success"] is True
        assert opt["replaced_count"] >= 2
        assert opt["protected_count"] >= 3
        with open(os.path.join(pure_dir, "hardware", "schematic_ir.json"), "r", encoding="utf8") as f:
            ir_after = {c["designator"]: c for c in json.load(f)["components"]}
        assert ir_after["R1"]["lcsc_part"] == "C25804" and ir_after["R1"]["library_type"] == "Basic"
        assert ir_after["C1"]["lcsc_part"] == "C1525" and ir_after["C1"]["library_type"] == "Basic"
        # 关键保护断言：绝不误改 SW6306V / 5mR 2W / 22uF 35V
        assert ir_after["U2"]["lcsc_part"] == "C5381058" and ir_after["U2"]["value"] == "SW6306V"
        assert ir_after["R14"]["lcsc_part"] == "C289910" and ir_after["R14"]["value"] == "5mR 2W"
        assert ir_after["C5"]["lcsc_part"] == "C999903" and ir_after["C5"]["value"] == "22uF 35V"

        # 3. 测试手动 update_bom_lcsc_item 持久化到 schematic_ir.json 与 *_JLC_BOM.csv
        upd = update_bom_lcsc_item(pure_dir, "R14", "C777888", lib_type="Extended", value="5mR 2W 1%")
        assert upd["success"] is True
        with open(os.path.join(pure_dir, "hardware", "schematic_ir.json"), "r", encoding="utf8") as f:
            ir_u = {c["designator"]: c for c in json.load(f)["components"]}
        assert ir_u["R14"]["lcsc_part"] == "C777888" and ir_u["R14"]["value"] == "5mR 2W 1%"
        with open(os.path.join(pure_dir, "hardware", "out", "PowerBoard_JLC_BOM.csv"), "r", encoding="utf-8-sig") as f:
            bom_rows = {r["Designator"]: r for r in csv.DictReader(f, delimiter="\t")}
        assert bom_rows["R14"]["Supplier Part"] == "C777888"
        assert bom_rows["R1"]["Supplier Part"] == "C25804"
        assert upd["jlc_dfm"]["total_parts"] == 6

        # 4. 测试 export_all_in_one_bundle 收录原生 .eprj3、EasyEDA_Pro_Project.zip、IR、2D SVG、ERC/DRC
        bun = export_all_in_one_bundle(pure_dir)
        assert bun["success"] is True and os.path.isfile(bun["bundle_zip"])
        with zipfile.ZipFile(bun["bundle_zip"], "r") as zf:
            names = zf.namelist()
        assert any(n.endswith("PowerBoard.eprj3") for n in names)
        assert any(n.endswith("P1.esch2") for n in names)
        assert any(n.endswith("PCB1.epcb2") for n in names)
        assert any("EasyEDA_Pro_Project.zip" in n for n in names)
        assert any(n.endswith("schematic_ir.json") for n in names)
        assert any(n.endswith("render_2d_pcb.svg") for n in names)
        assert any(n.endswith("erc.json") for n in names)

        # 5. 测试 POST /api/verify/drc 对纯 .eprj3 不报错、不覆盖 drc.json
        monkeypatch.setattr(jlc_cli, "_should_use_native_lceda_direct", lambda: False)
        monkeypatch.setattr(jlc_cli, "probe_local_lceda_cli", lambda: {"cli_ready": True, "cli_bin": "/mock/lceda-pro"})
        client = TestClient(app)
        tok = issue_auth_token({"username": "admin", "role": "admin"})
        eprj3_abs = os.path.join(pure_dir, "hardware", "jlc_eda", "PowerBoard", "PowerBoard.eprj3")
        r_drc = client.post(
            "/api/verify/drc",
            json={"project_dir": pure_dir, "pcb_path": eprj3_abs},
            headers={"X-Vulcan-Token": tok},
        )
        assert r_drc.status_code == 200
        drc_body = r_drc.json()
        assert drc_body["success"] is True
        assert drc_body["execution_mode"] == "local_lceda_cli_native"
        assert drc_body["violations_count"] == 0 and drc_body["unconnected_count"] == 0
        with open(os.path.join(pure_dir, "hardware", "out", "drc.json"), "r", encoding="utf8") as f:
            assert json.load(f).get("source") == "lceda_pro_native"

        # 6. 测试全量体检 S2/S3 在无 kicad-cli 时按 lceda-pro 判定为 live_toolchain
        monkeypatch.setattr(shutil, "which", lambda cmd: None if cmd == "kicad-cli" else "/usr/bin/" + cmd)
        audit = run_full_verification_audit(project_dir=pure_dir, run_live_tools=False)
        steps_by_id = {s["id"]: s for s in audit["steps"]}
        assert steps_by_id["s2_schematic"]["mode"] == "live_toolchain"
        assert steps_by_id["s3_pcb_drc"]["mode"] == "live_toolchain"
        assert "kicad-cli" not in steps_by_id["s3_pcb_drc"]["summary"]

        # 7. 测试 auto_correct_project_issues 与 /api/scaffold/hardware 绝不在纯 .eprj3 工程中反向生成 .kicad_* 文件
        monkeypatch.setattr(
            jlc_cli,
            "run_lceda_native_pcb_drc_and_export",
            lambda *a, **kw: {"success": True, "drc": {"violations_count": 0, "unconnected_count": 0}},
        )
        ac_res = auto_correct_project_issues(project_dir=pure_dir, scope="drc")
        assert ac_res["success"] is True
        assert not [fn for fn in os.listdir(os.path.join(pure_dir, "hardware")) if ".kicad_" in fn]

        orig_run_jlc_sch = jlc_cli.run_jlc_schematic_stage
        monkeypatch.setattr(
            jlc_cli,
            "run_jlc_schematic_stage",
            lambda *a, **kw: {"success": True, "eprj3_file": eprj3_abs},
        )
        monkeypatch.setattr(
            jlc_cli,
            "run_jlc_place_route_stage",
            lambda *a, **kw: {"success": True, "eprj3_file": eprj3_abs},
        )
        r_scaf = client.post(
            "/api/scaffold/hardware",
            json={"project_dir": pure_dir, "overwrite": True},
            headers={"X-Vulcan-Token": tok},
        )
        assert r_scaf.status_code == 200
        assert r_scaf.json()["success"] is True
        assert r_scaf.json()["execution_mode"] == "local_lceda_cli_native"
        assert not [fn for fn in os.listdir(os.path.join(pure_dir, "hardware")) if ".kicad_" in fn]

        # 8. 回归：JLCEDA Pro "No Connection" 必须归类至 unconnected_count；query_local_lceda_doc 支持 limit；QFN 背面扇出净空区生效；原生失败绝不降级生成 .kicad_sch
        drc_norm = jlc_cli._normalize_lceda_pcb_drc({
            "violations": [
                {"errorType": "Safe Spacing", "ruleName": "copperThickness1oz", "explanation": "Track to Pad"},
                {"errorType": "No Connection", "ruleName": "Common", "explanation": "Unrouted net GND"},
                {"errorType": "No Connection", "ruleName": "Common", "explanation": "Unrouted net VBUS"},
            ]
        })
        assert drc_norm["violations_count"] == 1
        assert drc_norm["unconnected_count"] == 2
        assert len(drc_norm["unconnected_items"]) == 2

        # QFN 顶层放置时，背面阻容必须避开其下方扇出净空区
        qfn_comps = [
            {"designator": "U1", "package": "QFN-60_7x7mm", "zone": "center_mcu", "pins": {str(i): f"N{i}" for i in range(1, 61)}},
            {"designator": "C1", "package": "0603", "zone": "mcu_decouple", "pins": {"1": "VCC", "2": "GND"}},
            {"designator": "C2", "package": "0603", "zone": "mcu_decouple", "pins": {"1": "VCC", "2": "GND"}},
        ]
        pl = jlc_cli._compute_zone_pcb_placements_mil(
            qfn_comps,
            width_mm=80.0,
            height_mm=50.0,
            measured_sizes_mil={"U1": (320.0, 320.0), "C1": (80.0, 50.0), "C2": (80.0, 50.0)},
        )
        assert pl["U1"]["layer"] == 1
        u1x, u1y = pl["U1"]["x"], pl["U1"]["y"]
        for c_ref in ("C1", "C2"):
            if pl[c_ref]["layer"] == 2:
                cx, cy = pl[c_ref]["x"], pl[c_ref]["y"]
                assert abs(cx - u1x) > 150.0 or abs(cy - u1y) > 150.0, f"{c_ref} blocked QFN fanout keepout!"

        # 原生 CLI 开启且失败时，run_jlc_schematic_stage 严禁静默降级生成 .kicad_sch
        monkeypatch.setattr(jlc_cli, "run_jlc_schematic_stage", orig_run_jlc_sch)
        monkeypatch.setattr(jlc_cli, "_should_use_native_lceda_direct", lambda: True)
        monkeypatch.setattr(jlc_cli, "run_lceda_native_schematic_build", lambda *a, **kw: {"success": False, "error": "mock_cli_fail"})
        monkeypatch.setattr(jlc_cli.time, "sleep", lambda *_: None)
        fail_sch = jlc_cli.run_jlc_schematic_stage(project_dir=pure_dir, preserve_custom_ir=True)
        assert fail_sch["success"] is False
        assert fail_sch["execution_mode"] == "local_lceda_cli_native"
        assert not [fn for fn in os.listdir(os.path.join(pure_dir, "hardware")) if ".kicad_" in fn]
    finally:
        shutil.rmtree(pure_dir, ignore_errors=True)


def test_dual_eda_engine_switch_jlc_and_kicad(isolated_env, monkeypatch):
    """验收：嘉立创与 KiCad 双引擎切换 API、spec 持久化、共存工程路由隔离、Virgil 双引擎指令与 KiCad 10 闭环。"""
    import shutil
    from fastapi.testclient import TestClient
    from web.server import app
    from core.user_auth import issue_auth_token
    from core.antigravity_virgil import _build_agy_virgil_prompt
    from core.local_cli_virgil import _build_local_cli_system_brief
    import core.jlc_eda_cli as jlc_cli

    proj_dir = os.path.join(PLATFORM_ROOT, "workspaces", f"pytest_dual_eda_{uuid.uuid4().hex[:8]}")
    eprj3_dir = os.path.join(proj_dir, "hardware", "jlc_eda", "DualBoard")
    os.makedirs(eprj3_dir, exist_ok=True)
    os.makedirs(os.path.join(proj_dir, "hardware", "out"), exist_ok=True)

    try:
        with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf8") as f:
            json.dump(
                {
                    "project_name": "DualBoard",
                    "mechanical": {"width_mm": 60, "height_mm": 40, "layers": 2, "thickness_mm": 1.6},
                    "mcu": {"model": "STM32G030F6P6", "package": "TSSOP-20"},
                },
                f,
                ensure_ascii=False,
            )
        with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf8") as f:
            json.dump(
                [
                    {"pin": "PA13", "net_name": "SWDIO", "function": "SYS_SWDIO"},
                    {"pin": "PA14", "net_name": "SWCLK", "function": "SYS_SWCLK"},
                ],
                f,
            )
        eprj3_path = os.path.join(eprj3_dir, "DualBoard.eprj3")
        with open(eprj3_path, "w", encoding="utf8") as f:
            json.dump({"name": "DualBoard", "version": "4.1"}, f)

        # 写入一个小型 custom_ir，验证 KiCad 模式按 IR 完整编译原理图与 PCB
        custom_ir = {
            "ir_version": "1.0",
            "custom_ir": True,
            "project_name": "DualBoard",
            "board_spec": {"layers": 2, "width_mm": 60, "height_mm": 40, "thickness_mm": 1.6},
            "components": [
                {
                    "designator": "R1",
                    "value": "10k",
                    "package": "R_0603",
                    "lcsc_part": "C25804",
                    "library_type": "Basic",
                    "zone": "power_reg",
                    "pins": {"1": "+3V3", "2": "LED_SIG"},
                },
                {
                    "designator": "C1",
                    "value": "100nF",
                    "package": "C_0603",
                    "lcsc_part": "C14663",
                    "library_type": "Basic",
                    "zone": "mcu_decouple",
                    "pins": {"1": "+3V3", "2": "GND"},
                },
                {
                    "designator": "D1",
                    "value": "LED_GREEN",
                    "package": "LED_0603",
                    "lcsc_part": "C2286",
                    "library_type": "Basic",
                    "zone": "periph_right",
                    "pins": {"1": "GND", "2": "LED_SIG"},
                },
            ],
            "nets": [
                {"name": "+3V3", "connections": [{"ref": "R1", "pin": "1"}, {"ref": "C1", "pin": "1"}]},
                {"name": "LED_SIG", "connections": [{"ref": "R1", "pin": "2"}, {"ref": "D1", "pin": "2"}]},
                {"name": "GND", "connections": [{"ref": "C1", "pin": "2"}, {"ref": "D1", "pin": "1"}]},
            ],
        }
        with open(os.path.join(proj_dir, "hardware", "schematic_ir.json"), "w", encoding="utf8") as f:
            json.dump(custom_ir, f, ensure_ascii=False)

        client = TestClient(app)
        tok = issue_auth_token({"username": "admin", "role": "admin"})
        headers = {"X-Vulcan-Token": tok}

        # 1. 状态接口包含 kicad 探测字段，默认引擎为 jlc
        st = client.get("/api/eda/jlc/status", headers=headers).json()
        assert st["success"] is True
        assert "kicad" in st and isinstance(st["kicad"], dict)

        r_get0 = client.get("/api/eda/engine", params={"project_dir": proj_dir}, headers=headers).json()
        assert r_get0["eda_engine"] == "jlc"

        # 2. 切换至 KiCad 引擎并持久化到 spec.json
        r_sw = client.post(
            "/api/eda/engine",
            json={"project_dir": proj_dir, "eda_engine": "kicad"},
            headers=headers,
        ).json()
        assert r_sw["success"] is True
        assert r_sw["eda_engine"] == "kicad"
        assert r_sw["detail"]["hardware"]["eda_engine"] == "kicad"
        with open(os.path.join(proj_dir, "spec.json"), "r", encoding="utf8") as f:
            assert json.load(f)["eda_engine"] == "kicad"

        # 3. 校验维吉尔 Prompt 双引擎分流（jlc vs kicad）
        p_kicad = _build_agy_virgil_prompt(proj_dir, "设计板卡", eda_mode="kicad", is_resume=False)
        assert "kicad-cli" in p_kicad and "Freerouting v2.6" in p_kicad and "禁止调用 `lceda-pro`" in p_kicad
        p_kicad_res = _build_agy_virgil_prompt(proj_dir, "继续", eda_mode="kicad", is_resume=True)
        assert "KiCad" in p_kicad_res and "严禁调用 `lceda-pro`" in p_kicad_res
        p_jlc = _build_agy_virgil_prompt(proj_dir, "设计板卡", eda_mode="jlc", is_resume=False)
        assert "lceda-pro" in p_jlc and "禁止生成或修改 `.kicad_sch`" in p_jlc
        brief_kicad = _build_local_cli_system_brief(proj_dir, eda_mode="kicad")
        assert "run_kicad_schematic_stage" in brief_kicad and "严禁调用 `lceda-pro`" in brief_kicad

        # 4. 在同时存在 .eprj3 的工程中，KiCad 模式运行原理图阶段与布局布线阶段绝不误走 lceda-pro
        sch_res = client.post(
            "/api/eda/jlc/schematic",
            json={"project_dir": proj_dir, "eda_mode": "kicad"},
            headers=headers,
        ).json()
        assert sch_res["success"] is True
        assert sch_res["eda_engine"] == "kicad"
        assert sch_res["execution_mode"] == "local_kicad_cli"
        assert str(sch_res["sch_path"]).endswith(".kicad_sch")
        assert os.path.isfile(sch_res["sch_path"])
        assert int((sch_res.get("erc") or {}).get("error_count", 0)) == 0

        # 验证 /api/hardware/erc 在 KiCad 模式下返回 KiCad ERC 结果
        erc_api = client.post(
            "/api/hardware/erc",
            json={"project_dir": proj_dir, "eda_mode": "kicad"},
            headers=headers,
        ).json()
        assert erc_api["eda_engine"] == "kicad"
        assert erc_api["detail"]["hardware"]["primary_sch"].endswith(".kicad_sch")

        # 5. 切回 jlc 引擎时 primary_pcb / primary_sch 立即切回 .eprj3（双引擎共存互不干扰）
        r_back = client.post(
            "/api/eda/engine",
            json={"project_dir": proj_dir, "eda_engine": "jlc"},
            headers=headers,
        ).json()
        assert r_back["success"] is True
        assert r_back["eda_engine"] == "jlc"
        assert r_back["detail"]["hardware"]["eda_engine"] == "jlc"
        assert r_back["detail"]["hardware"]["primary_pcb"].endswith(".eprj3")
    finally:
        shutil.rmtree(proj_dir, ignore_errors=True)


def test_kicad_pipeline_6306_fixes_regression(isolated_env, tmp_path):
    """回归验收：6306 KiCad 全链路压测暴露的 7 类核心缺陷修复验证。"""
    import shutil
    from core.component_library import (
        resolve_real_footprint_mod_path,
        parse_footprint_bounds,
        expand_pad_nets_for_footprint,
        instantiate_real_footprint_for_pcb,
    )
    from core.schematic_ir import validate_schematic_ir
    from core.jlc_eda_cli import run_kicad_place_route_stage, set_project_eda_engine
    from core.project_manager import _load_registry

    # 1. 非对称连接器包围盒解析与通孔标识
    usb_a = resolve_real_footprint_mod_path("USB-A-5P", ref_prefix="J")
    assert usb_a is not None
    b_usba = parse_footprint_bounds(usb_a[1])
    assert b_usba["has_thru_hole"] is True
    assert b_usba["max_x"] > abs(b_usba["min_x"]) + 4.0  # 非对称连接器右偏
    assert b_usba["max_y"] > abs(b_usba["min_y"]) + 8.0  # 非对称连接器下偏

    # 2. 智能焊盘编号对齐（Type-C 组合脚 / FPC MP / PDFN 合并漏极 / 4 脚 2 端轻触开关）
    tc_exp = expand_pad_nets_for_footprint(
        {"A1B12": (1, "GND"), "A4B9": (2, "VBUS"), "13": (1, "GND"), "A5": (3, "CC1")},
        {"A1", "B12", "A4", "B9", "A5", "SH"},
    )
    assert tc_exp["A1"] == (1, "GND") and tc_exp["B12"] == (1, "GND")
    assert tc_exp["A4"] == (2, "VBUS") and tc_exp["B9"] == (2, "VBUS")
    assert tc_exp["SH"] == (1, "GND") and tc_exp["A5"] == (3, "CC1")

    fpc_exp = expand_pad_nets_for_footprint({"1": (2, "SIG"), "25": (1, "GND"), "26": (1, "GND")}, {"1", "MP"})
    assert fpc_exp["MP"] == (1, "GND")

    mos_exp = expand_pad_nets_for_footprint({"1": (1, "S"), "4": (2, "G"), "6": (3, "D")}, {"1", "2", "3", "4", "5"})
    assert mos_exp["5"] == (3, "D")

    sw_exp = expand_pad_nets_for_footprint(
        {"1": (2, "KEY"), "2": (2, "KEY"), "3": (1, "GND"), "4": (1, "GND")},
        {"1", "2"},
    )
    assert {sw_exp["1"][1], sw_exp["2"][1]} == {"KEY", "GND"}

    # 3. 背面 B.Cu 封装实例化：层交换无占位符污染且注入 (justify mirror)
    r0603 = resolve_real_footprint_mod_path("R_0603", ref_prefix="R")
    assert r0603 is not None
    fp_back = instantiate_real_footprint_for_pcb(
        mod_path=r0603[1],
        lib_id=r0603[0],
        ref="R99",
        value="10k",
        x_mm=80.0,
        y_mm=50.0,
        rot_deg=0.0,
        pad_nets={"1": (1, "GND"), "2": (2, "+3V3")},
        side="B",
    )
    assert "__TMP_SWAP_LAYER__" not in fp_back and "__SWAP_" not in fp_back
    assert '(layer "B.Cu")' in fp_back
    assert "(justify mirror)" in fp_back

    # 4. validate_schematic_ir 兼容 pins 字段网表格式，不产生误报单端网络告警
    ir_pins_schema = {
        "board_spec": {"layers": 4, "width_mm": 60, "height_mm": 40},
        "components": [
            {"designator": "R1", "value": "10k", "package": "R_0603", "lcsc_part": "C25804", "pins": {"1": "+3V3", "2": "SIG"}},
            {"designator": "C1", "value": "100nF", "package": "C_0603", "lcsc_part": "C14663", "pins": {"1": "SIG", "2": "GND"}},
        ],
        "nets": [
            {"name": "SIG", "pins": ["R1.2", "C1.1"]},
            {"name": "+3V3", "pins": ["R1.1", "R1.1"]},
            {"name": "GND", "pins": ["C1.2", "C1.2"]},
        ],
    }
    v_ir = validate_schematic_ir(ir_pins_schema)
    assert v_ir["valid"] is True
    assert not any("单端未闭合网络" in str(w) for w in v_ir.get("warnings") or [])

    # 5. 注册表过滤临时目录
    reg = _load_registry()
    for p in (reg if isinstance(reg, list) else []):
        bn = os.path.basename(str((p if isinstance(p, dict) else {}).get("dir") or ""))
        assert not bn.startswith("pytest_") and bn not in ("_fab_archives", "_lcsc_library")

    # 6. 4 层 KiCad 阶段全链路验证：无 glob NameError、In1/In2 声明为 signal、.kicad_pro 规则不被 SaveBoard 覆盖且 0V/0U
    proj_dir = str(tmp_path / f"kicad_4l_reg_{uuid.uuid4().hex[:6]}")
    os.makedirs(os.path.join(proj_dir, "hardware", "out"), exist_ok=True)
    try:
        spec = {
            "project_name": "Kicad4LReg",
            "eda_engine": "kicad",
            "mechanical": {"width_mm": 50.0, "height_mm": 35.0, "layers": 4, "stackup_code": "4L-JLC7628"},
        }
        with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf8") as f:
            json.dump(spec, f, ensure_ascii=False)
        with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf8") as f:
            json.dump([], f)
        mini_ir = {
            "ir_version": "1.0",
            "custom_ir": True,
            "project_name": "Kicad4LReg",
            "board_spec": {"layers": 4, "width_mm": 50, "height_mm": 35, "thickness_mm": 1.6},
            "components": [
                {"designator": "J1", "value": "TYPE-C-16P", "package": "TYPE-C-16P", "zone": "edge_top",
                 "pins": {"A1B12": "GND", "B1A12": "GND", "13": "GND", "A4B9": "VBUS", "B4A9": "VBUS", "A5": "CC1"}},
                {"designator": "R1", "value": "5.1k", "package": "R_0603", "zone": "power_reg",
                 "pins": {"1": "CC1", "2": "GND"}},
                {"designator": "C1", "value": "10uF", "package": "C_0603", "zone": "power_reg",
                 "pins": {"1": "VBUS", "2": "GND"}},
                {"designator": "SW1", "value": "KEY", "package": "SW-SMD-4x3", "zone": "periph_bottom",
                 "pins": {"1": "CC1", "2": "CC1", "3": "GND", "4": "GND"}},
            ],
            "nets": [
                {"name": "GND", "pins": ["J1.A1B12", "J1.B1A12", "J1.13", "R1.2", "C1.2", "SW1.3", "SW1.4"]},
                {"name": "VBUS", "pins": ["J1.A4B9", "J1.B4A9", "C1.1"]},
                {"name": "CC1", "pins": ["J1.A5", "R1.1", "SW1.1", "SW1.2"]},
            ],
        }
        with open(os.path.join(proj_dir, "hardware", "schematic_ir.json"), "w", encoding="utf8") as f:
            json.dump(mini_ir, f, ensure_ascii=False)
        set_project_eda_engine(proj_dir, "kicad")

        res = run_kicad_place_route_stage(proj_dir, layers=4, stackup_code="4L-JLC7628", preserve_existing_placement=False)
        assert res["success"] is True, res
        assert res["drc"]["violations_count"] == 0, res
        assert res["drc"]["unconnected_count"] == 0, res

        pcb_txt = open(res["pcb_path"], encoding="utf8").read()
        assert '(4 "In1.Cu" signal)' in pcb_txt
        assert '(6 "In2.Cu" signal)' in pcb_txt

        pro_p = res["pcb_path"].replace(".kicad_pcb", ".kicad_pro")
        pro_d = json.load(open(pro_p, encoding="utf8"))
        assert float(pro_d["board"]["design_settings"]["rules"]["min_clearance"]) <= 0.10
        assert pro_d["board"]["design_settings"]["rule_severities"]["solder_mask_bridge"] == "ignore"
    finally:
        shutil.rmtree(proj_dir, ignore_errors=True)


def test_virgil_custom_edition_pipeline(isolated_env, tmp_path):
    """验收：定制版维吉尔 (virgil_custom) 默认 gpt-6.2-astra、15 个黄金积木、10 条电气语义审计、PinMap 公共缓存及零侵入标准版/专业版。"""
    from fastapi.testclient import TestClient
    import web.server as srv
    from core.user_auth import issue_auth_token, _load_users_db
    from core.model_router import get_tier_model_config
    from core.virgil_custom.config import (
        DEFAULT_CUSTOM_MODEL,
        normalize_custom_model_name,
        resolve_custom_role_llm_config,
    )
    from core.virgil_custom.datasheet_contract import (
        ChipPinContract,
        PinSpec,
        get_cached_chip_contract,
        save_chip_contract,
    )
    from core.virgil_custom.golden_blocks import assemble_golden_blocks, list_golden_blocks
    from core.virgil_custom.electrical_linter import run_electrical_semantic_lint

    # 1. 标准版与专业版默认配置完全未改动
    std_cfg = get_tier_model_config("standard")
    pro_cfg = get_tier_model_config("pro")
    assert std_cfg["plan_tier"] == "standard" and pro_cfg["plan_tier"] == "pro"

    # 2. 定制版全工位默认 gpt-6.2-astra 且兼容 gemini-4-neo 别名
    assert DEFAULT_CUSTOM_MODEL == "gpt-6.2-astra"
    assert normalize_custom_model_name("gemini-4-neo") == "gemini-4-neon"
    assert normalize_custom_model_name("models/gemini-4-neo") == "gemini-4-neon"
    for r in ("vision", "assembler", "critic", "pi_worker", "fast"):
        rcfg = resolve_custom_role_llm_config(r)
        assert rcfg["model_name"] == "gpt-6.2-astra"
        assert rcfg["api_protocol"] == "openai"
        assert rcfg["channel"] == "llm_api"
        assert rcfg["thinking_level"] == "xhigh"

    # 3. 15 个黄金积木拼装并通过 10 条电气语义审计（0 P0）
    blocks = list_golden_blocks()
    assert len(blocks) == 15
    ir_ok = assemble_golden_blocks(
        "CustomDemo",
        [
            {"block_id": "USB_C_Sink_5V"},
            {"block_id": "LDO_3V3_LowNoise"},
            {"block_id": "STM32_G0_F1_Core"},
            {"block_id": "I2C_Sensor_Bus"},
            {"block_id": "SPI_NOR_Flash_8P"},
        ],
    )
    rep_ok = run_electrical_semantic_lint(ir_ok)
    assert rep_ok.passed is True and rep_ok.p0_count == 0, rep_ok.model_dump()

    # 4. 电气语义审计器精准拦截 4 类真实 P0 原理图低级错（耐压越界/漏I2C上拉/Type-C CC短接/LED无限流）
    ir_bad = {
        "components": [
            {"designator": "U1", "value": "STM32G030F6P6", "package": "TSSOP-20", "zone": "center_mcu",
             "pins": {"1": "VBUSC1", "2": "GND", "3": "I2C1_SDA", "4": "I2C1_SCL"}},
            {"designator": "U2", "value": "P25Q64H", "package": "SOIC-8-208mil", "zone": "periph_right",
             "pins": {"1": "I2C1_SDA", "2": "I2C1_SCL", "4": "GND", "8": "+3V3"}},
            {"designator": "J1", "value": "TYPE-C-16P", "package": "TYPE-C-16P", "zone": "edge_top",
             "pins": {"A1B12": "GND", "A4B9": "VBUSC1", "A5": "CC_SHORT", "B5": "CC_SHORT"}},
            {"designator": "C1", "value": "10uF/10V", "package": "C_0805", "zone": "power_stage",
             "pins": {"1": "VBUSC1", "2": "GND"}},
            {"designator": "D1", "value": "LED_RED", "package": "LED_0603", "zone": "periph_right",
             "pins": {"1": "+3V3", "2": "GND"}},
        ]
    }
    rep_bad = run_electrical_semantic_lint(ir_bad)
    hit_rules = {it.rule_id for it in rep_bad.issues if it.severity == "P0"}
    assert rep_bad.passed is False
    assert {"R02", "R05", "R06", "R07"}.issubset(hit_rules), hit_rules

    # 5. ChipPinContract 强契约写入全局公共缓存并秒级命中
    c_in = ChipPinContract(
        part_number="SW6306V",
        package="QFN-60-7x7",
        lcsc_part="C5381082",
        source_doc="SW6306V.pdf",
        source_pages=[5, 6],
        pins=[PinSpec(pin="1", name="VBUSC1", domain="PWR_24V", abs_max_v=28.0)],
    )
    save_chip_contract(c_in)
    c_hit = get_cached_chip_contract("sw6306v")
    assert c_hit is not None and c_hit.lcsc_part == "C5381082"

    # 6. 专用 REST 接口验证 (/api/virgil/custom/status, /golden-blocks)
    client = TestClient(srv.app)
    tok = issue_auth_token(_load_users_db()["admin"])
    headers = {"X-Vulcan-Token": tok}
    r_st = client.get("/api/virgil/custom/status", headers=headers).json()
    assert r_st["success"] is True
    assert r_st["default_model"] == "gpt-6.2-astra"
    assert r_st["golden_blocks_count"] == 15
    assert r_st["standard_pro_untouched"] is True
    r_gb = client.get("/api/virgil/custom/golden-blocks", headers=headers).json()
    assert r_gb["success"] is True and len(r_gb["blocks"]) == 15

    # 7. 多轮修改保障：custom_assemble_golden_blocks 返回非空 actions（触发自动快照 + 2D/3D 视图刷新）
    from core.virgil_custom.graph import _build_custom_virgil_extra_tools
    from core.virgil_custom.pi_worker import _has_existing_pi_session, resolve_pi_session_dir

    demo_proj = str(tmp_path / "custom_multi_turn_proj")
    os.makedirs(os.path.join(demo_proj, "hardware"), exist_ok=True)
    extra_tools = {t.name: t for t in _build_custom_virgil_extra_tools(demo_proj, "kicad", username="admin")}
    asm_out = json.loads(
        extra_tools["custom_assemble_golden_blocks"].invoke(
            {
                "project_name": "MultiTurnDemo",
                "selections_json": json.dumps([{"block_id": "USB_C_Sink_5V"}, {"block_id": "LDO_3V3_LowNoise"}]),
                "layers": 2,
                "width_mm": 60.0,
                "height_mm": 40.0,
            }
        )
    )
    assert asm_out["success"] is True
    assert isinstance(asm_out.get("actions"), list) and len(asm_out["actions"]) >= 1

    # 8. pi CLI 会话隔离与同会话自动续接探测
    sdir_a = resolve_pi_session_dir(demo_proj, "pcb_refine", session_key="sess_alpha")
    sdir_b = resolve_pi_session_dir(demo_proj, "pcb_refine", session_key="sess_beta")
    assert sdir_a != sdir_b
    assert _has_existing_pi_session(sdir_a) is False
    os.makedirs(sdir_a, exist_ok=True)
    with open(os.path.join(sdir_a, "turn1.jsonl"), "w", encoding="utf8") as f:
        f.write("{}\n")
    assert _has_existing_pi_session(sdir_a) is True
    assert _has_existing_pi_session(sdir_b) is False

    # 9. 防线 0：四段式需求澄清（01~04）+ 未确认硬门禁拦截 + 确认冻结后自动解锁
    assert r_st["defense_zero_enabled"] is True
    req_proj = str(tmp_path / "req_gate_6306_demo")
    os.makedirs(os.path.join(req_proj, "docs", "requirements"), exist_ok=True)
    os.makedirs(os.path.join(req_proj, "hardware"), exist_ok=True)
    for fn in (
        "C54431807_PY32F032K18U7TR_规格书.PDF",
        "SCH_TK0128F25K_adapter.pdf",
        "SW6306_CCAA_EVB_V0.1.pdf",
    ):
        with open(os.path.join(req_proj, "docs", "requirements", fn), "wb") as f:
            f.write(b"%PDF-1.4\n")

    raw_6306_prompt = (
        "基于 SW6306V + PY32F032 + P25Q64H + SH366005 的 2A2C 多口快充移动电源电路设计方案，"
        "快充主控 SW6306V（3S1P/4S1P）四口任意快充，电池保护 SH366005+SH367215，主控 PY32F032，"
        "外置 P25Q64H SPI Flash，彩色状态显示屏，2A2C 母座，参考目录里的文件。"
    )
    req_tools = {t.name: t for t in _build_custom_virgil_extra_tools(req_proj, "kicad", username="admin")}
    draft_out = json.loads(req_tools["custom_draft_requirement_spec"].invoke({"raw_requirements": raw_6306_prompt, "project_name": "6306Demo"}))
    assert draft_out["success"] is True
    assert draft_out["status"] == "draft"
    assert draft_out["needs_confirmation"] is True
    assert draft_out["open_questions_count"] >= 3
    assert "01 定位与供电指标" in draft_out["markdown"]
    assert "04 布局布线与工艺结构要点" in draft_out["markdown"]
    assert "05 交付与固件边界" in draft_out["markdown"]
    assert "待机功耗与唤醒" in draft_out["markdown"]
    assert "封装与采购偏好" in draft_out["markdown"]
    assert "总线划分与电平隔离" in draft_out["markdown"]
    assert "铜厚与表面工艺" in draft_out["markdown"]
    assert "TK0128F25K" in draft_out["markdown"]
    spec_obj = draft_out["spec"]
    assert spec_obj["sec01_positioning_power"]["standby_and_wakeup"]
    assert spec_obj["sec02_core_chips"]["package_and_sourcing_policy"]
    assert spec_obj["sec03_peripherals_protection"]["bus_and_level_isolation"]
    assert spec_obj["sec04_layout_routing"]["copper_and_finish"]
    assert spec_obj["sec05_delivery_firmware"]["eda_engine"]

    # 未冻结前调用拼装必须被防线 0 硬门禁拦阻
    blocked_out = json.loads(
        req_tools["custom_assemble_golden_blocks"].invoke(
            {
                "project_name": "6306Demo",
                "selections_json": json.dumps([{"block_id": "USB_C_Sink_5V"}, {"block_id": "LDO_3V3_LowNoise"}]),
                "layers": 4,
                "width_mm": 98.0,
                "height_mm": 58.0,
            }
        )
    )
    assert blocked_out["success"] is False
    assert blocked_out.get("requirement_gate_blocked") is True

    # 用户确认并冻结规格书后，门禁放行且返回 actions
    freeze_out = json.loads(
        req_tools["custom_freeze_requirement_spec"].invoke(
            {
                "answers_json": json.dumps({"Q01": "4S1P + 100W (20V/5A)"}),
                "accept_recommendations": True,
                "user_confirmation_note": "确认，按推荐开画",
            }
        )
    )
    assert freeze_out["success"] is True
    assert freeze_out["status"] == "confirmed"
    assert isinstance(freeze_out.get("actions"), list) and len(freeze_out["actions"]) >= 1
    assert os.path.isfile(os.path.join(req_proj, "hardware", "requirement_spec.json"))

    unblocked_out = json.loads(
        req_tools["custom_assemble_golden_blocks"].invoke(
            {
                "project_name": "6306Demo",
                "selections_json": json.dumps([{"block_id": "USB_C_Sink_5V"}, {"block_id": "LDO_3V3_LowNoise"}]),
                "layers": 4,
                "width_mm": 98.0,
                "height_mm": 58.0,
            }
        )
    )
    assert unblocked_out["success"] is True

    # REST 查询端点验证
    r_spec = client.get("/api/virgil/custom/requirement-spec", params={"project_dir": req_proj}, headers=headers).json()
    assert r_spec["success"] is True and r_spec["confirmed"] is True


def test_lceda_board_coordinate_alignment_and_4l_engine():
    """验收：嘉立创 EDA V4.1+ 笛卡尔 Y-up 板框/覆铜左上角极性、分区 Y 轴方向、4L 规则覆写、焊盘网络补齐与缝合地孔避障。"""
    import shutil
    import subprocess
    import tempfile
    from core.jlc_eda_cli import (
        _compute_lceda_board_rect_mil,
        _build_lceda_drc_rule_targets,
        _build_lceda_init_pcb_js,
        _build_lceda_pour_and_stitch_js,
        _compute_zone_pcb_placements_mil,
    )

    # 1. 笛卡尔 Y 轴向上几何契约：板框与内缩覆铜均以左上角 (x_left, y_top) 为锚点向下延伸 h_mil
    rect = _compute_lceda_board_rect_mil(width_mm=98.0, height_mm=58.0, fillet_mm=2.0)
    assert rect["y_top"] > rect["cy"] > rect["y_bottom"]
    assert abs((rect["y_top"] - rect["h_mil"]) - rect["y_bottom"]) < 0.02
    assert abs((rect["x_left"] + rect["w_mil"]) - rect["x_right"]) < 0.02
    assert abs(rect["pour_x_left"] - (rect["x_left"] + rect["pour_inset_mil"])) < 0.02
    assert abs(rect["pour_y_top"] - (rect["y_top"] - rect["pour_inset_mil"])) < 0.02
    assert abs((rect["pour_y_top"] - rect["pour_h_mil"]) - (rect["y_bottom"] + rect["pour_inset_mil"])) < 0.02

    # 2. 分区布局遵循嘉立创 Y 轴向上：edge_top 的 Y 坐标必须严格高于 periph_bottom，且全部器件位于板框内
    zone_comps = [
        {"designator": "J1", "package": "TYPE-C-16P", "zone": "edge_top"},
        {"designator": "U1", "package": "QFN-40", "zone": "center_mcu", "pins": {str(i): f"N{i}" for i in range(1, 41)}},
        {"designator": "R1", "package": "0603", "zone": "periph_bottom"},
    ]
    placed = _compute_zone_pcb_placements_mil(zone_comps, width_mm=98.0, height_mm=58.0)
    assert placed["J1"]["y"] > placed["R1"]["y"], "edge_top must be above periph_bottom in JLCEDA Y-up coordinates"
    for ref, pos in placed.items():
        assert rect["x_left"] < pos["x"] < rect["x_right"], f"{ref} X out of board rect"
        assert rect["y_bottom"] < pos["y"] < rect["y_top"], f"{ref} Y out of board rect"

    # 3. 4L/6L vs 2L 工艺规则目标
    rt4 = _build_lceda_drc_rule_targets(4)
    rt2 = _build_lceda_drc_rule_targets(2)
    assert rt4["forceOverride"] is True
    assert rt4["safeSpacingMm"] == 0.09 and rt4["trackDefaultMm"] == 0.127
    assert rt4["viaInnerMinMm"] == 0.20 and rt4["viaOuterMinMm"] == 0.38
    assert rt2["forceOverride"] is False and rt2["safeSpacingMm"] == 0.127

    # 4. 生成的 Stage B 初始化与覆铜缝合 JS 契约校验（杜绝 y0 = cy - h/2 错位回归 + 完整语法检查）
    cfg = {
        "layers": 4,
        "rulePreset": "JLCPCB Capability(Multiple Layers Board)",
        "ruleTargets": rt4,
        **rect,
        "preserve_locked": False,
        "fpcDesignators": ["J7"],
        "board_has_gnd": True,
        "enable_stitch_vias": True,
    }
    init_js = _build_lceda_init_pcb_js(cfg)
    pour_js = _build_lceda_pour_and_stitch_js(cfg)

    assert "createPolygon(['R', xLeft, yTop, cfg.w_mil, cfg.h_mil, 0, cfg.fillet_mil])" in init_js
    assert "cfg.cy - cfg.h_mil / 2" not in init_js
    assert "overwriteCurrentRuleConfiguration(cfgObj)" in init_js
    assert "A4B9" in init_js and "padByNum['9']" in init_js
    assert "'R', cfg.pour_x_left, cfg.pour_y_top, cfg.pour_w_mil, cfg.pour_h_mil, 0, cfg.fillet_mil" in pour_js
    assert "cfg.cy - cfg.h_mil / 2" not in pour_js
    assert "pcb_PrimitiveVia.create('GND', vx, vy, 10, 18)" in pour_js
    assert "pcb_PrimitiveVia.delete(Array.from(badIds))" in pour_js

    if shutil.which("node"):
        for label, src in (("init_js", init_js), ("pour_js", pour_js)):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as tf:
                tf.write(f"async function __verify__(eda) {{\n{src}\n}}\n")
                tmp_js = tf.name
            try:
                proc = subprocess.run(["node", "--check", tmp_js], capture_output=True, text=True)
                assert proc.returncode == 0, f"{label} JS syntax error: {proc.stderr}"
            finally:
                os.unlink(tmp_js)

    # 5. 多页嘉立创原理图 ZIP (getSvgFile 返回 PK\x03\x04) 解包、自然页码排序、ID 隔离与多页总览合成
    import io
    import zipfile
    import xml.etree.ElementTree as ET
    from core.jlc_eda_cli import _save_lceda_schematic_svg_payload

    with tempfile.TemporaryDirectory() as td:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for pnum in (10, 2, 1):
                svg = (
                    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1191 846">'
                    f'<defs><pattern id="pat1" width="5" height="5"/></defs>'
                    f'<rect width="100" height="100" fill="url(#pat1)"/><text>PAGE_{pnum}</text></svg>'
                )
                zf.writestr(f"SCH_Schematic1_{pnum}-P{pnum}_2026-12-07.svg", svg)
        saved = _save_lceda_schematic_svg_payload(buf.getvalue(), td, title="MultiPageTest")
        assert os.path.isfile(saved["sch_svg_path"])
        assert [p["name"] for p in saved["pages"]] == ["P1", "P2", "P10"]
        overview_txt = open(saved["sch_svg_path"], "r", encoding="utf8").read()
        assert 'id="p1_pat1"' in overview_txt and 'id="p3_pat1"' in overview_txt
        assert "PAGE_1" in overview_txt and "PAGE_2" in overview_txt and "PAGE_10" in overview_txt
        ET.parse(saved["sch_svg_path"])

    # 6. 原理图自动分页必须避开嘉立创 A4 右下角标题栏 (x>=460, y<=190)、自顶向下排布并为 48+ 脚超大 IC 预留 2×3 空间
    from core.jlc_eda_cli import _plan_native_schematic_layout, _audit_lceda_schematic_svg_bounds

    sch_comps = [
        {"designator": "U_BIG", "lcsc_part": "C5100001", "zone": "power_stage", "pins": {str(p): f"P{p}" for p in range(1, 61)}},
        *[
            {"designator": f"U{i}", "lcsc_part": "C54431807", "zone": "center_mcu", "pins": {str(p): f"N{p}" for p in range(1, 33)}}
            for i in range(1, 4)
        ],
        *[
            {"designator": f"R{i}", "lcsc_part": "C21190", "zone": "power_stage", "pins": {"1": "VCC", "2": "GND"}}
            for i in range(1, 45)
        ],
    ]
    _, planned_sch = _plan_native_schematic_layout(sch_comps)
    by_des = {item["designator"]: item for item in planned_sch}
    assert 380 <= by_des["U_BIG"]["y"] <= 600, f"60-pin IC should sit vertically centered, got y={by_des['U_BIG']['y']}"
    for item in planned_sch:
        assert 100 <= item["x"] <= 1040 and 200 <= item["y"] <= 720
        if item["x"] >= 460:
            assert item["y"] >= 350, f"{item['designator']} at ({item['x']}, {item['y']}) collides with A4 title block!"

    # 7. 导出期 SVG 图框与标题栏几何硬门禁审计：精准拦截标题栏侵入与四边越界，同时忽略外栏 A..D/1..6 分区号
    with tempfile.TemporaryDirectory() as td_aud:
        sheet_head = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-10.5 -835.5 1191 846">'
            '<rect style="stroke-width:1;stroke:#A00000;fill:none;" width="1150" height="805" x="10" y="-815"/>'
            '<rect id="table-tb-1" x="460" y="-190" width="700" height="180" style="fill:none;"/>'
            '<text x="5" y="-103"><tspan>D</tspan></text>'
            '<text x="682" y="-5"><tspan>4</tspan></text>'
        )
        p_clean = os.path.join(td_aud, "P01.svg")
        with open(p_clean, "w", encoding="utf8") as f:
            f.write(
                sheet_head
                + '<polyline points="200 -400 220 -400" c_partid="wire" style="stroke:#008800;"/>'
                + '<text x="200" y="-420"><tspan>U1</tspan></text>'
                + '<text x="700" y="-420"><tspan>R1</tspan></text></svg>'
            )
        aud_ok = _audit_lceda_schematic_svg_bounds([p_clean])
        assert aud_ok["passed"] is True
        assert aud_ok["title_block_overlaps"] == 0 and aud_ok["border_overflows"] == 0

        p_bad_tb = os.path.join(td_aud, "P02.svg")
        with open(p_bad_tb, "w", encoding="utf8") as f:
            f.write(
                sheet_head
                + '<polyline points="700 -150 720 -150" c_partid="wire" style="stroke:#008800;"/>'
                + '<text x="700" y="-155"><tspan>F1</tspan></text></svg>'
            )
        aud_tb = _audit_lceda_schematic_svg_bounds([p_bad_tb])
        assert aud_tb["passed"] is False and aud_tb["title_block_overlaps"] >= 2 and aud_tb["border_overflows"] == 0

        p_bad_ov = os.path.join(td_aud, "P03.svg")
        with open(p_bad_ov, "w", encoding="utf8") as f:
            f.write(
                sheet_head
                + '<polyline points="1180 -500 1200 -500" c_partid="wire" style="stroke:#008800;"/>'
                + '<text x="300" y="-830"><tspan>U99</tspan></text></svg>'
            )
        aud_ov = _audit_lceda_schematic_svg_bounds([p_bad_ov])
        assert aud_ov["passed"] is False and aud_ov["border_overflows"] >= 2


def test_standard_and_pro_requirement_spec_clarification_gate(isolated_env, monkeypatch):
    """验收：专业版 (antigravity_cli) 与标准版 (codex_cli) 均已接入五段式《硬件规格确认单》拦截、微调冻结与规格注入。"""
    import shutil
    import uuid
    from fastapi.testclient import TestClient
    import core.antigravity_virgil as av
    import core.local_cli_virgil as lcv
    from core.billing_engine import change_subscription_plan
    from core.model_router import get_tier_model_config, save_tier_model_config
    from core.user_auth import _load_users_db, admin_delete_user, create_user_account, issue_auth_token
    from core.virgil_custom.requirement_spec import load_requirement_spec
    from web.server import app

    client = TestClient(app)

    # ---------- 1. 专业版 (Pro · antigravity_cli) ----------
    pro_uname = f"req_pro_{uuid.uuid4().hex[:6]}"
    assert create_user_account(pro_uname, "ReqPro123!", display_name="专业版确认单测试", role="user").get("success") is True
    change_subscription_plan(pro_uname, "pro", billing_cycle="monthly", note="pytest pro req gate")
    pro_rec = _load_users_db()[pro_uname]
    pro_headers = {"X-Vulcan-Token": issue_auth_token(pro_rec)}

    monkeypatch.setattr(
        av,
        "probe_antigravity_cli",
        lambda refresh=False: {
            "installed": True,
            "path": "/usr/local/bin/agy",
            "version": "1.5.25",
            "models": [{"id": "gemini-4-neon-xhigh", "label": "Neon (Extra High)"}],
            "error": "",
        },
    )
    pro_captured_prompts: list[str] = []

    def fake_pro_stream(cmd, cwd, env):
        pro_captured_prompts.append(" ".join(str(x) for x in cmd))
        yield {"_kind": "agy_event", "payload": {"event": "init", "conversation_id": "agy-req-001", "init": {"model": "gemini-4-neon-xhigh"}}}
        yield {
            "_kind": "agy_event",
            "payload": {
                "event": "result",
                "result": {
                    "conversation_id": "agy-req-001",
                    "status": "SUCCESS",
                    "duration_seconds": 1.0,
                    "response": "专业版已按冻结的五段式规格书开画。",
                    "usage": {"input_tokens": 500, "output_tokens": 80, "thinking_tokens": 20, "cache_read_tokens": 0},
                },
            },
        }
        yield {"_kind": "process_exit", "returncode": 0, "non_json_tail": []}

    monkeypatch.setattr(av, "_execute_agy_stream_once", fake_pro_stream)

    pro_ws_root = os.path.join(user_auth.USERS_WORKSPACES_ROOT, pro_uname)
    pro_proj = os.path.join(pro_ws_root, f"pytest_pro_req_{uuid.uuid4().hex[:6]}")
    os.makedirs(os.path.join(pro_proj, "hardware", "out"), exist_ok=True)
    with open(os.path.join(pro_proj, "spec.json"), "w", encoding="utf8") as f:
        json.dump({"project_name": "ProReq6306", "mechanical": {"width_mm": 98, "height_mm": 58, "layers": 4}}, f)
    with open(os.path.join(pro_proj, "pinout.json"), "w", encoding="utf8") as f:
        json.dump([], f)

    # ---------- 2. 标准版 (Standard · codex_cli) ----------
    std_uname = f"req_std_{uuid.uuid4().hex[:6]}"
    assert create_user_account(std_uname, "ReqStd123!", display_name="标准版确认单测试", role="user").get("success") is True
    change_subscription_plan(std_uname, "standard", billing_cycle="monthly", note="pytest std req gate")
    std_rec = _load_users_db()[std_uname]
    std_headers = {"X-Vulcan-Token": issue_auth_token(std_rec)}
    std_cfg = get_tier_model_config("standard")
    save_tier_model_config(
        "standard",
        {
            **std_cfg,
            "design_engine": "codex_cli",
            "base_url": "http://127.0.0.1:18080/v1",
            "model_name": "qwen3-coder-local",
            "api_key": "EMPTY",
        },
    )
    monkeypatch.setattr(
        lcv,
        "probe_local_cli_engines",
        lambda refresh=False: {
            "codex_cli": {"installed": True, "path": "/usr/local/bin/codex", "version": "0.118.0"},
            "claude_cli": {"installed": False, "path": "", "version": ""},
        },
    )
    std_captured_prompts: list[str] = []

    def fake_std_codex(cmd, cwd, env, stdin_text=None):
        std_captured_prompts.append(f"{' '.join(str(x) for x in cmd)}\n{stdin_text or ''}")
        yield {"_kind": "cli_event", "payload": {"type": "thread.started", "thread_id": "codex-req-001"}}
        yield {"_kind": "cli_event", "payload": {"type": "item.completed", "item": {"type": "agent_message", "text": "标准版已按冻结规格书开始设计。"}}}
        yield {"_kind": "process_exit", "returncode": 0, "non_json_tail": []}

    monkeypatch.setattr(lcv, "_execute_cli_stream_once", fake_std_codex)

    std_ws_root = os.path.join(user_auth.USERS_WORKSPACES_ROOT, std_uname)
    std_proj = os.path.join(std_ws_root, f"pytest_std_req_{uuid.uuid4().hex[:6]}")
    os.makedirs(os.path.join(std_proj, "hardware", "out"), exist_ok=True)
    with open(os.path.join(std_proj, "spec.json"), "w", encoding="utf8") as f:
        json.dump({"project_name": "StdReqBLDC", "mechanical": {"width_mm": 60, "height_mm": 40, "layers": 2}}, f)
    with open(os.path.join(std_proj, "pinout.json"), "w", encoding="utf8") as f:
        json.dump([], f)

    try:
        # Pro Turn 1: 模糊设计需求 -> 必须被五段式确认单拦住，且未提前调用 agy
        r_p1 = client.post(
            "/api/copilot/chat/stream",
            headers=pro_headers,
            json={"project_dir": pro_proj, "message": "基于 SW6306V + PY32F032 的 2A2C 多口快充移动电源电路设计方案", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r_p1.status_code == 200
        ev_p1 = [json.loads(l[5:].strip()) for l in r_p1.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        done_p1 = next(e for e in ev_p1 if e.get("type") == "done")
        assert done_p1.get("requirement_spec_pending") is True
        assert "硬件规格确认单" in done_p1["reply"] and "05 交付与固件边界" in done_p1["reply"]
        assert len(pro_captured_prompts) == 0, "Pro CLI must wait for requirement spec confirmation!"
        spec_p1 = load_requirement_spec(pro_proj)
        assert spec_p1 is not None and spec_p1.status == "draft"

        # Pro Turn 2: 附带局部微调确认 -> 冻结规格并把冻结的 01~05 规格注入专业版 agy 提示词
        r_p2 = client.post(
            "/api/copilot/chat/stream",
            headers=pro_headers,
            json={"project_dir": pro_proj, "message": "Q01 改为 3S1P + 65W，2 层 85x50mm，仅交付硬件，其余确认", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r_p2.status_code == 200
        assert len(pro_captured_prompts) == 1, f"r_p2={r_p2.text[:800]}"
        spec_p2 = load_requirement_spec(pro_proj)
        assert spec_p2 is not None and spec_p2.status == "confirmed"
        assert spec_p2.sec04_layout_routing.layers == 2
        assert "85x50mm" in spec_p2.sec04_layout_routing.board_size_mm
        assert "仅交付硬件" in spec_p2.sec05_delivery_firmware.firmware_scope
        assert "已冻结五段式《硬件与固件规格书》" in pro_captured_prompts[0]

        # Standard Turn 1: 模糊设计需求 -> 必须被五段式确认单拦住，且未提前调用 codex
        r_s1 = client.post(
            "/api/copilot/chat/stream",
            headers=std_headers,
            json={"project_dir": std_proj, "message": "帮我设计一块 12V 无刷电机驱动测试板", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r_s1.status_code == 200
        ev_s1 = [json.loads(l[5:].strip()) for l in r_s1.text.splitlines() if l.startswith("data:") and l[5:].strip()]
        done_s1 = next(e for e in ev_s1 if e.get("type") == "done")
        assert done_s1.get("requirement_spec_pending") is True
        assert "硬件规格确认单" in done_s1["reply"]
        assert len(std_captured_prompts) == 0, "Standard CLI must wait for requirement spec confirmation!"

        # Standard Turn 2: 点击「确认，按推荐开画」 -> 冻结规格并注入标准版 CLI
        r_s2 = client.post(
            "/api/copilot/chat/stream",
            headers=std_headers,
            json={"project_dir": std_proj, "message": "确认，按推荐开画", "module": "pcb", "eda_mode": "jlc"},
        )
        assert r_s2.status_code == 200
        assert len(std_captured_prompts) == 1
        spec_s2 = load_requirement_spec(std_proj)
        assert spec_s2 is not None and spec_s2.status == "confirmed"
        assert "已冻结五段式《硬件与固件规格书》" in std_captured_prompts[0]
    finally:
        shutil.rmtree(pro_proj, ignore_errors=True)
        shutil.rmtree(std_proj, ignore_errors=True)
        try:
            admin_delete_user(pro_uname)
        except Exception:
            pass
        try:
            admin_delete_user(std_uname)
        except Exception:
            pass


def test_obj_zip_to_glb_and_dual_side_3d_project_details(tmp_path):
    """验证 EasyEDA OBJ+MTL ZIP 转二进制 GLB 2.0 及工程详情暴露顶/底 3D 图与 GLB/STEP 路径。"""
    import io
    import struct
    import zipfile
    from core.pcb_3d_model import convert_obj_zip_to_glb
    from core.project_manager import get_project_details

    mtl_text = """# Designed by EasyEDA Pro
newmtl mtl_mask
Ka 0.05 0.18 0.45
Kd 0.05 0.18 0.45
Ks 0.25 0.25 0.25
d 1.00
endmtl
newmtl mtl_pad
Ka 0.83 0.67 0.13
Kd 0.83 0.67 0.13
Ks 0.83 0.67 0.13
d 1.00
endmtl
"""
    # 含 EasyEDA 非单位长度法线 vn (如 0 0 0.005) 与 2 个材质分组
    obj_text = """# Designed by EasyEDA Pro
mtllib board_3d.mtl
v 0 0 0
v 100 0 0
v 100 60 0
v 0 60 0
v 10 10 1.6
v 20 10 1.6
v 20 20 1.6
vn 0 0 0.005
vn 0 0 -0.004
usemtl mtl_mask
f 1//1 2//1 3//1
f 1//1 3//1 4//1
usemtl mtl_pad
f 5//2 6//2 7//2
"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("board_3d.mtl", mtl_text)
        zf.writestr("board_3d.obj", obj_text)

    proj = tmp_path / "proj_3d_demo"
    out_dir = proj / "hardware" / "out"
    model_dir = out_dir / "model_3d"
    model_dir.mkdir(parents=True, exist_ok=True)
    glb_path = model_dir / "board.glb"

    res = convert_obj_zip_to_glb(buf.getvalue(), str(glb_path))
    assert res["success"] is True
    assert res["triangles"] == 3
    assert res["material_groups"] == 2
    assert glb_path.is_file()

    # 校验 glTF 2.0 二进制头部与 JSON 块结构
    raw = glb_path.read_bytes()
    magic, version, total_len = struct.unpack("<4sII", raw[:12])
    assert magic == b"glTF"
    assert version == 2
    assert total_len == len(raw)
    json_len, json_type = struct.unpack("<I4s", raw[12:20])
    assert json_type == b"JSON"
    gltf = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
    assert len(gltf["meshes"][0]["primitives"]) == 2
    assert len(gltf["materials"]) == 2
    # 校验金色焊盘推导为高金属度，阻焊层为低金属度
    mat_by_name = {m["name"]: m["pbrMetallicRoughness"] for m in gltf["materials"]}
    assert mat_by_name["mtl_pad"]["metallicFactor"] > 0.6
    assert mat_by_name["mtl_mask"]["metallicFactor"] < 0.2
    # 校验 Z-up -> Y-up 旋转后板子厚轴落到 Y (1.6mm)，长宽为 X=100mm, Z=60mm
    assert res["bbox_mm"] == [100.0, 1.6, 60.0]

    # 写入顶/底 PNG 与 STEP，验证 get_project_details 准确暴露全部 3D 字段
    (out_dir / "render_3d_top.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    (out_dir / "render_3d_bottom.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 64)
    (model_dir / "demo_3D.step").write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")

    detail = get_project_details(str(proj))
    hw = detail["hardware"]
    assert hw["top_3d_img"].endswith("render_3d_top.png")
    assert hw["bottom_3d_img"].endswith("render_3d_bottom.png")
    assert hw["model_3d_glb"].endswith("board.glb")
    assert hw["model_3d_step"].endswith("demo_3D.step")


def test_epcb2_layered_2d_svg_and_strip_schematic_grid(tmp_path):
    """验证原生 .epcb2 分层矢量 2D PCB SVG 生成与原理图 SVG 背景网格剥离。"""
    import xml.etree.ElementTree as ET
    from core.epcb_2d_renderer import render_epcb2_layered_svg
    from core.jlc_eda_cli import _strip_lceda_svg_grid

    # 1. 验证原理图网格剥离（单页与多页前缀均彻底清除且保留合法 XML）
    sample_sch = (
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<rect id="fillBg" fill="#FFFCF8"/>'
        '<g id="gridBg"><defs><pattern id="gridPattern"><g id="gridCell"><path d="M0 0L10 10"/></g></pattern></defs>'
        '<rect fill="url(#gridPattern)"/></g>'
        '<g id="p2_gridBg"><defs><g id="p2_gridCell"/></defs></g>'
        '<g class="shapeBox"><rect x="0" y="0" width="100" height="50"/></g>'
        '</svg>'
    )
    cleaned = _strip_lceda_svg_grid(sample_sch)
    assert "gridBg" not in cleaned
    assert "gridPattern" not in cleaned
    assert 'id="fillBg"' in cleaned
    assert 'class="shapeBox"' in cleaned
    ET.fromstring(cleaned)

    # 2. 验证 .epcb2 分层矢量渲染生成独立 f_cu / b_cu / in_cu / silkscreen / edge_cuts 分组
    proj = tmp_path / "epcb_demo"
    pcb_dir = proj / "hardware" / "jlc_eda" / "epcb_demo" / "pcb"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    eprj3 = proj / "hardware" / "jlc_eda" / "epcb_demo" / "epcb_demo.eprj3"
    eprj3.write_text("{}", encoding="utf-8")

    lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp_r0603"}|',
        '{"type":"PAD","ticket":2,"id":"p1"}||{"layerId":1,"num":"1","centerX":-30,"centerY":0,"padAngle":0,"defaultPad":{"padType":"RECT","width":24,"height":30}}|',
        '{"type":"PAD","ticket":3,"id":"p2"}||{"layerId":1,"num":"2","centerX":30,"centerY":0,"padAngle":0,"defaultPad":{"padType":"RECT","width":24,"height":30}}|',
        '{"type":"POLY","ticket":4,"id":"s1"}||{"layerId":3,"width":6,"path":[-45,-20,"L",45,-20,45,20,-45,20,-45,-20]}|',
        '{"type":"DOCHEAD","ticket":5}||{"docType":"PCB","uuid":"pcb1"}|',
        '{"type":"POLY","ticket":6,"id":"outline1"}||{"layerId":11,"width":6,"path":["R",0,500,800,500,0,40]}|',
        '{"type":"COMPONENT","ticket":7,"id":"c1"}||{"layerId":1,"x":200,"y":250,"angle":0}|',
        '{"type":"ATTR","ticket":8,"id":"a1"}||{"parentId":"c1","key":"Footprint","value":"fp_r0603"}|',
        '{"type":"ATTR","ticket":9,"id":"a2"}||{"parentId":"c1","key":"Designator","value":"R1"}|',
        '{"type":"COMPONENT","ticket":10,"id":"c2"}||{"layerId":2,"x":500,"y":250,"angle":90}|',
        '{"type":"ATTR","ticket":11,"id":"a3"}||{"parentId":"c2","key":"Footprint","value":"fp_r0603"}|',
        '{"type":"ATTR","ticket":12,"id":"a4"}||{"parentId":"c2","key":"Designator","value":"R2"}|',
        '{"type":"LINE","ticket":13,"id":"l1"}||{"layerId":1,"startX":170,"startY":250,"endX":300,"endY":250,"width":10,"netName":"VCC"}|',
        '{"type":"LINE","ticket":14,"id":"l2"}||{"layerId":2,"startX":500,"startY":220,"endX":600,"endY":220,"width":10,"netName":"GND"}|',
        '{"type":"LINE","ticket":15,"id":"l3"}||{"layerId":15,"startX":100,"startY":100,"endX":700,"endY":100,"width":8,"netName":"GND"}|',
        '{"type":"LINE","ticket":16,"id":"l_del"}||{"layerId":1,"startX":0,"startY":0,"endX":9999,"endY":9999,"width":10}|',
        '{"type":"LINE","ticket":17,"id":"l_del"}|||',
        '{"type":"VIA","ticket":18,"id":"v1"}||{"centerX":300,"centerY":250,"viaDiameter":18,"holeDiameter":10,"netName":"VCC"}|',
    ]
    (pcb_dir / "PCB1.epcb2").write_text("\n".join(lines) + "\n", encoding="utf-8")

    res = render_epcb2_layered_svg(str(proj), eprj3_file=str(eprj3))
    assert res["success"] is True
    assert res["components"] == 2
    assert res["vias"] == 1
    assert res["tracks_by_layer"] == {1: 1, 2: 1, 15: 1}  # l_del tombstone 已剔除

    svg_text = open(res["pcb_svg_path"], encoding="utf-8").read()
    root = ET.fromstring(svg_text)
    ids = {el.attrib.get("id") for el in root.iter() if el.attrib.get("id")}
    for expected in ("board_substrate", "f_cu", "b_cu", "in_cu", "multi_layer", "silkscreen", "edge_cuts"):
        assert expected in ids
    assert ">R1<" in svg_text and ">R2<" in svg_text


def test_custom_engineering_lessons_and_linter_r11_r12():
    """验证定制版硬件经验库动态注入与防线 3 确定性规则 R11 (大封装冗余) / R12 (Buck 功率管热/EMI) 检出能力。"""
    from core.virgil_custom.electrical_linter import run_electrical_semantic_lint
    from core.virgil_custom.engineering_lessons import (
        format_lessons_for_prompt,
        load_engineering_lessons,
        select_relevant_lessons,
    )

    lessons = load_engineering_lessons(only_enabled=True)
    ids = {x["id"] for x in lessons}
    assert {"EXP-PWR-001", "EXP-PWR-002", "EXP-PWR-003"}.issubset(ids)

    # 1. 验证关键词动态匹配：功率/Buck 需求自动命中 3 条核心经验，纯低速传感器需求不污染上下文
    pwr_matched = select_relevant_lessons("设计一块 90x55mm 紧凑型 100W Buck-Boost 2A2C 快充板，使用 NMOS")
    assert {x["id"] for x in pwr_matched} >= {"EXP-PWR-001", "EXP-PWR-002", "EXP-PWR-003"}
    prompt_block = format_lessons_for_prompt("设计 65W Buck 降压快充模块")
    assert "PDFN3333" in prompt_block and "Snubber" in prompt_block and "散热过孔" in prompt_block

    # 2. 构造反例 IR：4 颗 DFN-8(5x6) MOSFET（2 颗 Buck + 2 颗 VBUS 路径），栅极直连 U1 且 SW1 无 Snubber
    bad_ir = {
        "board_spec": {"width_mm": 85, "height_mm": 55, "layers": 4},
        "components": [
            {"designator": "U1", "value": "SW6306V", "package": "QFN-60", "pins": {"1": "HG1", "2": "LG1", "3": "SW1", "4": "VBUS_PWR", "5": "GND"}},
            {"designator": "C1", "value": "100nF 50V", "package": "0603", "library_type": "Basic", "pins": {"1": "VBUS_PWR", "2": "GND"}},
            {"designator": "Q1", "value": "BSC050N04LS", "package": "DFN-8(5x6)", "pins": {"1": "SW1", "4": "HG1", "5": "VBUS_PWR"}},
            {"designator": "Q2", "value": "BSC050N04LS", "package": "DFN-8(5x6)", "pins": {"1": "GND", "4": "LG1", "5": "SW1"}},
            {"designator": "Q3", "value": "BSC050N04LS", "package": "DFN-8(5x6)", "pins": {"1": "VBUS_C1", "4": "G_C1", "5": "VBUS_PWR"}},
            {"designator": "Q4", "value": "BSC050N04LS", "package": "DFN-8(5x6)", "pins": {"1": "VBUS_C2", "4": "G_C2", "5": "VBUS_PWR"}},
        ],
    }
    rep_bad = run_electrical_semantic_lint(bad_ir)
    rule_ids_bad = [it.rule_id for it in rep_bad.issues]
    assert "R11" in rule_ids_bad, f"应命中 R11 大封装冗余: {rule_ids_bad}"
    assert rule_ids_bad.count("R12") == 2, f"应同时检出栅极阻尼缺失与 SW Snubber 缺失: {rep_bad.issues}"

    # 3. 构造正例 IR：改用 PDFN3333 (3.3x3.3mm) + 串联栅极电阻 R_G + SW1 RC Snubber -> R11/R12 全部清零
    good_ir = {
        "board_spec": {"width_mm": 85, "height_mm": 55, "layers": 4},
        "components": [
            {"designator": "U1", "value": "SW6306V", "package": "QFN-60", "pins": {"1": "HG1_DRV", "2": "LG1_DRV", "3": "SW1", "4": "VBUS_PWR", "5": "GND"}},
            {"designator": "C1", "value": "100nF 50V", "package": "0603", "library_type": "Basic", "pins": {"1": "VBUS_PWR", "2": "GND"}},
            {"designator": "RG1", "value": "2.2R", "package": "0603", "library_type": "Basic", "pins": {"1": "HG1_DRV", "2": "HG1"}},
            {"designator": "RG2", "value": "2.2R", "package": "0603", "library_type": "Basic", "pins": {"1": "LG1_DRV", "2": "LG1"}},
            {"designator": "RS1", "value": "2.2R", "package": "0805", "library_type": "Basic", "pins": {"1": "SW1", "2": "SW1_SNUB"}},
            {"designator": "CS1", "value": "1nF 50V", "package": "0603", "library_type": "Basic", "pins": {"1": "SW1_SNUB", "2": "GND"}},
            {"designator": "Q1", "value": "AON7544", "package": "PDFN3333", "pins": {"1": "SW1", "4": "HG1", "5": "VBUS_PWR"}},
            {"designator": "Q2", "value": "AON7544", "package": "PDFN3333", "pins": {"1": "GND", "4": "LG1", "5": "SW1"}},
            {"designator": "Q3", "value": "AON7544", "package": "PDFN3333", "pins": {"1": "VBUS_C1", "4": "G_C1", "5": "VBUS_PWR"}},
            {"designator": "Q4", "value": "AON7544", "package": "PDFN3333", "pins": {"1": "VBUS_C2", "4": "G_C2", "5": "VBUS_PWR"}},
        ],
    }
    rep_good = run_electrical_semantic_lint(good_ir)
    rule_ids_good = [it.rule_id for it in rep_good.issues]
    assert "R11" not in rule_ids_good
    assert "R12" not in rule_ids_good


def test_eco_auto_optimize_and_post_confirm_lessons_all_tiers(tmp_path, monkeypatch):
    """验证标准版/专业版/定制版共享的 ECO 自动优化、无缝直通执行、事后经验确认沉淀与全版本经验库注入。"""
    from core.antigravity_virgil import _build_agy_virgil_prompt
    from core.local_cli_virgil import _build_local_cli_system_brief
    from core.virgil_custom import engineering_lessons as el_mod
    from core.virgil_custom.eco_optimizer import (
        confirm_pending_lessons,
        dismiss_pending_lessons,
        load_pending_lessons,
        optimize_eco_prompt_and_lessons,
        should_auto_optimize_eco,
        stream_auto_eco_optimize_sse,
    )

    # 隔离测试用全局经验库路径，避免污染真实 config/virgil_custom_lessons.json
    isolated_store = tmp_path / "test_lessons.json"
    monkeypatch.setattr(el_mod, "LESSONS_STORE_PATH", str(isolated_store))

    proj = tmp_path / "eco_demo"
    hw = proj / "hardware"
    hw.mkdir(parents=True, exist_ok=True)
    ir_obj = {
        "board_spec": {"width_mm": 98, "height_mm": 58, "layers": 4},
        "components": [
            {"designator": "U1", "value": "SW6306V", "package": "QFN-60", "pins": {"1": "HG1_DRV", "2": "LG1_DRV", "3": "SW1", "4": "VBUS_PWR", "5": "GND", "6": "SW6306_KEY"}},
            {"designator": "RG1", "value": "2.2R", "package": "0603", "pins": {"1": "HG1_DRV", "2": "HG1"}},
            {"designator": "RG2", "value": "2.2R", "package": "0603", "pins": {"1": "LG1_DRV", "2": "LG1"}},
            {"designator": "Q1", "value": "BSC050N04LS", "package": "DFN-8(5x6)", "pins": {"1": "SW1", "4": "HG1", "5": "VBUS_PWR"}},
            {"designator": "Q2", "value": "BSC050N04LS", "package": "DFN-8(5x6)", "pins": {"1": "GND", "4": "LG1", "5": "SW1"}},
            {"designator": "Q3", "value": "BSC050N04LS", "package": "DFN-8(5x6)", "pins": {"1": "VBUS_C1", "4": "G_C1", "5": "VBUS_PWR"}},
            {"designator": "Q4", "value": "BSC050N04LS", "package": "DFN-8(5x6)", "pins": {"1": "VBUS_C2", "4": "G_C2", "5": "VBUS_PWR"}},
            {"designator": "Q16", "value": "2N7002", "package": "SOT-23", "pins": {"1": "KEY_MCU", "2": "GND", "3": "SW6306_KEY"}},
        ],
        "nets": ["SW1", "HG1", "LG1", "VBUS_PWR", "VBUS_C1", "VBUS_C2", "GND", "SW6306_KEY"],
    }
    (hw / "schematic_ir.json").write_text(json.dumps(ir_obj, ensure_ascii=False), encoding="utf-8")

    # 1. 智能分流校验
    assert should_auto_optimize_eco(str(proj), "你好") is False
    assert should_auto_optimize_eco(str(proj), "把 R5 改成 10k") is False
    raw_feedback = "DFN-8(5x6)这个封装有点大，影响缩板，buck电路的NMOS管温度很高还有电磁干扰"
    assert should_auto_optimize_eco(str(proj), raw_feedback) is True

    # 2. SSE 前置优化钩子：输出 ECO 卡片 + 精准识别 SW1（排除 SW6306_KEY）+ 暂存待确认经验（未直接写全局库）
    outcome: dict = {}
    evts = list(
        stream_auto_eco_optimize_sse(
            project_dir=str(proj),
            user_msg=raw_feedback,
            eda_mode="jlc",
            tier="pro",
            outcome=outcome,
            use_llm=False,
        )
    )
    assert outcome["optimized"] is True
    assert "【ECO 工程变更执行单】" in outcome["effective_message"]
    assert "PDFN3333" in outcome["effective_message"]
    assert "SW1" in outcome["effective_message"]
    assert "SW6306_KEY" not in outcome["effective_message"]
    assert any(e.get("type") == "eco_optimized" for e in evts)
    # 避免已优化指令再次被二次改写
    assert should_auto_optimize_eco(str(proj), outcome["effective_message"]) is False

    # 3. 事后确认沉淀 vs 暂不沉淀
    pending = load_pending_lessons(str(proj))
    assert len(pending) == 3
    first_id = pending[0]["candidate_id"]
    c_res = confirm_pending_lessons(str(proj), candidate_ids=[first_id])
    assert c_res["committed_count"] == 1
    assert len(load_pending_lessons(str(proj))) == 2
    d_res = dismiss_pending_lessons(str(proj))
    assert d_res["dismissed_count"] == 2
    assert load_pending_lessons(str(proj)) == []

    # 4. 验证专业版与标准版主提示词均已自动注入共享经验库
    pro_prompt = _build_agy_virgil_prompt(str(proj), "优化 Buck 功率管 PDFN3333 散热与 EMI", eda_mode="jlc", is_resume=False)
    pro_resume = _build_agy_virgil_prompt(str(proj), "优化 Buck 功率管 PDFN3333 散热与 EMI", eda_mode="jlc", is_resume=True)
    std_prompt = _build_local_cli_system_brief(str(proj), eda_mode="jlc")
    assert "EXP-PWR-001" in pro_prompt and "EXP-PWR-001" in pro_resume
    assert "EXP-PWR-001" in std_prompt


def test_custom_critic_selected_api_error_and_dsn_lesson(isolated_env, tmp_path, monkeypatch):
    """验证 Critic 使用当前 API、调用失败时的门禁、3D 产物与 DSN 规范。"""
    import time as _t
    from core.virgil_custom import model_api, config as custom_cfg, schematic_critic
    from core.virgil_custom.agy_orchestrator import _build_custom_6defense_agy_prompt, _detect_stale_3d_artifacts
    from core.virgil_custom.engineering_lessons import load_engineering_lessons

    assert custom_cfg.save_custom_model_route(dict(provider="google", api_protocol="gemini", model_name="gemini-4-neon",
        base_url="https://model.test", api_key="test-key", thinking_level="medium"))["success"]
    assert custom_cfg.resolve_custom_role_llm_config("critic")["thinking_level"] == "medium"

    # 2. 验证 EXP-PCB-004 已持久化并在编排提示词中明确强调 (type power) + (plane "GND")
    lessons = load_engineering_lessons(only_enabled=True)
    by_id = {x["id"]: x for x in lessons}
    assert "EXP-PCB-004" in by_id
    assert "type power" in by_id["EXP-PCB-004"]["title"]
    assert any("plane" in d for d in by_id["EXP-PCB-004"]["dos"])

    # 3. 模型成功与独立审校失败两条路径
    proj = tmp_path / "critic_fb"
    hw = proj / "hardware"
    (hw / "out" / "model_3d").mkdir(parents=True, exist_ok=True)
    (hw / "jlc_eda" / "demo" / "pcb").mkdir(parents=True, exist_ok=True)
    ir_obj = {
        "board_spec": {"width_mm": 84, "height_mm": 52, "layers": 4},
        "components": [
            {"designator": "R1", "value": "10k", "package": "R_0603", "library_type": "Basic", "pins": {"1": "+3V3", "2": "GND"}},
        ],
        "nets": ["+3V3", "GND"],
    }
    (hw / "schematic_ir.json").write_text(json.dumps(ir_obj, ensure_ascii=False), encoding="utf-8")

    calls = []

    def fake_invoke(prompt, *, project_dir, role, timeout):
        calls.append(role)
        if len(calls) > 1:
            raise TimeoutError("fixture timeout")
        return {"pass_gate": True, "p0_count": 0, "p1_count": 0, "summary": "通过", "issues": []}

    monkeypatch.setattr(model_api, "invoke_custom_json", fake_invoke)
    cres = schematic_critic.run_independent_schematic_critic(str(proj))
    assert cres["success"] and cres["llm_invoked"]
    assert cres["critic"]["model_used"] == "gemini-4-neon"
    failed = schematic_critic.run_independent_schematic_critic(str(proj))
    assert not failed["success"] and "timeout" in failed["error"]
    assert calls == ["critic", "critic"]

    # 4. 验证 3D 产物滞后检测（.epcb2 新于 render_3d_top.png 超过 15s）
    old_ts = _t.time() - 3600
    top_png = hw / "out" / "render_3d_top.png"
    bot_png = hw / "out" / "render_3d_bottom.png"
    glb = hw / "out" / "model_3d" / "board.glb"
    for p in (top_png, bot_png, glb):
        p.write_bytes(b"old")
        os.utime(p, (old_ts, old_ts))
    epcb = hw / "jlc_eda" / "demo" / "pcb" / "PCB2.epcb2"
    epcb.write_text("fresh", encoding="utf-8")
    stale = _detect_stale_3d_artifacts(str(proj))
    assert len(stale) == 3

    # 5. 验证编排提示词包含 (type power) + (plane "GND") 铁律
    p_resume = _build_custom_6defense_agy_prompt(str(proj), "重跑布线", eda_mode="jlc", is_resume=True)
    assert "type power" in p_resume and "plane" in p_resume


def test_firmware_diagnostics_parser_and_real_gcc_compile(tmp_path):
    """验证结构化 ARM-GCC / ld / Keil 报错解析器，以及 compile_firmware_to_elf 的真实编译诊断返回。"""
    import shutil
    from core.firmware_diagnostics import parse_compiler_diagnostics
    from core.scaffold_generator import compile_firmware_to_elf, generate_firmware_scaffold

    proj = tmp_path / "fw_diag_demo"
    proj.mkdir(parents=True, exist_ok=True)
    spec = {
        "project_name": "FwDiagDemo",
        "mcu": {"model": "STM32G030F6P6", "family": "STM32G0", "package": "TSSOP-20"},
        "power": {"operating_voltage": "3.3V"},
        "peripherals": ["LED", "UART"],
    }
    pinout = [
        {"pin": "PA5", "net_name": "LED_STATUS", "function": "GPIO_OUT", "description": "状态指示灯"},
        {"pin": "PA9", "net_name": "UART_TX", "function": "USART1_TX", "description": "调试串口发送"},
    ]
    (proj / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    (proj / "pinout.json").write_text(json.dumps(pinout, ensure_ascii=False), encoding="utf-8")

    # 1. 多源编译与链接日志结构化解析测试
    sample_log = "\n".join([
        f"{proj}/firmware/App/main.c:12:10: fatal error: missing_drv.h: No such file or directory",
        f"{proj}/firmware/App/main.c:42:15: error: 'PIN_LED_X' undeclared (first use in this function)",
        f"{proj}/firmware/App/main.c:42:15: error: 'PIN_LED_X' undeclared (first use in this function)",  # 重复条目应去重
        f"{proj}/firmware/App/main.c:55:9: warning: unused variable 'tmp' [-Wunused-variable]",
        f"/usr/bin/arm-none-eabi-ld: {proj}/firmware/App/main.c:88: undefined reference to `bsp_pwm_init'",
        "/usr/bin/arm-none-eabi-ld: region `FLASH' overflowed by 512 bytes",
        "Error: L6218E: Undefined symbol SystemCoreClock (referred from startup.o).",
    ])
    parsed = parse_compiler_diagnostics(sample_log, project_dir=str(proj))
    assert parsed["error_count"] == 5
    assert parsed["warning_count"] == 1
    codes = {item["code"] for item in parsed["errors"]}
    assert "PREPROC_MISSING_HEADER" in codes
    assert "GCC_UNDECLARED_IDENT" in codes
    assert "LD_UNDEFINED_REF" in codes
    assert "LD_FLASH_OVERFLOW" in codes
    assert "L6218E" in codes
    assert parsed["warnings"][0]["code"] == "-Wunused-variable"
    assert parsed["errors"][0]["file"] == "firmware/App/main.c"
    assert parsed["errors"][0]["firmware_rel_path"] == "App/main.c"
    assert "PIN_LED_X" in parsed["fix_prompt_snippet"]

    # 2. 真实 ARM-GCC 编译测试（若宿主机装有 arm-none-eabi-gcc）
    if shutil.which("arm-none-eabi-gcc"):
        gen_res = generate_firmware_scaffold(str(proj), overwrite=True)
        assert gen_res["success"] is True
        ok_res = compile_firmware_to_elf(str(proj))
        assert ok_res["success"] is True
        assert ok_res["error_count"] == 0
        assert ok_res["diagnostics"]["error_count"] == 0
        assert ok_res["elf_path"].endswith(".elf")

        # 注入故意未声明标识符错误，验证返回精准定位与建议
        broken_c = proj / "firmware" / "App" / "broken_check.c"
        broken_c.parent.mkdir(parents=True, exist_ok=True)
        broken_c.write_text("void broken_fn(void) { int a = UNDEFINED_MACRO_XYZ; (void)a; }\n", encoding="utf-8")
        bad_res = compile_firmware_to_elf(str(proj))
        assert bad_res["success"] is False
        assert bad_res["error_count"] >= 1
        first_err = bad_res["diagnostics"]["errors"][0]
        assert first_err["code"] == "GCC_UNDECLARED_IDENT"
        assert first_err["filename"] == "broken_check.c"
        assert first_err["line"] == 1
        assert "bsp_pinout.h" in first_err["suggested_fix"]


def test_pyocd_debugger_graceful_fallback_confirm_gate_and_mock_debug(tmp_path, monkeypatch):
    """验证跨平台 pyOCD 引擎：未安装优雅降级、烧录/擦除确认门禁、探针锁保护与全套在线调试动作（含 RTT）。"""
    import struct
    from core import pyocd_debugger as dbg

    proj = tmp_path / "pyocd_demo"
    fw_build = proj / "firmware" / "build"
    fw_build.mkdir(parents=True, exist_ok=True)
    (proj / "spec.json").write_text(
        json.dumps({"project_name": "PyOcdDemo", "mcu": {"model": "PY32F032F15P6"}}),
        encoding="utf-8",
    )
    elf_file = fw_build / "PyOcdDemo.elf"
    elf_file.write_bytes(b"\x7fELFfake_image_payload")

    # 1. 目标芯片自动推导
    tgt_py32 = dbg.resolve_pyocd_target(str(proj))
    assert tgt_py32["target"] == "py32f030x8"
    assert "pyocd pack install" in tgt_py32["pack_hint"]
    assert dbg.resolve_pyocd_target(str(proj), explicit_target="STM32G030C8Tx")["target"] == "stm32g030c8tx"

    # 2. 未安装 pyocd 时的优雅降级
    monkeypatch.setattr(
        dbg,
        "_load_pyocd_runtime",
        lambda: {"available": False, "version": "", "error": "No module named pyocd", "install_cmd": "pip install pyocd"},
    )
    doc_missing = dbg.pyocd_doctor(str(proj))
    assert doc_missing["success"] is True
    assert doc_missing["pyocd_available"] is False
    assert doc_missing["install_cmd"] == "pip install pyocd"
    assert doc_missing["latest_image"]["name"] == "PyOcdDemo.elf"

    # 3. 破坏性操作未 confirm 时必须被安全门禁拦截
    flash_gate = dbg.pyocd_flash_firmware(str(proj), confirm=False)
    assert flash_gate["success"] is False
    assert flash_gate["needs_confirmation"] is True
    erase_gate = dbg.pyocd_erase_flash(str(proj), confirm=False)
    assert erase_gate["success"] is False
    assert erase_gate["needs_confirmation"] is True

    # 4. Mock 完整 pyOCD 运行时，验证烧录、擦除、寄存器、内存、断点与 SEGGER RTT 读取
    events_log = []
    rtt_cb_addr = 0x20000100
    rtt_buf_addr = 0x20000200
    rtt_msg = b"BOOT_OK:SW6306\n"
    mem_store = bytearray(0x400)
    # 写入 SEGGER RTT 控制块 (offset 0x100) 与上行环形缓冲 (offset 0x200)
    mem_store[0x100 : 0x110] = b"SEGGER RTT\x00\x00\x00\x00\x00\x00"
    mem_store[0x110 : 0x118] = struct.pack("<II", 1, 1)  # MaxNumUp=1, MaxNumDown=1
    mem_store[0x118 : 0x130] = struct.pack("<IIIIII", 0, rtt_buf_addr, 128, len(rtt_msg), 0, 0)
    mem_store[0x200 : 0x200 + len(rtt_msg)] = rtt_msg

    class _FakeProbe:
        unique_id = "STLINK-MOCK-001"
        description = "Mock ST-Link V2"
        vendor_name = "STMicroelectronics"
        product_name = "ST-LINK/V2"

    class _FakeTarget:
        def __init__(self):
            self.state = "HALTED"
            self.bps = set()

        def get_state(self):
            return self.state

        def halt(self):
            self.state = "HALTED"
            events_log.append("halt")

        def resume(self):
            self.state = "RUNNING"
            events_log.append("resume")

        def reset(self):
            self.state = "RUNNING"
            events_log.append("reset")

        def step(self):
            self.state = "HALTED"
            events_log.append("step")

        def read_core_register(self, name):
            return {"pc": 0x08000412, "sp": 0x20001FC0, "lr": 0x08000101, "xpsr": 0x61000000}.get(name, 0x1234)

        def read32(self, addr):
            return {0xE000ED28: 0x00000082, 0xE000ED2C: 0x40000000}.get(addr, 0)

        def write32(self, addr, value):
            off = addr - 0x20000000
            if 0 <= off <= len(mem_store) - 4:
                mem_store[off : off + 4] = struct.pack("<I", value)

        def read_memory_block8(self, addr, size):
            off = addr - 0x20000000
            return list(mem_store[off : off + size])

        def set_breakpoint(self, addr):
            self.bps.add(addr)
            return True

        def remove_breakpoint(self, addr):
            self.bps.discard(addr)

    class _FakeSession:
        def __init__(self):
            self.probe = _FakeProbe()
            self.target = _FakeTarget()
            self.is_open = False

        def open(self):
            self.is_open = True

        def close(self):
            self.is_open = False

        def __enter__(self):
            self.open()
            return self

        def __exit__(self, *args):
            self.close()

    class _FakeConnectHelper:
        @staticmethod
        def get_all_connected_probes(blocking=False):
            return [_FakeProbe()]

        @staticmethod
        def session_with_chosen_probe(**kwargs):
            return _FakeSession()

    class _FakeFileProgrammer:
        def __init__(self, session, **kwargs):
            self.session = session

        def program(self, path):
            events_log.append(f"program:{os.path.basename(path)}")

    class _FakeFlashEraser:
        class Mode:
            CHIP = "chip"
            MASS = "mass"

        def __init__(self, session, mode):
            self.mode = mode

        def erase(self, addrs):
            events_log.append(f"erase:{self.mode}")

    monkeypatch.setattr(
        dbg,
        "_load_pyocd_runtime",
        lambda: {
            "available": True,
            "version": "0.36.0-mock",
            "ConnectHelper": _FakeConnectHelper,
            "FileProgrammer": _FakeFileProgrammer,
            "FlashEraser": _FakeFlashEraser,
            "error": "",
        },
    )
    monkeypatch.setattr(
        dbg,
        "resolve_elf_symbol",
        lambda elf_p, sym: rtt_cb_addr if sym == "_SEGGER_RTT" else (0x08000400 if sym == "main" else None),
    )

    try:
        doc_ok = dbg.pyocd_doctor(str(proj))
        assert doc_ok["pyocd_available"] is True
        assert doc_ok["probe_count"] == 1
        assert doc_ok["ready_to_flash"] is True

        fl_ok = dbg.pyocd_flash_firmware(str(proj), confirm=True)
        assert fl_ok["success"] is True
        assert "program:PyOcdDemo.elf" in events_log

        er_ok = dbg.pyocd_erase_flash(str(proj), mode="chip", confirm=True)
        assert er_ok["success"] is True
        assert "erase:chip" in events_log

        c_res = dbg.pyocd_debug_action(str(proj), action="connect")
        assert c_res["success"] is True and c_res["core"]["pc"] == "0x08000412"

        r_res = dbg.pyocd_debug_action(str(proj), action="registers")
        assert r_res["success"] is True
        assert r_res["registers"]["pc"] == "0x08000412"
        assert r_res["fault_registers"]["CFSR"] == "0x00000082"

        m_res = dbg.pyocd_debug_action(str(proj), action="memory", address="0x20000200", length=16)
        assert m_res["success"] is True and "BOOT_OK" in m_res["hexdump"]

        bp_res = dbg.pyocd_debug_action(str(proj), action="breakpoint", symbol="main")
        assert bp_res["success"] is True and bp_res["address"] == "0x08000400"

        rtt_res = dbg.pyocd_debug_action(str(proj), action="rtt", duration_sec=0.05)
        assert rtt_res["success"] is True
        assert "BOOT_OK:SW6306" in rtt_res["text"]
        # RdOff 应已推进至 WrOff，二次读取无重复旧日志
        rtt_res2 = dbg.pyocd_debug_action(str(proj), action="rtt", duration_sec=0.05)
        assert rtt_res2["success"] is True and rtt_res2["bytes_read"] == 0

        d_res = dbg.pyocd_debug_action(str(proj), action="disconnect")
        assert d_res["success"] is True
    finally:
        dbg.close_all_debug_sessions()


def test_virgil_custom_firmware_workbench_routing_and_api(isolated_env, monkeypatch):
    """验证定制版维吉尔固件工作台全链路：跳过 PCB 防线 0 / ECO 重写、独立会话槽位、13 个定制工具与 REST API。"""
    import shutil
    import uuid
    from fastapi.testclient import TestClient

    from core.user_auth import _load_users_db, issue_auth_token
    from core.virgil_custom import agy_orchestrator as ao
    from core.virgil_custom import graph as custom_graph
    from web.server import app

    admin_rec = _load_users_db()["admin"]
    admin_headers = {"X-Vulcan-Token": issue_auth_token(admin_rec)}
    ws_root = admin_rec.get("workspace_root") or os.path.join(PLATFORM_ROOT, "workspaces")
    proj_dir = os.path.join(ws_root, f"pytest_custom_fw_{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(proj_dir, "firmware", "Drivers"), exist_ok=True)
    with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf-8") as f:
        json.dump({"project_name": "CustomFwBoard", "mcu": {"model": "STM32G030F6P6"}}, f)
    with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf-8") as f:
        json.dump([{"pin": "PA5", "net_name": "LED_RUN", "function": "GPIO_OUT"}], f)

    try:
        # 1. 验证定制版 LangGraph 工具集已挂载全部 13 个工具（含 3 个新固件/pyOCD 工具）
        tools = custom_graph._build_custom_virgil_extra_tools(proj_dir, eda_mode="jlc", username="admin")
        tool_names = {t.name for t in tools}
        assert {
            "custom_compile_firmware_diagnostics",
            "custom_pyocd_doctor",
            "custom_pyocd_flash_or_debug",
        }.issubset(tool_names)
        assert len(tools) >= 13

        # 2. 验证 PCB 与 Firmware 的 agy 会话槽位彼此隔离
        pcb_slot = ao._custom_session_slot_key(proj_dir, "admin", "jlc", module="pcb")
        fw_slot = ao._custom_session_slot_key(proj_dir, "admin", "jlc", module="firmware")
        assert pcb_slot != fw_slot
        assert fw_slot.endswith(":firmware")

        # 3. 验证固件模式提示词包含 5 条固件铁律（SSOT bsp_pinout.h、GCC 诊断、pyOCD confirm 门禁、不改 hardware/）
        fw_prompt = ao._build_custom_firmware_agy_prompt(
            proj_dir,
            "请完善 LED 闪烁驱动并验证编译",
            active_file_path="firmware/App/main.c",
            is_resume=False,
        )
        assert "bsp_pinout.h" in fw_prompt
        assert "compile_firmware_to_elf" in fw_prompt
        assert "pyocd_debugger" in fw_prompt
        assert "confirm=True" in fw_prompt
        assert "hardware/" in fw_prompt

        # 4. 验证 FastAPI REST 端点（诊断解析、pyOCD doctor、pyOCD flash 确认门禁、定制版固件 SSE 路由）
        client = TestClient(app)

        r_diag = client.post(
            "/api/firmware/diagnostics/parse",
            headers=admin_headers,
            json={"project_dir": proj_dir, "log": "firmware/App/main.c:9:5: error: 'FOO' undeclared (first use in this function)"},
        )
        assert r_diag.status_code == 200
        assert r_diag.json()["diagnostics"]["error_count"] == 1
        assert r_diag.json()["diagnostics"]["errors"][0]["code"] == "GCC_UNDECLARED_IDENT"

        r_doc = client.get(f"/api/firmware/debug/doctor?project_dir={proj_dir}", headers=admin_headers)
        assert r_doc.status_code == 200
        assert r_doc.json()["success"] is True
        assert r_doc.json()["target_info"]["target"] == "stm32g030f6px"

        # 准备假镜像测 flash confirm=False 门禁
        os.makedirs(os.path.join(proj_dir, "firmware", "build"), exist_ok=True)
        with open(os.path.join(proj_dir, "firmware", "build", "CustomFwBoard.elf"), "wb") as f:
            f.write(b"\x7fELFmock")
        r_fl = client.post(
            "/api/firmware/debug/flash",
            headers=admin_headers,
            json={"project_dir": proj_dir, "confirm": False},
        )
        assert r_fl.status_code == 200
        assert r_fl.json()["needs_confirmation"] is True

        # 5. 验证 /api/copilot/chat/stream (virgil_mode=custom, module=firmware) 真正走入定制版固件通道且跳过防线 0 PCB 草案拦截
        from core.virgil_custom.config import save_custom_model_route
        from core import pcb_agent_graph
        assert save_custom_model_route(dict(provider="anthropic", api_protocol="anthropic", model_name="firmware-model",
            base_url="https://model.test", api_key="test-key"))["success"]
        calls = []
        def firmware_graph(**kwargs):
            calls.append(kwargs)
            yield {"type": "done", "success": True, "reply": "已完成定制版固件工作台检查。"}
        monkeypatch.setattr(pcb_agent_graph, "stream_virgil_agent", firmware_graph)

        r_sse = client.post(
            "/api/copilot/chat/stream",
            headers=admin_headers,
            json={
                "project_dir": proj_dir,
                "message": "帮我检查当前 STM32G030 固件 LED 引脚绑定并编译",
                "module": "firmware",
                "virgil_mode": "custom",
                "eda_mode": "jlc",
            },
        )
        assert r_sse.status_code == 200
        events = [json.loads(ln[5:].strip()) for ln in r_sse.text.splitlines() if ln.startswith("data:") and ln[5:].strip()]
        # 绝不触发 PCB 防线 0 硬件规格确认单
        assert not any(e.get("tool") == "custom_draft_requirement_spec" for e in events)
        done_evt = next(e for e in events if e.get("type") == "done")
        assert done_evt["success"] is True
        assert done_evt["module"] == "firmware"
        assert "定制版固件工作台" in done_evt["reply"]
        assert len(calls) == 1 and calls[0]["module"] == "firmware"
        assert calls[0]["override_config"]["model_name"] == "firmware-model"
        assert calls[0]["override_config"]["api_protocol"] == "anthropic"
        assert "bsp_pinout.h" in calls[0]["extra_system_prompt"]
    finally:
        shutil.rmtree(proj_dir, ignore_errors=True)


def test_lceda_blank_schematic_svg_guard_preserves_valid_pages(tmp_path):
    """验证嘉立创空白 20x20 原理图 SVG 防覆写门禁：不破坏已有有效矢量图，但正常非空多页 ZIP 可正常刷新。"""
    import io
    import zipfile
    from core.jlc_eda_cli import _is_empty_lceda_schematic_svg, _save_lceda_schematic_svg_payload

    out_dir = tmp_path / "out"
    pages_dir = out_dir / "sch_pages"
    pages_dir.mkdir(parents=True, exist_ok=True)

    valid_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1191" height="846" viewBox="-10 -835 1191 846">'
        '<g class="shapeBox"><path d="M10 10 L100 100" stroke="#000"/><text x="20" y="20">U1</text></g></svg>'
    )
    blank_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="-10 -10 20 20">'
        '<defs></defs><rect id="fillBg" x="-10" y="-10" width="100%" height="100%" fill="#FFFCF8"/>'
        '<g class="shapeBox"/></svg>'
    )
    assert _is_empty_lceda_schematic_svg(blank_svg) is True
    assert _is_empty_lceda_schematic_svg(valid_svg) is False

    # 先放置有效原理图
    (pages_dir / "P01.svg").write_text(valid_svg, encoding="utf-8")
    (out_dir / "render_2d_sch.svg").write_text(valid_svg, encoding="utf-8")

    # 1. 构造含 14 页全空白 20x20 SVG 的 ZIP，验证不会覆写已有有效图
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(1, 15):
            zf.writestr(f"bench_sch_P{i}.svg", blank_svg)
    res_blank = _save_lceda_schematic_svg_payload(buf.getvalue(), str(out_dir), title="demo")
    assert res_blank.get("preserved_existing") is True
    assert len(res_blank.get("pages") or []) == 1
    assert "U1" in (pages_dir / "P01.svg").read_text(encoding="utf-8")
    assert "U1" in (out_dir / "render_2d_sch.svg").read_text(encoding="utf-8")

    # 2. 构造含 2 页有效原理图的 ZIP，验证正常解包并合成总览图
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as zf:
        zf.writestr("demo_P1.svg", valid_svg)
        zf.writestr("demo_P2.svg", valid_svg.replace("U1", "U2"))
    res_ok = _save_lceda_schematic_svg_payload(buf2.getvalue(), str(out_dir), title="demo")
    assert not res_ok.get("preserved_existing")
    assert len(res_ok.get("pages") or []) == 2
    assert "U2" in (pages_dir / "P02.svg").read_text(encoding="utf-8")
    assert "sheet_P2" in (out_dir / "render_2d_sch.svg").read_text(encoding="utf-8")


def test_admin_usage_project_daily_and_cumulative_api(isolated_env):
    """验证管理后台按工程每日消耗（含截至当日累计）与全历史累计消耗统计，以及工程名精确过滤不串项目。"""
    from datetime import datetime, timedelta, timezone
    from fastapi.testclient import TestClient

    from core.billing_engine import record_token_usage
    from core.turbopcb_db import db_session
    from core.user_auth import _load_users_db, issue_auth_token
    from web.server import app

    admin_rec = _load_users_db()["admin"]
    headers = {"X-Vulcan-Token": issue_auth_token(admin_rec)}

    # 构造两个名称前缀重叠的工程：6306 与 bench_6306_custom（验证精确匹配不串工程）
    p_short = "/tmp/ws/6306"
    p_long = "/tmp/ws/bench_6306_custom"

    record_token_usage(
        username="admin", project_dir=p_short, task_type="pcb", model_tier="pro",
        provider_id="agy", model_name="gemini-4-neon", prompt_tokens=1000, completion_tokens=500,
        user_prompt="历史 20 天前 6306 设计", engine_type="antigravity_cli",
    )
    record_token_usage(
        username="admin", project_dir=p_short, task_type="pcb", model_tier="pro",
        provider_id="agy", model_name="gemini-4-neon", prompt_tokens=2000, completion_tokens=1000,
        user_prompt="今天 6306 优化", engine_type="antigravity_cli",
    )
    record_token_usage(
        username="admin", project_dir=p_long, task_type="virgil_custom_pcb", model_tier="pro",
        provider_id="virgil_custom_agy", model_name="gemini-4-neon-xhigh", prompt_tokens=5000, completion_tokens=2000,
        user_prompt="今天定制版 bench_6306_custom 缩板", engine_type="virgil_custom_agy",
    )

    # 把第一条 6306 记录移到 20 天前（超出 days=7 窗口，验证历史累计 > 近7天周期统计）
    old_iso = (datetime.now(timezone.utc) - timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db_session() as conn:
        conn.execute(
            "UPDATE token_usage_ledger SET created_at = ? WHERE user_prompt = ?",
            (old_iso, "历史 20 天前 6306 设计"),
        )

    client = TestClient(app)
    r_all = client.get("/api/admin/usage/daily?days=7", headers=headers)
    assert r_all.status_code == 200
    body = r_all.json()
    assert body["success"] is True
    assert "6306" in body["projects"]
    assert "bench_6306_custom" in body["projects"]

    by_proj = {p["project_name"]: p for p in body["project_totals"]}
    assert by_proj["6306"]["today_total_tokens"] == 3000
    assert by_proj["6306"]["period_total_tokens"] == 3000
    assert by_proj["6306"]["cumulative_total_tokens"] == 4500  # 1500 (20天前) + 3000 (今天)
    assert by_proj["6306"]["active_days"] == 2
    assert by_proj["bench_6306_custom"]["cumulative_total_tokens"] == 7000

    # 验证 project_daily_rows 包含截至当日累计 (running_total_tokens = 4500)
    today_6306_row = next(r for r in body["project_daily_rows"] if r["project_name"] == "6306")
    assert today_6306_row["total_tokens"] == 3000
    assert today_6306_row["running_total_tokens"] == 4500

    # 验证按工程精确筛选 project=6306 不误匹配 bench_6306_custom
    r_filt = client.get("/api/admin/usage/daily?days=7&project=6306", headers=headers)
    assert r_filt.status_code == 200
    f_body = r_filt.json()
    assert [p["project_name"] for p in f_body["project_totals"]] == ["6306"]

    r_reqs = client.get("/api/admin/usage/requests?project=6306", headers=headers)
    assert r_reqs.status_code == 200
    req_items = r_reqs.json()["items"]
    assert len(req_items) == 2
    assert all(it["project_name"] == "6306" for it in req_items)


def test_custom_api_admin_route_and_user_turn(isolated_env, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from core.virgil_custom import model_api
    from core.virgil_custom.config import get_custom_model_route
    from core import pcb_agent_graph
    from core.turbopcb_db import db_session
    from web.server import app

    name = "custom_api_tester"
    user_auth.create_user_account(name, "TestPassword")
    accounts = user_auth._load_users_db()
    admin = {"X-Vulcan-Token": user_auth.issue_auth_token(accounts["admin"])}
    user = {"X-Vulcan-Token": user_auth.issue_auth_token(accounts[name])}
    client = TestClient(app)
    with db_session() as conn:
        conn.execute("INSERT INTO tier_model_configs (plan_tier, design_engine,model_name,thinking_level,updated_at) VALUES ('custom','codex_gpt','subscription-model','xhigh',CURRENT_TIMESTAMP)")
    migrated = get_custom_model_route()
    assert (migrated["provider"], migrated["api_protocol"], migrated["model_name"]) == ("openai","openai","subscription-model")
    update = dict(plan_tier="custom", provider="deepseek", api_protocol="openai", model_name="api-test",
                  base_url="https://model.test", api_key="test-secret", thinking_level="high")
    assert client.post("/api/admin/tier_models", json=update, headers=user).status_code == 403
    assert client.post("/api/admin/tier_models", json={**update, "api_protocol": "invalid"}, headers=admin).status_code == 400
    saved = client.post("/api/admin/tier_models", json=update, headers=admin)
    assert saved.json()["custom"]["has_api_key"] and "test-secret" not in saved.text
    assert client.post("/api/admin/tier_models", json={**update, "api_key": ""}, headers=admin).json()["custom"]["has_api_key"]
    assert not client.post("/api/admin/tier_models", json={**update, "api_key": "", "base_url": "https://other.test"}, headers=admin).json()["custom"]["has_api_key"]
    assert client.post("/api/admin/tier_models", json=update, headers=admin).json()["success"]
    assert client.post("/api/copilot/chat/stream", json={"virgil_mode": "pro"}, headers=user).status_code == 403

    class ReplyModel(BaseChatModel):
        @property
        def _llm_type(self):
            return "test-model"
        def bind_tools(self, tools, **kwargs):
            return self
        def _generate(self, messages, **kwargs):
            message = AIMessage(content="OK", usage_metadata={"input_tokens":10,"output_tokens":5,"total_tokens":15})
            return ChatResult(generations=[ChatGeneration(message=message)])

    def build_model(cfg, **kwargs):
        assert cfg["model_name"] == "api-test" and cfg["provider"] == "deepseek"
        return ReplyModel()

    monkeypatch.setattr(model_api, "build_custom_chat_model", build_model)
    monkeypatch.setattr(pcb_agent_graph, "_checkpoint_db_path", lambda: str(tmp_path / "graph.db"))
    assert client.post("/api/admin/tier_models/test", json={"plan_tier":"custom"}, headers=user).status_code == 403
    assert client.post("/api/admin/tier_models/test", json={"plan_tier":"custom"}, headers=admin).json()["success"]
    project = os.path.join(user_auth.USERS_WORKSPACES_ROOT, name, "board")
    os.makedirs(project)
    for turn in range(2):
        response = client.post("/api/copilot/chat/stream", headers=user, json={
            "project_dir": project, "virgil_mode": "custom", "module": "firmware", "message": "你好",
            "llm_model": "client-override", "engine_type": "cli",
        })
        events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
        done = events[-1]
        assert done["type"] == "done" and done["reply"] == "OK"
        assert done["token_usage"]["engine_type"] == "langgraph"
        assert done["module"] == "firmware"
    projects = client.get(f"/api/admin/users/{name}/projects", headers=admin).json()["projects"]
    report = next(p for p in projects if p["project_dir"] == project)
    assert report["total_tokens"] == 30
    assert sum(day["total_tokens"] for day in report["daily"]) == 30


def test_admin_user_project_inventory_and_all_time_daily_usage(isolated_env, tmp_path):
    from fastapi.testclient import TestClient
    from core.turbopcb_db import db_session
    from web.server import app

    uname = "project_report_user"
    assert user_auth.create_user_account(uname, "TestPass123")["success"]
    accounts = user_auth._load_users_db()
    admin_headers = {"X-Vulcan-Token": user_auth.issue_auth_token(accounts["admin"])}
    user_headers = {"X-Vulcan-Token": user_auth.issue_auth_token(accounts[uname])}
    workspace = os.path.join(user_auth.USERS_WORKSPACES_ROOT, uname)
    board = os.path.join(workspace, "board")
    os.makedirs(board)
    with open(os.path.join(board, "spec.json"), "w", encoding="utf8") as f:
        json.dump({"project_name": "样板 A"}, f)
    old = str(tmp_path / "archived" / "board")
    with db_session() as conn:
        conn.executemany(
            """INSERT INTO token_usage_ledger
               (username, project_dir, total_tokens, weighted_tokens, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            [
                (uname, board, 10, 30, "2024-05-01T15:59:59Z"),
                (uname, board, 20, 60, "2024-05-01T16:00:00Z"),
                (uname, board, 3, 9, "2024-05-02T01:00:00Z"),
                (uname, old, 8, 24, "2024-05-02T00:00:00Z"),
                (uname, "", 7, 21, "2024-05-02T00:00:00Z"),
                ("admin", board, 99, 99, "2024-05-02T00:00:00Z"),
            ],
        )
    client = TestClient(app)
    endpoint = f"/api/admin/users/{uname}/projects"
    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers=user_headers).status_code == 403
    assert client.get("/api/admin/users/missing_account/projects", headers=admin_headers).status_code == 404
    res = client.get(endpoint, headers=admin_headers)
    assert res.status_code == 200
    data = res.json()
    projects = {p["project_dir"]: p for p in data["projects"]}
    assert set(projects) == {board, old, os.path.join(workspace, "starter-env-alarm")}
    assert projects[board]["project_name"] == "样板 A"
    assert projects[board]["total_tokens"] == 33
    assert projects[board]["weighted_tokens"] == 99
    assert projects[board]["daily"] == [
        {"date": "2024-05-02", "total_tokens": 23, "weighted_tokens": 69},
        {"date": "2024-05-01", "total_tokens": 10, "weighted_tokens": 30},
    ]
    assert projects[old]["in_workspace"] is False
    assert projects[old]["total_tokens"] == 8
    assert projects[os.path.join(workspace, "starter-env-alarm")]["daily"] == []
    assert data["unassigned"]["total_tokens"] == 7


def test_verify_signoff_dual_gates_p0_veto_and_dfm_basic_count(tmp_path, monkeypatch):
    """验证质检签核双门禁（硬件打样 vs 固件交付）、P0 一票否决、S4 真实基础库/扩展库统计与 S3 物理/网表解耦。"""
    import core.project_manager as pm
    import core.jlc_eda_cli as jlc

    proj = tmp_path / "dual_gate_board"
    hw = proj / "hardware"
    out = hw / "out"
    eprj_dir = hw / "jlc_eda" / "dual_gate_board"
    fw_drv = proj / "firmware" / "Drivers"
    fw_bld = proj / "firmware" / "build"
    for d in (out, eprj_dir, fw_drv, fw_bld, out / "model_3d"):
        d.mkdir(parents=True, exist_ok=True)

    (proj / "spec.json").write_text(
        json.dumps({
            "project_name": "dual_gate_board",
            "eda_engine": "jlc",
            "mcu": {"model": "STM32G030F6P6", "package": "TSSOP-20"},
            "mechanical": {"width_mm": 60, "height_mm": 40, "layers": 4, "thickness_mm": 1.6},
            "design_rules": {"signal_trace_mm": 0.2, "power_trace_mm": 0.5, "via_drill_mm": 0.3, "via_size_mm": 0.6, "clearance_mm": 0.2},
        }),
        encoding="utf-8",
    )
    (proj / "pinout.json").write_text(
        json.dumps([
            {"pin": "PA5", "net_name": "LED_RUN", "function": "GPIO_Output"},
            {"pin": "PA6", "net_name": "LCD_SCK", "function": "SPI1_SCK"},
            {"pin": "PA13", "net_name": "SWDIO", "function": "SYS_SWDIO"},
            {"pin": "PA14", "net_name": "SWCLK", "function": "SYS_SWCLK"},
        ]),
        encoding="utf-8",
    )
    (eprj_dir / "dual_gate_board.eprj3").write_text('{"name":"dual_gate_board"}', encoding="utf-8")
    (out / "dual_gate_board_JLCPCB_Gerber.zip").write_bytes(b"PK\x03\x04fake")
    (out / "dual_gate_board_JLC_BOM.csv").write_text(
        "No.\tQuantity\tComment\tDesignator\tFootprint\tValue\tManufacturer Part\tManufacturer\tSupplier Part\tSupplier\n"
        "1\t4\t100nF\tC1,C2,C3,C4\tC0603\t100nF\tCC0603\tYAGEO\tC14663\tLCSC\n"
        "2\t1\tSTM32G030\tU1\tTSSOP-20\tSTM32G030F6P6\tSTM32G030F6P6\tST\tC529330\tLCSC\n",
        encoding="utf-8",
    )
    (out / "dual_gate_board_JLC_CPL.csv").write_text("Designator,Mid X,Mid Y,Layer,Rotation\nU1,10,10,Top,0\n", encoding="utf-8")
    (out / "erc.json").write_text(json.dumps({"error_count": 0, "warning_count": 0, "ran": True}), encoding="utf-8")
    (out / "render_3d_top.png").write_bytes(b"png")
    (out / "render_3d_bottom.png").write_bytes(b"png")
    (out / "model_3d" / "board.glb").write_bytes(b"glb")
    (hw / "schematic_ir.json").write_text(
        json.dumps({
            "components": [
                {"designator": "C1", "value": "100nF", "package": "C_0603", "library_type": "Basic", "pins": {"1": "+3V3", "2": "GND"}},
                {"designator": "U1", "value": "STM32G030F6P6", "package": "TSSOP-20", "library_type": "Extended", "pins": {"1": "+3V3", "2": "GND"}},
            ],
            "nets": ["+3V3", "GND"],
        }),
        encoding="utf-8",
    )
    # 固件仅覆盖 LED_RUN，故意遗漏 LCD_SCK（验证硬件可独立放行打样，固件门禁提示待完善）
    (fw_drv / "app_led.c").write_text('#include "bsp_pinout.h"\nint led_idx(void){return PIN_LED_RUN_PIN_INDEX;}\n', encoding="utf-8")
    (fw_bld / "dual_gate_board.elf").write_bytes(b"\x7fELFmock")

    monkeypatch.setattr(jlc, "probe_local_lceda_cli", lambda: {"cli_ready": True, "cli_bin": "/mock/lceda"})

    # Case 1: 0 DRC + 0 ERC + 真实 Basic/Extended 统计 + 固件未覆盖全引脚 -> 硬件可放行打样、固件待完善
    (out / "drc.json").write_text(json.dumps({"violations_count": 0, "unconnected_count": 0, "violations": []}), encoding="utf-8")
    r1 = pm.run_full_verification_audit(str(proj), run_live_tools=False)["audit"]
    assert r1["hardware_signoff"]["ready"] is True
    assert r1["hardware_signoff"]["score"] >= 90
    assert r1["firmware_signoff"]["ready"] is False
    assert r1["dimensions"]["jlcpcb_dfm"]["basic_count"] == 1
    assert r1["dimensions"]["jlcpcb_dfm"]["extended_count"] == 1

    # Case 2: 仅存在 1 条 Netlist Error [Import Changes] -> physical_violations_count=0, netlist_sync_count=1（非物理短路 P0）
    (out / "drc.json").write_text(
        json.dumps({
            "violations_count": 1,
            "unconnected_count": 0,
            "violations": [{"type": "Netlist Error", "rule_name": "Import Changes", "description": "PCB and schematic netlist does not match."}],
        }),
        encoding="utf-8",
    )
    r2 = pm.run_full_verification_audit(str(proj), run_live_tools=False)["audit"]
    assert r2["dimensions"]["kicad_drc"]["physical_violations_count"] == 0
    assert r2["dimensions"]["kicad_drc"]["netlist_sync_count"] == 1
    assert r2["hardware_signoff"]["p0_blockers"] == []
    assert r2["hardware_signoff"]["ready"] is False

    # Case 3: 存在 1 条未连飞线 (P0) -> 强制一票否决且硬封顶 <= 65 分，绝不被均值掩盖
    (out / "drc.json").write_text(json.dumps({"violations_count": 0, "unconnected_count": 1, "violations": []}), encoding="utf-8")
    r3 = pm.run_full_verification_audit(str(proj), run_live_tools=False)["audit"]
    assert r3["hardware_signoff"]["ready"] is False
    assert r3["hardware_signoff"]["score"] <= 65
    assert r3["overall_score"] <= 65
    assert any("未连接飞线" in b for b in r3["hardware_signoff"]["p0_blockers"])























