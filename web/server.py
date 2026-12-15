#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI-PCB Platform Web 平台后端服务 (FastAPI v2.0 - 通用化平台版)

提供现代交互式 Web 界面与 RESTful API：
  1. 仪表盘与环境预检：真实探测 KiCad CLI、ARM GCC、Python、Git 及当前激活 LLM 模型
  2. 模型与 Agent 配置中心：支持多 Provider 配置、分场景模型路由、API 连通性测试、Agent 参数与环境变量定制
  3. 多工程工作空间切换：支持工程自动发现、切换、新建及 SSOT (spec.json & pinout.json) 实时同步
  4. 软硬件协同中枢：支持文档提炼与表单直填合一、引脚冲突智能预检、确定性生成 `bsp_pinout.h`
  5. 闭环验收中心：动态调用 `kicad-cli pcb drc`、`kicad-cli pcb render` (实时 3D 渲染) 与 `arm-none-eabi-gcc` 固件验证
"""

import sys
import os
import re
import glob
import json
import shutil
import subprocess
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLATFORM_ROOT not in sys.path:
    sys.path.insert(0, PLATFORM_ROOT)
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
DISTILLER_PY = os.path.join(PLATFORM_ROOT, "knowledge_distiller", "distiller.py")

from core.config_manager import load_settings, save_settings, resolve_llm_config
from core.user_auth import (
    AUTH_COOKIE_NAME,
    DEFAULT_TOKEN_TTL_SECONDS,
    ensure_default_admin_user,
    extract_user_from_request,
    verify_auth_token,
    authenticate_user,
    list_all_users,
    get_account_role,
    create_user_account,
    admin_update_user,
    admin_reset_user_password,
    change_own_password,
    admin_toggle_user_active,
    admin_delete_user,
    set_current_user_ctx,
    reset_current_user_ctx,
    get_current_user_ctx,
    is_current_user_admin,
    get_effective_workspace_root,
    sanitize_user_project_dir,
    sanitize_user_file_path,
)
from core.tenant_auth import (
    resolve_request_tenant,
    validate_tenant_project_path,
    list_tenant_projects,
    desensitize_skill_detail,
    mask_cloud_settings,
    load_licenses_config
)
from core.llm_client import test_llm_connection
from core.agent_runner import (
    detect_installed_agents,
    generate_agent_command,
    dispatch_agent_task,
    get_task_status,
    kill_agent_task
)
from core.project_manager import (
    get_account_project_inventory,
    list_projects,
    get_project_details,
    register_project_dir,
    validate_pinout_matrix,
    generate_bsp_pinout_header,
    sync_project_bsp_header,
    save_project_ssot,
    render_project_3d,
    export_project_3d_step,
    verify_project_firmware,
    save_project_source_file,
    open_local_desktop_tool,
    export_all_in_one_bundle
)
from core.mcu_database import (
    list_mcu_profiles,
    list_project_templates,
    get_project_template,
    match_mcu_profile
)
from core.scaffold_generator import (
    generate_firmware_scaffold,
    compile_firmware_to_elf,
    generate_hardware_scaffold,
    export_production_package,
    export_jlcpcb_smt_files,
    export_easyeda_pro_package,
    render_project_2d_svg,
    update_bom_lcsc_item,
    optimize_bom_to_jlc_basic,
    analyze_jlcpcb_dfm_and_cost
)
from core.pipeline_orchestrator import (
    start_autonomous_pipeline,
    get_pipeline_status,
    stop_pipeline,
    auto_heal_pcb_drc
)
from core.copilot_engine import (
    get_copilot_history,
    run_copilot_turn,
    stream_copilot_turn,
    clear_copilot_history,
    rollback_copilot_snapshot,
    list_copilot_sessions,
    new_copilot_session,
    switch_copilot_session,
    delete_copilot_session,
)

from core.turbopcb_db import ensure_db_initialized, get_db_backend_info
from core.storage_adapter import STORAGE_ADAPTER
from core.billing_engine import (
    PLAN_CATALOG,
    QuotaExceededError,
    PlanUpgradeRequiredError,
    get_or_create_subscription,
    get_account_billing_overview,
    change_subscription_plan,
    recharge_wallet,
    update_subscription_preferences,
    list_all_subscriptions_admin,
    list_model_weights,
    set_model_weight,
    adjust_user_bonus_tokens,
    bind_user_phone,
    admin_get_daily_token_usage,
    admin_get_user_project_usage,
    admin_list_token_usage_logs,
    PaymentGatewayAdapter,
)
from core.model_router import (
    list_available_models,
    list_available_gemini_models,
    resolve_model_for_user,
    get_tier_model_configs,
    get_tier_model_config,
    save_tier_model_config,
    _resolve_gemini_env_keys,
    _normalize_gemini_model_name,
    _normalize_thinking_level,
    _split_gemini_model_and_thinking,
)
from core.stackup_engine import (
    MAX_SUPPORTED_LAYERS,
    validate_layer_count,
    list_stackup_templates,
    get_stackup_template,
    recommend_stackup,
)
from core.schematic_ir import load_schematic_ir, save_schematic_ir
from core.jlc_eda_cli import (
    EDA_BRIDGE_HUB,
    probe_local_lceda_cli,
    get_jlc_eda_status,
    get_project_workflow_state,
    run_jlc_schematic_stage,
    confirm_schematic_lock,
    run_jlc_place_route_stage,
)
from core.tianbo_fab import (
    TIANBO_FREE_MONTHLY_QUOTA,
    calculate_tianbo_surcharge,
    get_monthly_fab_quota,
    check_project_fab_eligibility,
    submit_tianbo_fab_order,
    list_fab_orders,
    cancel_fab_order,
    admin_update_fab_order_status,
    TianboErpAdapter,
)

app = FastAPI(title="TurboPCB Cloud Platform v1.0 (JLCEDA CLI & Tianbo Fab Edition)")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
if os.path.exists(STATIC_DIR):
    from fastapi.staticfiles import StaticFiles
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

FRONTEND_DIST_DIR = os.path.join(PLATFORM_ROOT, "frontend", "dist")
FRONTEND_ASSETS_DIR = os.path.join(FRONTEND_DIST_DIR, "assets")
if os.path.isdir(FRONTEND_ASSETS_DIR):
    from fastapi.staticfiles import StaticFiles
    app.mount("/assets", StaticFiles(directory=FRONTEND_ASSETS_DIR), name="frontend-assets")

ADMIN_DIST_DIR = os.path.join(PLATFORM_ROOT, "frontend", "dist-admin")
ADMIN_ASSETS_DIR = os.path.join(ADMIN_DIST_DIR, "assets")
if os.path.isdir(ADMIN_ASSETS_DIR):
    from fastapi.staticfiles import StaticFiles
    app.mount("/admin/assets", StaticFiles(directory=ADMIN_ASSETS_DIR), name="admin-assets")

ensure_default_admin_user()
ensure_db_initialized()

PUBLIC_AUTH_PATHS = {
    "/",
    "/admin",
    "/admin/",
    "/favicon.ico",
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/logout",
    "/api/auth/me",
    "/api/billing/plans",
    "/api/billing/webhook/payment",
    "/api/tianbo/webhook/status",
    "/api/health",
}

ADMIN_ONLY_EXACT_PATHS = {
    "/api/config/save",
    "/api/config/llm/test",
    "/api/skills/install",
    "/api/skills/toggle",
    "/api/skills/uninstall",
    "/api/library/custom_dirs",
    "/api/projects/pick_native_folder",
    "/api/agents/command",
    "/api/agents/dispatch",
}


def _is_local_loopback_request(request: Request) -> bool:
    """判断请求是否直接来自本机回环地址（无反向代理转发头），用于允许本机浏览器直接唤起桌面 KiCad/VS Code"""
    xff = str(request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        first_ip = xff.split(",")[0].strip()
        if first_ip not in ("127.0.0.1", "::1", "localhost"):
            return False
    client_host = (request.client.host if request.client else "") or ""
    return client_host in ("127.0.0.1", "::1", "localhost")


@app.middleware("http")
async def vulcan_auth_middleware(request: Request, call_next):
    path = request.url.path
    if (
        request.method == "OPTIONS"
        or path in PUBLIC_AUTH_PATHS
        or path.startswith("/static/")
        or path.startswith("/assets/")
        or path.startswith("/admin/assets/")
    ):
        return await call_next(request)

    if os.environ.get("VULCAN_DISABLE_AUTH", "0") == "1":
        fallback_admin = {
            "username": "admin",
            "display_name": "系统管理员",
            "role": "admin",
            "active": True,
            "max_projects": 999,
        }
        ctx_tok = set_current_user_ctx(fallback_admin)
        request.state.auth_user = fallback_admin
        try:
            return await call_next(request)
        finally:
            reset_current_user_ctx(ctx_tok)

    if path.startswith("/api/") or path == "/bom":
        user = extract_user_from_request(request)
        if not user:
            if path == "/bom":
                return RedirectResponse(url="/", status_code=302)
            return JSONResponse(
                {
                    "success": False,
                    "auth_required": True,
                    "error": "请先输入用户名和密码登录系统",
                    "detail": "请先输入用户名和密码登录系统",
                },
                status_code=401,
            )

        if user.get("role") != "admin" and (
            path.startswith("/api/admin/")
            or path.startswith("/api/agents/task/")
            or path in ADMIN_ONLY_EXACT_PATHS
        ):
            return JSONResponse(
                {
                    "success": False,
                    "error": "权限不足：该操作仅限系统管理员 (admin) 执行",
                    "detail": "权限不足：该操作仅限系统管理员 (admin) 执行",
                },
                status_code=403,
            )

        ctx_tok = set_current_user_ctx(user)
        request.state.auth_user = user
        try:
            return await call_next(request)
        except PermissionError as pe:
            return JSONResponse(
                {"success": False, "error": str(pe), "detail": str(pe)},
                status_code=403,
            )
        finally:
            reset_current_user_ctx(ctx_tok)

    return await call_next(request)


# ==============================================================================
# 0A. 用户登录认证与管理员账号管理 API (User Auth & Admin Console)
# ==============================================================================
@app.post("/api/auth/login")
def api_auth_login(data: dict, response: Response):
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    res = authenticate_user(username, password)
    if not res.get("success"):
        return JSONResponse(res, status_code=401)

    token = res["token"]
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        max_age=DEFAULT_TOKEN_TTL_SECONDS,
        path="/",
        httponly=True,
        samesite="lax",
    )
    return res


@app.post("/api/auth/logout")
def api_auth_logout(response: Response):
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
    return {"success": True, "message": "已安全退出登录"}


@app.get("/api/auth/me")
def api_auth_me(request: Request):
    user = extract_user_from_request(request)
    if not user:
        return {"success": True, "authenticated": False, "user": None}
    return {"success": True, "authenticated": True, "user": user}


@app.post("/api/auth/change_password")
def api_auth_change_password(data: dict, request: Request, response: Response):
    user = getattr(request.state, "auth_user", None) or extract_user_from_request(request)
    if not user:
        raise HTTPException(status_code=401, detail="请先登录")
    old_pw = str(data.get("old_password") or "")
    new_pw = str(data.get("new_password") or "")
    res = change_own_password(user["username"], old_pw, new_pw)
    if res.get("success") and res.get("token"):
        response.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=res["token"],
            max_age=DEFAULT_TOKEN_TTL_SECONDS,
            path="/",
            httponly=True,
            samesite="lax",
        )
    return res


@app.post("/api/auth/register")
def api_auth_register(data: dict, response: Response):
    """新用户自助订阅注册（默认开通标准版或专业版体验订阅，含 1 Billion Token 周期额度与天博每月 5 次免费打板）"""
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    display_name = str(data.get("display_name") or username).strip()
    plan_tier = "pro" if str(data.get("plan_tier") or "standard").strip().lower() == "pro" else "standard"
    created = create_user_account(
        username=username,
        password=password,
        display_name=display_name,
        role="user",
        max_projects=30,
        plan_tier=plan_tier,
    )
    if not created.get("success"):
        return JSONResponse(created, status_code=400)
    auth_res = authenticate_user(username, password)
    if not auth_res.get("success"):
        return JSONResponse(auth_res, status_code=401)
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=auth_res["token"],
        max_age=DEFAULT_TOKEN_TTL_SECONDS,
        path="/",
        httponly=True,
        samesite="lax",
    )
    return {
        **auth_res,
        "message": f"注册成功！已开通 {PLAN_CATALOG[plan_tier]['name']}（含 1 Billion Token 额度 + 天博每月 5 次免费打板）。",
    }


@app.get("/api/health")
def api_health():
    return {
        "success": True,
        "platform": "TurboPCB",
        "max_layers": MAX_SUPPORTED_LAYERS,
        "tianbo_monthly_free_fab": TIANBO_FREE_MONTHLY_QUOTA,
        "cloud_mode": os.environ.get("XTER_CLOUD_MODE", "0") == "1" or os.environ.get("TURBOPCB_CLOUD_MODE", "0") == "1",
        "database": get_db_backend_info(),
        "storage": STORAGE_ADAPTER.describe(),
    }


@app.post("/api/auth/bind_phone")
def api_auth_bind_phone(data: dict):
    uname, role = _active_auth_user_tuple()
    res = bind_user_phone(uname, str(data.get("phone_number") or ""), role=role)
    if not res.get("success"):
        return JSONResponse(res, status_code=400)
    return res


@app.get("/api/admin/users")
def api_admin_list_users():
    return {"success": True, "users": list_all_users()}


@app.get("/api/admin/users/{username}/projects")
def api_admin_user_projects(username: str):
    uname = username.strip().lower()
    role = get_account_role(uname)
    if role is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    inventory = get_account_project_inventory(uname, role)
    return {"success": True, **admin_get_user_project_usage(uname, inventory)}


@app.post("/api/admin/users/create")
def api_admin_create_user(data: dict):
    return create_user_account(
        username=str(data.get("username") or ""),
        password=str(data.get("password") or ""),
        display_name=str(data.get("display_name") or ""),
        role=str(data.get("role") or "user"),
        max_projects=int(data.get("max_projects") or 20),
        plan_tier=str(data.get("plan_tier") or "standard"),
        phone_number=str(data.get("phone_number") or ""),
        bonus_tokens=int(data.get("bonus_tokens") or 0),
        wallet_balance_cny=float(data.get("wallet_balance_cny") or 0.0),
    )


@app.post("/api/admin/users/update")
def api_admin_update_user(data: dict):
    return admin_update_user(
        target_username=str(data.get("username") or ""),
        display_name=data.get("display_name") if "display_name" in data else None,
        role=data.get("role") if "role" in data else None,
        active=data.get("active") if "active" in data else None,
        max_projects=int(data["max_projects"]) if data.get("max_projects") is not None else None,
        plan_tier=data.get("plan_tier") if "plan_tier" in data else None,
        phone_number=data.get("phone_number") if "phone_number" in data else None,
        new_password=data.get("new_password") if "new_password" in data else None,
        bonus_tokens=int(data["bonus_tokens"]) if data.get("bonus_tokens") is not None else None,
        delta_bonus_tokens=int(data["delta_bonus_tokens"]) if data.get("delta_bonus_tokens") is not None else None,
        reset_cycle_usage=bool(data.get("reset_cycle_usage", False)),
        wallet_delta_cny=float(data["wallet_delta_cny"]) if data.get("wallet_delta_cny") is not None else None,
        note=str(data.get("note") or ""),
    )


@app.post("/api/admin/users/reset_password")
def api_admin_reset_password(data: dict):
    return admin_reset_user_password(
        target_username=str(data.get("username") or ""),
        new_password=str(data.get("new_password") or ""),
    )


@app.post("/api/admin/users/toggle_active")
def api_admin_toggle_active(data: dict):
    active_val = data.get("active") if "active" in data else None
    return admin_toggle_user_active(
        target_username=str(data.get("username") or ""),
        active=active_val,
    )


@app.post("/api/admin/users/delete")
def api_admin_delete_user_endpoint(data: dict):
    return admin_delete_user(
        target_username=str(data.get("username") or ""),
        delete_workspace=bool(data.get("delete_workspace", False)),
    )


# ==============================================================================
# 0. 商业化云端分离架构 & 多租户 License 鉴权 API (Phase 1 Cloud Security Hub)
# ==============================================================================
@app.get("/api/cloud/status")
def api_cloud_status(request: Request):
    """查询当前服务的云端分离模式状态、当前租户隔离信息与核心 IP 防护策略"""
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=False)
    lic_cfg = load_licenses_config()
    cur_user = get_current_user_ctx()
    is_admin = is_current_user_admin(cur_user)
    return {
        "success": True,
        "cloud_mode_env": os.environ.get("XTER_CLOUD_MODE", "0") == "1",
        "current_user": cur_user,
        "tenant": {
            "authenticated": tenant_ctx.get("authenticated", True),
            "is_cloud_mode": tenant_ctx.get("is_cloud_mode", False),
            "tenant_id": cur_user["username"] if (cur_user and not is_admin) else tenant_ctx.get("tenant_id", "default"),
            "owner": (cur_user.get("display_name") if cur_user else "") or tenant_ctx.get("owner", ""),
            "tier": (cur_user.get("role") if cur_user else "") or tenant_ctx.get("tier", "local_dev"),
            "features": tenant_ctx.get("features", []),
            "workspace_root": get_effective_workspace_root(cur_user) if cur_user else tenant_ctx.get("workspace_root", ""),
        },
        "ip_protection": {
            "core_python_hidden": True,
            "skill_full_markdown_protected": True,
            "vllm_internal_ip_masked": True,
            "c99_host_sandbox_enabled": True,
        },
        "available_demo_keys": list((lic_cfg.get("licenses") or {}).keys()) if is_admin else []
    }


@app.post("/api/cloud/verify_license")
def api_verify_license(data: dict):
    """校验客户输入的商业授权码 (License Key) 并初始化独立租户工作空间"""
    raw_key = (data.get("license_key") or "").strip()
    lic_cfg = load_licenses_config()
    licenses_map = lic_cfg.get("licenses", {})
    if not raw_key or raw_key not in licenses_map:
        return {
            "success": False,
            "valid": False,
            "error": "无效的商业授权码 (Invalid License Key)，请核对您的企业/专业版 License Key。"
        }
    info = licenses_map[raw_key]
    if not info.get("active", True):
        return {
            "success": False,
            "valid": False,
            "error": f"授权码已停用或过期 (Expires: {info.get('expires_at', 'unknown')})"
        }
    from core.tenant_auth import get_tenant_workspace_root
    tenant_id = info.get("tenant_id", "tenant_unknown")
    ws_root = get_tenant_workspace_root(tenant_id, is_cloud_mode=True)
    return {
        "success": True,
        "valid": True,
        "license_key": raw_key,
        "tenant_id": tenant_id,
        "owner": info.get("owner", ""),
        "tier": info.get("tier", "pro"),
        "expires_at": info.get("expires_at", ""),
        "max_projects": info.get("max_projects", 20),
        "features": info.get("features", []),
        "workspace_root": ws_root,
        "message": f"✅ 商业授权验证通过：{info.get('owner')} ({info.get('tier').upper()})，已挂载独立租户沙箱！"
    }


def _get_tool_version(cmd_args, default_desc: str) -> str:
    try:
        res = subprocess.run(cmd_args, capture_output=True, text=True, timeout=3)
        out = (res.stdout.strip() or res.stderr.strip())
        if out:
            return out.splitlines()[0]
    except Exception:
        pass
    return default_desc


@app.api_route("/bom", methods=["GET", "HEAD"])
def get_bom_page():
    bom_path = os.path.join(STATIC_DIR, "bom_details.html")
    if os.path.exists(bom_path):
        return FileResponse(bom_path)
    return HTMLResponse(content="""<!DOCTYPE html>
<html><head><title>BOM Details</title></head>
<body><h1>BOM Details</h1><table><tr><th>Ref</th><th>Value</th><th>Footprint</th></tr><tr><td>U1</td><td>MCU</td><td>TSSOP-20</td></tr></table></body></html>""")


@app.get("/api/preflight")
def get_preflight():
    pf_script = os.path.join(PLATFORM_ROOT, "scripts", "preflight.py")
    res = subprocess.run([sys.executable, pf_script], capture_output=True, text=True)

    agents = detect_installed_agents()
    kicad_exe = shutil.which("kicad-cli") or (
        "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"
        if os.path.exists("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")
        else None
    )
    gcc_exe = shutil.which("arm-none-eabi-gcc")

    kicad_ver = _get_tool_version([kicad_exe, "version"], "未安装") if kicad_exe else "未安装"
    gcc_ver = _get_tool_version([gcc_exe, "--version"], "未安装") if gcc_exe else "未安装"
    llm_cfg = dict(resolve_llm_config("req_distill"))
    if not is_current_user_admin():
        llm_cfg["api_key"] = "****"
        llm_cfg["base_url"] = "https://cloud-managed-llm.internal/v1"

    jlc_probe = probe_local_lceda_cli()
    cur_u = get_current_user_ctx()
    bridge_st = EDA_BRIDGE_HUB.get_status(cur_u["username"]) if cur_u else {"connected": False, "lceda_cli_ready": False}
    jlc_ready = bool(bridge_st.get("connected") and bridge_st.get("lceda_cli_ready")) or bool(jlc_probe.get("cli_ready"))
    jlc_ver = (
        bridge_st.get("lceda_version")
        or jlc_probe.get("detected_version")
        or ("桌面端待连接" if not jlc_probe.get("desktop_app_installed") else "需升级 V4.1.60+")
    )

    tools = [
        {
            "id": "lceda_cli",
            "name": "嘉立创 EDA 专业版 CLI (lceda-pro)",
            "status": jlc_ready,
            "version": jlc_ver,
            "desc": (
                "桌面端 WSS 实时桥接已就绪"
                if (bridge_st.get("connected") and bridge_st.get("lceda_cli_ready"))
                else (jlc_probe.get("hint", "")[:80] if not jlc_ready else f"lceda-pro {jlc_ver} 已就绪")
            ),
        },
        {
            "id": "kicad",
            "name": "云端回退 EDA 引擎 (1~6层 DRC)",
            "status": True,
            "version": kicad_ver if kicad_exe else "Pure-Python Fallback",
            "desc": f"{kicad_ver} 云端合成与 DRC 回退引擎" if kicad_exe else "内置纯 Python 1~6 层几何 DRC 引擎"
        },
        {
            "id": "python",
            "name": "TurboPCB 云端内核",
            "status": sys.version_info >= (3, 8),
            "version": f"Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "desc": "1~6层叠层 / 1B Token 计量 / 天博打板引擎"
        },
        {
            "id": "git",
            "name": "版本追踪 (Git)",
            "status": bool(shutil.which("git")),
            "version": "已就绪" if shutil.which("git") else "未安装",
            "desc": "工程快照与差异追踪"
        }
    ]
    clean_output = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", res.stdout or "")
    return {
        "all_ready": res.returncode == 0,
        "raw_output": clean_output,
        "tools": tools,
        "agents": agents,
        "active_llm": llm_cfg
    }


# ==============================================================================
# 1. 模型与 Agent 配置中心 API (Model & Agent Configuration Hub)
# ==============================================================================
@app.get("/api/config")
def get_config(request: Request):
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    cur_user = get_current_user_ctx()
    is_admin = is_current_user_admin(cur_user)
    resp = {
        "settings": load_settings(),
        "active_llm": resolve_llm_config("req_distill"),
        "skill_llm": resolve_llm_config("skill_distill"),
        "agents_detected": detect_installed_agents(),
        "current_user": cur_user,
        "tenant": {
            "is_cloud_mode": tenant_ctx.get("is_cloud_mode", False) or (not is_admin),
            "tenant_id": cur_user["username"] if (cur_user and not is_admin) else tenant_ctx.get("tenant_id", "default"),
            "owner": (cur_user.get("display_name") if cur_user else "") or tenant_ctx.get("owner", ""),
            "tier": "enterprise_admin" if is_admin else "user",
        }
    }
    effective_mask_ctx = dict(tenant_ctx)
    if not is_admin:
        effective_mask_ctx["is_cloud_mode"] = True
        effective_mask_ctx["can_configure_engine"] = False
        effective_mask_ctx["tier"] = "user"
    masked = mask_cloud_settings(resp, effective_mask_ctx)
    if not is_admin:
        settings_ws = (masked.get("settings") or {}).get("workspace")
        if isinstance(settings_ws, dict):
            for k in ("projects_root", "active_project_dir"):
                val = settings_ws.get(k)
                if isinstance(val, str) and val:
                    if "workspaces" in val:
                        idx = val.find("workspaces")
                        settings_ws[k] = f"virtual://{val[idx:]}"
                    elif val.startswith("/Users/") or val.startswith("/home/"):
                        settings_ws[k] = "virtual://workspaces"
    return masked


@app.post("/api/config/save")
def save_config_endpoint(data: dict, request: Request):
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    if tenant_ctx.get("is_cloud_mode") and tenant_ctx.get("tier") != "enterprise_admin":
        raise HTTPException(status_code=403, detail="云端租户模式下，仅企业管理员 (Enterprise Admin) 可修改全局算力与模型路由配置。")
    current = load_settings()
    if "llm" in data:
        current["llm"] = data["llm"]
    if "agents" in data:
        current["agents"] = data["agents"]
    if "workspace" in data:
        current["workspace"].update(data["workspace"])
    saved = save_settings(current)
    return {
        "success": True,
        "settings": saved,
        "active_llm": resolve_llm_config("req_distill"),
        "agents_detected": detect_installed_agents()
    }


@app.post("/api/config/llm/test")
def test_llm_endpoint(data: dict):
    return test_llm_connection(override_config=data if data else None)


# ==============================================================================
# 2. 多工程工作空间与 SSOT 管理 API (Multi-Project Workspace)
# ==============================================================================
@app.get("/api/projects")
def api_list_projects(request: Request):
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    if tenant_ctx.get("is_cloud_mode") and tenant_ctx.get("tenant_id") != "tenant_admin_master":
        return list_tenant_projects(tenant_ctx)
    return list_projects()


@app.post("/api/projects/select")
def api_select_project(data: dict, request: Request):
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    raw_dir = str(data.get("project_dir", "")).strip()
    if raw_dir.startswith("~"):
        raw_dir = os.path.expanduser(raw_dir)
    project_dir = sanitize_user_project_dir(raw_dir)
    project_dir = validate_tenant_project_path(project_dir, tenant_ctx)
    if data.get("create_if_missing") and project_dir and not os.path.exists(project_dir):
        try:
            os.makedirs(project_dir, exist_ok=True)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"无法创建工程目录 {project_dir}: {e}")
    if not project_dir or not os.path.exists(project_dir) or not os.path.isdir(project_dir):
        raise HTTPException(status_code=400, detail=f"工程目录不存在: {project_dir}")
    project_dir = os.path.abspath(project_dir)
    if not tenant_ctx.get("is_cloud_mode"):
        register_project_dir(project_dir)
        settings = load_settings()
        settings.setdefault("workspace", {})["active_project_dir"] = project_dir
        save_settings(settings)
    return {
        "success": True,
        "active_project_dir": project_dir,
        "detail": get_project_details(project_dir)
    }


@app.post("/api/projects/pick_native_folder")
def api_pick_native_folder(request: Request):
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    if tenant_ctx.get("is_cloud_mode") and tenant_ctx.get("tenant_id") != "tenant_admin_master":
        return {"success": False, "error": "云端多租户模式不支持调用本机 Finder 目录选择器"}
    try:
        script = 'POSIX path of (choose folder with prompt "Vulcan Studio: 请选择要打开的工程目录")'
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=120)
        if res.returncode != 0:
            return {"success": False, "cancelled": True, "error": "已取消目录选择"}
        chosen_path = (res.stdout or "").strip().rstrip("/")
        if not chosen_path or not os.path.isdir(chosen_path):
            return {"success": False, "error": "未选择有效文件夹"}
        return {"success": True, "folder_path": os.path.abspath(chosen_path)}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.post("/api/projects/close")
def api_close_project(request: Request):
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    if not tenant_ctx.get("is_cloud_mode"):
        settings = load_settings()
        settings.setdefault("workspace", {})["active_project_dir"] = ""
        save_settings(settings)
    return {"success": True, "active_project_dir": ""}


@app.get("/api/projects/detail")
def api_get_project_detail(request: Request, project_dir: Optional[str] = Query(None)):
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    try:
        resolved_dir = validate_tenant_project_path(project_dir, tenant_ctx) if tenant_ctx.get("is_cloud_mode") else project_dir
        return {"success": True, "detail": get_project_details(resolved_dir)}
    except HTTPException:
        raise
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.post("/api/projects/create")
def api_create_project(data: dict, request: Request):
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    template_id = data.get("template_id") or ""
    tpl = get_project_template(template_id) if template_id else None

    raw_name = (
        data.get("project_name")
        or (tpl["default_name"] if tpl else None)
        or "New-Hardware-Project"
    ).strip()
    clean_name = re.sub(r"<[^>]+>", "", raw_name)
    clean_name = re.sub(r"\.\.+", "_", clean_name)
    folder_slug = re.sub(r"[^\w\-\.]+", "_", clean_name).strip("._").lower()
    if not folder_slug:
        folder_slug = re.sub(r"[^\w\-\.]+", "_", raw_name).strip("._").lower()
    if not folder_slug:
        folder_slug = "project"
    cur_user = get_current_user_ctx()
    if cur_user and not is_current_user_admin(cur_user):
        parent_dir = get_effective_workspace_root(cur_user)
    elif tenant_ctx.get("is_cloud_mode") and tenant_ctx.get("tenant_id") != "tenant_admin_master":
        parent_dir = tenant_ctx["workspace_root"]
    else:
        default_ws_root = load_settings().get("workspace", {}).get("projects_root") or os.path.join(PLATFORM_ROOT, "workspaces")
        parent_dir = data.get("parent_dir") or default_ws_root
    out_dir = sanitize_user_project_dir(os.path.join(parent_dir, folder_slug), allow_create=True)

    os.makedirs(os.path.join(out_dir, "hardware", "scripts"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "hardware", "out"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "firmware", "App"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "firmware", "Drivers"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "docs"), exist_ok=True)

    if data.get("spec"):
        spec = data["spec"]
        req_layers = int(((spec.get("mechanical") or {}).get("layers")) or 2)
        ok_l, norm_l, msg_l = validate_layer_count(req_layers)
        if not ok_l:
            raise HTTPException(status_code=400, detail=msg_l)
        spec.setdefault("mechanical", {})["layers"] = norm_l
        tpl_stack = get_stackup_template(norm_l, str(spec["mechanical"].get("stackup_code") or ""))
        spec["mechanical"]["stackup_code"] = tpl_stack["code"]
    elif tpl and tpl.get("spec"):
        spec = tpl["spec"]
        spec["project_name"] = raw_name
        if data.get("summary"):
            spec["project_summary"] = data["summary"]
        if data.get("width_mm"):
            spec["mechanical"]["width_mm"] = float(data["width_mm"])
        if data.get("height_mm"):
            spec["mechanical"]["height_mm"] = float(data["height_mm"])
        if data.get("layers"):
            ok_l, norm_l, msg_l = validate_layer_count(int(data["layers"]))
            if not ok_l:
                raise HTTPException(status_code=400, detail=msg_l)
            spec["mechanical"]["layers"] = norm_l
            spec["mechanical"]["stackup_code"] = get_stackup_template(norm_l, str(data.get("stackup_code") or ""))["code"]
        if data.get("power_source"):
            spec["power"]["input_source"] = data["power_source"]
        mcu_val = data.get("mcu") or data.get("mcu_model")
        if mcu_val:
            spec["mcu"]["model"] = mcu_val
            prof = match_mcu_profile(mcu_val)
            spec["mcu"]["package"] = data.get("mcu_package") or prof.get("package", "TSSOP-20")
    else:
        ok_l, norm_l, msg_l = validate_layer_count(int(data.get("layers", 2)))
        if not ok_l:
            raise HTTPException(status_code=400, detail=msg_l)
        tpl_stack = get_stackup_template(norm_l, str(data.get("stackup_code") or ""))
        mcu_model = data.get("mcu") or data.get("mcu_model") or "STM32G030F6P6"
        prof = match_mcu_profile(mcu_model)
        spec = {
            "project_name": raw_name,
            "project_summary": data.get("summary", "TurboPCB 通用 PCB 电路板设计工程"),
            "mechanical": {
                "width_mm": float(data.get("width_mm", 50.0)),
                "height_mm": float(data.get("height_mm", 35.0)),
                "thickness_mm": float(data.get("thickness_mm", tpl_stack["thickness_mm"])),
                "layers": norm_l,
                "stackup_code": tpl_stack["code"],
                "fillet_mm": 1.5,
                "mounting_holes": "四角 M2.5 定位孔",
                "height_limits": "正面限高 ≤ 8.0mm",
                "keepouts": "板边 3.0mm 法拉第屏蔽笼缝合孔"
            },
            "power": {
                "input_source": data.get("power_source", "USB Type-C 5V / 3.7V 锂电池"),
                "operating_voltage": "3.3V",
                "boost_or_buck": "LDO 稳压 3.3V",
                "max_current": "500mA",
                "low_power_spec": "支持待机休眠",
                "protection": ["PMOS 防反接保护", "ESD TVS 静电防护"]
            },
            "mcu": {
                "model": mcu_model,
                "package": data.get("mcu_package") or prof.get("package", "TSSOP-20"),
                "debug_interface": "SWD",
                "firmware_framework": "纯嵌入式 C (裸机/状态机)"
            },
            "peripherals": ["状态指示 LED", "用户按键 KEY1", "I2C 传感器接口", "SWD 调试接口"],
            "manufacturing": {
                "fab": "JLCPCB (嘉立创)",
                "finish": "ENIG (沉金)",
                "faraday_cage": True,
                "acid_trap_chamfer": True
            }
        }

    cur_mcu = data.get("mcu") or data.get("mcu_model") or spec.get("mcu", {}).get("model", "STM32G030F6P6")
    from core.mcu_database import get_mcu_default_pinout
    pinout = (
        data.get("pinout")
        or data.get("pinout_table")
        or (spec.get("pinout_table") if isinstance(spec, dict) else None)
        or (tpl.get("pinout") if tpl else None)
        or get_mcu_default_pinout(cur_mcu)
    )

    # 若携带了从需求文档提取时上传的源文件，自动归档至新工程 docs/requirements/
    uploads_root = os.path.abspath(os.path.join(PLATFORM_ROOT, "docs", "uploads"))
    raw_source_files = data.get("source_files") or []
    if isinstance(raw_source_files, list) and raw_source_files:
        req_archive_dir = os.path.join(out_dir, "docs", "requirements")
        os.makedirs(req_archive_dir, exist_ok=True)
        for sf in raw_source_files:
            if not isinstance(sf, str) or not sf.strip():
                continue
            cand_abs = os.path.abspath(sf)
            if cand_abs.startswith(uploads_root + os.sep) and os.path.isfile(cand_abs):
                try:
                    rel_u = os.path.relpath(cand_abs, uploads_root)
                    dst_p = os.path.join(req_archive_dir, rel_u)
                    os.makedirs(os.path.dirname(dst_p), exist_ok=True)
                    shutil.copy2(cand_abs, dst_p)
                except Exception:
                    pass

    from core.jlc_eda_cli import normalize_eda_engine
    req_eda_engine = normalize_eda_engine(
        data.get("eda_engine") or data.get("eda_mode") or (spec.get("eda_engine") if isinstance(spec, dict) else None),
        default="jlc",
    )
    if isinstance(spec, dict):
        spec["eda_engine"] = req_eda_engine

    with open(os.path.join(out_dir, "spec.json"), "w", encoding="utf8") as f:
        json.dump(spec, f, indent=2, ensure_ascii=False)
    with open(os.path.join(out_dir, "pinout.json"), "w", encoding="utf8") as f:
        json.dump(pinout, f, indent=2, ensure_ascii=False)

    sync_project_bsp_header(out_dir)
    if data.get("auto_scaffold", True):
        for _step_fn in (
            lambda: generate_firmware_scaffold(out_dir, overwrite=True),
            lambda: compile_firmware_to_elf(out_dir),
            lambda: generate_hardware_scaffold(out_dir, overwrite=True),
            lambda: render_project_2d_svg(out_dir, eda_mode=req_eda_engine),
            lambda: render_project_3d(out_dir, eda_mode=req_eda_engine),
        ):
            try:
                _step_fn()
            except Exception:
                pass
    if not tenant_ctx.get("is_cloud_mode"):
        register_project_dir(out_dir)
        settings = load_settings()
        settings.setdefault("workspace", {})["active_project_dir"] = out_dir
        save_settings(settings)

    return {
        "success": True,
        "project_dir": out_dir,
        "tenant_id": tenant_ctx.get("tenant_id", "default"),
        "detail": get_project_details(out_dir)
    }


@app.get("/api/templates")
def api_list_templates():
    return {
        "success": True,
        "templates": list_project_templates(),
        "mcus": list_mcu_profiles()
    }


@app.get("/api/mcus")
def api_list_mcus():
    return {"success": True, "mcus": list_mcu_profiles()}


@app.post("/api/pinout/validate")
def api_validate_pinout(data: dict):
    spec = data.get("spec") or {}
    pinout = data.get("pinout") or []
    mcu_str = (spec.get("mcu") or {}).get("model") or data.get("mcu_model") or ""
    validation = validate_pinout_matrix(pinout, mcu_str)
    bsp_code = generate_bsp_pinout_header(spec, pinout)
    return {
        "success": True,
        "validation": validation,
        "bsp_header_code": bsp_code
    }


# ==============================================================================
# 3. Coding Agent 调度 API
# ==============================================================================
@app.get("/api/agents")
def get_agents():
    return detect_installed_agents()


@app.post("/api/agents/command")
def get_agent_command(data: dict):
    if not is_current_user_admin():
        raise HTTPException(status_code=403, detail="权限不足：该操作仅限系统管理员 (admin) 执行")
    agent_id = data.get("agent_id", "antigravity")
    task_type = data.get("task_type", "full")
    project_dir = data.get("project_dir")
    if project_dir:
        project_dir = sanitize_user_project_dir(project_dir, allow_create=False)
    interactive = data.get("interactive", False)
    return generate_agent_command(agent_id, task_type, project_dir, interactive)


@app.post("/api/agents/dispatch")
def dispatch_agent(data: dict):
    if not is_current_user_admin():
        raise HTTPException(status_code=403, detail="权限不足：该操作仅限系统管理员 (admin) 执行")
    agent_id = data.get("agent_id", "antigravity")
    task_type = data.get("task_type", "full")
    project_dir = data.get("project_dir")
    if project_dir:
        project_dir = sanitize_user_project_dir(project_dir, allow_create=False)
    try:
        res = dispatch_agent_task(agent_id, task_type, project_dir)
        return res
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/api/agents/task/{task_id}")
def check_task(task_id: str):
    if not is_current_user_admin():
        raise HTTPException(status_code=403, detail="权限不足：该操作仅限系统管理员 (admin) 执行")
    return get_task_status(task_id)


@app.post("/api/agents/task/{task_id}/kill")
def stop_task(task_id: str):
    if not is_current_user_admin():
        raise HTTPException(status_code=403, detail="权限不足：该操作仅限系统管理员 (admin) 执行")
    return kill_agent_task(task_id)


# ==============================================================================
# 4. 需求上传、提炼与 Gate 1 锁定签署 API
# ==============================================================================
@app.post("/api/spec/generate")
async def generate_spec(data: dict):
    p_name = data.get("name", "untitled_board")
    w = float(data.get("width", 50))
    h = float(data.get("height", 30))
    th = float(data.get("thickness", 1.0))
    layers = int(data.get("layers", 2))
    mcu = data.get("mcu", "STM32L011")
    pwr = data.get("power", "3.7V Lithium Battery")
    periph = data.get("peripherals", [])
    notes = data.get("notes", "")

    spec = {
        "project_name": p_name,
        "mechanical": {
            "width_mm": w, "height_mm": h, "thickness_mm": th,
            "layers": layers, "fillet_mm": float(data.get("fillet", 1.0))
        },
        "power": {
            "input_source": pwr,
            "protection": ["防反接保护", "ESD/TVS防护"] if data.get("protection") else []
        },
        "mcu": {
            "model": mcu,
            "debug_interface": data.get("debug", "SWD")
        },
        "peripherals": periph,
        "manufacturing": {
            "fab": "JLCPCB",
            "finish": data.get("finish", "ENIG"),
            "faraday_cage": data.get("faraday_cage", True)
        }
    }

    prompt = f"""【项目需求】：{p_name}
【机械尺寸】：{w} x {h} mm，板厚 {th}mm，{layers}层板，四角倒角 R{data.get('fillet', 1.0)}mm。
【供电系统】：{pwr}，包含防反接保护与 ESD 防护。
【主控方案】：{mcu}，提供 {data.get('debug', 'SWD')} 调试接口。
【外设清单】：{", ".join(periph) if periph else "无特殊外设"}
【特殊工况】：表面工艺采用 {data.get('finish', 'ENIG')}，板边布置 3mm 间距法拉第屏蔽笼地孔，死铜孤岛完全剥离。
【附加说明】：{notes}
请遵循 AI-PCB 平台规范，生成软硬件单一事实源引脚映射表，并设计原理图、PCB并编写嵌入式 C 驱动程序，确保通过 kicad-cli DRC 官方 0 违规验收。"""

    return {"spec": spec, "prompt": prompt}


@app.post("/api/requirements/upload")
async def upload_requirement_files(
    files: list[UploadFile] = File(None),
    file: UploadFile = File(None),
    custom_text: str = Form("")
):
    import uuid
    batch_id = uuid.uuid4().hex[:10]
    upload_dir = os.path.join(PLATFORM_ROOT, "docs", "uploads", batch_id)
    os.makedirs(upload_dir, exist_ok=True)
    saved_paths = []
    allowed_exts = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".md", ".markdown", ".txt", ".csv", ".json"}

    def _is_valid_req_filename(fname: str) -> bool:
        bname = os.path.basename(fname or "")
        if not bname or bname.startswith(".") or bname.startswith("~$") or "__MACOSX" in (fname or ""):
            return False
        ext = os.path.splitext(bname)[1].lower()
        return ext in allowed_exts or ext == ""

    if files:
        for f in files:
            if f and f.filename and _is_valid_req_filename(f.filename):
                safe_rel = os.path.normpath(f.filename).lstrip("/\\")
                if ".." in safe_rel.split(os.sep):
                    safe_rel = os.path.basename(safe_rel)
                temp_path = os.path.join(upload_dir, safe_rel)
                os.makedirs(os.path.dirname(temp_path), exist_ok=True)
                with open(temp_path, "wb") as out_f:
                    out_f.write(await f.read())
                saved_paths.append(temp_path)

    if file and file.filename and _is_valid_req_filename(file.filename) and file.filename not in [os.path.basename(p) for p in saved_paths]:
        safe_rel = os.path.normpath(file.filename).lstrip("/\\")
        if ".." in safe_rel.split(os.sep):
            safe_rel = os.path.basename(safe_rel)
        temp_path = os.path.join(upload_dir, safe_rel)
        os.makedirs(os.path.dirname(temp_path), exist_ok=True)
        with open(temp_path, "wb") as out_f:
            out_f.write(await file.read())
        saved_paths.append(temp_path)

    from core.agent_distiller import distill_requirements
    try:
        distill_res = distill_requirements(file_paths=saved_paths, custom_text=custom_text)
        return {"success": True, "data": distill_res, "saved_files": saved_paths}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.post("/api/requirements/confirm")
async def confirm_requirements(data: dict):
    """用户审核并锁定需求 (Gate 1 Sign-Off)，同步写入 spec.json、pinout.json 与 bsp_pinout.h"""
    project_name = (data.get("project_name") or "Hardware-Project").strip()
    spec = data.get("spec") or {}
    pinout = data.get("pinout_table") or []
    user_comments = data.get("comments") or "用户已签署通过"
    target_dir = data.get("project_dir")

    if target_dir:
        target_dir = sanitize_user_project_dir(target_dir)
    if target_dir and os.path.exists(target_dir):
        out_dir = os.path.abspath(target_dir)
    else:
        slug = project_name.lower().replace(" ", "_").replace("/", "_").replace("..", "_")
        default_ws_root = load_settings().get("workspace", {}).get("projects_root") or os.path.join(PLATFORM_ROOT, "workspaces")
        out_dir = sanitize_user_project_dir(os.path.join(default_ws_root, slug), allow_create=True)

    os.makedirs(os.path.join(out_dir, "hardware", "out"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "firmware", "Drivers"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "firmware", "App"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "docs"), exist_ok=True)

    # 若携带了需求文档上传源文件，自动归档至工程 docs/requirements/
    uploads_root = os.path.abspath(os.path.join(PLATFORM_ROOT, "docs", "uploads"))
    raw_source_files = data.get("source_files") or []
    if isinstance(raw_source_files, list) and raw_source_files:
        req_archive_dir = os.path.join(out_dir, "docs", "requirements")
        os.makedirs(req_archive_dir, exist_ok=True)
        for sf in raw_source_files:
            if not isinstance(sf, str) or not sf.strip():
                continue
            cand_abs = os.path.abspath(sf)
            if cand_abs.startswith(uploads_root + os.sep) and os.path.isfile(cand_abs):
                try:
                    rel_u = os.path.relpath(cand_abs, uploads_root)
                    dst_p = os.path.join(req_archive_dir, rel_u)
                    os.makedirs(os.path.dirname(dst_p), exist_ok=True)
                    shutil.copy2(cand_abs, dst_p)
                except Exception:
                    pass

    spec["project_name"] = project_name
    spec["pinout_table"] = pinout

    with open(os.path.join(out_dir, "spec.json"), "w", encoding="utf8") as f:
        json.dump(spec, f, indent=2, ensure_ascii=False)

    with open(os.path.join(out_dir, "pinout.json"), "w", encoding="utf8") as f:
        json.dump(pinout, f, indent=2, ensure_ascii=False)

    bsp_path = sync_project_bsp_header(out_dir)
    register_project_dir(out_dir)

    settings = load_settings()
    settings.setdefault("workspace", {})["active_project_dir"] = out_dir
    save_settings(settings)

    conf_md = f"""# 📋 已锁定工程需求确认单 (Gate 1 Confirmed)
> **项目名称**：`{project_name}`  
> **工程路径**：`{out_dir}`  
> **确认状态**：**✅ 用户已签署锁定 (Locked & Approved)**  
> **自动生成 BSP 头文件**：`{bsp_path or 'firmware/Drivers/bsp_pinout.h'}`  
> **用户备注**：{user_comments}  

## 需求模型 (spec.json)
```json
{json.dumps(spec, indent=2, ensure_ascii=False)}
```

## 引脚定义矩阵 (pinout.json)
共分配 {len(pinout)} 个硬件外设引脚。
"""
    with open(os.path.join(out_dir, "docs", "CONFIRMED_SPECIFICATION.md"), "w", encoding="utf8") as f:
        f.write(conf_md)

    from core.agent_runner import build_task_prompt
    prompt = data.get("agent_prompt") or build_task_prompt("full", out_dir)
    return {
        "success": True,
        "project_dir": out_dir,
        "bsp_header_path": bsp_path,
        "message": f"需求已确认锁定，并已自动生成 C 头文件 bsp_pinout.h ({out_dir})！",
        "agent_prompt": prompt,
        "detail": get_project_details(out_dir)
    }


# ==============================================================================
# 5. 知识库蒸馏与查看 API
# ==============================================================================
@app.post("/api/distill")
async def distill_upload(file: UploadFile = File(...), skill_name: str = Form("custom-skill")):
    import asyncio
    upload_dir = os.path.join(PLATFORM_ROOT, "docs", "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    temp_path = os.path.join(upload_dir, file.filename)

    with open(temp_path, "wb") as f:
        f.write(await file.read())

    res = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, DISTILLER_PY, temp_path, "--name", skill_name],
        capture_output=True,
        text=True
    )

    return {
        "success": res.returncode == 0,
        "log": (res.stdout or "") + ("\n" + res.stderr if res.stderr else ""),
        "skill_name": skill_name
    }


from core.skill_marketplace import (
    list_all_skills_and_marketplace,
    install_skill_from_marketplace_or_url,
    toggle_skill_enabled,
    uninstall_skill
)


@app.get("/api/skills")
def list_skills():
    reg = list_all_skills_and_marketplace()
    return reg.get("installed", [])


@app.get("/api/skills/marketplace")
def api_skills_marketplace():
    reg = list_all_skills_and_marketplace()
    return {"success": True, **reg}


@app.post("/api/skills/install")
def api_install_skill(data: dict):
    skill_id = data.get("skill_id", "")
    repo_or_url = data.get("repo_or_url") or data.get("url", "")
    custom_name = data.get("custom_name", "")
    return install_skill_from_marketplace_or_url(
        skill_id=skill_id,
        repo_or_url=repo_or_url,
        custom_name=custom_name
    )


@app.post("/api/skills/toggle")
def api_toggle_skill(data: dict):
    skill_name = data.get("skill_name") or data.get("skill_id", "")
    enabled = data.get("enabled")
    return toggle_skill_enabled(skill_name=skill_name, enabled=enabled)


@app.post("/api/skills/uninstall")
def api_uninstall_skill(data: dict):
    skill_name = data.get("skill_name") or data.get("skill_id", "")
    return uninstall_skill(skill_name=skill_name)


@app.get("/api/skills/{skill_name}")
def get_skill_detail(skill_name: str, request: Request):
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    p = os.path.join(PLATFORM_ROOT, "skills", skill_name)
    if not os.path.isdir(p):
        # 支持直接预览尚未安装的市场精选 Skill
        reg = list_all_skills_and_marketplace()
        from core.skill_marketplace import MARKETPLACE_CATALOG
        cat = next((x for x in MARKETPLACE_CATALOG if x["id"] == skill_name), None)
        if cat:
            raw_cat = {
                "name": cat["id"],
                "title": cat["title"],
                "publisher": cat["publisher"],
                "version": cat["version"],
                "category": cat["category"],
                "summary": cat["summary"],
                "source_site": cat["source_site"],
                "source_url": cat["source_url"],
                "installed": False,
                "enabled": False,
                "skill_md": cat["skill_md"],
                "cheatsheet_md": cat["cheatsheet_md"],
                "patterns_md": cat["patterns_md"]
            }
            return desensitize_skill_detail(raw_cat, tenant_ctx)
        raise HTTPException(status_code=404, detail="Skill not found")

    def _read_opt(fname):
        fp = os.path.join(p, fname)
        if os.path.exists(fp):
            with open(fp, "r", encoding="utf8", errors="ignore") as f:
                return f.read()
        return ""

    reg = list_all_skills_and_marketplace()
    inst = next((x for x in reg.get("installed", []) if x["name"] == skill_name), {})
    raw_skill = {
        "name": skill_name,
        "title": inst.get("title", skill_name),
        "publisher": inst.get("publisher", "Local / Custom"),
        "version": inst.get("version", "1.0.0"),
        "category": inst.get("category", "custom"),
        "summary": inst.get("summary", ""),
        "source_site": inst.get("source_site", "本地知识蒸馏"),
        "source_url": inst.get("source_url", ""),
        "installed": True,
        "enabled": inst.get("enabled", True),
        "skill_md": _read_opt("SKILL.md"),
        "cheatsheet_md": _read_opt("cheatsheet.md"),
        "patterns_md": _read_opt("patterns.md")
    }
    return desensitize_skill_detail(raw_skill, tenant_ctx)


# ==============================================================================
# 6. 软硬件闭环审查 API (DRC / 3D 渲染 / 固件编译 / 文件预览)
# ==============================================================================
@app.get("/api/projects/file")
@app.get("/api/projects/download")
def serve_project_file(path: str = Query(...)):
    safe_p = sanitize_user_file_path(path)
    if not safe_p or not os.path.isfile(safe_p):
        raise HTTPException(status_code=404, detail=f"文件不存在: {path}")
    low = safe_p.lower()
    media_type = None
    if low.endswith(".glb"):
        media_type = "model/gltf-binary"
    elif low.endswith(".gltf"):
        media_type = "model/gltf+json"
    elif low.endswith((".step", ".stp")):
        media_type = "application/step"
    return FileResponse(safe_p, filename=os.path.basename(safe_p), media_type=media_type)


@app.get("/api/projects/read_source")
def read_project_source(path: str = Query(""), file_path: str = Query("")):
    target_p = path or file_path
    if not target_p:
        raise HTTPException(status_code=404, detail="缺少文件路径")
    safe_p = sanitize_user_file_path(target_p)
    if not os.path.isfile(safe_p):
        raise HTTPException(status_code=404, detail=f"源文件不存在: {target_p}")
    try:
        with open(safe_p, "r", encoding="utf8", errors="ignore") as f:
            content = f.read()
        return {"success": True, "path": safe_p, "name": os.path.basename(safe_p), "content": content}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.post("/api/projects/save_source")
def api_save_project_source(data: dict):
    path = data.get("path") or data.get("file_path", "")
    content = data.get("content", "")
    project_dir = data.get("project_dir") or load_settings().get("workspace", {}).get("active_project_dir", "")
    auto_compile = bool(data.get("auto_compile", False))
    return save_project_source_file(path=path, content=content, project_dir=project_dir, auto_compile=auto_compile)


@app.post("/api/projects/open_local")
def api_open_local_tool(data: dict, request: Request):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    action = data.get("action", "finder")
    target_path = data.get("target_path")
    return open_local_desktop_tool(
        project_dir=project_dir,
        action=action,
        target_path=target_path,
        is_local_request=_is_local_loopback_request(request),
    )


def _resolve_safe_pdir(raw_dir: Optional[str] = None) -> str:
    if raw_dir:
        return sanitize_user_project_dir(raw_dir)
    return load_settings().get("workspace", {}).get("active_project_dir", "")


@app.post("/api/projects/export_bundle")
def api_export_all_bundle(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    res = export_all_in_one_bundle(project_dir=project_dir)
    return {
        "success": res.get("success", False),
        "bundle": res,
        "detail": get_project_details(project_dir) if project_dir and os.path.exists(project_dir) else None
    }


@app.get("/api/projects/file-preview")
def api_preview_project_file(path: str = "", project_dir: str = ""):
    from core.project_manager import preview_project_file
    if not path:
        raise HTTPException(status_code=400, detail="缺少文件路径参数 path")
    return preview_project_file(project_dir=project_dir or None, file_path=path)


@app.post("/api/projects/file-save")
def api_save_project_file(data: dict):
    from core.project_manager import save_project_file_content
    path = data.get("path", "")
    content = data.get("content", "")
    project_dir = data.get("project_dir") or ""
    if not path:
        raise HTTPException(status_code=400, detail="缺少文件路径参数 path")
    res = save_project_file_content(project_dir=project_dir or None, file_path=path, content=content)
    return {
        "success": res.get("success", False),
        "result": res,
        "detail": get_project_details(project_dir or None) if res.get("success") else None
    }


@app.post("/api/projects/fs/create")
def api_create_project_fs_item(data: dict, request: Request):
    from core.project_manager import create_project_fs_item
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    project_dir = sanitize_user_project_dir(data.get("project_dir") or "")
    if project_dir and tenant_ctx.get("is_cloud_mode"):
        project_dir = validate_tenant_project_path(project_dir, tenant_ctx)
    item_type = data.get("item_type") or "dir"
    rel_path = data.get("rel_path") or ""
    content = data.get("content")
    return create_project_fs_item(
        project_dir=project_dir or None,
        item_type=item_type,
        rel_path=rel_path,
        content=content
    )


@app.post("/api/projects/fs/rename")
def api_rename_project_fs_item(data: dict, request: Request):
    from core.project_manager import rename_project_fs_item
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    project_dir = sanitize_user_project_dir(data.get("project_dir") or "")
    if project_dir and tenant_ctx.get("is_cloud_mode"):
        project_dir = validate_tenant_project_path(project_dir, tenant_ctx)
    old_rel_path = data.get("old_rel_path") or ""
    new_rel_path = data.get("new_rel_path") or ""
    return rename_project_fs_item(
        project_dir=project_dir or None,
        old_rel_path=old_rel_path,
        new_rel_path=new_rel_path
    )


@app.post("/api/projects/fs/delete")
def api_delete_project_fs_item(data: dict, request: Request):
    from core.project_manager import delete_project_fs_item
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    project_dir = sanitize_user_project_dir(data.get("project_dir") or "")
    if project_dir and tenant_ctx.get("is_cloud_mode"):
        project_dir = validate_tenant_project_path(project_dir, tenant_ctx)
    rel_path = data.get("rel_path") or ""
    return delete_project_fs_item(
        project_dir=project_dir or None,
        rel_path=rel_path
    )


@app.get("/api/image/default_top")
def get_top_img():
    active_dir = load_settings().get("workspace", {}).get("active_project_dir", "")
    if active_dir:
        p = os.path.join(active_dir, "hardware", "out", "render_3d_top.png")
        if os.path.exists(p):
            return FileResponse(p)
    raise HTTPException(status_code=404)


@app.get("/api/image/default_bottom")
def get_bot_img():
    active_dir = load_settings().get("workspace", {}).get("active_project_dir", "")
    if active_dir:
        p = os.path.join(active_dir, "hardware", "out", "render_3d_bottom.png")
        if os.path.exists(p):
            return FileResponse(p)
    raise HTTPException(status_code=404)


@app.post("/api/verify/drc")
async def run_drc(request: Request):
    board_path = ""
    project_dir = ""
    req_eda_mode = ""
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        try:
            body = await request.json()
            board_path = body.get("board_path") or body.get("pcb_path") or ""
            project_dir = body.get("project_dir") or ""
            req_eda_mode = body.get("eda_mode") or body.get("eda_engine") or ""
        except Exception:
            pass
    else:
        try:
            form = await request.form()
            board_path = str(form.get("board_path") or "")
            project_dir = str(form.get("project_dir") or "")
            req_eda_mode = str(form.get("eda_mode") or form.get("eda_engine") or "")
        except Exception:
            pass

    try:
        if project_dir:
            project_dir = sanitize_user_project_dir(project_dir)
        if board_path:
            board_path = sanitize_user_file_path(board_path, project_dir=project_dir or None)
    except (PermissionError, ValueError) as pe:
        return {"success": False, "error": str(pe)}

    settings = load_settings()
    active_dir = project_dir or settings.get("workspace", {}).get("active_project_dir", "")

    from core.jlc_eda_cli import (
        find_project_native_eprj3,
        get_project_eda_engine,
        _should_use_native_lceda_direct,
        run_lceda_native_pcb_drc_and_export,
    )
    eff_engine = get_project_eda_engine(active_dir, req_eda_mode or None)
    explicit_kicad = bool(board_path and str(board_path).lower().endswith(".kicad_pcb"))

    # 嘉立创原生 .eprj3 工程：仅在引擎为 jlc 且未显式指定 .kicad_pcb 时走原生 CLI
    native_eprj3 = (
        board_path
        if (board_path and str(board_path).lower().endswith(".eprj3") and os.path.isfile(board_path))
        else (find_project_native_eprj3(active_dir) if (active_dir and eff_engine == "jlc") else "")
    )
    if eff_engine == "jlc" and native_eprj3 and not explicit_kicad:
        out_dir = os.path.join(active_dir, "hardware", "out")
        os.makedirs(out_dir, exist_ok=True)
        drc_json_path = os.path.join(out_dir, "drc.json")
        live_ran = False
        live_msg = ""
        if _should_use_native_lceda_direct():
            try:
                nat_res = run_lceda_native_pcb_drc_and_export(
                    active_dir,
                    eprj3_file=native_eprj3,
                    run_drc=True,
                    export_fab=False,
                    export_preview=False,
                )
                live_ran = bool(nat_res.get("success"))
                live_msg = str(nat_res.get("error") or "")
            except Exception as e:
                live_msg = str(e)
        d = {}
        if os.path.exists(drc_json_path):
            try:
                with open(drc_json_path, "r", encoding="utf8") as f:
                    d = json.load(f)
            except Exception:
                d = {}
        violations = d.get("violations", []) if isinstance(d, dict) else []
        unconnected = d.get("unconnected_items", d.get("unconnected", [])) if isinstance(d, dict) else []
        v_cnt = int(d.get("violations_count", len(violations))) if isinstance(d, dict) else len(violations)
        u_cnt = int(d.get("unconnected_count", len(unconnected))) if isinstance(d, dict) else len(unconnected)
        drc_payload = {
            "board_path": native_eprj3,
            "violations_count": v_cnt,
            "unconnected_count": u_cnt,
            "violations": violations[:30],
            "unconnected": unconnected[:30],
            "source": d.get("source", "lceda_pro_native") if isinstance(d, dict) else "lceda_pro_native",
        }
        return {
            "success": True if (live_ran or os.path.exists(drc_json_path)) else False,
            "board_path": native_eprj3,
            "execution_mode": "local_lceda_cli_native",
            "violations_count": v_cnt,
            "unconnected_count": u_cnt,
            "violations": violations[:30],
            "unconnected": unconnected[:30],
            "drc": drc_payload,
            "raw": live_msg or f"嘉立创 EDA 专业版原生 DRC 完成: {v_cnt} 违规, {u_cnt} 未连接",
        }

    if (not board_path or str(board_path).lower().endswith(".eprj3")) and active_dir:
        pcb_cands = sorted(glob.glob(os.path.join(active_dir, "hardware", "*.kicad_pcb")))
        pcb_cands.sort(key=lambda p: (0 if "test" not in os.path.basename(p).lower() else 1, os.path.basename(p)))
        board_path = pcb_cands[0] if pcb_cands else ""

    if not board_path or not os.path.exists(board_path):
        return {"success": False, "error": f"当前工程未找到 PCB 工程文件（.eprj3 / .kicad_pcb）: {board_path or '无'}"}

    out_dir = os.path.join(os.path.dirname(board_path), "out")
    os.makedirs(out_dir, exist_ok=True)
    drc_json_path = os.path.join(out_dir, "drc.json")

    exe = shutil.which("kicad-cli") or "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"

    kicad_ok = False
    res_stdout = ""
    res_returncode = -1
    if exe and os.path.exists(exe):
        try:
            res = subprocess.run(
                [exe, "pcb", "drc", "--refill-zones", "--save-board", "--format", "json", "-o", drc_json_path, board_path],
                capture_output=True,
                text=True,
                timeout=60
            )
            res_stdout = res.stdout or res.stderr
            res_returncode = res.returncode
            kicad_ok = os.path.exists(drc_json_path) and os.path.getsize(drc_json_path) > 10
        except (FileNotFoundError, Exception):
            kicad_ok = False

    if not kicad_ok:
        from core.drc_engine import run_pure_python_drc
        return run_pure_python_drc(board_path, drc_json_path)

    d = json.load(open(drc_json_path, encoding="utf8")) if os.path.exists(drc_json_path) else {}
    violations = d.get("violations", [])
    unconnected = d.get("unconnected_items", [])
    drc_payload = {
        "board_path": board_path,
        "source": "kicad_cli",
        "violations_count": len(violations),
        "unconnected_count": len(unconnected),
        "violations": violations[:30],
        "unconnected": unconnected[:30],
    }
    return {
        "success": True if kicad_ok else (res_returncode == 0),
        "board_path": board_path,
        "execution_mode": "local_kicad_cli",
        "violations_count": len(violations),
        "unconnected_count": len(unconnected),
        "violations": violations[:30],
        "unconnected": unconnected[:30],
        "drc": drc_payload,
        "raw": res_stdout
    }


@app.post("/api/verify/render3d")
def api_render_3d(data: dict):
    try:
        project_dir = _resolve_safe_pdir(data.get("project_dir"))
        pcb_path = sanitize_user_file_path(data["pcb_path"], project_dir=project_dir) if data.get("pcb_path") else None
        eda_mode = data.get("eda_mode") or data.get("eda_engine") or None
        return render_project_3d(project_dir, pcb_path, eda_mode=eda_mode)
    except (FileNotFoundError, ValueError, PermissionError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        return {"success": False, "error": f"3D 渲染失败: {str(e)}"}


@app.post("/api/export/step3d")
def api_export_step_3d(data: dict):
    try:
        project_dir = _resolve_safe_pdir(data.get("project_dir"))
        pcb_path = sanitize_user_file_path(data["pcb_path"], project_dir=project_dir) if data.get("pcb_path") else None
        eda_mode = data.get("eda_mode") or data.get("eda_engine") or None
        res = export_project_3d_step(project_dir, pcb_path=pcb_path, eda_mode=eda_mode)
        if res.get("success"):
            res["detail"] = get_project_details(project_dir)
        return res
    except (FileNotFoundError, ValueError, PermissionError) as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        return {"success": False, "error": f"STEP 3D 模型导出失败: {str(e)}"}


@app.post("/api/verify/firmware")
def api_verify_firmware(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    return verify_project_firmware(project_dir)


@app.post("/api/scaffold/firmware")
def api_scaffold_firmware(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    overwrite = bool(data.get("overwrite", True))
    scaf_res = generate_firmware_scaffold(project_dir, overwrite=overwrite)
    build_res = compile_firmware_to_elf(project_dir)
    return {
        "success": scaf_res.get("success", False) and build_res.get("success", False),
        "scaffold": scaf_res,
        "build": build_res,
        "detail": get_project_details(project_dir)
    }


@app.post("/api/scaffold/hardware")
def api_scaffold_hardware(data: dict):
    from core.jlc_eda_cli import (
        find_project_native_eprj3,
        get_project_eda_engine,
        _should_use_native_lceda_direct,
        run_jlc_schematic_stage,
        run_jlc_place_route_stage,
    )

    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    overwrite = bool(data.get("overwrite", True))
    eff_engine = get_project_eda_engine(project_dir, data.get("eda_mode") or data.get("eda_engine"))
    hw_dir = os.path.join(project_dir, "hardware") if project_dir else ""
    has_legacy_kicad = bool(hw_dir and glob.glob(os.path.join(hw_dir, "*.kicad_pcb")))
    native_eprj3 = find_project_native_eprj3(project_dir) if (project_dir and eff_engine == "jlc") else ""
    has_ir = bool(hw_dir and os.path.isfile(os.path.join(hw_dir, "schematic_ir.json")))

    # 嘉立创模式下：优先原生 CLI，严禁反向生成 .kicad_pcb 骨架
    if project_dir and eff_engine == "jlc" and not has_legacy_kicad and (native_eprj3 or has_ir or _should_use_native_lceda_direct()):
        sch_res = run_jlc_schematic_stage(project_dir=project_dir, role="admin", eda_mode="jlc")
        pcb_res = (
            run_jlc_place_route_stage(project_dir=project_dir, auto_lock_schematic_if_ready=True, eda_mode="jlc")
            if sch_res.get("success")
            else {}
        )
        ok = bool(sch_res.get("success") and pcb_res.get("success", True))
        return {
            "success": ok,
            "execution_mode": "local_lceda_cli_native",
            "hardware": {
                "success": ok,
                "schematic": sch_res,
                "pcb": pcb_res,
                "eprj3_file": pcb_res.get("eprj3_file") or sch_res.get("eprj3_file") or find_project_native_eprj3(project_dir),
            },
            "render": render_project_3d(project_dir, eda_mode="jlc"),
            "detail": get_project_details(project_dir),
        }

    hw_res = generate_hardware_scaffold(project_dir, overwrite=overwrite)
    render_res = render_project_3d(project_dir, hw_res.get("pcb_path"), eda_mode="kicad")
    return {
        "success": hw_res.get("success", False),
        "execution_mode": "local_kicad_cli",
        "hardware": hw_res,
        "render": render_res,
        "detail": get_project_details(project_dir)
    }


@app.post("/api/scaffold/export")
def api_scaffold_export(data: dict):
    try:
        if not isinstance(data, dict):
            data = {}
        project_dir = _resolve_safe_pdir(data.get("project_dir"))
        raw_pcb = data.get("pcb_path")
        pcb_path = sanitize_user_file_path(raw_pcb, project_dir=project_dir) if raw_pcb else None
        eda_mode = data.get("eda_mode") or data.get("eda_engine") or None
        if pcb_path and (os.path.isdir(pcb_path) or not os.path.isfile(pcb_path)):
            return JSONResponse(
                status_code=400,
                content={
                    "success": False,
                    "error": f"Invalid PCB file: {pcb_path}",
                    "export": {"success": False, "error": f"Invalid PCB file: {pcb_path}"}
                }
            )
        exp_res = export_production_package(project_dir, pcb_path, eda_mode=eda_mode)
        if not exp_res.get("success", False):
            return JSONResponse(
                status_code=400,
                content={
                    "success": False,
                    "error": exp_res.get("error", "Export failed"),
                    "export": exp_res,
                    "detail": get_project_details(project_dir) if project_dir and os.path.isdir(project_dir) else None
                }
            )
        return {
            "success": exp_res.get("success", False),
            "export": exp_res,
            "detail": get_project_details(project_dir) if project_dir and os.path.isdir(project_dir) else None
        }
    except (FileNotFoundError, IsADirectoryError, ValueError) as e:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": str(e),
                "export": {"success": False, "error": str(e)}
            }
        )
    except Exception as e:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": str(e),
                "export": {"success": False, "error": str(e)}
            }
        )


@app.post("/api/verify/drc_heal")
def api_drc_self_heal(data: dict):
    from core.jlc_eda_cli import find_project_native_eprj3, get_project_eda_engine, run_lceda_native_freerouting, run_lceda_native_pcb_drc_and_export

    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    pcb_path = sanitize_user_file_path(data["pcb_path"], project_dir=project_dir) if data.get("pcb_path") else None
    eff_engine = get_project_eda_engine(project_dir, data.get("eda_mode") or data.get("eda_engine"))
    explicit_kicad = bool(pcb_path and str(pcb_path).lower().endswith(".kicad_pcb"))

    native_eprj3 = find_project_native_eprj3(project_dir) if (project_dir and eff_engine == "jlc") else ""
    if eff_engine == "jlc" and native_eprj3 and not explicit_kicad:
        route_res = run_lceda_native_freerouting(project_dir, max_passes=25, timeout_sec=360, eprj3_file=native_eprj3)
        try:
            run_lceda_native_pcb_drc_and_export(project_dir, eprj3_file=native_eprj3, run_drc=False, export_fab=False, export_preview=True)
        except Exception:
            pass
        heal_res = {
            "success": bool(route_res.get("success")),
            "final_violations": int(route_res.get("violations_count", 0) or 0),
            "final_unconnected": int(route_res.get("unconnected_count", 0) or 0),
            "log": route_res.get("log") or route_res.get("error") or "",
            "execution_mode": "local_lceda_cli_native",
        }
        return {
            "success": heal_res["success"],
            "heal": heal_res,
            "detail": get_project_details(project_dir) if project_dir else None,
        }

    if (not pcb_path or str(pcb_path).lower().endswith(".eprj3")) and project_dir:
        pcbs = sorted(glob.glob(os.path.join(project_dir, "hardware", "*.kicad_pcb")))
        pcbs.sort(key=lambda p: (0 if "test" not in os.path.basename(p).lower() else 1, os.path.basename(p)))
        pcb_path = pcbs[0] if pcbs else ""

    heal_res = auto_heal_pcb_drc(pcb_path)
    return {
        "success": heal_res.get("success", False),
        "heal": heal_res,
        "detail": get_project_details(project_dir) if project_dir else None
    }


@app.post("/api/verify/full_audit")
def api_run_full_verification_audit(data: dict):
    from core.project_manager import run_full_verification_audit
    project_dir = data.get("project_dir") or load_settings().get("workspace", {}).get("active_project_dir", "")
    run_live = bool(data.get("run_live_tools", True))
    selected_steps = data.get("selected_steps")
    custom_rules = data.get("custom_rules")
    auto_heal = bool(data.get("auto_heal", False))
    return run_full_verification_audit(
        project_dir=project_dir or None,
        run_live_tools=run_live,
        selected_steps=selected_steps if isinstance(selected_steps, list) else None,
        custom_rules=custom_rules if isinstance(custom_rules, dict) else None,
        auto_heal=auto_heal
    )


@app.post("/api/verify/custom_rules")
def api_save_custom_verification_rules(data: dict):
    from core.project_manager import save_project_custom_verify_rules, run_full_verification_audit
    project_dir = data.get("project_dir") or load_settings().get("workspace", {}).get("active_project_dir", "")
    rules = data.get("custom_rules") or data.get("rules") or {}
    save_res = save_project_custom_verify_rules(project_dir=project_dir or None, rules=rules)
    if not save_res.get("success"):
        return save_res
    audit_res = run_full_verification_audit(
        project_dir=project_dir or None,
        run_live_tools=bool(data.get("run_live_tools", False)),
        custom_rules=save_res.get("rules")
    )
    return {
        "success": True,
        "rules": save_res.get("rules"),
        "audit": audit_res.get("audit"),
        "detail": audit_res.get("detail")
    }


@app.post("/api/verify/auto_correct")
def api_auto_correct_project_issues(data: dict):
    from core.project_manager import auto_correct_project_issues
    project_dir = data.get("project_dir") or load_settings().get("workspace", {}).get("active_project_dir", "")
    scope = data.get("scope") or "all"
    return auto_correct_project_issues(project_dir=project_dir or None, scope=scope)



@app.post("/api/pipeline/start")
def api_start_pipeline(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    mode = data.get("mode", "fast_deterministic")
    override_agents = data.get("agents_map")
    try:
        res = start_autonomous_pipeline(project_dir=project_dir, mode=mode, override_agents=override_agents, blocking=False)
        return {"success": True, "pipeline": res}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/api/pipeline/status/{pipeline_id}")
def api_get_pipeline_status(pipeline_id: str):
    return get_pipeline_status(pipeline_id)


@app.post("/api/pipeline/stop/{pipeline_id}")
def api_stop_pipeline(pipeline_id: str):
    return stop_pipeline(pipeline_id)


# ==============================================================================
# 7. P4/P5: 嘉立创 (JLCPCB / LCSC / EasyEDA) 制造增强、SSOT 快捷引脚同步与双模块 Copilot API
# ==============================================================================
@app.post("/api/verify/render2d")
def api_render_2d_svg(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    pcb_path = sanitize_user_file_path(data["pcb_path"], project_dir=project_dir) if data.get("pcb_path") else None
    sch_path = sanitize_user_file_path(data["sch_path"], project_dir=project_dir) if data.get("sch_path") else None
    eda_mode = data.get("eda_mode") or data.get("eda_engine") or None
    res = render_project_2d_svg(project_dir, pcb_path=pcb_path, sch_path=sch_path, eda_mode=eda_mode)
    return {
        "success": res.get("success", False),
        "svg": res,
        "detail": get_project_details(project_dir) if project_dir and os.path.exists(project_dir) else None
    }


@app.post("/api/pcb/export_jlc")
def api_export_jlcpcb_smt(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    pcb_path = sanitize_user_file_path(data["pcb_path"], project_dir=project_dir) if data.get("pcb_path") else None
    eda_mode = data.get("eda_mode") or data.get("eda_engine") or None
    jlc_res = export_jlcpcb_smt_files(project_dir, pcb_path=pcb_path, eda_mode=eda_mode)
    prod_res = export_production_package(project_dir, pcb_path=pcb_path, eda_mode=eda_mode)
    return {
        "success": jlc_res.get("success", False),
        "jlc": jlc_res,
        "export": prod_res,
        "detail": get_project_details(project_dir) if project_dir and os.path.exists(project_dir) else None
    }


@app.post("/api/pcb/export_easyeda")
def api_export_easyeda_pro(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    pcb_path = sanitize_user_file_path(data["pcb_path"], project_dir=project_dir) if data.get("pcb_path") else None
    project_format = str(data.get("project_format") or "eprj3").strip().lower()
    res = export_easyeda_pro_package(project_dir, pcb_path=pcb_path, project_format=project_format)
    return {
        "success": res.get("success", False),
        "project_format": res.get("project_format", "eprj3"),
        "easyeda_zip": res.get("easyeda_zip", ""),
        "eprj3_dir": res.get("eprj3_dir", ""),
        "eprj3_file": res.get("eprj3_file", ""),
        "eprj2_path": res.get("eprj2_path", ""),
        "epro2_path": res.get("epro2_path", ""),
        "included_files": res.get("included_files", []),
        "size_kb": res.get("size_kb", 0),
        "editor_url": res.get("editor_url", ""),
        "error": res.get("error", ""),
        "easyeda": res,
        "detail": get_project_details(project_dir) if project_dir and os.path.exists(project_dir) else None
    }


@app.post("/api/pcb/bom/update")
def api_update_bom_lcsc(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    reference = data.get("reference", "")
    lcsc_code = data.get("lcsc") or data.get("lcsc_code", "")
    lib_type = data.get("lib_type") or data.get("library_type", "Basic")
    value = data.get("value")
    res = update_bom_lcsc_item(project_dir, reference=reference, lcsc_code=lcsc_code, lib_type=lib_type, value=value)
    return {
        "success": res.get("success", False),
        "update": res,
        "detail": get_project_details(project_dir) if project_dir and os.path.exists(project_dir) else None
    }


@app.post("/api/pcb/bom/optimize_jlc")
def api_optimize_bom_jlc_basic(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    res = optimize_bom_to_jlc_basic(project_dir)
    return {
        "success": res.get("success", False),
        "optimize": res,
        "detail": get_project_details(project_dir) if project_dir and os.path.exists(project_dir) else None
    }


@app.post("/api/ssot/quick_pinout")
def api_save_quick_pinout(data: dict):
    """在 PCB 工坊或固件工坊内直接修改共享引脚表 (pinout.json)，自动刷新 bsp_pinout.h 并可选一键重绘 PCB 或重编译固件"""
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    if not project_dir or not os.path.exists(project_dir):
        return {"success": False, "error": "工程目录不存在"}
    cur_detail = get_project_details(project_dir)
    spec = data.get("spec") or cur_detail.get("spec", {})
    pinout = data.get("pinout")
    if not isinstance(pinout, list):
        return {"success": False, "error": "引脚表格式无效"}

    mcu_str = (spec.get("mcu") or {}).get("model") or ""
    validation = validate_pinout_matrix(pinout, mcu_str)
    save_res = save_project_ssot(project_dir, spec, pinout)

    rebuild_pcb = bool(data.get("rebuild_pcb") or data.get("auto_rebuild_pcb", False))
    recompile_fw = bool(data.get("recompile_fw") or data.get("auto_compile_fw", False))
    hw_res = None
    fw_res = None
    if rebuild_pcb:
        hw_res = generate_hardware_scaffold(project_dir, overwrite=True)
        render_project_3d(project_dir, hw_res.get("pcb_path"))
    if recompile_fw:
        fw_res = compile_firmware_to_elf(project_dir)

    return {
        "success": save_res.get("success", False),
        "validation": validation,
        "hardware": hw_res,
        "firmware_build": fw_res,
        "detail": get_project_details(project_dir)
    }


@app.get("/api/copilot/history")
def api_get_copilot_history(project_dir: Optional[str] = Query(None)):
    pdir = _resolve_safe_pdir(project_dir)
    cur_user = get_current_user_ctx()
    eff_user = str((cur_user or {}).get("username") or "admin").lower()
    sess_meta = list_copilot_sessions(pdir, username=eff_user)
    return {
        "success": True,
        "project_dir": pdir,
        "history": get_copilot_history(pdir),
        "active_session_id": sess_meta.get("active_session_id", ""),
        "sessions": sess_meta.get("sessions", []),
    }


@app.get("/api/copilot/sessions")
def api_list_copilot_sessions(project_dir: Optional[str] = Query(None)):
    pdir = _resolve_safe_pdir(project_dir)
    cur_user = get_current_user_ctx()
    eff_user = str((cur_user or {}).get("username") or "admin").lower()
    return list_copilot_sessions(pdir, username=eff_user)


def _ensure_session_idle(pdir):
    username, _ = _active_auth_user_tuple()
    if _run_registry().active(username.lower(), pdir):
        raise HTTPException(409, "请先停止当前工程的维吉尔任务，再变更对话。")


@app.post("/api/copilot/sessions/new")
def api_new_copilot_session(data: dict):
    pdir = _resolve_safe_pdir(data.get("project_dir"))
    _ensure_session_idle(pdir)
    cur_user = get_current_user_ctx()
    eff_user = str((cur_user or {}).get("username") or "admin").lower()
    return new_copilot_session(pdir, username=eff_user)


@app.post("/api/copilot/sessions/switch")
def api_switch_copilot_session(data: dict):
    pdir = _resolve_safe_pdir(data.get("project_dir"))
    session_id = str(data.get("session_id") or "").strip()
    _ensure_session_idle(pdir)
    cur_user = get_current_user_ctx()
    eff_user = str((cur_user or {}).get("username") or "admin").lower()
    res = switch_copilot_session(pdir, session_id=session_id, username=eff_user)
    if not res.get("success"):
        return JSONResponse(res, status_code=404 if "未找到" in str(res.get("error") or "") else 400)
    return res


@app.post("/api/copilot/sessions/delete")
def api_delete_copilot_session(data: dict):
    pdir = _resolve_safe_pdir(data.get("project_dir"))
    session_id = str(data.get("session_id") or "").strip()
    _ensure_session_idle(pdir)
    cur_user = get_current_user_ctx()
    eff_user = str((cur_user or {}).get("username") or "admin").lower()
    res = delete_copilot_session(pdir, session_id=session_id, username=eff_user)
    if not res.get("success"):
        return JSONResponse(res, status_code=404 if "不存在" in str(res.get("error") or "") else 400)
    return res


def _ensure_user_project_for_action(project_dir: str, hint_text: str = "", eda_mode: str = "") -> str:
    """当前端处于无工程的空白状态而用户直接通过对话/构建输入新需求时，自动初始化一个全新用户工程目录"""
    if project_dir:
        project_dir = sanitize_user_project_dir(project_dir)
    if project_dir and os.path.exists(project_dir):
        return project_dir
    import re
    import time
    from core.jlc_eda_cli import normalize_eda_engine
    eff_eda = normalize_eda_engine(eda_mode, default="jlc")
    default_ws_root = load_settings().get("workspace", {}).get("projects_root") or os.path.join(PLATFORM_ROOT, "workspaces")
    os.makedirs(default_ws_root, exist_ok=True)
    m_name = re.search(r"([A-Za-z][A-Za-z0-9_-]{3,28})", hint_text or "")
    slug = (m_name.group(1).lower() if m_name and m_name.group(1).lower() not in ("pinout", "drc", "gcc", "bom", "skill", "pcb", "c99") else f"user-project-{time.strftime('%m%d-%H%M')}")
    out_dir = sanitize_user_project_dir(os.path.join(default_ws_root, slug), allow_create=True)
    os.makedirs(os.path.join(out_dir, "hardware", "out"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "firmware", "App"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "firmware", "Drivers"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "docs"), exist_ok=True)
    spec_file = os.path.join(out_dir, "spec.json")
    pinout_file = os.path.join(out_dir, "pinout.json")
    if not os.path.exists(spec_file):
        init_spec = {
            "project_name": slug.upper(),
            "project_summary": (hint_text or "用户自定义新建软硬件协同项目")[:120],
            "eda_engine": eff_eda,
            "mechanical": {"width_mm": 50.0, "height_mm": 35.0, "thickness_mm": 1.6, "layers": 2, "fillet_mm": 1.5},
            "power": {"input_source": "5V / 3.3V", "operating_voltage": "3.3V", "boost_or_buck": "LDO 稳压", "protection": ["ESD 防护"]},
            "mcu": {"model": "STM32G030F6P6", "package": "TSSOP-20", "debug_interface": "SWD"},
            "peripherals": []
        }
        with open(spec_file, "w", encoding="utf8") as f:
            json.dump(init_spec, f, indent=2, ensure_ascii=False)
    if not os.path.exists(pinout_file):
        init_pinout = [
            {"pin": "PA0", "net_name": "USER_IO0", "function": "GPIO_Input", "description": "用户自定义信号输入"},
            {"pin": "PA1", "net_name": "STATUS_LED", "function": "GPIO_Output", "description": "状态指示输出"},
            {"pin": "PA13", "net_name": "SWDIO", "function": "SYS_SWDIO", "description": "SWD 调试数据接口"},
            {"pin": "PA14", "net_name": "SWCLK", "function": "SYS_SWCLK", "description": "SWD 调试时钟接口"}
        ]
        with open(pinout_file, "w", encoding="utf8") as f:
            json.dump(init_pinout, f, indent=2, ensure_ascii=False)
    sync_project_bsp_header(out_dir)
    register_project_dir(out_dir)
    settings = load_settings()
    settings.setdefault("workspace", {})["active_project_dir"] = out_dir
    save_settings(settings)
    return out_dir


def _requested_virgil_edition(data: dict) -> str:
    edition = str(data.get("virgil_mode") or "default").strip().lower()
    if edition not in ("default", "standard", "pro", "custom"):
        raise HTTPException(status_code=400, detail="请选择有效的维吉尔版本")
    if edition == "default":
        uname, role = _active_auth_user_tuple()
        if get_or_create_subscription(uname, role=role)["plan_tier"] == "pro":
            return "pro"
    if edition == "pro":
        uname, role = _active_auth_user_tuple()
        if role != "admin" and get_or_create_subscription(uname, role=role)["plan_tier"] != "pro":
            raise HTTPException(status_code=403, detail="专业版维吉尔需要专业版订阅")
    return edition


@app.post("/api/copilot/chat")
def api_copilot_chat(data: dict):
    virgil_mode = _requested_virgil_edition(data)
    raw_dir = data.get("project_dir") or load_settings().get("workspace", {}).get("active_project_dir", "")
    message = data.get("message", "")
    req_eda_raw = data.get("eda_mode") or data.get("eda_engine") or ""
    project_dir = _ensure_user_project_for_action(raw_dir, message, eda_mode=str(req_eda_raw))
    _ensure_session_idle(project_dir)
    module = data.get("module", "pcb")
    engine_type = data.get("engine_type") or data.get("engine", "llm")
    agent_id = data.get("agent_id", "antigravity")
    from core.jlc_eda_cli import get_project_eda_engine
    active_file_path = data.get("active_file_path", "")
    eda_mode = get_project_eda_engine(project_dir, req_eda_raw or None)
    cur_user = get_current_user_ctx()
    is_admin = is_current_user_admin(cur_user)
    llm_provider = str(data.get("llm_provider") or "") if is_admin else ""
    llm_model = str(data.get("llm_model") or "") if is_admin else ""
    if virgil_mode == "custom":
        from core.virgil_custom.graph import stream_custom_virgil_agent
        uname, role = _active_auth_user_tuple()
        for evt in stream_custom_virgil_agent(project_dir, message, username=uname, role=role,
                                             eda_mode=eda_mode, module=module, active_file_path=active_file_path):
            if evt.get("type") == "done":
                return evt
            if evt.get("type") == "error":
                return JSONResponse({"success": False, **evt}, status_code=evt.get("status_code", 500))
        raise HTTPException(status_code=502, detail="定制版未返回结果")
    model_id = virgil_mode if virgil_mode in ("standard", "pro") else ""
    res = run_copilot_turn(
        project_dir=project_dir,
        module=module,
        message=message,
        engine_type=engine_type if is_admin else "llm",
        agent_id=agent_id,
        active_file_path=active_file_path,
        eda_mode=eda_mode,
        llm_provider=llm_provider,
        llm_model=llm_model,
        model_id=model_id,
    )
    if not res.get("success") and res.get("status_code") in (402, 403):
        return JSONResponse(res, status_code=int(res["status_code"]))
    return res


def _build_copilot_sse_response(cur_user, gen_factory):
    """统一的 SSE 包装器：每步安全绑定/重置 ContextVar，兼容 AnyIO 线程池调度。"""
    def _event_stream():
        gen = gen_factory()
        try:
            while True:
                ctx_tok = set_current_user_ctx(cur_user)
                err_payload = None
                done_iter = False
                evt = None
                try:
                    evt = next(gen)
                except StopIteration:
                    done_iter = True
                except Exception as exc:
                    err_payload = {"type": "error", "error": str(exc), "status_code": 500}
                finally:
                    reset_current_user_ctx(ctx_tok)

                if done_iter:
                    return
                if err_payload is not None:
                    yield f"data: {json.dumps(err_payload, ensure_ascii=False)}\n\n"
                    return
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
        except GeneratorExit:
            gen.close()
            return

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _run_registry():
    from core.copilot_runs import runs
    return runs


def _turn_response(cur_user, data, target, runner, **kwargs):
    if data.get("run_control") is not True:
        _ensure_session_idle(kwargs["project_dir"])
        return _build_copilot_sse_response(cur_user, lambda: runner(**kwargs))
    try:
        run = _run_registry().start(cur_user, target, kwargs)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _run_stream(run)


def _run_stream(run):
    return StreamingResponse(run.events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _owned_run(run_id):
    username, _ = _active_auth_user_tuple()
    run = _run_registry().owned(username.lower(), run_id)
    if not run:
        raise HTTPException(404, "找不到此运行任务")
    return run


@app.get("/api/copilot/runs/active")
def api_active_copilot_run(project_dir: str):
    username, _ = _active_auth_user_tuple()
    run = _run_registry().active(username.lower(), _resolve_safe_pdir(project_dir))
    return {"run": run.describe() if run else None}


@app.get("/api/copilot/runs/{run_id}/events")
def api_copilot_run_events(run_id: str):
    return _run_stream(_owned_run(run_id))


@app.post("/api/copilot/runs/{run_id}/{action}")
def api_control_copilot_run(run_id: str, action: str):
    if action not in ("pause", "continue", "stop"):
        raise HTTPException(400, "请选择暂停、继续或停止")
    return _owned_run(run_id).control(action)


@app.post("/api/copilot/chat/stream")
def api_copilot_chat_stream(data: dict):
    """SSE 真流式维吉尔 LangGraph 智能体接口：支持工具轨迹、人工确认门控与实时逐字输出。"""
    virgil_mode = _requested_virgil_edition(data)
    raw_dir = data.get("project_dir") or load_settings().get("workspace", {}).get("active_project_dir", "")
    message = data.get("message", "")
    req_eda_raw = data.get("eda_mode") or data.get("eda_engine") or ""
    project_dir = _ensure_user_project_for_action(raw_dir, message, eda_mode=str(req_eda_raw))
    module = data.get("module", "pcb")
    engine_type = data.get("engine_type") or data.get("engine", "llm")
    agent_id = data.get("agent_id", "antigravity")
    from core.jlc_eda_cli import get_project_eda_engine
    active_file_path = data.get("active_file_path", "")
    eda_mode = get_project_eda_engine(project_dir, req_eda_raw or None)
    cur_user = get_current_user_ctx()
    is_admin = is_current_user_admin(cur_user)
    llm_provider = str(data.get("llm_provider") or "") if is_admin else ""
    llm_model = str(data.get("llm_model") or "") if is_admin else ""
    eff_engine = engine_type if is_admin else "llm"

    norm_module = str(module or "pcb").strip().lower()
    if virgil_mode == "custom" and norm_module in ("pcb", "firmware"):
        from core.virgil_custom.graph import stream_custom_virgil_agent

        eff_user = str((cur_user or {}).get("username") or "admin").lower()
        eff_role = str((cur_user or {}).get("role") or "user")
        return _turn_response(cur_user, data, "custom", stream_custom_virgil_agent,
            project_dir=project_dir,
            message=message,
            username=eff_user,
            role=eff_role,
            eda_mode=eda_mode,
            module=norm_module,
            active_file_path=active_file_path,
        )

    return _turn_response(cur_user, data, "chat", stream_copilot_turn,
        project_dir=project_dir,
        module="firmware" if norm_module == "firmware" else "pcb",
        message=message,
        engine_type=eff_engine,
        agent_id=agent_id,
        active_file_path=active_file_path,
        eda_mode=eda_mode,
        llm_provider=llm_provider,
        llm_model=llm_model,
        model_id=virgil_mode if virgil_mode in ("standard", "pro") else "",
    )


@app.post("/api/copilot/chat/resume")
def api_copilot_chat_resume(data: dict):
    """恢复 LangGraph HITL 人工审批中断态（确认执行 / 补充修改意见 / 取消）并继续 SSE 流式输出。"""
    from core.pcb_agent_graph import resume_virgil_agent

    from core.jlc_eda_cli import get_project_eda_engine
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    approved = bool(data.get("approved", False))
    cancelled = bool(data.get("cancelled", False))
    feedback = str(data.get("feedback") or "").strip()
    eda_mode = get_project_eda_engine(project_dir, data.get("eda_mode") or data.get("eda_engine"))
    virgil_mode = _requested_virgil_edition(data)
    cur_user = get_current_user_ctx()
    eff_user = str((cur_user or {}).get("username") or "admin").lower()
    eff_role = str((cur_user or {}).get("role") or "user")

    if virgil_mode == "pro":
        from core.pro_workflow import stream_pro
        return _turn_response(cur_user, data, "pro", stream_pro, project_dir=project_dir,
            username=eff_user, role=eff_role, eda_mode=eda_mode, message=feedback,
            module="firmware" if data.get("module") == "firmware" else "pcb",
            decision={"approved": approved, "cancelled": cancelled, "thread_id": data.get("thread_id") or ""})

    if virgil_mode == "custom":
        from core.virgil_custom.graph import resume_custom_virgil_agent

        return _turn_response(cur_user, data, "custom_resume", resume_custom_virgil_agent,
            project_dir=project_dir,
            approved=approved,
            cancelled=cancelled,
            feedback=feedback,
            username=eff_user,
            role=eff_role,
            eda_mode=eda_mode,
            module="firmware" if data.get("module") == "firmware" else "pcb",
        )

    return _turn_response(cur_user, data, "resume", resume_virgil_agent,
        model_id=virgil_mode if virgil_mode in ("standard", "pro") else "",
        project_dir=project_dir,
        approved=approved,
        cancelled=cancelled,
        feedback=feedback,
        username=eff_user,
        role=eff_role,
        eda_mode=eda_mode,
        module="firmware" if data.get("module") == "firmware" else "pcb",
    )


@app.get("/api/copilot/pending")
def api_copilot_pending(project_dir: Optional[str] = Query(None), module: str = "pcb", virgil_mode: str = "default"):
    """查询当前工程是否存在挂起待人工确认的维吉尔设计提案（刷新页面时恢复审批卡片）。"""
    from core.pcb_agent_graph import get_pending_virgil_approval

    pdir = _resolve_safe_pdir(project_dir)
    cur_user = get_current_user_ctx()
    eff_user = str((cur_user or {}).get("username") or "admin").lower()
    if _requested_virgil_edition({"virgil_mode": virgil_mode}) == "pro":
        from pathlib import Path
        from core.pro_workflow import pending as pro_pending
        return {"success": True, "pending": pro_pending(Path(pdir), eff_user)}
    pending = get_pending_virgil_approval(pdir, username=eff_user, module=module)
    return {"success": True, "pending": pending}


@app.post("/api/copilot/rollback")
def api_copilot_rollback(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    snapshot_id = data.get("snapshot_id", "")
    return rollback_copilot_snapshot(project_dir=project_dir, snapshot_id=snapshot_id)


@app.post("/api/copilot/clear")
def api_copilot_clear(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    module = data.get("module", "all")
    cur_user = get_current_user_ctx()
    eff_user = str((cur_user or {}).get("username") or "admin").lower()
    _ensure_session_idle(project_dir)
    return clear_copilot_history(project_dir=project_dir, module=module, username=eff_user)


@app.post("/api/firmware/simulate")
def api_firmware_simulate(data: dict, request: Request):
    tenant_ctx = resolve_request_tenant(request, require_auth_if_cloud=True)
    from core.firmware_simulator import run_firmware_simulation
    raw_dir = _resolve_safe_pdir(data.get("project_dir"))
    project_dir = validate_tenant_project_path(raw_dir, tenant_ctx) if tenant_ctx.get("is_cloud_mode") else raw_dir
    adc_mv = int(data.get("adc_mv", 1200))
    temp_c = float(data.get("temp_c", 26.5))
    vbat_mv = int(data.get("vbat_mv", 3300))
    button_pressed = bool(data.get("button_pressed", False))
    ticks = int(data.get("ticks", 12))
    custom_c_code = str(data.get("custom_c_code") or "")
    return run_firmware_simulation(
        project_dir=project_dir,
        adc_mv=adc_mv,
        temp_c=temp_c,
        vbat_mv=vbat_mv,
        button_pressed=button_pressed,
        ticks=ticks,
        custom_c_code=custom_c_code
    )


# ==============================================================================
# v3.0 专业通用底座 API：双轨元器件库、验证子电路积木、原理图 ERC、自动布线、桌面 KiCad 无损同步与 PlatformIO 多架构引擎
# ==============================================================================

@app.get("/api/library/status")
def api_library_status():
    from core.component_library import get_library_status_summary
    st = get_library_status_summary()
    st["lcsc_cached_footprints_count"] = st.get("lcsc_cached_count", 0)
    return {"success": True, **st}


@app.post("/api/library/search")
def api_library_search(data: dict):
    from core.component_library import search_local_kicad_libraries
    query = str(data.get("query") or "").strip()
    limit = int(data.get("limit", 30))
    return search_local_kicad_libraries(query=query, limit=limit)


@app.post("/api/library/fetch_lcsc")
def api_library_fetch_lcsc(data: dict):
    from core.component_library import fetch_lcsc_component, ensure_project_lib_tables
    lcsc_id = str(data.get("lcsc_id") or "").strip()
    project_dir = data.get("project_dir") or load_settings().get("workspace", {}).get("active_project_dir", "")
    res = fetch_lcsc_component(lcsc_id)
    if res.get("success") and project_dir and os.path.isdir(project_dir):
        ensure_project_lib_tables(project_dir)
    return res


@app.post("/api/library/custom_dirs")
def api_library_custom_dirs(data: dict):
    from core.component_library import add_custom_kicad_lib_dir, get_custom_kicad_lib_dirs, ensure_project_lib_tables
    dirs_to_add = data.get("dirs") or data.get("symbol_dirs") or data.get("footprint_dirs") or []
    last_res = {"success": True, "custom_lib_dirs": get_custom_kicad_lib_dirs()}
    for d in dirs_to_add:
        if str(d).strip():
            last_res = add_custom_kicad_lib_dir(str(d).strip())
    project_dir = data.get("project_dir") or load_settings().get("workspace", {}).get("active_project_dir", "")
    if project_dir and os.path.isdir(project_dir):
        ensure_project_lib_tables(project_dir)
    return last_res


@app.get("/api/hardware/circuit_blocks")
def api_hardware_circuit_blocks(project_dir: Optional[str] = None):
    from core.circuit_blocks import VERIFIED_CIRCUIT_BLOCKS, infer_active_circuit_blocks
    pdir = _resolve_safe_pdir(project_dir)
    spec, pinout = {}, []
    if pdir and os.path.isdir(pdir):
        sf = os.path.join(pdir, "spec.json")
        pf = os.path.join(pdir, "pinout.json")
        if os.path.isfile(sf):
            try:
                spec = json.load(open(sf, "r", encoding="utf8"))
            except Exception:
                pass
        if os.path.isfile(pf):
            try:
                pinout = json.load(open(pf, "r", encoding="utf8"))
            except Exception:
                pass
    active_ids = infer_active_circuit_blocks(spec, pinout)
    return {
        "success": True,
        "blocks": VERIFIED_CIRCUIT_BLOCKS,
        "active_blocks": active_ids,
    }


@app.post("/api/hardware/apply_blocks")
def api_hardware_apply_blocks(data: dict):
    from core.autorouter import synthesize_or_update_real_pcb
    from core.scaffold_generator import render_project_2d_svg
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "未找到当前激活工程目录"}
    block_ids = data.get("circuit_blocks") or []
    sf = os.path.join(project_dir, "spec.json")
    pf = os.path.join(project_dir, "pinout.json")
    spec = json.load(open(sf, "r", encoding="utf8")) if os.path.isfile(sf) else {}
    pinout = json.load(open(pf, "r", encoding="utf8")) if os.path.isfile(pf) else []
    spec["circuit_blocks"] = [str(b).strip() for b in block_ids if str(b).strip()]
    with open(sf, "w", encoding="utf8") as f:
        json.dump(spec, f, indent=2, ensure_ascii=False)

    res = synthesize_or_update_real_pcb(
        project_dir=project_dir,
        spec=spec,
        pinout=pinout,
        preserve_existing_placement=True,
        run_autoroute=True,
        overwrite_sch=True,
    )
    try:
        render_project_2d_svg(project_dir, pcb_path=res.get("pcb_path"), sch_path=res.get("sch_path"))
        render_project_3d(project_dir, res.get("pcb_path"))
    except Exception:
        pass
    return {
        "success": True,
        "result": res,
        "detail": get_project_details(project_dir),
    }


@app.post("/api/hardware/erc")
def api_hardware_erc(data: dict):
    from core.circuit_blocks import run_kicad_sch_erc
    from core.jlc_eda_cli import find_project_native_eprj3, get_project_eda_engine, run_lceda_native_erc

    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "未找到有效工程目录"}
    eff_engine = get_project_eda_engine(project_dir, data.get("eda_mode") or data.get("eda_engine"))
    native_eprj3 = find_project_native_eprj3(project_dir) if eff_engine == "jlc" else ""
    if eff_engine == "jlc" and native_eprj3:
        erc_res = run_lceda_native_erc(project_dir, eprj3_file=native_eprj3)
    else:
        erc_res = run_kicad_sch_erc(project_dir)
    return {
        "success": erc_res.get("ran", False),
        "eda_engine": eff_engine,
        "erc": erc_res,
        "detail": get_project_details(project_dir),
    }


@app.post("/api/hardware/autoroute")
def api_hardware_autoroute(data: dict):
    from core.autorouter import run_freerouting_autoroute, record_desktop_kicad_sync_baseline
    from core.scaffold_generator import render_project_2d_svg
    from core.jlc_eda_cli import find_project_native_eprj3, get_project_eda_engine, run_lceda_native_freerouting, run_lceda_native_pcb_drc_and_export

    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    pcb_path = sanitize_user_file_path(data["pcb_path"], project_dir=project_dir) if data.get("pcb_path") else ""
    eff_engine = get_project_eda_engine(project_dir, data.get("eda_mode") or data.get("eda_engine"))
    explicit_kicad = bool(pcb_path and str(pcb_path).lower().endswith(".kicad_pcb"))

    max_passes = int(data.get("max_passes", 20))
    native_eprj3 = find_project_native_eprj3(project_dir) if (project_dir and eff_engine == "jlc") else ""
    if eff_engine == "jlc" and native_eprj3 and not explicit_kicad:
        route_res = run_lceda_native_freerouting(
            project_dir=project_dir,
            max_passes=max_passes,
            timeout_sec=360,
            eprj3_file=native_eprj3,
        )
        if route_res.get("success"):
            try:
                run_lceda_native_pcb_drc_and_export(
                    project_dir,
                    eprj3_file=native_eprj3,
                    run_drc=False,
                    export_fab=True,
                    export_preview=True,
                )
            except Exception:
                pass
        return {
            "success": bool(route_res.get("success")),
            "eda_engine": "jlc",
            "autoroute": route_res,
            "detail": get_project_details(project_dir) if project_dir else None,
        }

    if (not pcb_path or str(pcb_path).lower().endswith(".eprj3")) and project_dir:
        cands = sorted(glob.glob(os.path.join(project_dir, "hardware", "*.kicad_pcb")))
        cands.sort(key=lambda p: (0 if "test" not in os.path.basename(p).lower() else 1, os.path.basename(p)))
        pcb_path = cands[0] if cands else ""

    if not pcb_path or not os.path.isfile(pcb_path):
        return {"success": False, "error": "当前工程尚未生成 PCB 工程文件（.kicad_pcb / .eprj3），请先生成原理图与 PCB"}

    force_fallback = bool(data.get("force_fallback", False))
    try:
        route_res = run_freerouting_autoroute(pcb_path=pcb_path, max_passes=max_passes, force_fallback=force_fallback)
    except Exception:
        from core.autorouter import run_pure_python_grid_astar_autoroute
        route_res = run_pure_python_grid_astar_autoroute(pcb_path)
    if route_res.get("success") and project_dir:
        try:
            render_project_2d_svg(project_dir, pcb_path=pcb_path, eda_mode="kicad")
            render_project_3d(project_dir, pcb_path, eda_mode="kicad")
            record_desktop_kicad_sync_baseline(project_dir)
        except Exception:
            pass
    return {
        "success": route_res.get("success", False),
        "eda_engine": "kicad",
        "autoroute": route_res,
        "detail": get_project_details(project_dir) if project_dir else None,
    }


@app.post("/api/hardware/sync_kicad")
def api_hardware_sync_kicad(data: dict):
    from core.autorouter import sync_from_desktop_kicad
    from core.jlc_eda_cli import find_project_native_eprj3, get_project_eda_engine, run_lceda_native_erc, run_lceda_native_pcb_drc_and_export

    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "工程目录不存在"}
    eff_engine = get_project_eda_engine(project_dir, data.get("eda_mode") or data.get("eda_engine"))
    native_eprj3 = find_project_native_eprj3(project_dir) if eff_engine == "jlc" else ""
    if eff_engine == "jlc" and native_eprj3:
        erc_r = run_lceda_native_erc(project_dir, eprj3_file=native_eprj3)
        pcb_r = run_lceda_native_pcb_drc_and_export(
            project_dir,
            eprj3_file=native_eprj3,
            run_drc=True,
            export_fab=True,
            export_preview=True,
        )
        sync_res = {
            "success": bool(pcb_r.get("success") or erc_r.get("ran")),
            "execution_mode": "local_lceda_cli_native",
            "message": "已从本机嘉立创 EDA 专业版原生工程回读最新原理图/PCB、刷新 2D/3D 预览与 DRC/BOM/CPL！",
            "erc": erc_r,
            "pcb": pcb_r,
        }
        return {
            "success": sync_res["success"],
            "sync": sync_res,
            "detail": get_project_details(project_dir),
        }
    sync_res = sync_from_desktop_kicad(project_dir)
    return {
        "success": sync_res.get("success", False),
        "sync": sync_res,
        "detail": get_project_details(project_dir),
    }


@app.post("/api/hardware/open_desktop_kicad")
def api_open_desktop_kicad(data: dict, request: Request):
    from core.jlc_eda_cli import find_project_native_eprj3, get_project_eda_engine

    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "工程目录不存在"}
    target_path = data.get("target_path") or data.get("pcb_path") or None
    eff_engine = get_project_eda_engine(project_dir, data.get("eda_mode") or data.get("eda_engine"))
    if eff_engine == "kicad":
        act = "kicad"
    else:
        kicad_pcbs = glob.glob(os.path.join(project_dir, "hardware", "*.kicad_pcb"))
        act = "lceda" if (find_project_native_eprj3(project_dir) or not kicad_pcbs) else "kicad"
    return open_local_desktop_tool(
        project_dir=project_dir,
        action=act,
        target_path=target_path,
        is_local_request=_is_local_loopback_request(request),
    )


@app.get("/api/firmware/pio_status")
def api_firmware_pio_status(project_dir: Optional[str] = None):
    from core.pio_engine import get_pio_status
    pdir = _resolve_safe_pdir(project_dir)
    return {"success": True, **get_pio_status(pdir)}


@app.post("/api/firmware/pio_generate")
def api_firmware_pio_generate(data: dict):
    from core.pio_engine import generate_platformio_project
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    overwrite = bool(data.get("overwrite", True))
    res = generate_platformio_project(project_dir, overwrite=overwrite)
    return {
        "success": res.get("success", False),
        "pio": res,
        "detail": get_project_details(project_dir) if project_dir else None,
    }


@app.post("/api/firmware/pio_build")
def api_firmware_pio_build(data: dict):
    from core.pio_engine import build_with_platformio_or_gcc
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    engine = str(data.get("engine") or "auto")
    res = build_with_platformio_or_gcc(project_dir, engine=engine)
    return {
        "success": res.get("success", False),
        "build": res,
        "detail": get_project_details(project_dir) if project_dir else None,
    }


@app.post("/api/firmware/pio_install_lib")
def api_firmware_pio_install_lib(data: dict):
    from core.pio_engine import install_pio_library
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    lib_spec = str(data.get("lib_spec") or "").strip()
    res = install_pio_library(project_dir, lib_spec)
    return {
        **res,
        "detail": get_project_details(project_dir) if project_dir else None,
    }


@app.post("/api/firmware/diagnostics/parse")
def api_firmware_diagnostics_parse(data: dict):
    from core.firmware_diagnostics import parse_compiler_diagnostics
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    raw_log = str(data.get("log") or data.get("compiler_output") or "")
    diagnostics = parse_compiler_diagnostics(raw_log, project_dir=project_dir)
    return {
        "success": True,
        "diagnostics": diagnostics,
    }


@app.get("/api/firmware/debug/doctor")
def api_firmware_debug_doctor(project_dir: Optional[str] = None, target: str = ""):
    from core.pyocd_debugger import pyocd_doctor
    pdir = _resolve_safe_pdir(project_dir)
    return pyocd_doctor(pdir, explicit_target=str(target or ""))


@app.post("/api/firmware/debug/flash")
def api_firmware_debug_flash(data: dict):
    from core.pyocd_debugger import pyocd_flash_firmware
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    return pyocd_flash_firmware(
        project_dir=project_dir,
        image_path=str(data.get("image_path") or ""),
        target=str(data.get("target") or ""),
        probe_id=str(data.get("probe_id") or ""),
        verify=bool(data.get("verify", True)),
        reset_after=bool(data.get("reset_after", True)),
        frequency_hz=int(data.get("frequency_hz") or 1_000_000),
        confirm=bool(data.get("confirm", False)),
    )


@app.post("/api/firmware/debug/erase")
def api_firmware_debug_erase(data: dict):
    from core.pyocd_debugger import pyocd_erase_flash
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    return pyocd_erase_flash(
        project_dir=project_dir,
        target=str(data.get("target") or ""),
        probe_id=str(data.get("probe_id") or ""),
        mode=str(data.get("mode") or "chip"),
        frequency_hz=int(data.get("frequency_hz") or 1_000_000),
        confirm=bool(data.get("confirm", False)),
    )


@app.post("/api/firmware/debug/action")
def api_firmware_debug_action(data: dict):
    from core.pyocd_debugger import pyocd_debug_action
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    return pyocd_debug_action(
        project_dir=project_dir,
        action=str(data.get("action") or ""),
        probe_id=str(data.get("probe_id") or ""),
        target=str(data.get("target") or ""),
        address=str(data.get("address") or ""),
        length=int(data.get("length") or 64),
        symbol=str(data.get("symbol") or ""),
        frequency_hz=int(data.get("frequency_hz") or 1_000_000),
        rtt_channel=int(data.get("rtt_channel") or 0),
        duration_sec=float(data.get("duration_sec") or 1.0),
        elf_path=str(data.get("elf_path") or ""),
    )


@app.get("/api/design-spec/overview")
def api_design_spec_overview():
    from core.design_spec_engine import get_kb_overview
    return {"success": True, **get_kb_overview()}


@app.get("/api/design-spec/lookup")
def api_design_spec_lookup(
    query: str = "",
    chapter_no: int = 0,
    page_no: int = 0,
    feature_tag: str = "",
    include_diagrams: bool = False,
    max_results: int = 3,
):
    from core.design_spec_engine import lookup_design_spec
    return {
        "success": True,
        **lookup_design_spec(
            query=query,
            chapter_no=chapter_no, page_no=page_no,
            feature_tag=feature_tag,
            include_diagrams=include_diagrams,
            max_results=max_results,
        ),
    }


@app.post("/api/verify/pcb_spec_audit")
def api_verify_pcb_spec_audit(data: dict):
    from core.pcb_spec_auditor import audit_project_pcb_spec
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    exp_layers = int(data.get("expected_layers") or 0) or None
    report = audit_project_pcb_spec(project_dir, expected_layers=exp_layers)
    return {"success": True, "report": report}


@app.post("/api/verify/schematic_spec_audit")
def api_verify_schematic_spec_audit(data: dict):
    from core.schematic_spec_auditor import audit_project_schematic_spec
    from core.virgil_custom.electrical_linter import lint_project_schematic
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    sch_report = audit_project_schematic_spec(project_dir)
    lint_res = lint_project_schematic(project_dir)
    return {"success": True, "report": sch_report, "lint": lint_res.get("report")}


# ==============================================================================
# 10. TurboPCB 商业化订阅、1 Billion Token 计量、分级模型、嘉立创 CLI 与天博打板 API
# ==============================================================================
def _active_auth_user_tuple() -> tuple[str, str]:
    u = get_current_user_ctx()
    if u and u.get("username"):
        return str(u["username"]).lower(), str(u.get("role") or "user")
    return "admin", "admin"


@app.get("/api/billing/plans")
def api_billing_plans():
    return {
        "success": True,
        "plans": list(PLAN_CATALOG.values()),
        "included_tokens_per_cycle": 1_000_000_000,
        "max_layers": MAX_SUPPORTED_LAYERS,
        "tianbo_monthly_free_fab": TIANBO_FREE_MONTHLY_QUOTA,
    }


@app.get("/api/billing/overview")
def api_billing_overview(limit: int = 30):
    uname, role = _active_auth_user_tuple()
    overview = get_account_billing_overview(uname, role=role, limit=limit)
    overview["tianbo_quota"] = get_monthly_fab_quota(uname, role=role)
    overview["models"] = []
    return overview


@app.post("/api/billing/checkout")
def api_billing_checkout(data: dict):
    uname, _role = _active_auth_user_tuple()
    return PaymentGatewayAdapter.create_checkout_intent(
        username=uname,
        intent_type=str(data.get("intent_type") or "subscription"),
        channel=str(data.get("channel") or "wechat_pay"),
        plan_tier=str(data.get("plan_tier") or "pro"),
        billing_cycle=str(data.get("billing_cycle") or "monthly"),
        amount_cny=float(data.get("amount_cny") or 0.0),
    )


@app.post("/api/billing/subscribe")
def api_billing_subscribe(data: dict):
    uname, role = _active_auth_user_tuple()
    plan_tier = str(data.get("plan_tier") or "standard").strip().lower()
    billing_cycle = str(data.get("billing_cycle") or "monthly").strip().lower()
    payment_channel = str(data.get("payment_channel") or "sandbox_checkout").strip()
    external_ref = str(data.get("external_ref") or "").strip()
    return change_subscription_plan(
        username=uname,
        plan_tier=plan_tier,
        billing_cycle=billing_cycle,
        payment_channel=payment_channel,
        external_ref=external_ref,
        role=role,
    )


@app.post("/api/billing/recharge")
def api_billing_recharge(data: dict):
    uname, role = _active_auth_user_tuple()
    return recharge_wallet(
        username=uname,
        amount_cny=float(data.get("amount_cny") or 0.0),
        payment_channel=str(data.get("payment_channel") or "sandbox_checkout"),
        external_ref=str(data.get("external_ref") or ""),
        note=str(data.get("note") or ""),
        role=role,
    )


@app.post("/api/billing/preferences")
def api_billing_preferences(data: dict):
    uname, role = _active_auth_user_tuple()
    overage_enabled = data.get("overage_enabled") if "overage_enabled" in data else None
    preferred_model_id = data.get("preferred_model_id") if "preferred_model_id" in data else None
    if preferred_model_id:
        try:
            resolve_model_for_user(uname, str(preferred_model_id), role=role, check_quota=True)
        except PlanUpgradeRequiredError as pe:
            return JSONResponse({"success": False, "error": str(pe), "error_code": "PLAN_UPGRADE_REQUIRED"}, status_code=403)
        except QuotaExceededError as qe:
            return JSONResponse({"success": False, "error": str(qe), "error_code": "QUOTA_EXCEEDED"}, status_code=402)
    return update_subscription_preferences(
        username=uname,
        overage_enabled=overage_enabled,
        preferred_model_id=preferred_model_id,
        role=role,
    )


@app.post("/api/billing/webhook/payment")
async def api_billing_payment_webhook(request: Request):
    raw_body = await request.body()
    sig = str(request.headers.get("X-TurboPCB-Signature") or "")
    if not PaymentGatewayAdapter.verify_webhook_signature(raw_body, sig):
        raise HTTPException(status_code=401, detail="无效的支付 Webhook 签名")
    payload = json.loads(raw_body.decode("utf-8"))
    evt = str(payload.get("event") or "")
    target_user = str(payload.get("username") or "").strip().lower()
    if not target_user:
        raise HTTPException(status_code=400, detail="Webhook 缺少 username")
    if evt == "subscription.paid":
        return change_subscription_plan(
            username=target_user,
            plan_tier=str(payload.get("plan_tier") or "pro"),
            billing_cycle=str(payload.get("billing_cycle") or "monthly"),
            payment_channel=str(payload.get("channel") or "webhook"),
            external_ref=str(payload.get("order_no") or ""),
            reset_cycle_usage=True,
        )
    if evt == "wallet.recharged":
        return recharge_wallet(
            username=target_user,
            amount_cny=float(payload.get("amount_cny") or 0.0),
            payment_channel=str(payload.get("channel") or "webhook"),
            external_ref=str(payload.get("order_no") or ""),
        )
    return {"success": True, "ignored": True, "event": evt}


@app.get("/api/admin/billing/subscriptions")
def api_admin_list_subscriptions():
    return {"success": True, "subscriptions": list_all_subscriptions_admin()}


@app.get("/api/admin/usage/daily")
def api_admin_usage_daily(days: int = 30, username: str = "", project: str = ""):
    return {"success": True, **admin_get_daily_token_usage(days=days, username=username, project=project)}


@app.get("/api/admin/usage/requests")
def api_admin_usage_requests(
    limit: int = 100,
    offset: int = 0,
    username: str = "",
    date: str = "",
    q: str = "",
    project: str = "",
):
    return {
        "success": True,
        **admin_list_token_usage_logs(
            limit=limit,
            offset=offset,
            username=username,
            date_str=date,
            query=q,
            project=project,
        ),
    }


@app.post("/api/admin/billing/set_plan")
def api_admin_set_plan(data: dict):
    target_user = str(data.get("username") or "").strip().lower()
    if not target_user:
        return {"success": False, "error": "请指定用户名"}
    return change_subscription_plan(
        username=target_user,
        plan_tier=str(data.get("plan_tier") or "standard"),
        billing_cycle=str(data.get("billing_cycle") or "monthly"),
        payment_channel="manual_admin",
        note=str(data.get("note") or "管理员后台调整订阅版本"),
        reset_cycle_usage=bool(data.get("reset_cycle_usage", False)),
    )


@app.post("/api/admin/billing/grant_wallet")
def api_admin_grant_wallet(data: dict):
    target_user = str(data.get("username") or "").strip().lower()
    if not target_user:
        return {"success": False, "error": "请指定用户名"}
    return recharge_wallet(
        username=target_user,
        amount_cny=float(data.get("amount_cny") or 0.0),
        payment_channel="manual_admin",
        note=str(data.get("note") or "管理员后台赠送/充值超额 Token 余额"),
    )


@app.post("/api/admin/billing/adjust_tokens")
def api_admin_adjust_tokens(data: dict):
    target_user = str(data.get("username") or "").strip().lower()
    if not target_user:
        return {"success": False, "error": "请指定用户名"}
    role = get_account_role(target_user)
    if role is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    amounts = {}
    for key in ("set_total_tokens", "set_bonus_tokens", "delta_tokens"):
        value = data.get(key)
        if value is None:
            continue
        try:
            amounts[key] = int(str(value))
        except ValueError:
            raise HTTPException(status_code=422, detail="Token 数量须为整数")
        if key != "delta_tokens" and amounts[key] < 0:
            raise HTTPException(status_code=422, detail="设定的额度不能为负数")
    return adjust_user_bonus_tokens(
        username=target_user,
        **amounts,
        role=role,
        reset_cycle_usage=bool(data.get("reset_cycle_usage", False)),
        note=str(data.get("note") or ""),
    )


@app.get("/api/admin/tier_models")
def api_admin_get_tier_models(refresh_models: bool = False):
    from core.local_cli_virgil import probe_local_cli_engines

    from core.virgil_custom.config import CUSTOM_PROVIDERS, get_custom_model_route
    cli_engines = probe_local_cli_engines(refresh=refresh_models)
    return {
        "success": True,
        "configs": get_tier_model_configs(),
        "custom": get_custom_model_route(),
        "custom_providers": CUSTOM_PROVIDERS,
        "env_status": {
            "gemini_key_set": bool(_resolve_gemini_env_keys()),
        },
        "gemini_models": list_available_gemini_models(refresh=refresh_models),
        "antigravity_cli": cli_engines.get("antigravity_cli") or {},
        "cli_engines": cli_engines,
        "thinking_levels": [
            {"value": "", "label": "默认（模型自适应）"},
            {"value": "minimal", "label": "Minimal（极速/极少思考）"},
            {"value": "low", "label": "Low（低强度思考）"},
            {"value": "medium", "label": "Medium（中等思考）"},
            {"value": "high", "label": "High（深度思考）"},
            {"value": "xhigh", "label": "XHigh（极致深度推理）"},
        ],
    }


@app.post("/api/admin/tier_models")
def api_admin_save_tier_model(data: dict):
    tier = str(data.get("plan_tier") or "").strip().lower()
    if tier == "custom":
        from core.virgil_custom.config import save_custom_model_route
        res = save_custom_model_route(data)
    else:
        res = save_tier_model_config(tier, data)
    if not res.get("success"):
        return JSONResponse(res, status_code=400)
    return res


@app.post("/api/admin/tier_models/custom/gemini_models")
def api_admin_custom_gemini_models(data: dict):
    from core.virgil_custom.config import list_custom_gemini_models

    return list_custom_gemini_models(data)


@app.post("/api/admin/tier_models/test")
def api_admin_test_tier_model(data: dict):
    tier = str(data.get("plan_tier") or "standard").strip().lower()
    if tier == "custom":
        from time import monotonic
        from core.virgil_custom.config import resolve_custom_role_llm_config
        from core.virgil_custom.model_api import build_custom_chat_model, custom_connection_error

        cfg = resolve_custom_role_llm_config("fast")
        if not cfg["api_key"]:
            return {"success": False, "error": "尚未配置此服务商的 API Key"}
        started = monotonic()
        try:
            model = build_custom_chat_model(cfg, timeout=20, max_retries=0)
            model.invoke("Reply OK.")
        except Exception as exc:
            return {"success": False, "error": custom_connection_error(cfg, exc)}
        return {"success": True, "model_name": cfg["model_name"], "latency_ms": round((monotonic() - started) * 1000)}
    saved = get_tier_model_config(tier)
    test_target = str(data.get("test_target") or "").strip().lower()
    if tier == "pro":
        test_target = test_target or str(saved.get("design_engine") or "codex_cli")
        if test_target == "codex_cli":
            from core.local_cli_virgil import test_local_cli_connection
            return test_local_cli_connection("codex_cli", "", "", "", native=True)
        if test_target != "antigravity_cli":
            return {"success": False, "error": "请选择专业版支持的 CLI"}
    if test_target == "antigravity_cli":
        from core.antigravity_virgil import test_antigravity_cli_connection

        agy_model = str(data.get("agy_model") if "agy_model" in data else saved.get("agy_model", "")).strip()
        agy_effort = str(data.get("agy_effort") if "agy_effort" in data else saved.get("agy_effort", "")).strip().lower()
        return test_antigravity_cli_connection(agy_model=agy_model, agy_effort=agy_effort)
    if test_target in ("codex_cli", "claude_cli"):
        from core.local_cli_virgil import test_local_cli_connection

        t_url = str(data.get("base_url") if "base_url" in data else saved.get("base_url", "")).strip()
        t_key = str(data.get("api_key") if "api_key" in data else saved.get("api_key", "")).strip()
        t_model = str(data.get("model_name") or saved.get("model_name") or "").strip()
        return test_local_cli_connection(engine=test_target, base_url=t_url, api_key=t_key, model_name=t_model)

    protocol = str(data.get("api_protocol") or saved.get("api_protocol") or "openai").strip().lower()
    base_url = str(data.get("base_url") if "base_url" in data else saved.get("base_url", "")).strip()
    api_key = str(data.get("api_key") if "api_key" in data else saved.get("api_key", "")).strip()
    model_name = str(data.get("model_name") or saved.get("model_name") or "").strip()
    thinking_level = _normalize_thinking_level(
        data.get("thinking_level") if "thinking_level" in data else saved.get("thinking_level", "")
    )
    if protocol == "gemini":
        if not base_url:
            base_url = "https://generativelanguage.googleapis.com"
        if model_name:
            model_name, thinking_level = _split_gemini_model_and_thinking(model_name, thinking_level)
        if not api_key:
            env_keys = _resolve_gemini_env_keys()
            if env_keys:
                api_key = env_keys[0]
    override = {
        "provider_id": f"tier_{tier}",
        "provider_name": str(data.get("provider_name") or saved.get("provider_name") or tier),
        "base_url": base_url,
        "api_key": api_key,
        "model_name": model_name,
        "api_protocol": protocol,
        "thinking_level": thinking_level,
        "model_tier": "pro" if tier == "pro" else "standard",
        "temperature": float(data.get("temperature") if data.get("temperature") is not None else saved.get("temperature", 0.2)),
    }
    return test_llm_connection(override_config=override)


@app.get("/api/admin/billing/model_weights")
def api_admin_list_model_weights():
    return {"success": True, "model_weights": list_model_weights()}


@app.post("/api/admin/billing/model_weights")
def api_admin_set_model_weight(data: dict):
    return set_model_weight(
        model_id=str(data.get("model_id") or ""),
        weight_multiplier=float(data.get("weight_multiplier") or 1.0),
        cache_discount=float(data.get("cache_discount") or 0.2),
        model_tier=data.get("model_tier"),
    )


@app.get("/api/models/catalog")
def api_models_catalog():
    uname, role = _active_auth_user_tuple()
    sub = get_or_create_subscription(uname, role=role)
    models = list_available_models(user_tier=sub["plan_tier"], is_admin=True) if role == "admin" else []
    return {
        "success": True,
        "plan_tier": sub["plan_tier"],
        "preferred_model_id": "",
        "models": models,
    }


@app.post("/api/models/select")
def api_models_select(data: dict):
    uname, role = _active_auth_user_tuple()
    if role != "admin":
        return JSONResponse(
            {"success": False, "error": "模型由平台按订阅版本自动分配，无需手动选择"},
            status_code=403,
        )
    model_id = str(data.get("model_id") or "").strip()
    try:
        resolved = resolve_model_for_user(uname, model_id, role=role, check_quota=True)
    except PlanUpgradeRequiredError as pe:
        return JSONResponse({"success": False, "error": str(pe), "error_code": "PLAN_UPGRADE_REQUIRED"}, status_code=403)
    except QuotaExceededError as qe:
        return JSONResponse({"success": False, "error": str(qe), "error_code": "QUOTA_EXCEEDED"}, status_code=402)
    res = update_subscription_preferences(uname, preferred_model_id=resolved["catalog_model_id"], role=role)
    return {
        "success": True,
        "selected_model": {
            "id": resolved["catalog_model_id"],
            "label": resolved["model_label"],
            "tier": resolved["model_tier"],
            "provider_id": resolved["provider_id"],
        },
        "subscription": res["subscription"],
        "message": f"已切换为：{resolved['model_label']}",
    }


@app.get("/api/stackup/templates")
def api_stackup_templates():
    return {
        "success": True,
        "max_supported_layers": MAX_SUPPORTED_LAYERS,
        "templates": list_stackup_templates(),
    }


@app.post("/api/stackup/recommend")
def api_stackup_recommend(data: dict):
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    spec = data.get("spec")
    pinout = data.get("pinout")
    if (not spec or pinout is None) and project_dir and os.path.isdir(project_dir):
        det = get_project_details(project_dir)
        spec = spec or det.get("spec") or {}
        pinout = pinout if pinout is not None else (det.get("pinout") or [])
    return {"success": True, **recommend_stackup(spec or {}, pinout or [])}


@app.get("/api/eda/jlc/status")
def api_jlc_eda_status():
    uname, _role = _active_auth_user_tuple()
    return get_jlc_eda_status(uname)


@app.get("/api/eda/engine")
def api_get_eda_engine(project_dir: Optional[str] = None):
    from core.jlc_eda_cli import get_project_eda_engine, probe_local_kicad_cli, probe_local_lceda_cli

    pdir = _resolve_safe_pdir(project_dir)
    return {
        "success": True,
        "eda_engine": get_project_eda_engine(pdir),
        "kicad": probe_local_kicad_cli(),
        "lceda": probe_local_lceda_cli(),
    }


@app.post("/api/eda/engine")
def api_set_eda_engine(data: dict):
    from core.jlc_eda_cli import get_project_eda_engine, set_project_eda_engine

    pdir = _resolve_safe_pdir(data.get("project_dir"))
    if not pdir or not os.path.isdir(pdir):
        return JSONResponse({"success": False, "error": "请先选择或新建工程"}, status_code=400)
    raw_engine = data.get("eda_engine") or data.get("eda_mode") or data.get("engine") or "jlc"
    prev_engine = get_project_eda_engine(pdir)
    res = set_project_eda_engine(pdir, str(raw_engine))
    if not res.get("success"):
        return JSONResponse(res, status_code=400)

    # 引擎发生变化时清空旧的 CLI 上下文指针，确保维吉尔下轮立即加载新引擎系统指令
    if res.get("eda_engine") != prev_engine:
        uname, _ = _active_auth_user_tuple()
        try:
            from core.antigravity_virgil import clear_agy_project_session
            clear_agy_project_session(uname, pdir)
        except Exception:
            pass
        try:
            from core.local_cli_virgil import clear_local_cli_sessions
            clear_local_cli_sessions(uname, pdir)
        except Exception:
            pass

    res["detail"] = get_project_details(pdir)
    return res


@app.get("/api/virgil/custom/status")
def api_virgil_custom_status():
    """返回定制版的当前模型路由、工位状态和工具清单。"""
    from core.virgil_custom import get_custom_virgil_status

    return get_custom_virgil_status()


@app.get("/api/virgil/custom/golden-blocks")
def api_virgil_custom_golden_blocks():
    from core.virgil_custom.datasheet_contract import list_cached_chip_contracts
    from core.virgil_custom.golden_blocks import list_golden_blocks

    return {
        "success": True,
        "blocks": list_golden_blocks(),
        "cached_chip_contracts": list_cached_chip_contracts(),
    }


@app.post("/api/virgil/custom/lint")
def api_virgil_custom_lint(data: dict):
    from core.virgil_custom.electrical_linter import lint_project_schematic

    pdir = _resolve_safe_pdir(data.get("project_dir"))
    if not pdir or not os.path.isdir(pdir):
        return JSONResponse({"success": False, "error": "工程目录不存在"}, status_code=400)
    return lint_project_schematic(pdir)


@app.post("/api/virgil/custom/extract-pinmap")
def api_virgil_custom_extract_pinmap(data: dict):
    from core.virgil_custom.datasheet_contract import extract_chip_pin_contract

    pdir = _resolve_safe_pdir(data.get("project_dir"))
    if not pdir or not os.path.isdir(pdir):
        return JSONResponse({"success": False, "error": "工程目录不存在"}, status_code=400)
    part_number = str(data.get("part_number") or "").strip()
    pages = data.get("pages") if isinstance(data.get("pages"), list) else None
    force_refresh = bool(data.get("force_refresh", False))
    return extract_chip_pin_contract(pdir, part_number=part_number, pages=pages, force_refresh=force_refresh)


@app.post("/api/virgil/custom/critic")
def api_virgil_custom_critic(data: dict):
    from core.virgil_custom.schematic_critic import run_independent_schematic_critic

    pdir = _resolve_safe_pdir(data.get("project_dir"))
    if not pdir or not os.path.isdir(pdir):
        return JSONResponse({"success": False, "error": "工程目录不存在"}, status_code=400)
    reqs = str(data.get("user_requirements") or "").strip()
    return run_independent_schematic_critic(pdir, user_requirements=reqs)


@app.get("/api/virgil/custom/requirement-spec")
def api_virgil_custom_get_requirement_spec(project_dir: Optional[str] = None):
    """查询工程防线 0（01~04 四段式硬件规格书）状态与内容。"""
    from core.virgil_custom.requirement_spec import get_requirement_spec_gate_status

    pdir = _resolve_safe_pdir(project_dir)
    if not pdir or not os.path.isdir(pdir):
        return JSONResponse({"success": False, "error": "工程目录不存在"}, status_code=400)
    return {"success": True, **get_requirement_spec_gate_status(pdir)}


@app.post("/api/virgil/custom/requirement-spec/draft")
def api_virgil_custom_draft_requirement_spec(data: dict):
    """防线 0：自动将用户原始需求 + 参考目录文档整理为增强五段式（01~05）《硬件规格确认单》草案。"""
    from core.jlc_eda_cli import get_project_eda_engine
    from core.virgil_custom.requirement_spec import draft_four_part_requirement_spec

    pdir = _resolve_safe_pdir(data.get("project_dir"))
    if not pdir or not os.path.isdir(pdir):
        return JSONResponse({"success": False, "error": "工程目录不存在"}, status_code=400)
    raw_req = str(data.get("raw_requirements") or "").strip()
    pname = str(data.get("project_name") or "").strip()
    use_llm = bool(data.get("use_llm", False))
    eff_eda = get_project_eda_engine(pdir, data.get("eda_mode"))
    return draft_four_part_requirement_spec(
        pdir,
        raw_prompt=raw_req,
        project_name=pname,
        use_llm=use_llm,
        eda_mode=eff_eda,
    )


@app.post("/api/virgil/custom/requirement-spec/freeze")
def api_virgil_custom_freeze_requirement_spec(data: dict):
    """防线 0：冻结用户确认/修订后的四段式硬件规格书 (hardware/requirement_spec.json)。"""
    from core.virgil_custom.requirement_spec import freeze_requirement_spec

    pdir = _resolve_safe_pdir(data.get("project_dir"))
    if not pdir or not os.path.isdir(pdir):
        return JSONResponse({"success": False, "error": "工程目录不存在"}, status_code=400)
    updates = data.get("updates") if isinstance(data.get("updates"), dict) else None
    accept_rec = bool(data.get("accept_recommendations", True))
    note = str(data.get("user_confirmation_note") or "").strip()
    return freeze_requirement_spec(pdir, updates=updates, accept_recommendations=accept_rec, user_confirmation_note=note)


@app.get("/api/virgil/custom/lessons")
def api_virgil_custom_list_lessons(only_enabled: bool = False):
    """查询定制版已沉淀的结构化硬件工程经验库 (`config/virgil_custom_lessons.json`)。"""
    from core.virgil_custom.engineering_lessons import LESSONS_STORE_PATH, load_engineering_lessons

    items = load_engineering_lessons(only_enabled=only_enabled)
    return {
        "success": True,
        "count": len(items),
        "store_path": LESSONS_STORE_PATH,
        "lessons": items,
    }


@app.post("/api/virgil/custom/lessons")
def api_virgil_custom_record_lesson(data: dict):
    """新增或更新一条定制版硬件实战经验，立即可被后续设计工位与独立 Critic 自动引用。"""
    from core.virgil_custom.engineering_lessons import record_engineering_lesson

    title = str(data.get("title") or "").strip()
    rule_summary = str(data.get("rule_summary") or "").strip()
    if not title or not rule_summary:
        return JSONResponse({"success": False, "error": "title 与 rule_summary 不能为空"}, status_code=400)
    entry = record_engineering_lesson(
        title=title,
        rule_summary=rule_summary,
        domain=str(data.get("domain") or "general_hardware"),
        severity=str(data.get("severity") or "P1"),
        applies_to=data.get("applies_to") if isinstance(data.get("applies_to"), list) else None,
        dos=data.get("dos") if isinstance(data.get("dos"), list) else None,
        donts=data.get("donts") if isinstance(data.get("donts"), list) else None,
        verification_checklist=data.get("verification_checklist") if isinstance(data.get("verification_checklist"), list) else None,
        source=str(data.get("source") or "api_submission"),
        lesson_id=str(data.get("id") or ""),
    )
    return {"success": True, "lesson": entry}


@app.post("/api/virgil/eco/optimize")
def api_virgil_eco_optimize(data: dict):
    """全版本共享 · 手动将口语改板反馈优化为可执行《ECO 工程变更执行单》并暂存待确认经验草案。"""
    from core.virgil_custom.eco_optimizer import load_pending_lessons, optimize_eco_prompt_and_lessons

    pdir = _resolve_safe_pdir(data.get("project_dir"))
    if not pdir or not os.path.isdir(pdir):
        return JSONResponse({"success": False, "error": "工程目录不存在"}, status_code=400)
    msg = str(data.get("message") or "").strip()
    if not msg:
        return JSONResponse({"success": False, "error": "请先输入您的改板想法或审板意见"}, status_code=400)
    eda_mode = str(data.get("eda_mode") or "jlc").strip().lower()
    tier = str(data.get("virgil_mode") or data.get("tier") or "custom").strip().lower()
    use_llm = bool(data.get("use_llm", True))
    res = optimize_eco_prompt_and_lessons(
        project_dir=pdir,
        user_msg=msg,
        eda_mode=eda_mode,
        tier=tier,
        use_llm=use_llm,
        persist_pending_lessons=True,
    )
    res["pending_lessons"] = load_pending_lessons(pdir)
    return res


@app.get("/api/virgil/lessons/pending")
def api_virgil_pending_lessons(project_dir: Optional[str] = None):
    """查询指定工程待用户事后确认沉淀的硬件经验草案列表。"""
    from core.virgil_custom.eco_optimizer import load_pending_lessons

    pdir = _resolve_safe_pdir(project_dir)
    if not pdir or not os.path.isdir(pdir):
        return {"success": True, "pending_lessons": []}
    return {"success": True, "pending_lessons": load_pending_lessons(pdir)}


@app.post("/api/virgil/lessons/confirm")
def api_virgil_confirm_pending_lessons(data: dict):
    """事后确认沉淀：将用户勾选/确认的工程经验写入全局经验库（标准版/专业版/定制版全版本生效）。"""
    from core.virgil_custom.eco_optimizer import confirm_pending_lessons

    pdir = _resolve_safe_pdir(data.get("project_dir"))
    if not pdir or not os.path.isdir(pdir):
        return JSONResponse({"success": False, "error": "工程目录不存在"}, status_code=400)
    cids = data.get("candidate_ids") if isinstance(data.get("candidate_ids"), list) else None
    return confirm_pending_lessons(pdir, candidate_ids=cids)


@app.post("/api/virgil/lessons/dismiss")
def api_virgil_dismiss_pending_lessons(data: dict):
    """放弃沉淀指定的待确认经验草案，不改动全局经验库。"""
    from core.virgil_custom.eco_optimizer import dismiss_pending_lessons

    pdir = _resolve_safe_pdir(data.get("project_dir"))
    if not pdir or not os.path.isdir(pdir):
        return JSONResponse({"success": False, "error": "工程目录不存在"}, status_code=400)
    cids = data.get("candidate_ids") if isinstance(data.get("candidate_ids"), list) else None
    return dismiss_pending_lessons(pdir, candidate_ids=cids)


@app.get("/api/eda/jlc/workflow")
def api_jlc_eda_workflow(project_dir: Optional[str] = None):
    pdir = _resolve_safe_pdir(project_dir)
    if not pdir or not os.path.isdir(pdir):
        return {"success": False, "error": "工程目录不存在"}
    det = get_project_details(pdir)
    rec = recommend_stackup(det.get("spec") or {}, det.get("pinout") or {})
    return {
        "success": True,
        "workflow": get_project_workflow_state(pdir),
        "stackup_recommendation": rec,
    }


@app.get("/api/eda/jlc/ir")
def api_jlc_eda_get_ir(project_dir: Optional[str] = None):
    pdir = _resolve_safe_pdir(project_dir)
    if not pdir or not os.path.isdir(pdir):
        return {"success": False, "error": "工程目录不存在"}
    ir_data = load_schematic_ir(pdir)
    return {"success": True, "exists": ir_data is not None, "schematic_ir": ir_data}


@app.post("/api/eda/jlc/ir")
def api_jlc_eda_save_ir(data: dict):
    pdir = _resolve_safe_pdir(data.get("project_dir"))
    if not pdir or not os.path.isdir(pdir):
        return {"success": False, "error": "工程目录不存在"}
    ir_payload = data.get("schematic_ir")
    if not isinstance(ir_payload, dict):
        return JSONResponse({"success": False, "error": "缺少合法的 schematic_ir 对象"}, status_code=400)
    saved = save_schematic_ir(pdir, ir_payload)
    return {"success": True, "schematic_ir": saved}


@app.post("/api/eda/jlc/schematic")
def api_jlc_eda_schematic(data: dict):
    from core.jlc_eda_cli import get_project_eda_engine

    uname, role = _active_auth_user_tuple()
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "请先选择或新建工程"}
    blocks = data.get("blocks") if isinstance(data.get("blocks"), list) else None
    eda_mode = get_project_eda_engine(project_dir, data.get("eda_mode") or data.get("eda_engine"))
    return run_jlc_schematic_stage(
        project_dir,
        username=uname,
        selected_blocks=blocks,
        user_requirements=str(data.get("user_requirements") or ""),
        model_id=str(data.get("model_id") or ""),
        role=role,
        use_llm_enrichment=bool(data.get("use_llm_enrichment", False)),
        eda_mode=eda_mode,
    )


@app.post("/api/eda/jlc/schematic/lock")
def api_jlc_eda_schematic_lock(data: dict):
    uname, _role = _active_auth_user_tuple()
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "请先选择工程"}
    locked = bool(data.get("locked", True))
    return confirm_schematic_lock(project_dir, username=uname, locked=locked)


@app.post("/api/eda/jlc/place_route")
def api_jlc_eda_place_route(data: dict):
    from core.jlc_eda_cli import get_project_eda_engine

    uname, _role = _active_auth_user_tuple()
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "请先选择工程"}
    raw_layers = data.get("layers")
    layers_int = int(raw_layers) if raw_layers not in (None, "") else None
    if layers_int is not None:
        ok_l, _, msg_l = validate_layer_count(layers_int)
        if not ok_l:
            return JSONResponse({"success": False, "error": msg_l}, status_code=400)
    eda_mode = get_project_eda_engine(project_dir, data.get("eda_mode") or data.get("eda_engine"))
    return run_jlc_place_route_stage(
        project_dir=project_dir,
        username=uname,
        layers=layers_int,
        stackup_code=str(data.get("stackup_code") or ""),
        preserve_existing_placement=bool(data.get("preserve_existing_placement", True)),
        auto_lock_schematic_if_ready=bool(data.get("auto_lock_schematic_if_ready", True)),
        eda_mode=eda_mode,
    )


@app.websocket("/api/eda/bridge/ws")
async def ws_desktop_eda_bridge(websocket: WebSocket):
    """Tauri 用户端桌面程序反向桥接通道：接收本机 lceda-pro 体检心跳并承接云端下发的 EDA CLI 指令"""
    tok = (
        websocket.query_params.get("token")
        or websocket.headers.get("x-vulcan-token")
        or ""
    ).strip()
    user = verify_auth_token(tok)
    if not user:
        await websocket.close(code=4401)
        return

    uname = user["username"]
    await websocket.accept()
    EDA_BRIDGE_HUB.register(uname, websocket, metadata={"os": websocket.query_params.get("os", "desktop")})
    try:
        await websocket.send_json({
            "type": "bridge_welcome",
            "username": uname,
            "platform": "TurboPCB",
            "message": "已连接到 TurboPCB 云端嘉立创 EDA CLI 调度中心",
        })
        while True:
            msg = await websocket.receive_json()
            mtype = str(msg.get("type") or "")
            if mtype == "heartbeat":
                EDA_BRIDGE_HUB.update_heartbeat(uname, msg.get("metadata") or msg)
                await websocket.send_json({"type": "heartbeat_ack"})
            elif mtype == "rpc_result":
                req_id = str(msg.get("request_id") or "")
                EDA_BRIDGE_HUB.resolve_rpc_response(req_id, msg.get("result") or {})
    except WebSocketDisconnect:
        EDA_BRIDGE_HUB.unregister(uname, websocket)
    except Exception:
        EDA_BRIDGE_HUB.unregister(uname, websocket)


@app.get("/api/tianbo/quota")
def api_tianbo_quota():
    uname, role = _active_auth_user_tuple()
    return {"success": True, "quota": get_monthly_fab_quota(uname, role=role)}


@app.get("/api/tianbo/eligibility")
def api_tianbo_eligibility(project_dir: Optional[str] = None):
    uname, role = _active_auth_user_tuple()
    pdir = _resolve_safe_pdir(project_dir)
    return check_project_fab_eligibility(pdir, uname, role=role)


@app.post("/api/tianbo/quote")
def api_tianbo_quote(data: dict):
    layers = int(data.get("layers") or 2)
    ok_l, norm_l, msg_l = validate_layer_count(layers)
    if not ok_l:
        return JSONResponse({"success": False, "error": msg_l}, status_code=400)
    quote = calculate_tianbo_surcharge(
        layers=norm_l,
        width_mm=float(data.get("width_mm") or 60.0),
        height_mm=float(data.get("height_mm") or 40.0),
        thickness_mm=float(data.get("thickness_mm") or 1.6),
        copper_oz=str(data.get("copper_oz") or "1oz"),
        quantity=int(data.get("quantity") or 5),
        surface_finish=str(data.get("surface_finish") or "ENIG"),
    )
    return {"success": True, "quote": quote}


@app.post("/api/tianbo/orders/submit")
def api_tianbo_submit_order(data: dict):
    uname, role = _active_auth_user_tuple()
    project_dir = _resolve_safe_pdir(data.get("project_dir"))
    res = submit_tianbo_fab_order(uname, project_dir, data, role=role)
    if not res.get("success"):
        code = 429 if res.get("quota_exhausted") else (403 if res.get("phone_required") else 400)
        return JSONResponse(res, status_code=code)
    return res


@app.get("/api/tianbo/orders")
def api_tianbo_list_orders(all: int = 0):
    uname, role = _active_auth_user_tuple()
    is_admin = role == "admin"
    return {
        "success": True,
        "quota": get_monthly_fab_quota(uname, role=role),
        "orders": list_fab_orders(uname, is_admin=is_admin, all_users=(is_admin and all == 1)),
    }


@app.post("/api/tianbo/orders/{order_id}/cancel")
def api_tianbo_cancel_order(order_id: str):
    uname, role = _active_auth_user_tuple()
    return cancel_fab_order(uname, order_id, is_admin=(role == "admin"))


@app.get("/api/admin/tianbo/orders")
def api_admin_tianbo_list_orders():
    return {
        "success": True,
        "orders": list_fab_orders("admin", is_admin=True, all_users=True),
    }


@app.post("/api/admin/tianbo/orders/{order_id}/status")
def api_admin_tianbo_update_status(order_id: str, data: dict):
    return admin_update_fab_order_status(
        order_id=order_id,
        new_status=str(data.get("status") or ""),
        tracking_number=str(data.get("tracking_number") or ""),
        review_comment=str(data.get("review_comment") or ""),
        external_erp_id=str(data.get("external_erp_id") or ""),
    )


@app.post("/api/tianbo/webhook/status")
async def api_tianbo_status_webhook(request: Request):
    raw_body = await request.body()
    sig = str(request.headers.get("X-Tianbo-Signature") or "")
    if not TianboErpAdapter.verify_webhook_signature(raw_body, sig):
        raise HTTPException(status_code=401, detail="无效的天博科技 ERP Webhook 签名")
    payload = json.loads(raw_body.decode("utf-8"))
    return admin_update_fab_order_status(
        order_id=str(payload.get("order_id") or ""),
        new_status=str(payload.get("status") or ""),
        tracking_number=str(payload.get("tracking_number") or ""),
        review_comment=str(payload.get("review_comment") or ""),
        external_erp_id=str(payload.get("external_erp_id") or ""),
    )


@app.api_route("/admin", methods=["GET", "HEAD"])
@app.api_route("/admin/", methods=["GET", "HEAD"])
def admin_portal_page():
    admin_html = os.path.join(ADMIN_DIST_DIR, "admin.html")
    if os.path.isfile(admin_html):
        return FileResponse(admin_html)
    raise HTTPException(
        status_code=503,
        detail="管理后台尚未构建，请运行 pnpm --dir frontend run build:admin",
    )


@app.api_route("/", methods=["GET", "HEAD"])
def index(request: Request):
    use_legacy = str(request.query_params.get("legacy") or "").strip() == "1"
    modern_index = os.path.join(FRONTEND_DIST_DIR, "index.html")
    if not use_legacy and os.path.isfile(modern_index):
        return FileResponse(modern_index)
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("TURBOPCB_BACKEND_PORT", "18960"))
    host = os.environ.get("TURBOPCB_HOST", "127.0.0.1")
    uvicorn.run(app, host=host, port=port)
