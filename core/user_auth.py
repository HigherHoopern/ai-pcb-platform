#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio 多用户认证、角色权限控制与独立工作空间隔离引擎 (User Auth & RBAC)

核心能力：
  1. 账号体系：分为管理员 (`admin`) 与普通用户 (`user`) 两级角色。
  2. 安全存储：采用 PBKDF2-HMAC-SHA256 (200,000 轮随机盐哈希) 持久化于 `config/users.json`，绝不明文落盘。
  3. 会话令牌：基于服务端密钥 (`config/auth_secret.key`) 签发带密码版本号 (`ver`) 的 HMAC-SHA256 Token，
     同时支持 `X-Vulcan-Token` / `Authorization: Bearer` 请求头与 `vulcan_auth_token` HttpOnly/Lax Cookie（保障图片预览与文件下载鉴权）。
  4. 多用户隔离：基于 `contextvars.ContextVar` 注入请求级用户上下文；普通用户严格隔离在 `workspaces/users/<username>/`
     与独立状态文件 `config/user_state/<username>.json` 中，互不可见且禁止读取或篡改全局算力密钥与其他用户工程。
"""

import os
import re
import json
import time
import hmac
import base64
import shutil
import secrets
import hashlib
from contextvars import ContextVar, Token
from typing import Dict, Any, List, Optional, Tuple

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(PLATFORM_ROOT, "config")
WORKSPACES_DIR = os.path.join(PLATFORM_ROOT, "workspaces")
USERS_WORKSPACES_ROOT = os.path.join(WORKSPACES_DIR, "users")
USER_STATE_DIR = os.path.join(CONFIG_DIR, "user_state")
USERS_DB_FILE = os.path.join(CONFIG_DIR, "users.json")
AUTH_SECRET_FILE = os.path.join(CONFIG_DIR, "auth_secret.key")

PBKDF2_ITERATIONS = 200_000
DEFAULT_TOKEN_TTL_SECONDS = 7 * 24 * 3600  # 7 days
AUTH_COOKIE_NAME = "vulcan_auth_token"

DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_INITIAL_PASSWORD = os.environ.get("VULCAN_ADMIN_INIT_PASSWORD", "admin@kunming")

USERNAME_REGEX = re.compile(r"^[a-zA-Z0-9_.-]{2,32}$")
RESERVED_USERNAMES = {"users", "tenants", "_lcsc_library", "root", "system", "null", "undefined", "api", "static"}

# 请求级当前登录用户上下文 (None 表示内部 CLI 脚本调用或未经过 HTTP 鉴权中间件)
CURRENT_AUTH_USER: ContextVar[Optional[Dict[str, Any]]] = ContextVar("CURRENT_AUTH_USER", default=None)


def set_current_user_ctx(user: Optional[Dict[str, Any]]) -> Token:
    return CURRENT_AUTH_USER.set(user)


def reset_current_user_ctx(token: Token) -> None:
    CURRENT_AUTH_USER.reset(token)


def get_current_user_ctx() -> Optional[Dict[str, Any]]:
    return CURRENT_AUTH_USER.get()


def is_current_user_admin(user: Optional[Dict[str, Any]] = None) -> bool:
    u = user if user is not None else get_current_user_ctx()
    if u is None:
        return True
    return u.get("role") == "admin"


# ==============================================================================
# 1. 密码哈希与签名密钥管理
# ==============================================================================
def _get_or_create_auth_secret() -> bytes:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    env_sec = os.environ.get("VULCAN_AUTH_SECRET", "").strip()
    if env_sec:
        return env_sec.encode("utf-8")
    if os.path.isfile(AUTH_SECRET_FILE):
        try:
            with open(AUTH_SECRET_FILE, "r", encoding="utf8") as f:
                raw = f.read().strip()
            if len(raw) >= 32:
                return raw.encode("utf-8")
        except Exception:
            pass
    new_sec = secrets.token_hex(32)
    with open(AUTH_SECRET_FILE, "w", encoding="utf8") as f:
        f.write(new_sec)
    try:
        os.chmod(AUTH_SECRET_FILE, 0o600)
    except Exception:
        pass
    return new_sec.encode("utf-8")


def _hash_password(password: str, salt_hex: Optional[str] = None) -> Tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return dk.hex(), salt.hex()


def _verify_password(password: str, expected_hash_hex: str, salt_hex: str) -> bool:
    if not expected_hash_hex or not salt_hex:
        return False
    try:
        calc_hash, _ = _hash_password(password, salt_hex=salt_hex)
        return hmac.compare_digest(calc_hash, expected_hash_hex)
    except Exception:
        return False


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(s: str) -> bytes:
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode((s + pad).encode("ascii"))


# ==============================================================================
# 2. 用户数据库读写与内置管理员自动初始化
# ==============================================================================
def _load_users_db() -> Dict[str, Dict[str, Any]]:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    users_map: Dict[str, Dict[str, Any]] = {}
    if os.path.isfile(USERS_DB_FILE):
        try:
            with open(USERS_DB_FILE, "r", encoding="utf8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and "users" in raw and isinstance(raw["users"], dict):
                users_map = raw["users"]
            elif isinstance(raw, dict):
                users_map = raw
        except Exception:
            users_map = {}

    if DEFAULT_ADMIN_USERNAME not in users_map:
        pw_hash, salt_hex = _hash_password(DEFAULT_ADMIN_INITIAL_PASSWORD)
        now_str = time.strftime("%Y-%m-%d %H:%M:%S")
        users_map[DEFAULT_ADMIN_USERNAME] = {
            "username": DEFAULT_ADMIN_USERNAME,
            "display_name": "系统管理员",
            "role": "admin",
            "password_hash": pw_hash,
            "salt": salt_hex,
            "ver": 1,
            "active": True,
            "max_projects": 999,
            "created_at": now_str,
            "last_login_at": "",
        }
        _save_users_db(users_map)
    return users_map


def _save_users_db(users_map: Dict[str, Dict[str, Any]]) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    payload = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "users": users_map,
    }
    with open(USERS_DB_FILE, "w", encoding="utf8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    try:
        os.chmod(USERS_DB_FILE, 0o600)
    except Exception:
        pass


def ensure_default_admin_user() -> None:
    """服务启动时确保内置管理员账号 (admin) 已在 users.json 中就绪"""
    _load_users_db()


def _public_user_dict(rec: Dict[str, Any]) -> Dict[str, Any]:
    uname = rec.get("username", "")
    role = rec.get("role", "user")
    ws_root = WORKSPACES_DIR if role == "admin" else os.path.join(USERS_WORKSPACES_ROOT, uname)
    proj_count = 0
    if os.path.isdir(ws_root):
        try:
            for entry in os.listdir(ws_root):
                if entry.startswith(".") or entry in ("users", "tenants", "_lcsc_library"):
                    continue
                if os.path.isdir(os.path.join(ws_root, entry)):
                    proj_count += 1
        except Exception:
            pass
    virtual_ws = "virtual://workspaces" if role == "admin" else f"virtual://workspaces/users/{uname}"
    return {
        "username": uname,
        "display_name": rec.get("display_name") or uname,
        "role": role,
        "active": bool(rec.get("active", True)),
        "max_projects": int(rec.get("max_projects", 20)),
        "project_count": proj_count,
        "workspace_root": virtual_ws,
        "created_at": rec.get("created_at", ""),
        "last_login_at": rec.get("last_login_at", ""),
    }


# ==============================================================================
# 3. Token 签发、解析与请求提取
# ==============================================================================
def issue_auth_token(user_rec: Dict[str, Any], ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS) -> str:
    payload = {
        "u": user_rec["username"],
        "r": user_rec.get("role", "user"),
        "v": int(user_rec.get("ver", 1)),
        "exp": int(time.time()) + int(ttl_seconds),
    }
    body_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_get_or_create_auth_secret(), body_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{body_b64}.{_b64url_encode(sig)}"


def verify_auth_token(token: str) -> Optional[Dict[str, Any]]:
    if not token or "." not in token:
        return None
    parts = token.strip().split(".")
    if len(parts) != 2:
        return None
    body_b64, sig_b64 = parts
    try:
        expected_sig = hmac.new(_get_or_create_auth_secret(), body_b64.encode("ascii"), hashlib.sha256).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            return None
        payload = json.loads(_b64url_decode(body_b64).decode("utf-8"))
    except Exception:
        return None

    if int(payload.get("exp", 0)) < int(time.time()):
        return None

    uname = str(payload.get("u", "")).strip().lower()
    if not uname:
        return None

    users_map = _load_users_db()
    rec = users_map.get(uname)
    if not rec or not rec.get("active", True):
        return None
    if int(rec.get("ver", 1)) != int(payload.get("v", 1)):
        return None
    return _public_user_dict(rec)


def extract_user_from_request(request) -> Optional[Dict[str, Any]]:
    """依次尝试从 X-Vulcan-Token、Authorization Bearer、Cookie 或 Query 参数解析当前登录用户"""
    candidates: List[str] = []
    hdr_tok = (request.headers.get("X-Vulcan-Token") or "").strip()
    if hdr_tok:
        candidates.append(hdr_tok)

    auth_hdr = (request.headers.get("Authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        bearer_val = auth_hdr[7:].strip()
        if "." in bearer_val:
            candidates.append(bearer_val)

    cookie_tok = (request.cookies.get(AUTH_COOKIE_NAME) or "").strip()
    if cookie_tok:
        candidates.append(cookie_tok)

    q_tok = (request.query_params.get("auth_token") or "").strip()
    if q_tok:
        candidates.append(q_tok)

    for tok in candidates:
        user = verify_auth_token(tok)
        if user:
            return user
    return None


# ==============================================================================
# 4. 登录与管理员用户 CRUD 接口
# ==============================================================================
def authenticate_user(username: str, password: str) -> Dict[str, Any]:
    uname = (username or "").strip().lower()
    pw = password or ""
    if not uname or not pw:
        return {"success": False, "error": "请输入用户名和密码"}

    users_map = _load_users_db()
    rec = users_map.get(uname)
    if not rec or not _verify_password(pw, rec.get("password_hash", ""), rec.get("salt", "")):
        return {"success": False, "error": "用户名或密码错误"}

    if not rec.get("active", True):
        return {"success": False, "error": "该账号已被管理员停用，请联系管理员"}

    rec["last_login_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save_users_db(users_map)

    if rec.get("role") != "admin":
        ensure_user_workspace_initialized(uname)

    token = issue_auth_token(rec)
    return {
        "success": True,
        "token": token,
        "user": _public_user_dict(rec),
    }


def list_all_users() -> List[Dict[str, Any]]:
    users_map = _load_users_db()
    items = [_public_user_dict(rec) for rec in users_map.values()]
    items.sort(key=lambda u: (0 if u["username"] == "admin" else (1 if u["role"] == "admin" else 2), u["username"]))
    return items


def create_user_account(
    username: str,
    password: str,
    display_name: str = "",
    role: str = "user",
    max_projects: int = 20,
) -> Dict[str, Any]:
    uname = (username or "").strip().lower()
    if not USERNAME_REGEX.match(uname):
        return {
            "success": False,
            "error": "用户名格式不合法：请使用 2~32 位英文字母、数字、下划线(_)、中划线(-)或点(.)",
        }
    if uname in RESERVED_USERNAMES:
        return {"success": False, "error": f"用户名 `{uname}` 为系统保留名称，请更换其他名称"}
    if not password or len(password) < 6:
        return {"success": False, "error": "密码长度不能少于 6 位字符"}
    norm_role = "admin" if str(role).strip().lower() == "admin" else "user"

    users_map = _load_users_db()
    if uname in users_map:
        return {"success": False, "error": f"用户 `{uname}` 已存在"}

    pw_hash, salt_hex = _hash_password(password)
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    rec = {
        "username": uname,
        "display_name": (display_name or "").strip() or uname,
        "role": norm_role,
        "password_hash": pw_hash,
        "salt": salt_hex,
        "ver": 1,
        "active": True,
        "max_projects": max(1, int(max_projects or 20)),
        "created_at": now_str,
        "last_login_at": "",
    }
    users_map[uname] = rec
    _save_users_db(users_map)

    if norm_role != "admin":
        ensure_user_workspace_initialized(uname)

    return {
        "success": True,
        "message": f"已成功创建{'管理员' if norm_role == 'admin' else '普通用户'}账号：{uname}",
        "user": _public_user_dict(rec),
    }


def admin_reset_user_password(target_username: str, new_password: str) -> Dict[str, Any]:
    uname = (target_username or "").strip().lower()
    if not new_password or len(new_password) < 6:
        return {"success": False, "error": "新密码长度不能少于 6 位字符"}

    users_map = _load_users_db()
    rec = users_map.get(uname)
    if not rec:
        return {"success": False, "error": f"用户 `{uname}` 不存在"}

    pw_hash, salt_hex = _hash_password(new_password)
    rec["password_hash"] = pw_hash
    rec["salt"] = salt_hex
    rec["ver"] = int(rec.get("ver", 1)) + 1
    _save_users_db(users_map)
    return {
        "success": True,
        "message": f"已重置用户 `{uname}` 的密码（该用户旧会话已自动失效）",
        "user": _public_user_dict(rec),
    }


def change_own_password(username: str, old_password: str, new_password: str) -> Dict[str, Any]:
    uname = (username or "").strip().lower()
    if not old_password or not new_password:
        return {"success": False, "error": "请输入原密码与新密码"}
    if len(new_password) < 6:
        return {"success": False, "error": "新密码长度不能少于 6 位字符"}

    users_map = _load_users_db()
    rec = users_map.get(uname)
    if not rec:
        return {"success": False, "error": "用户不存在"}
    if not _verify_password(old_password, rec.get("password_hash", ""), rec.get("salt", "")):
        return {"success": False, "error": "原密码不正确"}

    pw_hash, salt_hex = _hash_password(new_password)
    rec["password_hash"] = pw_hash
    rec["salt"] = salt_hex
    rec["ver"] = int(rec.get("ver", 1)) + 1
    _save_users_db(users_map)

    new_tok = issue_auth_token(rec)
    return {
        "success": True,
        "token": new_tok,
        "message": "密码修改成功",
        "user": _public_user_dict(rec),
    }


def admin_toggle_user_active(target_username: str, active: Optional[bool] = None) -> Dict[str, Any]:
    uname = (target_username or "").strip().lower()
    if uname == DEFAULT_ADMIN_USERNAME:
        return {"success": False, "error": "内置主管理员账号 `admin` 不可被停用"}

    users_map = _load_users_db()
    rec = users_map.get(uname)
    if not rec:
        return {"success": False, "error": f"用户 `{uname}` 不存在"}

    new_active = (not bool(rec.get("active", True))) if active is None else bool(active)
    rec["active"] = new_active
    if not new_active:
        rec["ver"] = int(rec.get("ver", 1)) + 1
    _save_users_db(users_map)
    return {
        "success": True,
        "message": f"用户 `{uname}` 已{'启用' if new_active else '停用'}",
        "user": _public_user_dict(rec),
    }


def admin_delete_user(target_username: str, delete_workspace: bool = False) -> Dict[str, Any]:
    uname = (target_username or "").strip().lower()
    if uname == DEFAULT_ADMIN_USERNAME:
        return {"success": False, "error": "内置主管理员账号 `admin` 不可删除"}

    users_map = _load_users_db()
    if uname not in users_map:
        return {"success": False, "error": f"用户 `{uname}` 不存在"}

    del users_map[uname]
    _save_users_db(users_map)

    state_file = os.path.join(USER_STATE_DIR, f"{uname}.json")
    if os.path.isfile(state_file):
        try:
            os.remove(state_file)
        except Exception:
            pass

    if delete_workspace:
        ws_dir = os.path.join(USERS_WORKSPACES_ROOT, uname)
        if os.path.isdir(ws_dir):
            shutil.rmtree(ws_dir, ignore_errors=True)

    return {"success": True, "message": f"已删除用户 `{uname}`"}


# ==============================================================================
# 5. 普通用户独立工作空间初始化、状态存储与路径沙箱校验
# ==============================================================================
def _user_state_path(username: str) -> str:
    os.makedirs(USER_STATE_DIR, exist_ok=True)
    safe_u = re.sub(r"[^a-zA-Z0-9_.-]", "_", username.lower())
    return os.path.join(USER_STATE_DIR, f"{safe_u}.json")


def load_user_workspace_state(username: str) -> Dict[str, Any]:
    fp = _user_state_path(username)
    if os.path.isfile(fp):
        try:
            with open(fp, "r", encoding="utf8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"active_project_dir": "", "registered_dirs": []}


def save_user_workspace_state(username: str, state: Dict[str, Any]) -> None:
    fp = _user_state_path(username)
    with open(fp, "w", encoding="utf8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def ensure_user_workspace_initialized(username: str) -> str:
    """确保普通用户的独立工作空间 `workspaces/users/<username>` 已创建，并在首次进入时播种示例工程"""
    safe_u = re.sub(r"[^a-zA-Z0-9_.-]", "_", username.lower())
    user_ws = os.path.abspath(os.path.join(USERS_WORKSPACES_ROOT, safe_u))
    os.makedirs(user_ws, exist_ok=True)

    state = load_user_workspace_state(safe_u)
    if not state.get("seeded"):
        # 若用户目录下还没有任何工程，复制一份干净的 starter-env-alarm 示例工程
        existing_subdirs = [
            d for d in os.listdir(user_ws)
            if not d.startswith(".") and os.path.isdir(os.path.join(user_ws, d))
        ]
        starter_dest = os.path.join(user_ws, "starter-env-alarm")
        seed_src = os.path.join(WORKSPACES_DIR, "smart-env-alarm-01")
        if not existing_subdirs:
            if os.path.isdir(seed_src):
                shutil.copytree(
                    seed_src,
                    starter_dest,
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(".sim_build", ".copilot_snapshots", "__pycache__", "*.pyc", ".DS_Store"),
                )
                try:
                    from core.autorouter import record_desktop_kicad_sync_baseline
                    record_desktop_kicad_sync_baseline(starter_dest)
                except Exception:
                    pass
            else:
                os.makedirs(os.path.join(starter_dest, "hardware", "out"), exist_ok=True)
                os.makedirs(os.path.join(starter_dest, "firmware", "App"), exist_ok=True)
                os.makedirs(os.path.join(starter_dest, "firmware", "Drivers"), exist_ok=True)
            state["active_project_dir"] = starter_dest
            state["registered_dirs"] = [starter_dest]
        state["seeded"] = True
        save_user_workspace_state(safe_u, state)

    return user_ws


def get_effective_workspace_root(user: Optional[Dict[str, Any]] = None) -> str:
    u = user if user is not None else get_current_user_ctx()
    if u and u.get("role") != "admin":
        return ensure_user_workspace_initialized(u["username"])
    return WORKSPACES_DIR


def get_effective_active_project_dir(
    fallback_global_dir: str = "",
    user: Optional[Dict[str, Any]] = None,
) -> str:
    u = user if user is not None else get_current_user_ctx()
    if u and u.get("role") != "admin":
        ws_root = ensure_user_workspace_initialized(u["username"])
        st = load_user_workspace_state(u["username"])
        act = str(st.get("active_project_dir") or "").strip()
        if act:
            abs_act = os.path.abspath(act)
            if abs_act.startswith(ws_root + os.sep) and os.path.isdir(abs_act):
                return abs_act
        # 回退到该用户工作空间下第一个有效工程目录
        for entry in sorted(os.listdir(ws_root)):
            if entry.startswith("."):
                continue
            cand = os.path.join(ws_root, entry)
            if os.path.isdir(cand):
                st["active_project_dir"] = cand
                save_user_workspace_state(u["username"], st)
                return cand
        return ""
    return fallback_global_dir


def set_effective_active_project_dir(project_dir: str, user: Optional[Dict[str, Any]] = None) -> None:
    u = user if user is not None else get_current_user_ctx()
    if u and u.get("role") != "admin":
        ws_root = ensure_user_workspace_initialized(u["username"])
        st = load_user_workspace_state(u["username"])
        if not project_dir:
            st["active_project_dir"] = ""
        else:
            abs_p = sanitize_user_project_dir(project_dir, allow_create=False, user=u)
            st["active_project_dir"] = abs_p
            reg = [p for p in st.get("registered_dirs", []) if p != abs_p and p.startswith(ws_root + os.sep)]
            reg.insert(0, abs_p)
            st["registered_dirs"] = reg
        save_user_workspace_state(u["username"], st)
        return

    from core.config_manager import load_settings, save_settings
    settings = load_settings()
    settings.setdefault("workspace", {})["active_project_dir"] = os.path.abspath(project_dir) if project_dir else ""
    save_settings(settings)


def sanitize_user_project_dir(
    raw_dir: Optional[str],
    allow_create: bool = False,
    user: Optional[Dict[str, Any]] = None,
) -> str:
    """校验并规范化工程路径：普通用户严禁越出 `workspaces/users/<username>/`"""
    if raw_dir is None:
        return ""
    cleaned = str(raw_dir).replace("\x00", "").strip()
    if not cleaned:
        return ""

    u = user if user is not None else get_current_user_ctx()
    if cleaned.startswith("virtual://"):
        v_path = cleaned[len("virtual://"):].lstrip("/")
        if u and u.get("role") != "admin":
            user_sub = f"workspaces/users/{u['username']}/"
            if v_path.startswith(user_sub):
                cleaned = v_path[len(user_sub):]
            elif v_path == f"workspaces/users/{u['username']}":
                cleaned = ""
            elif v_path.startswith("workspaces/"):
                cleaned = v_path[len("workspaces/"):]
            else:
                cleaned = v_path
        else:
            cleaned = v_path
    if u and u.get("role") != "admin":
        ws_root = ensure_user_workspace_initialized(u["username"])
        if not os.path.isabs(cleaned):
            abs_p = os.path.abspath(os.path.join(ws_root, cleaned.lstrip("/\\")))
        else:
            abs_p = os.path.abspath(cleaned)
        if abs_p == ws_root or not abs_p.startswith(ws_root + os.sep):
            raise PermissionError("权限受限：普通用户仅允许访问个人独立工作空间内的工程目录")
        return abs_p

    expanded = os.path.expanduser(cleaned)
    if not os.path.isabs(expanded):
        abs_p = os.path.abspath(os.path.join(PLATFORM_ROOT, expanded))
    else:
        abs_p = os.path.abspath(expanded)

    forbidden_prefixes = ("/etc", "/root", "/var", "/proc", "/sys", "/dev", "/private/etc")
    if any(abs_p == prefix or abs_p.startswith(prefix + os.sep) for prefix in forbidden_prefixes):
        safe_name = os.path.basename(abs_p.rstrip("/\\")) or "default_project"
        abs_p = os.path.abspath(os.path.join(WORKSPACES_DIR, safe_name))

    return abs_p


def sanitize_user_file_path(
    raw_file_path: str,
    project_dir: Optional[str] = None,
    user: Optional[Dict[str, Any]] = None,
) -> str:
    """校验文件读取/下载/保存路径：拦截敏感认证配置，且普通用户仅可读写本人工作空间文件"""
    if not raw_file_path:
        raise PermissionError("文件路径不能为空")
    raw_file_path = str(raw_file_path).replace("\x00", "").strip()
    if not raw_file_path:
        raise PermissionError("文件路径不能为空")

    u = user if user is not None else get_current_user_ctx()
    base_dir = sanitize_user_project_dir(project_dir, user=u) if project_dir else ""
    if raw_file_path.startswith("virtual://"):
        v_rel = raw_file_path[len("virtual://"):].lstrip("/")
        if u and u.get("role") != "admin":
            ws_root = ensure_user_workspace_initialized(u["username"])
            user_sub = f"workspaces/users/{u['username']}/"
            if v_rel.startswith(user_sub):
                abs_f = os.path.abspath(os.path.join(ws_root, v_rel[len(user_sub):]))
            elif v_rel.startswith("workspaces/"):
                abs_f = os.path.abspath(os.path.join(ws_root, v_rel[len("workspaces/"):]))
            else:
                abs_f = os.path.abspath(os.path.join(ws_root, v_rel))
        else:
            abs_f = os.path.abspath(os.path.join(PLATFORM_ROOT, v_rel))
    elif os.path.isabs(raw_file_path):
        abs_f = os.path.abspath(raw_file_path)
    elif base_dir:
        cand_in_base = os.path.abspath(os.path.join(base_dir, raw_file_path))
        cand_in_hw = os.path.abspath(os.path.join(base_dir, "hardware", raw_file_path))
        abs_f = cand_in_hw if (not os.path.exists(cand_in_base) and os.path.exists(cand_in_hw)) else cand_in_base
    else:
        abs_f = os.path.abspath(raw_file_path)

    # 任何角色均禁止通过工程文件接口直接下载认证密钥库或 .env
    forbidden_files = {
        os.path.abspath(USERS_DB_FILE),
        os.path.abspath(AUTH_SECRET_FILE),
        os.path.abspath(os.path.join(PLATFORM_ROOT, ".env")),
        os.path.abspath(os.path.join(CONFIG_DIR, "settings.json")),
        os.path.abspath(os.path.join(CONFIG_DIR, "licenses.json")),
    }
    if abs_f in forbidden_files or abs_f.startswith(os.path.abspath(USER_STATE_DIR) + os.sep):
        raise PermissionError("安全策略拦截：禁止直接访问系统敏感配置文件")

    if u and u.get("role") != "admin":
        ws_root = ensure_user_workspace_initialized(u["username"])
        if not abs_f.startswith(ws_root + os.sep):
            raise PermissionError("权限受限：普通用户仅可访问本人工作空间内的工程文件")

    return abs_f
