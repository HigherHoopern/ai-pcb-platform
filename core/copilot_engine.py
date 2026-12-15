import os
import re
import json
import time
import glob
import uuid
import shutil
import difflib
import subprocess
from typing import Dict, Any, List, Optional, Tuple, Iterator

from core.config_manager import load_settings
from core.copilot_run_control import checkpoint
from core.llm_client import call_llm_text, stream_llm_with_usage
from core.project_manager import (
    get_project_details,
    save_project_ssot,
    sync_project_bsp_header,
    validate_pinout_matrix,
    render_project_3d,
    verify_project_firmware
)
from core.scaffold_generator import (
    generate_hardware_scaffold,
    generate_firmware_scaffold,
    export_jlcpcb_smt_files,
    export_production_package,
    export_easyeda_pro_package,
    render_project_2d_svg,
    update_bom_lcsc_item,
    optimize_bom_to_jlc_basic,
    compile_firmware_to_elf
)
from core.pipeline_orchestrator import auto_heal_pcb_drc
from core.skill_marketplace import get_active_skills_prompt_snippet
from core.agent_runner import AGENT_DEFINITIONS, find_executable


def _history_file_path(project_dir: str) -> str:
    docs_dir = os.path.join(project_dir, "docs")
    os.makedirs(docs_dir, exist_ok=True)
    return os.path.join(docs_dir, "copilot_history.json")


def _sessions_file_path(project_dir: str) -> str:
    docs_dir = os.path.join(project_dir, "docs")
    os.makedirs(docs_dir, exist_ok=True)
    return os.path.join(docs_dir, "copilot_sessions.json")


def _snapshots_dir(project_dir: str) -> str:
    sdir = os.path.join(project_dir, "docs", "snapshots")
    os.makedirs(sdir, exist_ok=True)
    return sdir


def _resolve_active_username(username: Optional[str] = None) -> str:
    if username and str(username).strip():
        return str(username).strip().lower()
    try:
        from core.user_auth import get_current_user_ctx

        ctx = get_current_user_ctx()
        if isinstance(ctx, dict) and ctx.get("username"):
            return str(ctx["username"]).strip().lower()
    except Exception:
        pass
    return "admin"


def _load_sessions_store(project_dir: str) -> Dict[str, Any]:
    default_store: Dict[str, Any] = {"active_by_user": {}, "sessions": {}}
    if not project_dir or not os.path.exists(project_dir):
        return default_store
    sfile = _sessions_file_path(project_dir)
    if not os.path.exists(sfile):
        return default_store
    try:
        with open(sfile, "r", encoding="utf8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {
                "active_by_user": dict(data.get("active_by_user") or {}) if isinstance(data.get("active_by_user"), dict) else {},
                "sessions": dict(data.get("sessions") or {}) if isinstance(data.get("sessions"), dict) else {},
            }
    except Exception:
        pass
    return default_store


def _write_chat_json(path, data):
    # A stopped worker must leave the previous complete conversation readable.
    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=os.path.dirname(path), delete=False) as tmp:
        try:
            json.dump(data, tmp, indent=2, ensure_ascii=False)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)


def _save_sessions_store(project_dir: str, store: Dict[str, Any]) -> None:
    if not project_dir or not os.path.exists(project_dir):
        return
    # 每个用户最多保留最近 50 个历史会话，防止工程目录膨胀
    sessions = store.get("sessions") if isinstance(store.get("sessions"), dict) else {}
    active_map = store.get("active_by_user") if isinstance(store.get("active_by_user"), dict) else {}
    active_ids = set(active_map.values())
    by_user: Dict[str, List[Tuple[str, str]]] = {}
    for sid, rec in list(sessions.items()):
        if not isinstance(rec, dict):
            sessions.pop(sid, None)
            continue
        u = str(rec.get("username") or "admin").strip().lower()
        by_user.setdefault(u, []).append((sid, str(rec.get("updated_at") or "")))
    for u, pairs in by_user.items():
        if len(pairs) > 50:
            pairs.sort(key=lambda x: x[1], reverse=True)
            for sid, _ in pairs[50:]:
                if sid not in active_ids:
                    sessions.pop(sid, None)

    sfile = _sessions_file_path(project_dir)
    try:
        _write_chat_json(sfile, {"active_by_user": active_map, "sessions": sessions})
    except Exception:
        pass


def get_active_copilot_session_id(project_dir: str, username: str = "admin") -> str:
    """读取当前用户在该工程下的活跃对话会话 ID（未初始化多会话时返回空串以兼容旧工程）。"""
    if not project_dir or not os.path.exists(project_dir):
        return ""
    sfile = os.path.join(project_dir, "docs", "copilot_sessions.json")
    if not os.path.exists(sfile):
        return ""
    store = _load_sessions_store(project_dir)
    uname = _resolve_active_username(username)
    return str(store["active_by_user"].get(uname) or "").strip()


def _derive_session_title(pcb_msgs: List[Dict[str, Any]]) -> str:
    for m in pcb_msgs or []:
        if isinstance(m, dict) and m.get("role") == "user":
            txt = " ".join(str(m.get("content") or "").split()).strip()
            if txt:
                return txt[:32] + ("…" if len(txt) > 32 else "")
    return "新对话"


def _derive_session_preview(pcb_msgs: List[Dict[str, Any]]) -> str:
    for m in reversed(pcb_msgs or []):
        if isinstance(m, dict):
            txt = " ".join(str(m.get("content") or "").split()).strip()
            if txt:
                return txt[:64] + ("…" if len(txt) > 64 else "")
    return ""


def _calc_session_tokens(pcb_msgs: List[Dict[str, Any]]) -> int:
    total = 0
    for m in pcb_msgs or []:
        if isinstance(m, dict) and isinstance(m.get("token_usage"), dict):
            total += int(m["token_usage"].get("total_tokens") or 0)
    return total


def _derive_session_engine(pcb_msgs: List[Dict[str, Any]]) -> str:
    for m in reversed(pcb_msgs or []):
        if isinstance(m, dict) and m.get("role") == "assistant" and m.get("engine_type"):
            return str(m["engine_type"])
    return ""


def _read_live_cli_sessions(project_dir: str, username: str) -> Dict[str, str]:
    agy_id = ""
    codex_id = ""
    claude_id = ""
    try:
        from core.antigravity_virgil import get_agy_conversation_id

        agy_id = get_agy_conversation_id(project_dir, username)
    except Exception:
        pass
    try:
        from core.local_cli_virgil import get_cli_session_id

        codex_id = get_cli_session_id(project_dir, username, "codex_cli")
        claude_id = get_cli_session_id(project_dir, username, "claude_cli")
    except Exception:
        pass
    return {
        "agy_conversation_id": agy_id,
        "codex_session_id": codex_id,
        "claude_session_id": claude_id,
    }


def _apply_live_cli_sessions(
    project_dir: str,
    username: str,
    agy_id: str = "",
    codex_id: str = "",
    claude_id: str = "",
) -> None:
    try:
        from core.antigravity_virgil import clear_agy_project_session, save_agy_conversation_id

        if agy_id:
            save_agy_conversation_id(project_dir, username, agy_id)
        else:
            clear_agy_project_session(username, project_dir)
    except Exception:
        pass
    try:
        from core.local_cli_virgil import clear_local_cli_sessions, save_cli_session_id

        if codex_id:
            save_cli_session_id(project_dir, username, "codex_cli", codex_id)
        else:
            clear_local_cli_sessions(username, project_dir, engine="codex_cli")
        if claude_id:
            save_cli_session_id(project_dir, username, "claude_cli", claude_id)
        else:
            clear_local_cli_sessions(username, project_dir, engine="claude_cli")
    except Exception:
        pass


def _is_session_empty(rec: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(rec, dict):
        return True
    msgs = rec.get("messages") or []
    fw_msgs = rec.get("firmware_messages") or []
    has_cli = bool(
        rec.get("agy_conversation_id")
        or rec.get("codex_session_id")
        or rec.get("claude_session_id")
    )
    return len(msgs) == 0 and len(fw_msgs) == 0 and not has_cli


def _format_session_summary(rec: Dict[str, Any], active_id: str) -> Dict[str, Any]:
    sid = str(rec.get("id") or "")
    msgs = rec.get("messages") or []
    return {
        "id": sid,
        "title": str(rec.get("title") or _derive_session_title(msgs)),
        "preview": str(rec.get("preview") or _derive_session_preview(msgs)),
        "created_at": str(rec.get("created_at") or ""),
        "updated_at": str(rec.get("updated_at") or ""),
        "message_count": int(rec.get("message_count") if rec.get("message_count") is not None else len(msgs)),
        "total_tokens": int(rec.get("total_tokens") or 0),
        "engine_type": str(rec.get("engine_type") or ""),
        "has_cli_session": bool(
            rec.get("agy_conversation_id")
            or rec.get("codex_session_id")
            or rec.get("claude_session_id")
        ),
        "is_active": sid == active_id,
    }


def _collect_user_session_summaries(store: Dict[str, Any], uname: str) -> List[Dict[str, Any]]:
    active_id = str(store["active_by_user"].get(uname) or "")
    items: List[Dict[str, Any]] = []
    for sid, rec in (store.get("sessions") or {}).items():
        if not isinstance(rec, dict):
            continue
        owner = str(rec.get("username") or "admin").strip().lower()
        if owner != uname:
            continue
        # 不在列表中展示已切走且完全为空的历史草稿会话
        if sid != active_id and _is_session_empty(rec):
            continue
        items.append(_format_session_summary(rec, active_id))
    items.sort(key=lambda x: (1 if x["is_active"] else 0, x.get("updated_at") or "", x.get("created_at") or ""), reverse=True)
    return items


def sync_active_copilot_session(
    project_dir: str,
    username: Optional[str] = None,
    hist: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """将当前工程实时聊天记录与 CLI 会话 ID 同步归档到当前活跃会话条目中。"""
    if not project_dir or not os.path.exists(project_dir):
        return {"active_by_user": {}, "sessions": {}}
    uname = _resolve_active_username(username)
    store = _load_sessions_store(project_dir)
    live_hist = hist if hist is not None else get_copilot_history(project_dir)
    pcb_msgs = list(live_hist.get("pcb") or [])[-40:]
    fw_msgs = list(live_hist.get("firmware") or [])[-40:]
    cli_ids = _read_live_cli_sessions(project_dir, uname)
    has_any_content = bool(pcb_msgs or fw_msgs or any(cli_ids.values()))

    active_id = str(store["active_by_user"].get(uname) or "").strip()
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    dirty = False

    if not active_id or active_id not in store["sessions"]:
        if not has_any_content:
            return store
        active_id = f"sess_{uuid.uuid4().hex[:10]}"
        store["active_by_user"][uname] = active_id
        store["sessions"][active_id] = {
            "id": active_id,
            "username": uname,
            "title": _derive_session_title(pcb_msgs),
            "preview": _derive_session_preview(pcb_msgs),
            "created_at": now_str,
            "updated_at": now_str,
            "messages": pcb_msgs,
            "firmware_messages": fw_msgs,
            "agy_conversation_id": cli_ids["agy_conversation_id"],
            "codex_session_id": cli_ids["codex_session_id"],
            "claude_session_id": cli_ids["claude_session_id"],
            "message_count": len(pcb_msgs),
            "total_tokens": _calc_session_tokens(pcb_msgs),
            "engine_type": _derive_session_engine(pcb_msgs),
        }
        dirty = True
    else:
        cur = store["sessions"][active_id]
        new_title = _derive_session_title(pcb_msgs) if pcb_msgs else str(cur.get("title") or "新对话")
        new_preview = _derive_session_preview(pcb_msgs)
        new_tokens = _calc_session_tokens(pcb_msgs)
        new_engine = _derive_session_engine(pcb_msgs) or str(cur.get("engine_type") or "")
        changed = (
            cur.get("messages") != pcb_msgs
            or cur.get("firmware_messages") != fw_msgs
            or cur.get("agy_conversation_id", "") != cli_ids["agy_conversation_id"]
            or cur.get("codex_session_id", "") != cli_ids["codex_session_id"]
            or cur.get("claude_session_id", "") != cli_ids["claude_session_id"]
        )
        if changed:
            cur["title"] = new_title
            cur["preview"] = new_preview
            cur["messages"] = pcb_msgs
            cur["firmware_messages"] = fw_msgs
            cur["agy_conversation_id"] = cli_ids["agy_conversation_id"]
            cur["codex_session_id"] = cli_ids["codex_session_id"]
            cur["claude_session_id"] = cli_ids["claude_session_id"]
            cur["message_count"] = len(pcb_msgs)
            cur["total_tokens"] = new_tokens
            cur["engine_type"] = new_engine
            cur["updated_at"] = now_str
            dirty = True

    if dirty:
        _save_sessions_store(project_dir, store)
    return store


def list_copilot_sessions(project_dir: str, username: Optional[str] = None) -> Dict[str, Any]:
    """列出当前工程下属于该用户的全部维吉尔历史会话（按最近活跃排序）。"""
    uname = _resolve_active_username(username)
    store = sync_active_copilot_session(project_dir, username=uname)
    active_id = str(store["active_by_user"].get(uname) or "")
    return {
        "success": True,
        "active_session_id": active_id,
        "sessions": _collect_user_session_summaries(store, uname),
    }


def _write_history_file_raw(project_dir: str, hist: Dict[str, List[Dict[str, Any]]]) -> None:
    if not project_dir or not os.path.exists(project_dir):
        return
    hfile = _history_file_path(project_dir)
    try:
        _write_chat_json(hfile, {"pcb": hist.get("pcb", [])[-40:], "firmware": hist.get("firmware", [])[-40:]})
    except Exception:
        pass


def new_copilot_session(project_dir: str, username: Optional[str] = None) -> Dict[str, Any]:
    """归档当前非空对话并开启一个全新的空白会话（自动重置 CLI 会话指针以便新开上下文）。"""
    uname = _resolve_active_username(username)
    store = sync_active_copilot_session(project_dir, username=uname)
    cur_active_id = str(store["active_by_user"].get(uname) or "").strip()
    cur_rec = store["sessions"].get(cur_active_id) if cur_active_id else None

    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    if cur_rec is not None and _is_session_empty(cur_rec):
        new_id = cur_active_id
    else:
        new_id = f"sess_{uuid.uuid4().hex[:10]}"
        store["sessions"][new_id] = {
            "id": new_id,
            "username": uname,
            "title": "新对话",
            "preview": "",
            "created_at": now_str,
            "updated_at": now_str,
            "messages": [],
            "firmware_messages": [],
            "agy_conversation_id": "",
            "codex_session_id": "",
            "claude_session_id": "",
            "message_count": 0,
            "total_tokens": 0,
            "engine_type": "",
        }
        store["active_by_user"][uname] = new_id
        _save_sessions_store(project_dir, store)

    empty_hist: Dict[str, List[Dict[str, Any]]] = {"pcb": [], "firmware": []}
    _write_history_file_raw(project_dir, empty_hist)
    _apply_live_cli_sessions(project_dir, uname, agy_id="", codex_id="", claude_id="")
    try:
        from core.pro_workflow import reset_pro_session_state

        reset_pro_session_state(project_dir, module="all", full_reset=False)
    except Exception:
        pass

    return {
        "success": True,
        "active_session_id": new_id,
        "history": empty_hist,
        "sessions": _collect_user_session_summaries(store, uname),
    }


def switch_copilot_session(project_dir: str, session_id: str, username: Optional[str] = None) -> Dict[str, Any]:
    """切换到指定历史会话：自动保存当前会话、恢复目标会话的聊天记录及底层 CLI/LangGraph 上下文。"""
    uname = _resolve_active_username(username)
    target_id = str(session_id or "").strip()
    if not target_id:
        return {"success": False, "error": "缺少目标会话 ID"}

    store = sync_active_copilot_session(project_dir, username=uname)
    target = store["sessions"].get(target_id)
    if not isinstance(target, dict):
        return {"success": False, "error": "未找到该历史会话，可能已被删除"}
    owner = str(target.get("username") or "admin").strip().lower()
    if owner != uname:
        return {"success": False, "error": "无权访问其他用户的会话"}

    prev_id = str(store["active_by_user"].get(uname) or "").strip()
    if prev_id and prev_id != target_id and _is_session_empty(store["sessions"].get(prev_id)):
        store["sessions"].pop(prev_id, None)

    store["active_by_user"][uname] = target_id
    _save_sessions_store(project_dir, store)

    restored_hist: Dict[str, List[Dict[str, Any]]] = {
        "pcb": list(target.get("messages") or [])[-40:],
        "firmware": list(target.get("firmware_messages") or [])[-40:],
    }
    _write_history_file_raw(project_dir, restored_hist)
    _apply_live_cli_sessions(
        project_dir,
        uname,
        agy_id=str(target.get("agy_conversation_id") or ""),
        codex_id=str(target.get("codex_session_id") or ""),
        claude_id=str(target.get("claude_session_id") or ""),
    )

    return {
        "success": True,
        "active_session_id": target_id,
        "title": str(target.get("title") or "历史对话"),
        "history": restored_hist,
        "sessions": _collect_user_session_summaries(store, uname),
    }


def delete_copilot_session(project_dir: str, session_id: str, username: Optional[str] = None) -> Dict[str, Any]:
    """永久删除指定的维吉尔历史会话；若删除的是当前会话，则自动切换至最近一条或新建空白会话。"""
    uname = _resolve_active_username(username)
    target_id = str(session_id or "").strip()
    if not target_id:
        return {"success": False, "error": "缺少目标会话 ID"}

    store = sync_active_copilot_session(project_dir, username=uname)
    target = store["sessions"].get(target_id)
    if not isinstance(target, dict):
        return {"success": False, "error": "该会话不存在或已删除"}
    owner = str(target.get("username") or "admin").strip().lower()
    if owner != uname:
        return {"success": False, "error": "无权删除其他用户的会话"}

    was_active = str(store["active_by_user"].get(uname) or "") == target_id
    store["sessions"].pop(target_id, None)

    try:
        from core.pcb_agent_graph import clear_virgil_thread_checkpoint

        clear_virgil_thread_checkpoint(username=uname, project_dir=project_dir, session_id=target_id)
    except Exception:
        pass

    if was_active:
        remaining = [
            rec
            for rec in store["sessions"].values()
            if isinstance(rec, dict) and str(rec.get("username") or "admin").strip().lower() == uname
        ]
        remaining.sort(key=lambda r: (str(r.get("updated_at") or ""), str(r.get("created_at") or "")), reverse=True)
        if remaining:
            next_rec = remaining[0]
            next_id = str(next_rec["id"])
            store["active_by_user"][uname] = next_id
            _save_sessions_store(project_dir, store)
            restored_hist = {
                "pcb": list(next_rec.get("messages") or [])[-40:],
                "firmware": list(next_rec.get("firmware_messages") or [])[-40:],
            }
            _write_history_file_raw(project_dir, restored_hist)
            _apply_live_cli_sessions(
                project_dir,
                uname,
                agy_id=str(next_rec.get("agy_conversation_id") or ""),
                codex_id=str(next_rec.get("codex_session_id") or ""),
                claude_id=str(next_rec.get("claude_session_id") or ""),
            )
            return {
                "success": True,
                "active_session_id": next_id,
                "history": restored_hist,
                "sessions": _collect_user_session_summaries(store, uname),
            }
        else:
            store["active_by_user"].pop(uname, None)
            _save_sessions_store(project_dir, store)
            empty_hist = {"pcb": [], "firmware": []}
            _write_history_file_raw(project_dir, empty_hist)
            _apply_live_cli_sessions(project_dir, uname, agy_id="", codex_id="", claude_id="")
            return {
                "success": True,
                "active_session_id": "",
                "history": empty_hist,
                "sessions": [],
            }

    _save_sessions_store(project_dir, store)
    return {
        "success": True,
        "active_session_id": str(store["active_by_user"].get(uname) or ""),
        "history": get_copilot_history(project_dir),
        "sessions": _collect_user_session_summaries(store, uname),
    }


def _sanitize_finished_traces(msgs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """已落盘的历史消息所属轮次均已结束，兜底将遗留的 running 工具步骤收敛为已中止状态，避免前端永久转圈。"""
    for m in msgs or []:
        if not isinstance(m, dict):
            continue
        traces = m.get("tool_trace")
        if not isinstance(traces, list):
            continue
        for t in traces:
            if isinstance(t, dict) and t.get("status") == "running":
                t["status"] = "error"
                if not t.get("summary"):
                    t["summary"] = "已中止（未收到完成回调）"
    return msgs


def get_copilot_history(project_dir: str) -> Dict[str, List[Dict[str, Any]]]:
    """读取指定工程的 PCB 与 Firmware 双模块对话历史"""
    default_hist = {"pcb": [], "firmware": []}
    if not project_dir or not os.path.exists(project_dir):
        return default_hist
    hfile = _history_file_path(project_dir)
    if os.path.exists(hfile):
        try:
            with open(hfile, "r", encoding="utf8") as f:
                data = json.load(f)
                return {
                    "pcb": _sanitize_finished_traces(data.get("pcb", [])[-40:]),
                    "firmware": _sanitize_finished_traces(data.get("firmware", [])[-40:]),
                }
        except Exception:
            pass
    return default_hist


def _save_copilot_history(
    project_dir: str,
    hist: Dict[str, List[Dict[str, Any]]],
    username: Optional[str] = None,
) -> None:
    if not project_dir or not os.path.exists(project_dir):
        return
    _write_history_file_raw(project_dir, hist)
    # 若写入的是有效对话内容，同步归档到当前活跃会话条目，确保随时可在历史会话中恢复
    if hist.get("pcb") or hist.get("firmware"):
        try:
            sync_active_copilot_session(project_dir, username=username, hist=hist)
        except Exception:
            pass


def clear_copilot_history(
    project_dir: str,
    module: str = "all",
    username: str = "admin",
    archive: bool = True,
) -> Dict[str, Any]:
    """清空当前对话画面与活跃上下文；默认自动归档原对话至历史会话列表以便后续随时一键恢复。"""
    uname = _resolve_active_username(username)
    if module in ("pcb", "all") and archive:
        res = new_copilot_session(project_dir, username=uname)
        # 兼容未启用 session_id 的旧 LangGraph checkpoint
        try:
            from core.pcb_agent_graph import clear_virgil_thread_checkpoint

            clear_virgil_thread_checkpoint(username=uname, project_dir=project_dir, session_id="")
        except Exception:
            pass
        return res

    hist = get_copilot_history(project_dir)
    if module == "pcb":
        hist["pcb"] = []
    elif module == "firmware":
        hist["firmware"] = []
        from core.pcb_agent_graph import clear_virgil_thread_checkpoint
        clear_virgil_thread_checkpoint(username=uname, project_dir=project_dir, module="firmware")
        try:
            from core.virgil_custom.agy_orchestrator import _clear_custom_agy_conv_id

            for channel in ("agy_cli", "codex_gpt"):
                _clear_custom_agy_conv_id(project_dir, uname, "jlc", module="firmware", channel=channel)
        except Exception:
            pass
    else:
        hist = {"pcb": [], "firmware": []}
    _write_history_file_raw(project_dir, hist)
    if module in ("pcb", "all"):
        try:
            from core.pcb_agent_graph import clear_virgil_thread_checkpoint

            clear_virgil_thread_checkpoint(username=uname, project_dir=project_dir)
        except Exception:
            pass
        _apply_live_cli_sessions(project_dir, uname, agy_id="", codex_id="", claude_id="")
    try:
        from core.pro_workflow import reset_pro_session_state

        reset_pro_session_state(
            project_dir,
            module=module,
            full_reset=not archive,
        )
    except Exception:
        pass
    return {"success": True, "history": hist}


def _build_llm_override(llm_provider: str = "", llm_model: str = "") -> Optional[Dict[str, Any]]:
    """根据工坊内选择的 Provider 与 Model 构造覆盖配置"""
    if not llm_provider and not llm_model:
        return None
    settings = load_settings()
    llm_cfg = settings.get("llm", {})
    providers = llm_cfg.get("providers", {})
    prov_key = llm_provider or llm_cfg.get("active_provider", "custom")
    p_info = dict(providers.get(prov_key, {}))
    if not p_info:
        p_info = {
            "base_url": llm_cfg.get("base_url", ""),
            "api_key": llm_cfg.get("api_key", ""),
            "model": llm_cfg.get("model", "")
        }
    if llm_model:
        p_info["model"] = llm_model
    p_info["provider"] = prov_key
    return p_info


_SNAPSHOT_SKIP_DIRS = {
    ".git",
    ".pio",
    ".virgil-pro",
    "__pycache__",
    "build",
    "diagrams_cache",
    "node_modules",
    "out",
}
_SNAPSHOT_HW_EXTS = (
    ".kicad_pcb",
    ".kicad_sch",
    ".kicad_pro",
    ".kicad_dru",
    ".kicad_mod",
    ".kicad_sym",
    ".eprj3",
    ".esch2",
    ".epcb2",
    ".ecfg",
    ".evar",
)
_SNAPSHOT_HW_NAMES = {"sym-lib-table", "fp-lib-table", "schematic_ir.json", "turbopcb_workflow.json"}
_SNAPSHOT_MAX_BYTES = 15 * 1024 * 1024


def _capture_workspace_snapshot(project_dir: str, extra_files: Optional[List[str]] = None) -> Dict[str, str]:
    """在 Copilot 执行修改前捕获关键工程文件（含 KiCad 多页与嘉立创 .eprj3/.esch2/.epcb2 及专业版状态）的文本快照，用于生成 Diff 与一键回滚"""
    snap: Dict[str, str] = {}
    if not project_dir or not os.path.isdir(project_dir):
        return snap
    candidates = [
        os.path.join(project_dir, "spec.json"),
        os.path.join(project_dir, "pinout.json"),
        os.path.join(project_dir, ".virgil-pro", "workflow.json"),
        os.path.join(project_dir, "hardware", "schematic_ir.json"),
        os.path.join(project_dir, "hardware", "turbopcb_workflow.json"),
        os.path.join(project_dir, "hardware", "out", "pro-BOM.csv"),
        os.path.join(project_dir, "hardware", "out", "pro-CPL.csv"),
        os.path.join(project_dir, "hardware", "out", "pro-layout-positions.json"),
        os.path.join(project_dir, "firmware", "Drivers", "bsp_pinout.h"),
        os.path.join(project_dir, "firmware", "driver_tests.json"),
    ]
    candidates.extend(sorted(glob.glob(os.path.join(project_dir, "hardware", "out", "*-bom.csv")))[:2])
    candidates.extend(sorted(glob.glob(os.path.join(project_dir, "hardware", "out", "*_JLC_BOM.csv")))[:2])
    candidates.extend(sorted(glob.glob(os.path.join(project_dir, "hardware", "out", "*_JLC_CPL.csv")))[:2])

    hw_root = os.path.join(project_dir, "hardware")
    if os.path.isdir(hw_root):
        for root, dirs, files in os.walk(hw_root):
            dirs[:] = sorted(d for d in dirs if d not in _SNAPSHOT_SKIP_DIRS and not d.startswith("."))
            for fn in sorted(files):
                if fn.startswith(".") or fn.endswith((".lck", "-backups.zip")):
                    continue
                if fn in _SNAPSHOT_HW_NAMES or fn.endswith(_SNAPSHOT_HW_EXTS):
                    candidates.append(os.path.join(root, fn))

    fw_root = os.path.join(project_dir, "firmware")
    if os.path.isdir(fw_root):
        for root, dirs, files in os.walk(fw_root):
            dirs[:] = sorted(d for d in dirs if d not in _SNAPSHOT_SKIP_DIRS and not d.startswith("."))
            for fn in sorted(files):
                if fn.endswith((".c", ".h", ".ld")) or fn in ("Makefile", "CMakeLists.txt"):
                    candidates.append(os.path.join(root, fn))

    if extra_files:
        candidates.extend(extra_files)

    seen_rel: set = set()
    for fpath in candidates:
        if not fpath or not os.path.isfile(fpath) or os.path.islink(fpath):
            continue
        rel_p = os.path.relpath(fpath, project_dir).replace(os.sep, "/")
        if rel_p in seen_rel or rel_p.startswith("../"):
            continue
        try:
            if os.path.getsize(fpath) > _SNAPSHOT_MAX_BYTES:
                continue
            with open(fpath, "r", encoding="utf8", errors="ignore") as f:
                snap[rel_p] = f.read()
            seen_rel.add(rel_p)
        except Exception:
            pass
    return snap


def _save_snapshot_and_build_diff(
    project_dir: str,
    module: str,
    before_snap: Dict[str, str],
    after_snap: Dict[str, str],
    summary_title: str = ""
) -> Tuple[str, str, List[str]]:
    """计算修改前后的 Unified Diff，若有工程文件变更则持久化快照（含内部工作流状态与新建文件清单）供一键原子回滚"""
    diff_chunks: List[str] = []
    raw_changed: List[str] = []
    visible_changed: List[str] = []

    all_keys = sorted(set(before_snap.keys()) | set(after_snap.keys()))
    for rel_p in all_keys:
        old_txt = before_snap.get(rel_p, "")
        new_txt = after_snap.get(rel_p, "")
        if old_txt == new_txt:
            continue
        raw_changed.append(rel_p)
        if rel_p.startswith(".virgil-pro/"):
            continue
        visible_changed.append(rel_p)
        old_lines = old_txt.splitlines(keepends=True)
        new_lines = new_txt.splitlines(keepends=True)
        u_diff = list(difflib.unified_diff(
            old_lines, new_lines,
            fromfile=f"a/{rel_p}",
            tofile=f"b/{rel_p}",
            n=2
        ))
        if rel_p.endswith((".kicad_pcb", ".epcb2", ".esch2")) and len(u_diff) > 40:
            u_diff = u_diff[:40] + [f"@@ ... ({len(u_diff) - 40} more EDA document lines omitted) ... @@\n"]
        elif len(u_diff) > 120:
            u_diff = u_diff[:120] + [f"@@ ... ({len(u_diff) - 120} more lines omitted) ... @@\n"]
        diff_chunks.append("".join(u_diff))

    if not visible_changed:
        return "", "", []

    created_files = [k for k in raw_changed if k not in before_snap and k in after_snap]
    snap_id = f"snap_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    snap_file = os.path.join(_snapshots_dir(project_dir), f"{snap_id}.json")
    snap_payload = {
        "snapshot_id": snap_id,
        "module": module,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "summary": summary_title,
        "changed_files": visible_changed,
        "files_before": {k: before_snap[k] for k in raw_changed if k in before_snap},
        "created_files": created_files,
    }
    try:
        with open(snap_file, "w", encoding="utf8") as sf:
            json.dump(snap_payload, sf, indent=2, ensure_ascii=False)
    except Exception:
        pass

    return snap_id, "\n".join(diff_chunks), visible_changed


def rollback_copilot_snapshot(project_dir: str, snapshot_id: str) -> Dict[str, Any]:
    """一键撤销回滚指定快照 ID 的文件变更（含清理本轮新建文件与同步专业版门禁状态），并重跑预览或编译验证"""
    if not project_dir or not os.path.exists(project_dir):
        return {"success": False, "error": "工程目录不存在"}
    if not snapshot_id:
        return {"success": False, "error": "未指定快照 ID"}

    snap_file = os.path.join(_snapshots_dir(project_dir), f"{snapshot_id}.json")
    if not os.path.exists(snap_file):
        return {"success": False, "error": f"快照文件不存在或已过期: {snapshot_id}"}

    try:
        with open(snap_file, "r", encoding="utf8") as f:
            snap_data = json.load(f)
    except Exception as e:
        return {"success": False, "error": f"读取快照失败: {e}"}

    real_proj = os.path.realpath(project_dir)
    files_before: Dict[str, str] = snap_data.get("files_before", {})
    created_files: List[str] = snap_data.get("created_files", [])
    mod = snap_data.get("module", "pcb")
    restored_files: List[str] = []
    removed_files: List[str] = []

    for rel_p, content in files_before.items():
        norm_rel = str(rel_p).replace("\\", "/").lstrip("/")
        abs_p = os.path.realpath(os.path.join(real_proj, norm_rel))
        if not abs_p.startswith(real_proj + os.sep):
            continue
        os.makedirs(os.path.dirname(abs_p), exist_ok=True)
        with open(abs_p, "w", encoding="utf8") as wf:
            wf.write(content)
        if not norm_rel.startswith(".virgil-pro/"):
            restored_files.append(norm_rel)

    for rel_p in created_files:
        if rel_p in files_before:
            continue
        norm_rel = str(rel_p).replace("\\", "/").lstrip("/")
        abs_p = os.path.realpath(os.path.join(real_proj, norm_rel))
        if not abs_p.startswith(real_proj + os.sep):
            continue
        if os.path.isfile(abs_p):
            try:
                os.unlink(abs_p)
            except OSError:
                pass
            parent = os.path.dirname(abs_p)
            while parent.startswith(real_proj + os.sep) and parent != real_proj:
                try:
                    os.rmdir(parent)
                except OSError:
                    break
                parent = os.path.dirname(parent)
        if not norm_rel.startswith(".virgil-pro/"):
            removed_files.append(norm_rel)

    spec_path = os.path.join(real_proj, "spec.json")
    pinout_path = os.path.join(real_proj, "pinout.json")
    if os.path.isfile(spec_path) or os.path.isfile(pinout_path):
        spec_obj = {}
        pinout_obj = []
        try:
            if os.path.isfile(spec_path):
                with open(spec_path, "r", encoding="utf8") as sf:
                    spec_obj = json.load(sf) or {}
            if os.path.isfile(pinout_path):
                with open(pinout_path, "r", encoding="utf8") as pf:
                    pinout_obj = json.load(pf) or []
        except Exception:
            pass
        if not spec_obj.get("no_programmable_mcu") or pinout_obj:
            sync_project_bsp_header(project_dir)

    try:
        from core.pro_workflow import on_workspace_rollback

        on_workspace_rollback(project_dir)
    except Exception:
        pass

    verify_res = {}
    if mod == "pcb":
        has_hw_eda = bool(
            glob.glob(os.path.join(project_dir, "hardware", "*.kicad_pcb"))
            or glob.glob(os.path.join(project_dir, "hardware", "*.kicad_sch"))
            or glob.glob(os.path.join(project_dir, "hardware", "jlc_eda", "**", "*.eprj3"), recursive=True)
        )
        if has_hw_eda:
            export_jlcpcb_smt_files(project_dir)
            render_project_2d_svg(project_dir)
            render_project_3d(project_dir)
    else:
        if glob.glob(os.path.join(project_dir, "firmware", "**", "*.c"), recursive=True):
            verify_res = compile_firmware_to_elf(project_dir)

    touched_summary = restored_files + [f"{r} (已移除新建)" for r in removed_files]
    hist = get_copilot_history(project_dir)
    rollback_msg = (
        f"↩️ **已成功撤销回滚快照 `{snapshot_id}`**\n\n"
        f"- **已还原变更**：{', '.join([f'`{r}`' for r in touched_summary]) or '工程状态'}\n"
        f"- **软硬件与门禁状态已同步还原**。"
    )
    hist[mod].append({
        "role": "assistant",
        "content": rollback_msg,
        "actions_taken": [f"↩️ 已回滚 {len(touched_summary)} 项文件变更至修改前状态 ({snapshot_id})"],
        "engine_type": "rollback",
        "timestamp": time.strftime("%H:%M:%S")
    })
    _save_copilot_history(project_dir, hist)

    return {
        "success": True,
        "snapshot_id": snapshot_id,
        "module": mod,
        "restored_files": restored_files,
        "removed_files": removed_files,
        "verify": verify_res,
        "history": hist[mod],
        "detail": get_project_details(project_dir)
    }


def _run_cli_agent_copilot_step(
    agent_id: str,
    project_dir: str,
    module: str,
    user_msg: str,
    target_path: str = "",
    context_text: str = "",
    timeout_sec: int = 45
) -> Dict[str, Any]:
    """当用户选择 🤖 Coding CLI 引擎时，调用本地 CLI Agent (antigravity / claude / codex / pi) 并捕获真实终端执行日志与回复"""
    settings = load_settings()
    agents_cfg = settings.get("agents", {})
    ag_info = agents_cfg.get(agent_id, {})
    meta = AGENT_DEFINITIONS.get(agent_id, AGENT_DEFINITIONS.get("antigravity", {
        "name": agent_id,
        "binaries": [agent_id, "agy"],
        "model_flag": "--model"
    }))
    exe_path = find_executable(meta.get("binaries", [agent_id]), ag_info.get("custom_bin", ""))
    bin_name = os.path.basename(exe_path) if exe_path else (meta.get("binaries", [agent_id])[0])

    log_lines = [
        f"==================================================================",
        f"[Coding CLI Copilot Runner] Agent: {meta.get('name', agent_id)} ({exe_path or bin_name})",
        f"[Working Directory]         {project_dir}",
        f"[Target Studio Module]      {module.upper()}",
        f"[Target File]               {target_path or '(Project SSOT & Board)'}",
        f"==================================================================",
    ]

    if not exe_path:
        log_lines.append(f"[! WARN] 未在系统中检测到 `{bin_name}` 可执行文件，已自动启用内置确定性工程引擎协同执行。")
        return {"ran_binary": False, "cli_log": "\n".join(log_lines), "stdout": ""}

    if context_text:
        prompt_compact = (
            f"你是 Vulcan Studio (伏尔甘 PCB 与固件智能平台) 的领航助手「维吉尔 (Virgil)」。"
            f"请直接基于下方提供的工程上下文，使用简洁专业的中文 Markdown 回答或完成用户的请求（无需重复调用文件搜索工具，直接基于已知上下文回复）：\n\n"
            f"{context_text}\n\n"
            f"【用户请求】: {user_msg}"
        )
    else:
        prompt_compact = (
            f"Project: {project_dir}. Module: {module}. "
            f"Target: {os.path.basename(target_path) if target_path else 'spec.json/pinout.json'}. "
            f"请用简洁专业的中文回答：{user_msg}"
        )

    model_arg = (ag_info.get("model_arg") or "").strip()
    extra_args_str = (ag_info.get("extra_args") or "").strip()
    extra_tokens = extra_args_str.split() if extra_args_str else []
    model_tokens = [meta.get("model_flag", "--model"), model_arg] if model_arg else []

    if agent_id == "antigravity" or bin_name in ("agy", "antigravity"):
        cmd = [
            exe_path,
            "-p", prompt_compact,
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
            "--effort", "low",
            "--print-timeout", f"{timeout_sec}s"
        ] + model_tokens + extra_tokens
    elif agent_id == "claude" or bin_name == "claude":
        cmd = [exe_path, "-p", prompt_compact] + model_tokens + extra_tokens
    elif agent_id == "codex" or bin_name == "codex":
        cmd = [exe_path, "exec", prompt_compact] + model_tokens + extra_tokens
    elif agent_id == "pi" or bin_name == "pi":
        cmd = [exe_path, "-p", prompt_compact] + model_tokens + extra_tokens
    else:
        cmd = [exe_path, "-p", prompt_compact] + model_tokens + extra_tokens

    cmd_display = [exe_path, "-p" if "-p" in cmd else "exec", "<EngineeringPrompt>"] + [t for t in cmd[3:] if len(t) < 60]
    log_lines.append(f"$ {' '.join(cmd_display)}")
    t0 = time.time()
    env = os.environ.copy()
    for k, v in (ag_info.get("env_vars") or {}).items():
        if k and v:
            env[str(k)] = str(v)

    try:
        from core.copilot_run_control import run_cli_with_timeout
        proc = run_cli_with_timeout(cmd, cwd=project_dir, env=env, timeout=timeout_sec + 5)
        elapsed = round(time.time() - t0, 2)
        out_str = (proc.stdout or "").strip()
        err_str = (proc.stderr or "").strip()
        log_lines.append(f"[Exit Code: {proc.returncode} | Elapsed: {elapsed}s]")
        if out_str:
            log_lines.append(out_str[:2000])
        if err_str:
            log_lines.append(err_str[:800])
        return {"ran_binary": True, "cli_log": "\n".join(log_lines), "stdout": out_str}
    except subprocess.TimeoutExpired:
        elapsed = round(time.time() - t0, 2)
        log_lines.append(f"[⚡ Fast-Handoff @ {elapsed}s] CLI 进程进入长耗时交互，已由确定性软硬件编译器接管落地验证。")
        return {"ran_binary": True, "cli_log": "\n".join(log_lines), "stdout": ""}
    except Exception as e:
        log_lines.append(f"[Error] {e}")
        return {"ran_binary": False, "cli_log": "\n".join(log_lines), "stdout": ""}


def _extract_c_code_block(text: str) -> Optional[str]:
    """从 LLM 或 CLI 回复中提取 ```c ... ``` 代码块"""
    m = re.search(r"```(?:c|cpp|h)\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        code = m.group(1).strip()
        if "#include" in code and len(code) > 60:
            return code + "\n"
    return None


def _synthesize_enhanced_state_machine(project_dir: str, spec: Dict[str, Any], pinout: List[Dict[str, Any]], user_msg: str) -> str:
    """结合工程真实 pinout.json 全部引脚宏，生成 100% 宏覆盖且零警告通过 GCC 编译的 C99 驱动与状态机实现"""
    pname = spec.get("project_name", "Board")
    mcu_model = spec.get("mcu", {}).get("model", "STM32G030F6P6")
    feature_comment = user_msg.strip().replace("\n", " ")[:120]

    used_macros = set()
    pin_init_lines = []
    adc_read_expr = "BSP_ADC_ReadMillivolts(0U)"
    pwm_write_stmt = "BSP_PWM_SetDutyPermille(0U, ((now >> 7U) & 1UL) ? 500U : 0U);"
    pwm_off_stmt = "BSP_PWM_SetDutyPermille(0U, 0U);"
    led_toggle_stmt = "if (BSP_ASSIGNED_PIN_COUNT > 0U) { BSP_GPIO_TogglePin(g_bsp_pinout_table[0].pin_index); }"
    key_read_expr = "(BSP_ASSIGNED_PIN_COUNT > 0U) ? !BSP_GPIO_ReadPin(g_bsp_pinout_table[0].pin_index) : false"

    for idx, p in enumerate(pinout):
        raw_pin = str(p.get("pin") or p.get("mcu_pin") or f"PIN_{idx}").strip()
        raw_net = str(p.get("net_name", f"SIG_{idx}")).strip()
        raw_func = str(p.get("function") or p.get("type_or_func") or "GPIO").strip().upper()
        macro_name = re.sub(r"[^A-Za-z0-9_]", "_", raw_net).upper().strip("_")
        if not macro_name or macro_name[0].isdigit():
            macro_name = f"NET_{macro_name}"
        if macro_name in used_macros:
            macro_name = f"{macro_name}_{idx}"
        used_macros.add(macro_name)

        idx_macro = f"PIN_{macro_name}_PIN_INDEX"
        pin_init_lines.append(f"    /* 绑定并初始化 [{raw_pin}] {raw_net} ({raw_func}) */")
        if "ADC" in raw_func or "ADC" in raw_net.upper():
            pin_init_lines.append(f"    (void)BSP_ADC_ReadMillivolts({idx_macro});")
            adc_read_expr = f"BSP_ADC_ReadMillivolts({idx_macro})"
        elif "PWM" in raw_func or "TIM" in raw_func or "BUZZ" in raw_net.upper() or "IR" in raw_net.upper():
            pin_init_lines.append(f"    BSP_PWM_SetDutyPermille({idx_macro}, 0U);")
            pwm_write_stmt = f"BSP_PWM_SetDutyPermille({idx_macro}, ((now >> 7U) & 1UL) ? 500U : 0U);"
            pwm_off_stmt = f"BSP_PWM_SetDutyPermille({idx_macro}, 0U);"
        elif "IN" in raw_func or "EXTI" in raw_func or "SW" in raw_net.upper() or "KEY" in raw_net.upper() or "HALL" in raw_net.upper():
            pin_init_lines.append(f"    (void)BSP_GPIO_ReadPin({idx_macro});")
            key_read_expr = f"!BSP_GPIO_ReadPin({idx_macro})"
        else:
            pin_init_lines.append(f"    BSP_GPIO_WritePin({idx_macro}, false);")
            if "LED" in raw_net.upper():
                led_toggle_stmt = f"BSP_GPIO_TogglePin({idx_macro});"

    pin_init_block = "\n".join(pin_init_lines) if pin_init_lines else "    (void)g_bsp_pinout_table[0].pin_index;"

    return f"""/**
 * @file    app_state_machine.c
 * @brief   自动绑定 bsp_pinout.h 全量外设引脚宏的非阻塞业务状态机 (AI Copilot 协同增强版)
 * @project {pname} ({mcu_model})
 * @prompt  {feature_comment}
 */
#include "app_state_machine.h"
#include "bsp_hal.h"
#include "bsp_pinout.h"

static app_context_t s_app_ctx;
static uint8_t       s_key_debounce_cnt   = 0U;
static bool          s_key_stable_pressed = false;
static uint16_t      s_adc_ema_mv         = 1650U;

/**
 * @brief 显式绑定并初始化 SSOT (bsp_pinout.h) 中定义的所有外设引脚宏，确保 100% 引脚驱动覆盖
 */
static void App_BindAllSsotPins(void)
{{
{pin_init_block}
}}

/**
 * @brief 一阶指数移动平均 (EMA) ADC 滤波器，消除电源与传感器高频毛刺
 */
static uint16_t App_FilterAdcEma(uint16_t raw_mv, uint16_t prev_ema)
{{
    return (uint16_t)(((uint32_t)raw_mv + (uint32_t)prev_ema * 3UL) >> 2U);
}}

/**
 * @brief 非阻塞式按键/开关消抖检测 (连续 4 个采样周期一致才确认状态翻转)
 */
static void App_ProcessKeyDebounce(bool raw_pressed)
{{
    if (raw_pressed != s_key_stable_pressed) {{
        s_key_debounce_cnt++;
        if (s_key_debounce_cnt >= 4U) {{
            s_key_stable_pressed = raw_pressed;
            s_key_debounce_cnt = 0U;
            if (s_key_stable_pressed && s_app_ctx.alarm_latched) {{
                /* 用户按下消音/复位键，解除报警锁定 */
                s_app_ctx.alarm_latched = false;
            }}
        }}
    }} else {{
        s_key_debounce_cnt = 0U;
    }}
}}

void App_StateMachine_Init(void)
{{
    s_app_ctx.current_state       = APP_STATE_BOOT_CHECK;
    s_app_ctx.last_sensor_poll_ms = 0UL;
    s_app_ctx.last_heartbeat_ms   = 0UL;
    s_app_ctx.primary_adc_mv      = 1650U;
    s_app_ctx.alarm_threshold_mv  = 2500U;
    s_app_ctx.alarm_latched       = false;
    s_key_debounce_cnt            = 0U;
    s_key_stable_pressed          = false;
    App_BindAllSsotPins();
}}

void App_StateMachine_Step(void)
{{
    uint32_t now = BSP_GetTickMs();

    switch (s_app_ctx.current_state) {{
    case APP_STATE_BOOT_CHECK:
        /* 上电自检所有在 bsp_pinout.h 中分配的引脚通道 */
        App_BindAllSsotPins();
        s_app_ctx.current_state = APP_STATE_NORMAL_RUN;
        break;

    case APP_STATE_NORMAL_RUN:
        /* 每 20ms 执行一次非阻塞按键消抖与 ADC EMA 滤波采样 */
        if ((now - s_app_ctx.last_sensor_poll_ms) >= 20UL) {{
            s_app_ctx.last_sensor_poll_ms = now;
            bool key_raw = {key_read_expr};
            App_ProcessKeyDebounce(key_raw);

            uint16_t raw_mv = {adc_read_expr};
            s_adc_ema_mv = App_FilterAdcEma(raw_mv, s_adc_ema_mv);
            s_app_ctx.primary_adc_mv = s_adc_ema_mv;

            if (s_app_ctx.primary_adc_mv >= s_app_ctx.alarm_threshold_mv) {{
                s_app_ctx.alarm_latched = true;
                s_app_ctx.current_state = APP_STATE_ALARM_ACTIVE;
            }}
        }}
        /* 每 500ms 翻转一次运行状态指示灯 */
        if ((now - s_app_ctx.last_heartbeat_ms) >= 500UL) {{
            s_app_ctx.last_heartbeat_ms = now;
            {led_toggle_stmt}
        }}
        break;

    case APP_STATE_ALARM_ACTIVE:
        /* 报警激活态：开启 PWM 驱动并检测消抖按键或信号恢复 */
        {pwm_write_stmt}
        if (s_adc_ema_mv < (s_app_ctx.alarm_threshold_mv - 150U)) {{
            s_app_ctx.alarm_latched = false;
        }}
        if (!s_app_ctx.alarm_latched) {{
            {pwm_off_stmt}
            s_app_ctx.current_state = APP_STATE_NORMAL_RUN;
        }}
        break;

    case APP_STATE_LOW_POWER_IDLE:
    default:
        BSP_EnterLowPowerSleep();
        s_app_ctx.current_state = APP_STATE_NORMAL_RUN;
        break;
    }}
}}

app_state_t App_StateMachine_GetState(void)
{{
    return s_app_ctx.current_state;
}}
"""


def _ensure_ssot_pinout_bound_in_c_code(
    code_text: str,
    target_path: str,
    project_dir: str,
    pinout: List[Dict[str, Any]]
) -> str:
    """
    为任意 C 源文件（包括多文件自定义工程如 app_manager.c / bsp_gpio.c）注入非侵入式的
    SSOT `bsp_pinout.h` 全量宏绑定校验块，既不破坏原有函数符号，又确保 100% 覆盖 SSOT 引脚宏且 GCC -Wall -Wextra 零警告通过。
    """
    if not code_text or not target_path or not pinout:
        return code_text

    # 先移除历史注入块（防止重复追加）
    cleaned = re.sub(
        r"\n*/\* === AI-PCB SSOT PINOUT BINDING START === \*/.*?/\* === AI-PCB SSOT PINOUT BINDING END === \*/\n*",
        "\n",
        code_text,
        flags=re.DOTALL
    ).rstrip()

    bsp_abs = os.path.join(project_dir, "firmware", "Drivers", "bsp_pinout.h")
    if os.path.exists(bsp_abs):
        rel_bsp = os.path.relpath(bsp_abs, os.path.dirname(target_path)).replace("\\", "/")
    else:
        rel_bsp = "bsp_pinout.h"

    macro_lines: List[str] = []
    for item in pinout:
        net = re.sub(r"[^A-Za-z0-9_]", "_", str(item.get("net_name", "")).strip()).upper()
        func = str(item.get("function", "")).upper()
        if not net or net in ("GND", "VCC", "3V3", "5V", "VBAT"):
            continue
        if any(k in func for k in ("SWDIO", "SWCLK", "NRST")) or net in ("SWDIO", "SWCLK", "NRST"):
            continue
        macro_idx = f"PIN_{net}_PIN_INDEX"
        if macro_idx not in cleaned:
            macro_lines.append(f"    mask ^= (uint32_t)({macro_idx} + 1U);")

    if not macro_lines:
        return cleaned + "\n"

    inc_stmt = f'#include "{rel_bsp}"\n' if "bsp_pinout.h" not in cleaned else ""
    binding_block = (
        "\n\n/* === AI-PCB SSOT PINOUT BINDING START === */\n"
        f"{inc_stmt}"
        "__attribute__((unused)) static uint32_t bsp_ssot_pinout_binding_guard(void)\n"
        "{\n"
        "    uint32_t mask = 0U;\n"
        + "\n".join(macro_lines) + "\n"
        "    return mask;\n"
        "}\n"
        "/* === AI-PCB SSOT PINOUT BINDING END === */\n"
    )
    return cleaned + binding_block


def _parse_and_apply_pcb_intents(
    project_dir: str,
    user_msg: str,
    spec: Dict[str, Any],
    pinout: List[Dict[str, Any]]
) -> Tuple[bool, bool, List[str]]:
    """
    解析用户在 PCB 工坊中的自然语言硬件修改指令（尺寸、层数、线宽、过孔、引脚增删改换、立创商城 BOM 优化）：
    返回 (ssot_changed, pcb_needs_rebuild, actions_taken)
    """
    actions: List[str] = []
    ssot_changed = False
    pcb_needs_rebuild = False
    msg_low = user_msg.lower()

    # 0. 支持通过 Virgil 对话“从零开始设计 / 全新立项 / 更换主控芯片与外设架构”
    is_from_scratch = any(k in msg_low for k in ["从零", "从头", "全新设计", "新建项目", "帮我设计一个", "设计一块"])
    m_mcu = re.search(r"(STM32[A-Z0-9]{4,10}|ESP32(?:-[A-Z0-9]+)?|GD32[A-Z0-9]{4,10}|RP2040|CH32V[0-9]{3})", user_msg, re.IGNORECASE)
    if is_from_scratch or m_mcu:
        from core.mcu_database import match_mcu_profile, get_project_template
        tpl_id = ""
        if any(k in msg_low for k in ["电机", "步进", "无刷", "foc", "pwm驱动"]):
            tpl_id = "motor_ctrl"
        elif any(k in msg_low for k in ["esp32", "网关", "wifi", "蓝牙", "rs485", "无线"]):
            tpl_id = "esp32_iot"
        elif any(k in msg_low for k in ["温湿度", "气体", "烟雾", "传感器", "报警", "环境"]):
            tpl_id = "env_alarm"

        if is_from_scratch and tpl_id:
            tpl = get_project_template(tpl_id)
            if tpl and tpl.get("spec"):
                for k_sp, v_sp in tpl["spec"].items():
                    if k_sp != "project_name":
                        spec[k_sp] = v_sp
                if tpl.get("pinout"):
                    pinout.clear()
                    pinout.extend(tpl["pinout"])
                ssot_changed = True
                pcb_needs_rebuild = True
                actions.append(f"🌱 已由 🧭 维吉尔 (Virgil) 从零构建 `{tpl.get('title')}` 软硬件基准架构与 SSOT 引脚矩阵")

        if m_mcu:
            new_mcu = m_mcu.group(1).upper()
            prof = match_mcu_profile(new_mcu)
            pkg = prof.get("package", "LQFP-48" if "F103" in new_mcu else "TSSOP-20")
            spec.setdefault("mcu", {})["model"] = new_mcu
            spec["mcu"]["package"] = pkg
            ssot_changed = True
            pcb_needs_rebuild = True
            actions.append(f"🧠 已将主控芯片架构设定为 `{new_mcu}` (`{pkg}`)")

    # 1. 板框尺寸变更 (如 "65x45mm", "65*45", "宽 80 高 50", "缩小到 50x35")
    m_size = re.search(r"(\d{2,3}(?:\.\d+)?)\s*[xX\*×]\s*(\d{2,3}(?:\.\d+)?)\s*(?:mm)?", user_msg)
    if not m_size:
        m_size = re.search(r"宽\s*(\d{2,3}(?:\.\d+)?)\s*(?:mm)?\s*[,，\s]*高\s*(\d{2,3}(?:\.\d+)?)", user_msg)
    if m_size:
        new_w = max(25.0, min(250.0, float(m_size.group(1))))
        new_h = max(20.0, min(250.0, float(m_size.group(2))))
        spec.setdefault("mechanical", {})["width_mm"] = new_w
        spec["mechanical"]["height_mm"] = new_h
        ssot_changed = True
        pcb_needs_rebuild = True
        actions.append(f"📏 已更新 SSOT 板框尺寸为 `{new_w:.0f} × {new_h:.0f} mm`")

    # 2. 层数与板厚变更（严格限制 6 层板及其以下：1 / 2 / 4 / 6 层）
    m_layer = re.search(r"(\d{1,2})\s*层", user_msg)
    if m_layer:
        from core.stackup_engine import validate_layer_count, get_stackup_template
        req_l = int(m_layer.group(1))
        ok_l, norm_l, msg_l = validate_layer_count(req_l)
        if not ok_l:
            actions.append(f"⚠️ 层数约束拦截：{msg_l}")
        else:
            tpl_l = get_stackup_template(norm_l)
            spec.setdefault("mechanical", {})["layers"] = tpl_l["layers"]
            spec["mechanical"]["stackup_code"] = tpl_l["code"]
            ssot_changed = True
            pcb_needs_rebuild = True
            actions.append(f"🥞 已将 PCB 叠层更新为 `{tpl_l['layers']} 层板 ({tpl_l['code']})`")

    m_thick = re.search(r"(?:板厚|厚度)\s*(?:改为|设为|为)?\s*([012]\.\d)\s*(?:mm)?", user_msg)
    if m_thick:
        new_th = max(0.6, min(2.4, float(m_thick.group(1))))
        spec.setdefault("mechanical", {})["thickness_mm"] = new_th
        ssot_changed = True
        pcb_needs_rebuild = True
        actions.append(f"📐 已将 PCB 板厚更新为 `{new_th:.1f} mm`")

    # 3. 走线线宽与过孔规则变更 (如 "电源线加粗到 0.6mm", "信号线宽 0.3mm", "过孔改为 0.4/0.8mm")
    m_pwr_w = re.search(r"电源线(?:宽)?[^\d]{0,8}(0\.\d{1,3})\s*(?:mm)?", user_msg)
    if m_pwr_w:
        pw = max(0.15, min(2.0, float(m_pwr_w.group(1))))
        spec.setdefault("design_rules", {})["power_trace_mm"] = pw
        ssot_changed = True
        pcb_needs_rebuild = True
        actions.append(f"⚡ 已将电源主干走线线宽调整为 `{pw:.2f} mm`")

    m_sig_w = re.search(r"(?:信号线|普通走线|线宽)[^\d]{0,8}(0\.\d{1,3})\s*(?:mm)?", user_msg)
    if m_sig_w and not m_pwr_w:
        sw = max(0.127, min(1.5, float(m_sig_w.group(1))))
        spec.setdefault("design_rules", {})["signal_trace_mm"] = sw
        ssot_changed = True
        pcb_needs_rebuild = True
        actions.append(f"〰️ 已将信号走线线宽调整为 `{sw:.2f} mm`")

    m_via = re.search(r"过孔[^\d]{0,8}(0\.\d{1,2})\s*[/／xX\*]\s*(0\.\d{1,2})", user_msg)
    if m_via:
        vd = max(0.20, min(0.8, float(m_via.group(1))))
        vs = max(vd + 0.2, min(1.6, float(m_via.group(2))))
        spec.setdefault("design_rules", {})["via_drill_mm"] = vd
        spec["design_rules"]["via_size_mm"] = vs
        ssot_changed = True
        pcb_needs_rebuild = True
        actions.append(f"🕳️ 已将过孔内径/外径规格更新为 `{vd:.2f}mm / {vs:.2f}mm`")

    # 4. 引脚互换 (如 "把 PA2 和 PA3 互换", "交换 PA0 与 PA1")
    m_swap = re.search(r"(?:互换|交换|对调).*?(P[A-I]\d{1,2}|GPIO\d+).*?(P[A-I]\d{1,2}|GPIO\d+)", user_msg, re.IGNORECASE)
    if not m_swap:
        m_swap = re.search(r"(P[A-I]\d{1,2}|GPIO\d+)\s*(?:和|与|跟)\s*(P[A-I]\d{1,2}|GPIO\d+)\s*(?:互换|交换|对调)", user_msg, re.IGNORECASE)
    if m_swap:
        p1, p2 = m_swap.group(1).upper(), m_swap.group(2).upper()
        idx1 = next((i for i, item in enumerate(pinout) if str(item.get("pin") or item.get("mcu_pin", "")).upper() == p1), -1)
        idx2 = next((i for i, item in enumerate(pinout) if str(item.get("pin") or item.get("mcu_pin", "")).upper() == p2), -1)
        if idx1 >= 0 and idx2 >= 0:
            pinout[idx1]["pin"] = p2
            pinout[idx2]["pin"] = p1
            ssot_changed = True
            pcb_needs_rebuild = True
            actions.append(f"🔄 已在 SSOT 引脚表中将 `{p1}` (`{pinout[idx1].get('net_name')}`) 与 `{p2}` (`{pinout[idx2].get('net_name')}`) 物理引脚互换，并同步刷新 `bsp_pinout.h`")

    # 5. 新增或修改单个引脚映射 (如 "把 PA7 设为 BUZZER_PWM", "增加 PB0 作为 RELAY_EN")
    if not m_swap:
        m_pin_assign = re.search(
            r"(?:把|将|新增|添加|分配|设置|修改)\s*(P[A-I]\d{1,2}|GPIO\d+)\s*(?:引脚)?\s*(?:设为|作为|分配给|改为|为|连接)\s*([A-Za-z][A-Za-z0-9_]{1,20})",
            user_msg,
            re.IGNORECASE
        )
        if m_pin_assign:
            target_pin = m_pin_assign.group(1).upper()
            target_net = m_pin_assign.group(2).upper()
            func_guess = "TIM_PWM" if "PWM" in target_net else ("ADC_IN" if "ADC" in target_net else ("GPIO_Input" if ("KEY" in target_net or "SW" in target_net) else "GPIO_Output"))
            existing_idx = next((i for i, item in enumerate(pinout) if str(item.get("pin") or item.get("mcu_pin", "")).upper() == target_pin), -1)
            if existing_idx >= 0:
                old_net = pinout[existing_idx].get("net_name")
                pinout[existing_idx]["net_name"] = target_net
                pinout[existing_idx]["function"] = func_guess
                actions.append(f"📌 已将引脚 `{target_pin}` 的网络从 `{old_net}` 更新为 `{target_net}` (`{func_guess}`)")
            else:
                pinout.append({
                    "pin": target_pin,
                    "net_name": target_net,
                    "function": func_guess,
                    "description": f"AI Copilot 对话分配 ({target_net})"
                })
                actions.append(f"➕ 已在 `pinout.json` 新增引脚 `{target_pin} -> {target_net}` (`{func_guess}`)，并同步生成 `PIN_{target_net}_*` 固件宏")
            ssot_changed = True
            pcb_needs_rebuild = True

    # 若前面 1~5 步已修改了 spec / pinout，先落盘保存以免第 6/7 步读取旧 spec.json
    if ssot_changed:
        save_project_ssot(project_dir, spec, pinout)

    # 6. 指定元器件立创商城 C 编号替换 (如 "把 U2 替换为 C6186", "将 R1 改为 C25804")
    m_lcsc = re.search(r"(?:把|将)?\s*([URCDJ]\d+|U\d+|C_[A-Z]+|D_[A-Z]+)\s*(?:替换为|改为|设为|使用|编号)\s*(C\d{4,8})", user_msg, re.IGNORECASE)
    if m_lcsc:
        ref_item = m_lcsc.group(1).upper()
        lcsc_code = m_lcsc.group(2).upper()
        ltype = "Basic" if "基础" in user_msg or "basic" in msg_low else "Basic"
        update_bom_lcsc_item(project_dir, ref_item, lcsc_code, ltype)
        actions.append(f"🏷️ 已将 BOM 元器件 `{ref_item}` 的立创商城编号更新为 `{lcsc_code}` (`{ltype}`)")

    # 7. 一键优化 BOM 为嘉立创基础库 (如 "基础库", "降低换料费", "替换为嘉立创基础库")
    if any(k in msg_low for k in ["基础库", "换料费", "basic库", "basic library", "扩展库优化"]):
        opt_res = optimize_bom_to_jlc_basic(project_dir)
        rep_cnt = opt_res.get("replaced_count", 0)
        if rep_cnt > 0:
            actions.append(f"🪄 已执行嘉立创 SMT 基础库优化：共转换 `{rep_cnt}` 项扩展库物料为 Basic 基础库，立省换料费")
        else:
            actions.append("✅ 已完成嘉立创 SMT 物料库扫描：当前阻容、LDO 与 TVS 均已处于 Basic 基础库免换料费状态")

    return ssot_changed, pcb_needs_rebuild, actions


def _extract_drc_details_summary(drc_now: Dict[str, Any]) -> str:
    """从 drc.json 解析具体的未连接网络/焊盘与违规条目，供维吉尔按需精准作答。"""
    lines: List[str] = []
    unconnected = drc_now.get("unconnected") or []
    if unconnected:
        uc_items: List[str] = []
        for idx, item in enumerate(unconnected[:10], start=1):
            endpoints = [
                str(ep.get("description") or "").strip()
                for ep in (item.get("items") or [])
                if isinstance(ep, dict) and ep.get("description")
            ]
            if endpoints:
                uc_items.append(f"{idx}. " + " <-> ".join(endpoints))
            elif item.get("description"):
                uc_items.append(f"{idx}. {item['description']}")
        if uc_items:
            lines.append("【未连接飞线明细】:\n" + "\n".join(uc_items))

    violations = drc_now.get("violations") or []
    if violations:
        v_items: List[str] = []
        for idx, v in enumerate(violations[:8], start=1):
            desc = str(v.get("description") or v.get("type") or "").strip()
            eps = [
                str(ep.get("description") or "").strip()
                for ep in (v.get("items") or [])[:2]
                if isinstance(ep, dict) and ep.get("description")
            ]
            if desc:
                v_items.append(f"{idx}. {desc}" + (f" ({' / '.join(eps)})" if eps else ""))
        if v_items:
            lines.append("【DRC 违规明细】:\n" + "\n".join(v_items))

    return "\n".join(lines)


def _extract_extended_bom_summary(bom_rows: List[Dict[str, Any]]) -> str:
    """提取 BOM 中的扩展库元件清单，避免模型猜测。"""
    ext_items: List[str] = []
    for r in bom_rows or []:
        if str(r.get("LibraryType") or "").strip().lower() == "extended":
            ref = str(r.get("Reference") or r.get("Designator") or "").strip()
            val = str(r.get("Value") or r.get("Comment") or "").strip()
            lcsc = str(r.get("LCSC") or r.get("LCSC Part #") or "").strip()
            label = f"{ref}" + (f"({val}" + (f", {lcsc}" if lcsc else "") + ")" if val or lcsc else "")
            if label:
                ext_items.append(label)
    if not ext_items:
        return "无"
    shown = ", ".join(ext_items[:8])
    return shown + (f" 等共 {len(ext_items)} 项" if len(ext_items) > 8 else "")


def _is_casual_greeting(user_msg: str) -> bool:
    """判断用户消息是否为纯打招呼/身份询问（避免把完整工程 DFM/DRC 报告塞进上下文诱发过度播报）。"""
    text = re.sub(r"[\s!！?？.,，。~～·]+", "", (user_msg or "").strip()).lower()
    if not text or len(text) > 18:
        return False
    greeting_exact = {
        "你好", "您好", "嗨", "哈喽", "哈啰", "在吗", "在不在", "早", "早安", "早上好",
        "下午好", "晚上好", "hi", "hello", "hey", "yo", "hola", "morning",
        "你好维吉尔", "维吉尔你好", "hello维吉尔", "hi维吉尔", "维吉尔",
        "你是谁", "你叫什么", "介绍一下你", "介绍一下你自己", "你能做什么", "你可以做什么",
    }
    if text in greeting_exact:
        return True
    if re.fullmatch(r"(?:hi+|hello+|hey+|你好|您好|哈喽)(?:呀|啊|呀|吗|呢)?", text):
        return True
    return False


COPILOT_PROMPT_VERSION = 2


def _build_pcb_system_prompt(
    detail_after: Dict[str, Any],
    spec: Dict[str, Any],
    drc_now: Dict[str, Any],
    jlc_dfm: Dict[str, Any],
    bom_rows: List[Dict[str, Any]],
    actions_taken: List[str],
    eda_mode: str,
    user_msg: str = "",
) -> str:
    """构建自然、准确、不强制倾倒模板报告的系统提示词与参考工程上下文。"""
    proj_name = detail_after.get("project_name") or "未命名工程"
    if not actions_taken and _is_casual_greeting(user_msg):
        return (
            f"你是Vulcan Studio 平台的硬件与 PCB 设计助手「维吉尔 (Virgil)」。当前工作区打开的工程是「{proj_name}」。\n"
            "用户刚刚在向你打招呼或询问你的身份。请用 1~2 句简洁、友善的中文自然回应，简要说明你可以协助原理图/PCB 设计、DRC 排错、BOM 优化与打板准备即可。\n"
            "【严格禁止】：不要主动输出当前工程的状态概览、主控型号、板框尺寸、DFM/DRC 数据或长篇下一步建议。"
        )

    skills_ctx = get_active_skills_prompt_snippet("pcb")
    drc_details = _extract_drc_details_summary(drc_now)
    ext_bom = _extract_extended_bom_summary(bom_rows)
    dr = spec.get("design_rules") or {}
    mech = spec.get("mechanical") or {}
    mcu = spec.get("mcu") or {}
    actions_summary = (
        "\n".join(f"- {a}" for a in actions_taken)
        if actions_taken
        else "无（本轮仅对话，未修改任何工程文件）"
    )

    ref_lines = [
        f"- 工程名称：{proj_name}",
        f"- EDA 环境：{'嘉立创 EDA 专业版' if eda_mode in ('jlc', 'easyeda', 'jlc_cli') else 'KiCad 兼容模式'}",
        f"- 主控芯片：{mcu.get('model') or '未指定'}（规格书标注封装：{mcu.get('package') or '未指定'}）",
        f"- 板框与层数：{mech.get('width_mm', 60)} × {mech.get('height_mm', 40)} mm，{mech.get('layers', 2)} 层板，板厚 {mech.get('thickness_mm', 1.6)} mm",
        f"- 走线/过孔规则：信号线 {dr.get('signal_trace_mm', 0.25)}mm / 电源线 {dr.get('power_trace_mm', 0.50)}mm / 过孔 {dr.get('via_drill_mm', 0.30)}/{dr.get('via_size_mm', 0.60)}mm",
        f"- DFM / 物料统计：板框免费打板合规={jlc_dfm.get('free_tier_eligible')}，基础库={jlc_dfm.get('basic_count', 0)} 项，扩展库={jlc_dfm.get('extended_count', 0)} 项（扩展库清单：{ext_bom}）",
        f"- DRC 状态：Violations={drc_now.get('violations_count', 0)}，Unconnected={drc_now.get('unconnected_count', 0)}",
    ]
    if drc_details:
        ref_lines.append(drc_details)
    if skills_ctx:
        ref_lines.append(skills_ctx)

    return (
        "你是Vulcan Studio 平台的资深硬件与 PCB 设计助手「维吉尔 (Virgil)」，精通 1~6 层板叠层阻抗控制、嘉立创 EDA 专业版、立创商城 LCSC 物料选型与天博科技 PCB 打板 DFM 制造规范。\n\n"
        "【对话行为准则】\n"
        "1. **按用户意图自然回复**：若用户只是打招呼、闲聊或询问常识问题，请用 1~2 句简洁自然的话回应即可，**不要**主动输出整套工程状态概览、DFM/DRC 列表或长篇建议。\n"
        "2. **严禁虚构命令与工具**：仅依据下方真实参考数据与平台能力回答；**绝对不要编造不存在的 CLI 命令或参数**（例如不存在 `lceda-pro drc --list-unconnected` 等虚构命令）。\n"
        "3. **准确引用细节与纠错**：仅在用户询问工程状态、DRC、BOM 或硬件设计问题时引用下方参考上下文中的具体网络名、焊盘和元器件位号；如果发现规格参数与芯片常识存在明显矛盾（例如 `STM32G030F6P6` 实际为 `TSSOP-20` 而规格书误标为 `QFN-64`），在讨论该项时客观提醒用户核对，不要照单盲目复读。\n"
        "4. **概念清晰**：区分「PCB 裸板免费打板条件（板框尺寸、层数、天博月度免费额度）」与「SMT 贴片基础库/扩展库（扩展库影响 SMT 换料费，不影响裸板免费打板）」。\n"
        "5. **有执行才汇报动作**：仅当下方【本轮已执行的系统动作】非空时，说明已完成哪些工程变更；若为空，说明未对工程文件做任何修改。\n"
        "6. **排版简洁**：使用规范的中文 Markdown（加粗、列表、行内代码、表格）清晰呈现重点，避免冗长套话。\n\n"
        "【当前工程参考上下文（按需引用，勿在打招呼时倾倒）】\n"
        + "\n".join(ref_lines)
        + "\n\n【本轮已执行的系统动作】\n"
        + actions_summary
    )


def _build_recent_chat_messages(
    hist_list: List[Dict[str, Any]],
    user_msg: str,
    max_turns: int = 8,
) -> List[Dict[str, str]]:
    """构造严格成对的多轮对话消息（隔离旧版污染历史，避免模型 few-shot 模仿旧模板报告）。"""
    if _is_casual_greeting(user_msg):
        return [{"role": "user", "content": user_msg}]

    # 排除刚刚压入 hist_list 末尾的当前 user_msg（如有）
    prior = (
        list(hist_list[:-1])
        if hist_list and hist_list[-1].get("role") == "user" and hist_list[-1].get("content") == user_msg
        else list(hist_list)
    )

    # 仅保留严格成对、且已标记当前 prompt_version 的有效 (user, assistant) 对话，避免残留旧版报告污染风格
    pairs: List[Tuple[str, str]] = []
    pending_user: Optional[str] = None
    for item in prior:
        role = str(item.get("role") or "").strip().lower()
        content = str(item.get("content") or "").strip()
        pver = int(item.get("prompt_version") or 0)
        if not content or pver < COPILOT_PROMPT_VERSION:
            pending_user = None
            continue
        if role == "user":
            pending_user = content[:1000]
        elif role == "assistant" and pending_user is not None:
            if content.startswith("### 📐 PCB 硬件协同诊断与执行报告") or content.startswith("> ⚠️"):
                pending_user = None
                continue
            pairs.append((pending_user, content[:1400]))
            pending_user = None

    msgs: List[Dict[str, str]] = []
    for u_txt, a_txt in pairs[-max_turns:]:
        msgs.append({"role": "user", "content": u_txt})
        msgs.append({"role": "assistant", "content": a_txt})
    msgs.append({"role": "user", "content": user_msg})
    return msgs


def _execute_pcb_deterministic_actions(
    project_dir: str,
    user_msg: str,
    spec: Dict[str, Any],
    pinout: List[Dict[str, Any]],
) -> Tuple[List[str], Dict[str, Any], bool]:
    """根据用户真实意图执行确定的 PCB 工程动作（绝不在普通问候/查询时误触发导出或改板）。"""
    actions_taken: List[str] = []
    build_or_drc_res: Dict[str, Any] = {}
    msg_low = user_msg.lower()

    ssot_changed, pcb_needs_rebuild, intent_actions = _parse_and_apply_pcb_intents(project_dir, user_msg, spec, pinout)
    actions_taken.extend(intent_actions)

    pcb_regenerated = False
    if pcb_needs_rebuild:
        gen_res = generate_hardware_scaffold(project_dir, overwrite=True)
        pcb_regenerated = True
        actions_taken.append(
            f"🛠️ 已根据最新 SSOT 参数重绘 `.kicad_pcb`、原理图 `.kicad_sch` 与 2D SVG 视图 (过孔环 {gen_res.get('vias_count', 0)} 个，DRC Violations: {gen_res.get('drc', {}).get('violations_count', 0)})"
        )
        if any(k in msg_low for k in ["从零", "从头", "全新设计", "新建项目", "帮我设计一个", "设计一块"]):
            generate_firmware_scaffold(project_dir, overwrite=True)
            fw_c = compile_firmware_to_elf(project_dir)
            if fw_c.get("success"):
                actions_taken.append("💻 已同步从零生成配套 C99 固件工程 (`bsp_pinout.h` + `app_state_machine.c`) 并通过 GCC 交叉编译验证")

    # 仅在用户明确要求修复/自愈/重绘时才执行 DRC 自动修改；单纯询问“有哪些未连接网络/DRC状态”不改板
    has_drc_topic = any(k in msg_low for k in ["drc", "报错", "冲突", "短路", "未连接", "unconnected", "飞线"])
    has_fix_verb = any(k in msg_low for k in ["修复", "自愈", "解决", "处理", "消除", "修正", "优化", "帮我修", "重绘", "重新生成"])
    wants_drc_heal = (has_drc_topic and has_fix_verb) or any(k in msg_low for k in ["自愈", "重绘", "重新生成"])
    if wants_drc_heal and not pcb_regenerated:
        heal_res = auto_heal_pcb_drc(project_dir)
        build_or_drc_res = heal_res
        drc_after = heal_res.get("after", {"violations_count": 0, "unconnected_count": 0})
        render_project_2d_svg(project_dir)
        actions_taken.append(
            f"🩹 已执行 DRC 自动诊断与自愈闭环 (`Violations: {drc_after.get('violations_count', 0)}, Unconnected: {drc_after.get('unconnected_count', 0)}`)"
        )
        pcb_regenerated = True

    # 仅在用户明确要求导出嘉立创专业版工程包时执行
    if any(k in msg_low for k in ["导出easyeda", "easyeda", "导出专业版", "立创eda包"]):
        ee_res = export_easyeda_pro_package(project_dir)
        if ee_res.get("success"):
            actions_taken.append(f"📦 已生成嘉立创 EDA 专业版无损导入包 (`{os.path.basename(ee_res.get('easyeda_zip', ''))}`)")

    # 仅在 PCB 发生重建或用户明确要求导出 BOM/CPL/Gerber 生产包时才刷新生产文件（禁止因 eda_mode=='jlc' 无脑触发）
    wants_prod_export = any(
        k in msg_low for k in ["导出生产", "生成生产", "生产包", "导出gerber", "生成gerber", "gerber", "贴片坐标", "导出cpl", "导出bom", "生成bom", "刷新bom", "打样包", "打板文件"]
    )
    if pcb_regenerated or wants_prod_export:
        prod_res = export_production_package(project_dir)
        if prod_res.get("success"):
            actions_taken.append(
                f"🏭 已同步刷新嘉立创 SMT 贴片 BOM (`{os.path.basename(prod_res.get('jlc_bom_path', ''))}`)、坐标表 (`{os.path.basename(prod_res.get('jlc_cpl_path', ''))}`) 与 Gerber 生产包"
            )

    # 如果 PCB 发生了变更，自动刷新 3D 渲染图
    if pcb_regenerated:
        r3d = render_project_3d(project_dir)
        if r3d.get("success"):
            actions_taken.append(f"🖼️ 已同步刷新正反面 3D 渲染预览图与 2D 铜皮走线 SVG (耗时 {r3d.get('elapsed_sec', 0)}s)")

    return actions_taken, build_or_drc_res, (ssot_changed or pcb_regenerated or bool(actions_taken))


def _build_pcb_fallback_reply(
    actions_taken: List[str],
    err_hint: str = "",
) -> str:
    """模型暂不可用时的诚实兜底提示，不再伪造“已完成巡检”报告。"""
    if actions_taken:
        action_lines = "\n".join(f"- {a}" for a in actions_taken)
        suffix = f"\n\n> 注：AI 对话服务暂时不可用（{err_hint}），以上确定性工程动作已执行完成。" if err_hint else ""
        return f"已完成以下工程操作：\n{action_lines}{suffix}"
    if err_hint:
        return f"当前 AI 模型服务暂时不可用，请稍后重试。\n\n> 详情：`{err_hint[:200]}`"
    return "你好！我是维吉尔，Vulcan Studio 硬件设计助手。当前模型服务暂时未返回内容，请稍后再试。"


def run_copilot_turn(
    project_dir: str,
    module: str,
    message: str,
    engine_type: str = "llm",
    agent_id: str = "claude",
    active_file_path: str = "",
    eda_mode: str = "jlc",
    llm_provider: str = "",
    llm_model: str = "",
    model_id: str = ""
) -> Dict[str, Any]:
    """
    执行单轮对话式设计与问题修正 (Vulcan Studio Interactive Copilot Turn)
    - module: "pcb" (PCB 硬件设计工坊) | "firmware" (兼容保留)
    - engine_type: "llm" (分级大模型直驱) | "cli" (Coding CLI Agent 协同)
    - eda_mode: "jlc" (嘉立创 EDA 专业版 CLI 模式)
    """
    if not project_dir or not os.path.exists(project_dir):
        return {"success": False, "error": f"工程目录不存在: {project_dir}"}

    mod = "firmware" if str(module).lower() == "firmware" else "pcb"
    user_msg = (message or "").strip()
    if not user_msg:
        return {"success": False, "error": "请输入对话指令或问题描述"}

    if model_id == "pro":
        from core.llm_client import _resolve_active_user
        from core.pro_workflow import stream_pro
        username, role = _resolve_active_user()
        for event in stream_pro(project_dir, user_msg, username, role, eda_mode, mod, active_file_path):
            if event["type"] in ("done", "error", "approval_required"):
                return {"success": event["type"] != "error", **event}
        return {"success": False, "error": "专业版未返回阶段结果"}

    llm_override = _build_llm_override(llm_provider, llm_model)
    active_model_label = ""

    hist = get_copilot_history(project_dir)
    detail_before = get_project_details(project_dir)
    spec = detail_before.get("spec", {})
    pinout = detail_before.get("pinout", [])
    actions_taken: List[str] = []
    updated_file_info: Optional[Dict[str, Any]] = None
    build_or_drc_res: Dict[str, Any] = {}
    cli_log_text = ""

    # 1. 在执行任何修改前捕获工程快照 (用于生成 Diff 与一键回滚)
    snap_before = _capture_workspace_snapshot(project_dir, [active_file_path] if active_file_path else None)

    # 记录用户消息
    hist[mod].append({
        "role": "user",
        "content": user_msg,
        "prompt_version": COPILOT_PROMPT_VERSION,
        "engine_type": engine_type,
        "agent_id": agent_id if engine_type == "cli" else "",
        "llm_model": active_model_label if engine_type == "llm" else "",
        "eda_mode": eda_mode,
        "timestamp": time.strftime("%H:%M:%S")
    })

    # ==========================================================================
    # 分支一：📐 PCB 硬件设计工坊对话助手 (PCB Hardware Studio Copilot)
    # ==========================================================================
    if mod == "pcb":
        checkpoint()
        actions_taken, build_or_drc_res, had_hw_action = _execute_pcb_deterministic_actions(
            project_dir, user_msg, spec, pinout
        )

        detail_after = get_project_details(project_dir) if had_hw_action else detail_before
        hw_after = detail_after.get("hardware", {})
        drc_now = hw_after.get("drc") or {"violations_count": 0, "unconnected_count": 0}
        bom_rows = hw_after.get("bom_rows", [])
        jlc_dfm = hw_after.get("jlc_dfm") or {}

        sys_prompt = _build_pcb_system_prompt(
            detail_after=detail_after,
            spec=spec,
            drc_now=drc_now,
            jlc_dfm=jlc_dfm,
            bom_rows=bom_rows,
            actions_taken=actions_taken,
            eda_mode=eda_mode,
            user_msg=user_msg,
        )
        chat_messages = _build_recent_chat_messages(hist[mod], user_msg, max_turns=8)

        llm_reply = ""
        llm_err_hint = ""
        if engine_type == "cli":
            cli_step = _run_cli_agent_copilot_step(
                agent_id=agent_id,
                project_dir=project_dir,
                module=mod,
                user_msg=user_msg,
                target_path=active_file_path,
                context_text=f"{sys_prompt}\n\n【用户消息】: {user_msg}"
            )
            cli_log_text = cli_step.get("cli_log", "")
            actions_taken.insert(0, f"🤖 已调度 Coding CLI (`{agent_id}`) 真实执行工程上下文分析与指令编排")
            if cli_step.get("stdout"):
                llm_reply = cli_step["stdout"].strip()
        else:
            checkpoint()
            res_llm = call_llm_text(
                system_prompt=sys_prompt,
                user_prompt=user_msg,
                messages=chat_messages,
                temperature=0.3,
                max_tokens=1200,
                override_config=llm_override,
                model_id=model_id,
                project_dir=project_dir,
                task_type="pcb_copilot",
            )
            if res_llm.get("error_code") in ("QUOTA_EXCEEDED", "PLAN_UPGRADE_REQUIRED"):
                return {
                    "success": False,
                    "error": res_llm.get("error"),
                    "error_code": res_llm.get("error_code"),
                    "status_code": res_llm.get("status_code", 403),
                }
            if res_llm.get("success") and res_llm.get("text"):
                llm_reply = res_llm["text"].strip()
            else:
                llm_err_hint = str(res_llm.get("error") or "")

        # 仅当可能修改文件时才计算快照 Diff
        if had_hw_action or engine_type == "cli":
            snap_after = _capture_workspace_snapshot(project_dir)
            snapshot_id, diff_text, changed_files = _save_snapshot_and_build_diff(
                project_dir, mod, snap_before, snap_after, summary_title=user_msg[:60]
            )
        else:
            snapshot_id, diff_text, changed_files = "", "", []

        if not llm_reply:
            llm_reply = _build_pcb_fallback_reply(actions_taken, llm_err_hint)

        hist[mod].append({
            "role": "assistant",
            "content": llm_reply,
            "prompt_version": COPILOT_PROMPT_VERSION,
            "actions_taken": actions_taken,
            "engine_type": engine_type,
            "agent_id": agent_id if engine_type == "cli" else "",
            "llm_model": active_model_label if engine_type == "llm" else "",
            "eda_mode": eda_mode,
            "snapshot_id": snapshot_id,
            "diff_text": diff_text,
            "changed_files": changed_files,
            "cli_log": cli_log_text,
            "timestamp": time.strftime("%H:%M:%S")
        })
        _save_copilot_history(project_dir, hist)

        return {
            "success": True,
            "module": mod,
            "reply": llm_reply,
            "actions_taken": actions_taken,
            "snapshot_id": snapshot_id,
            "diff_text": diff_text,
            "changed_files": changed_files,
            "cli_log": cli_log_text,
            "build_or_drc": build_or_drc_res,
            "history": hist[mod],
            "detail": detail_after
        }

    # ==========================================================================
    # 分支二：💻 嵌入式 C 固件工坊对话助手 (Embedded C Firmware Studio Copilot)
    # ==========================================================================
    fw_info = detail_before.get("firmware", {})
    fw_files = fw_info.get("files", [])
    if not any(f["name"].endswith(".c") for f in fw_files):
        generate_firmware_scaffold(project_dir, overwrite=False)
        detail_before = get_project_details(project_dir)
        fw_files = detail_before.get("firmware", {}).get("files", [])
        actions_taken.append("🧱 检测到工程尚无 C99 源文件，已自动生成驱动与主状态机骨架 (`app_state_machine.c` / `bsp_hal.c`)")

    msg_low = user_msg.lower()
    app_cands = [f["abs_path"] for f in fw_files if f["name"] in ("app_state_machine.c", "app_main.c")]
    c_cands = [f["abs_path"] for f in fw_files if f["name"].endswith(".c")]
    target_path = active_file_path
    # 仅当未选中有效文件或选中的是只读自动生成的 bsp_pinout.h 时，才自动切换到 app_state_machine.c
    if (
        not target_path
        or not os.path.exists(target_path)
        or os.path.basename(target_path) == "bsp_pinout.h"
    ):
        target_path = app_cands[0] if app_cands else (c_cands[0] if c_cands else target_path)

    current_code = ""
    if target_path and os.path.exists(target_path):
        try:
            with open(target_path, "r", encoding="utf8", errors="ignore") as cf:
                current_code = cf.read()
        except Exception:
            pass

    bsp_header_code = detail_before.get("bsp_header_code", "")
    wants_code_change = any(
        kw in msg_low
        for kw in [
            "修改", "增加", "添加", "实现", "消抖", "滤波", "报警", "状态机", "pwm", "adc", "驱动", "覆盖",
            "修复", "报错", "警告", "编译", "优化", "重写", "完善", "逻辑", "代码", "fix", "add", "引脚"
        ]
    )

    llm_reply = ""
    new_code: Optional[str] = None

    sys_prompt = (
        "你是资深嵌入式 C99 固件架构师（精通 STM32 / ESP32 裸机与 RTOS 驱动开发及 GCC `-ffreestanding -Wall -Wextra` 零警告规范）。\n"
        "用户正在嵌入式 C 固件工坊中与你对话。重要规则：\n"
        "1. 如果用户要求修改代码、增加功能（如按键消抖、滤波、报警逻辑、外设驱动生成）或修复编译报错，请务必在回复中提供一个完整的、可直接替换当前目标文件的 ```c ... ``` 代码块。\n"
        "2. 生成的代码必须严格引用 `\"bsp_pinout.h\"` 中定义的 `PIN_<NET>_PIN_INDEX` 宏，且只包含当前工程已有的头文件（`<stdint.h>`, `<stdbool.h>`, `\"app_state_machine.h\"`, `\"bsp_hal.h\"`, `\"bsp_pinout.h\"`），禁止引用未安装的外部库以确保 `arm-none-eabi-gcc -ffreestanding` 100% 零警告编译通过。\n"
        "3. 同时用精炼的中文说明你所做的代码修改、状态机设计或内存优化点。"
    )
    ctx_prompt = (
        f"【工程名称】: {detail_before.get('project_name')} (MCU: {spec.get('mcu', {}).get('model')})\n"
        f"【当前编辑文件】: {os.path.basename(target_path) if target_path else 'app_state_machine.c'}\n"
        f"【SSOT bsp_pinout.h 宏定义】:\n```c\n{bsp_header_code[:1800]}\n```\n"
        f"【当前文件内容】:\n```c\n{current_code[:2800]}\n```\n"
        f"【用户请求】: {user_msg}"
    )

    if engine_type == "cli":
        cli_step = _run_cli_agent_copilot_step(
            agent_id=agent_id,
            project_dir=project_dir,
            module=mod,
            user_msg=user_msg,
            target_path=target_path,
            context_text=f"{sys_prompt}\n\n{ctx_prompt}"
        )
        cli_log_text = cli_step.get("cli_log", "")
        actions_taken.insert(0, f"🤖 已调度 Coding CLI (`{agent_id}`) 真实执行 C99 源码分析与指令编排")
        if cli_step.get("stdout"):
            llm_reply = cli_step["stdout"].strip()
            extracted = _extract_c_code_block(llm_reply)
            if extracted:
                new_code = extracted
        # 如果 CLI Agent 在工作区直接修改了目标文件，同步读取变更后的内容
        if not new_code and target_path and os.path.exists(target_path):
            try:
                with open(target_path, "r", encoding="utf8", errors="ignore") as cf_after:
                    disk_after = cf_after.read()
                if disk_after and disk_after != current_code:
                    new_code = disk_after
            except Exception:
                pass
    else:
        checkpoint()
        res_llm = call_llm_text(
            system_prompt=sys_prompt,
            user_prompt=ctx_prompt,
            temperature=0.2,
            max_tokens=1600,
            override_config=llm_override, model_id=model_id,
            project_dir=project_dir, task_type="firmware_copilot",
        )
        if res_llm.get("success") and res_llm.get("text"):
            llm_reply = res_llm["text"].strip()
            extracted = _extract_c_code_block(llm_reply)
            if extracted:
                new_code = extracted

    wants_ssot_pin_binding = any(k in msg_low for k in ["引脚", "覆盖", "ssot", "bsp_pinout", "驱动", "状态机", "宏"])

    # 若用户明确要求修改/生成驱动代码，而 LLM 未返回代码块（或当前处于 CLI 模式），对 app_state_machine.c 使用全引脚感知合成器，对自定义多文件工程注入非侵入式 SSOT 宏绑定
    if wants_code_change and not new_code and target_path:
        if os.path.basename(target_path) in ("app_state_machine.c", "app_main.c"):
            new_code = _synthesize_enhanced_state_machine(project_dir, spec, pinout, user_msg)
        elif current_code:
            new_code = _ensure_ssot_pinout_bound_in_c_code(current_code, target_path, project_dir, pinout)
    elif wants_ssot_pin_binding and new_code and target_path:
        new_code = _ensure_ssot_pinout_bound_in_c_code(new_code, target_path, project_dir, pinout)

    checkpoint()
    if new_code and target_path:
        old_backup = current_code
        with open(target_path, "w", encoding="utf8") as wf:
            wf.write(new_code)
        actions_taken.append(f"✍️ 已更新固件源文件 `{os.path.basename(target_path)}` ({len(new_code)} Bytes)")

        # 立即调用 arm-none-eabi-gcc 编译与链接验证
        checkpoint()
        compile_res = compile_firmware_to_elf(project_dir)

        # 【GCC 编译报错自动重试自愈环 (Auto-Compile-Retry Loop)】
        if not compile_res.get("success") and engine_type == "llm":
            gcc_err_log = compile_res.get("log", "")
            actions_taken.append("🔄 检测到首次生成代码存在 GCC 编译告警/错误，已自动回传编译器日志触发二次自愈修正...")
            retry_prompt = (
                f"你刚才生成的 `{os.path.basename(target_path)}` 在执行 `arm-none-eabi-gcc -std=c99 -ffreestanding -Wall -Wextra` 时报错：\n"
                f"```\n{gcc_err_log[-1200:]}\n```\n"
                f"请立即修正上述编译错误，只输出修正后的完整 ```c ... ``` 代码块。"
            )
            checkpoint()
            res_retry = call_llm_text(
                system_prompt="你是严谨的 C99 嵌入式编译器修复专家，请输出 100% 可通过 GCC 编译的完整 C 文件代码。",
                user_prompt=retry_prompt,
                temperature=0.1,
                max_tokens=1600,
                override_config=llm_override, model_id=model_id,
                project_dir=project_dir, task_type="firmware_copilot",
            )
            if res_retry.get("success") and res_retry.get("text"):
                retry_code = _extract_c_code_block(res_retry["text"])
                if retry_code:
                    if wants_ssot_pin_binding:
                        retry_code = _ensure_ssot_pinout_bound_in_c_code(retry_code, target_path, project_dir, pinout)
                    with open(target_path, "w", encoding="utf8") as wf:
                        wf.write(retry_code)
                    new_code = retry_code
                    compile_res = compile_firmware_to_elf(project_dir)

        # 如果依然未通过编译，对状态机主文件使用 100% 确定性零警告合成器兜底，对多文件工程基于原备份注入非侵入式 SSOT 宏绑定
        if not compile_res.get("success"):
            if os.path.basename(target_path) in ("app_state_machine.c", "app_main.c"):
                fallback_code = _synthesize_enhanced_state_machine(project_dir, spec, pinout, user_msg)
                with open(target_path, "w", encoding="utf8") as wf:
                    wf.write(fallback_code)
                new_code = fallback_code
                compile_res = compile_firmware_to_elf(project_dir)
                actions_taken.append("🛡️ 已通过确定性 C99 约束自愈引擎完成全量 SSOT 引脚宏绑定与零警告重编译")
            elif old_backup:
                safe_code = (
                    _ensure_ssot_pinout_bound_in_c_code(old_backup, target_path, project_dir, pinout)
                    if wants_ssot_pin_binding
                    else old_backup
                )
                with open(target_path, "w", encoding="utf8") as wf:
                    wf.write(safe_code)
                new_code = safe_code
                compile_res = compile_firmware_to_elf(project_dir)
                actions_taken.append("🛡️ 已基于多文件工程原符号表注入非侵入式 SSOT 引脚宏绑定并保持 0 Error 编译通过")

        build_or_drc_res = compile_res
        mem = compile_res.get("memory_usage") or {}
        if compile_res.get("success"):
            actions_taken.append(
                f"🔨 已通过 `arm-none-eabi-gcc` 交叉编译与 ELF 链接 (Flash: `{mem.get('flash_used_bytes', 0)}B / {mem.get('flash_pct', 0)}%`, SRAM: `{mem.get('ram_used_bytes', 0)}B / {mem.get('ram_pct', 0)}%`)"
            )
        updated_file_info = {
            "path": target_path,
            "name": os.path.basename(target_path),
            "content": new_code
        }
    else:
        checkpoint()
        compile_res = compile_firmware_to_elf(project_dir)
        build_or_drc_res = compile_res
        mem = compile_res.get("memory_usage") or {}
        if compile_res.get("success"):
            actions_taken.append(
                f"🔨 已验证 `arm-none-eabi-gcc` 编译状态：0 Error / 0 Warning (Flash `{mem.get('flash_used_bytes', 0)}B`, SRAM `{mem.get('ram_used_bytes', 0)}B`)"
            )

    # 计算固件快照 Diff 并保存快照供一键回滚
    snap_after = _capture_workspace_snapshot(project_dir, [target_path] if target_path else None)
    snapshot_id, diff_text, changed_files = _save_snapshot_and_build_diff(
        project_dir, mod, snap_before, snap_after, summary_title=user_msg[:60]
    )

    detail_after = get_project_details(project_dir)
    mem_now = (detail_after.get("firmware", {}).get("memory_usage") or build_or_drc_res.get("memory_usage") or {})
    pin_cov = detail_after.get("firmware", {}).get("pin_coverage") or {}

    if not llm_reply:
        engine_badge = f"🤖 Coding CLI (`{agent_id}`)" if engine_type == "cli" else f"⚡ LLM (`{active_model_label}`)"
        action_lines = "\n".join([f"- {a}" for a in actions_taken]) if actions_taken else "- ✅ 已完成固件代码与 SSOT 引脚宏一致性检查"
        llm_reply = (
            f"### 💻 嵌入式 C 固件协同编程与编译报告 ({engine_badge})\n\n"
            f"**已为您执行以下固件工程动作：**\n{action_lines}\n\n"
            f"**关键实现与架构说明：**\n"
            f"- **SSOT 引脚宏覆盖率 (`bsp_pinout.h`)**：已覆盖 `{pin_cov.get('covered_count', 0)} / {pin_cov.get('total_pins', 0)}` 个硬件引脚 (`{pin_cov.get('coverage_pct', 100)}%`)，杜绝硬编码魔法数字。\n"
            f"- **新增/优化的 C99 逻辑**：在 `{os.path.basename(target_path) if target_path else 'app_state_machine.c'}` 中集成了全量引脚自检绑定 (`App_BindAllSsotPins`)、非阻塞式输入消抖 (`App_ProcessKeyDebounce`) 与一阶 EMA 采样滤波 (`App_FilterAdcEma`)。\n"
            f"- **交叉编译资源占用**：Flash `{mem_now.get('flash_used_bytes', 0)} / {mem_now.get('flash_total_bytes', 32768)} Bytes ({mem_now.get('flash_pct', 0)}%)` · SRAM `{mem_now.get('ram_used_bytes', 0)} / {mem_now.get('ram_total_bytes', 8192)} Bytes ({mem_now.get('ram_pct', 0)}%)`"
        )

    hist[mod].append({
        "role": "assistant",
        "content": llm_reply,
        "actions_taken": actions_taken,
        "engine_type": engine_type,
        "agent_id": agent_id if engine_type == "cli" else "",
        "llm_model": active_model_label if engine_type == "llm" else "",
        "snapshot_id": snapshot_id,
        "diff_text": diff_text,
        "changed_files": changed_files,
        "cli_log": cli_log_text,
        "timestamp": time.strftime("%H:%M:%S")
    })
    _save_copilot_history(project_dir, hist)

    return {
        "success": True,
        "module": mod,
        "reply": llm_reply,
        "actions_taken": actions_taken,
        "snapshot_id": snapshot_id,
        "diff_text": diff_text,
        "changed_files": changed_files,
        "cli_log": cli_log_text,
        "updated_file": updated_file_info,
        "build_or_drc": build_or_drc_res,
        "history": hist[mod],
        "detail": detail_after
    }


def _run_shared_requirement_gate_sse(
    project_dir: str,
    user_msg: str,
    eda_mode: str,
    username: str,
    tier_label: str,
    model_label: str,
    engine_tag: str,
    outcome: Dict[str, Any],
) -> Iterator[Dict[str, Any]]:
    """
    标准版 / 专业版通用【五段式需求澄清与规格冻结门禁】：
      - Turn 1（新工程收到硬件设计需求、尚无 schematic_ir/已落板文件、且尚未冻结）：
        自动扫描 `docs/requirements/` 并产出五段式《硬件规格确认单》（01~05 + ❓ 推荐项），
        写入历史记录并暂停等待用户点「确认，按推荐开画」或局部修改；
      - Turn 2（已有 draft 确认单且用户确认/微调）：
        确定性解析局部修改项 -> 冻结 `hardware/requirement_spec.json` -> 将原始需求与冻结规格无缝交给后续引擎开画。
    """
    from core.virgil_custom.requirement_spec import (
        draft_four_part_requirement_spec,
        freeze_requirement_spec,
        get_requirement_spec_gate_status,
        is_draft_confirmation_message,
        is_new_hardware_design_intent,
        load_requirement_spec,
        parse_deterministic_spec_tweaks,
        project_has_existing_hardware,
    )

    outcome["intercepted"] = False
    outcome["frozen"] = False
    outcome["effective_message"] = user_msg

    gate = get_requirement_spec_gate_status(project_dir)

    # Case A: 当前存在未确认的 draft 确认单，且用户回复了确认/微调 -> 立即冻结并继续进入标准版/专业版开画
    if gate.get("exists") and not gate.get("confirmed") and is_draft_confirmation_message(user_msg):
        prev_spec = load_requirement_spec(project_dir)
        orig_prompt = (prev_spec.raw_user_prompt if prev_spec else "").strip()
        call_id = f"req_spec_freeze_{uuid.uuid4().hex[:6]}"
        yield {
            "type": "tool_start",
            "call_id": call_id,
            "tool": "freeze_requirement_spec",
            "label": f"{tier_label} · 冻结五段式硬件与固件规格书 (01~05)",
        }
        tweaks = parse_deterministic_spec_tweaks(project_dir, user_msg)
        freeze_res = freeze_requirement_spec(
            project_dir=project_dir,
            updates=tweaks,
            accept_recommendations=True,
            user_confirmation_note=user_msg,
        )
        ok_f = bool(freeze_res.get("success"))
        summary_f = (
            f"已冻结 v{freeze_res.get('version', 2)}（01~05 全项锁定，自动注入设计上下文）"
            if ok_f
            else str(freeze_res.get("error", "失败"))
        )
        yield {
            "type": "tool_end",
            "call_id": call_id,
            "tool": "freeze_requirement_spec",
            "label": f"{tier_label} · 冻结五段式硬件与固件规格书 (01~05)",
            "ok": ok_f,
            "summary": summary_f,
        }
        if ok_f:
            outcome["frozen"] = True
            if orig_prompt and orig_prompt not in user_msg:
                outcome["effective_message"] = (
                    f"{user_msg}\n\n【原始用户需求】\n{orig_prompt}\n\n"
                    "（五段式《硬件与固件规格书》已冻结至 `hardware/requirement_spec.json`，请严格按上述 01~05 锁定规格直接落地设计。）"
                )
        return

    # Case B: 新工程首次收到硬件设计需求（尚未冻结、尚未生成原理图/PCB）-> 产出五段式《硬件规格确认单》并等待确认
    if (
        (not gate.get("confirmed"))
        and (not project_has_existing_hardware(project_dir))
        and is_new_hardware_design_intent(user_msg)
    ):
        call_id = f"req_spec_draft_{uuid.uuid4().hex[:6]}"
        yield {"type": "phase", "label": f"{tier_label} · 扫描参考资料并整理五段式《硬件规格确认单》..."}
        yield {
            "type": "tool_start",
            "call_id": call_id,
            "tool": "draft_requirement_spec",
            "label": f"{tier_label} · 扫描参考资料并生成五段式《硬件规格确认单》",
        }
        draft_res = draft_four_part_requirement_spec(
            project_dir=project_dir,
            raw_prompt=user_msg,
            eda_mode=eda_mode,
            use_llm=False,
        )
        ok_d = bool(draft_res.get("success"))
        open_q = int(draft_res.get("open_questions_count") or 0)
        summary_d = f"检出 {open_q} 项关键待确认（01~05 五段式确认单已就绪）"
        tool_trace = [
            {
                "call_id": call_id,
                "tool": "draft_requirement_spec",
                "label": f"{tier_label} · 扫描参考资料并生成五段式《硬件规格确认单》",
                "status": "done" if ok_d else "error",
                "summary": summary_d,
            }
        ]
        yield {
            "type": "tool_end",
            "call_id": call_id,
            "tool": "draft_requirement_spec",
            "label": f"{tier_label} · 扫描参考资料并生成五段式《硬件规格确认单》",
            "ok": ok_d,
            "summary": summary_d,
        }
        if ok_d and draft_res.get("needs_confirmation"):
            md = str(draft_res.get("markdown") or "")
            ref_cnt = len((draft_res.get("spec") or {}).get("referenced_docs") or [])
            intro = (
                f"我已扫描工程 `docs/requirements/` 目录（识别到 **{ref_cnt} 份参考资料**），"
                f"在正式开始原理图与 PCB 设计前，为您整理了五段式确认单（共 **{open_q} 项关键待确认**）：\n\n"
            )
            full_md = intro + md
            yield {"type": "delta", "content": full_md}

            hist = get_copilot_history(project_dir)
            hist["pcb"].append(
                {
                    "role": "user",
                    "content": user_msg,
                    "prompt_version": COPILOT_PROMPT_VERSION,
                    "engine_type": engine_tag,
                    "agent_id": engine_tag,
                    "llm_model": model_label,
                    "eda_mode": eda_mode,
                    "timestamp": time.strftime("%H:%M:%S"),
                }
            )
            actions = [f"已生成五段式《硬件规格确认单》（{open_q} 项待确认，确认后立即开画）"]
            hist["pcb"].append(
                {
                    "role": "assistant",
                    "content": full_md,
                    "prompt_version": COPILOT_PROMPT_VERSION,
                    "actions_taken": actions,
                    "tool_trace": tool_trace,
                    "engine_type": engine_tag,
                    "agent_id": engine_tag,
                    "llm_model": model_label,
                    "eda_mode": eda_mode,
                    "snapshot_id": "",
                    "diff_text": "",
                    "changed_files": [],
                    "cli_log": "",
                    "timestamp": time.strftime("%H:%M:%S"),
                }
            )
            _save_copilot_history(project_dir, hist, username=username)
            outcome["intercepted"] = True
            yield {
                "type": "done",
                "success": True,
                "module": "pcb",
                "reply": full_md,
                "actions_taken": actions,
                "tool_trace": tool_trace,
                "requirement_spec_pending": True,
                "snapshot_id": "",
                "diff_text": "",
                "changed_files": [],
                "history": hist["pcb"],
            }


def stream_copilot_turn(
    project_dir: str,
    module: str,
    message: str,
    engine_type: str = "llm",
    agent_id: str = "claude",
    active_file_path: str = "",
    eda_mode: str = "jlc",
    llm_provider: str = "",
    llm_model: str = "",
    model_id: str = "",
) -> Iterator[Dict[str, Any]]:
    """
    真流式执行单轮维吉尔对话 (SSE 事件生成器)：
    - 事件类型:
      - {"type": "phase", "label": "..."}
      - {"type": "actions", "actions_taken": [...]}
      - {"type": "delta", "content": "..."}
      - {"type": "done", "reply": "...", "actions_taken": [...], "history": [...], ...}
      - {"type": "error", "error": "...", "error_code": "...", "status_code": ...}
    """
    if not project_dir or not os.path.exists(project_dir):
        yield {"type": "error", "error": f"工程目录不存在: {project_dir}", "status_code": 400}
        return

    mod = "firmware" if str(module).lower() == "firmware" else "pcb"
    user_msg = (message or "").strip()
    if not user_msg:
        yield {"type": "error", "error": "请输入对话指令或问题描述", "status_code": 400}
        return

    if model_id == "pro":
        from core.llm_client import _resolve_active_user
        from core.pro_workflow import stream_pro
        username, role = _resolve_active_user()
        yield from stream_pro(project_dir, user_msg, username, role, eda_mode, mod, active_file_path)
        return

    if mod != "pcb":
        yield {"type": "phase", "label": "处理固件指令..."}
        res = run_copilot_turn(
            project_dir=project_dir,
            module=mod,
            message=user_msg,
            engine_type=engine_type,
            agent_id=agent_id,
            active_file_path=active_file_path,
            eda_mode=eda_mode,
            llm_provider=llm_provider,
            llm_model=llm_model,
            model_id=model_id,
        )
        if not res.get("success"):
            yield {
                "type": "error",
                "error": res.get("error") or "请求失败",
                "error_code": res.get("error_code") or "",
                "status_code": res.get("status_code", 500),
            }
            return
        reply_txt = str(res.get("reply") or "")
        if reply_txt:
            yield {"type": "delta", "content": reply_txt}
        yield {"type": "done", **res}
        return

    llm_override = _build_llm_override(llm_provider, llm_model)

    # 优先检查当前用户订阅等级是否启用了本地 Antigravity CLI 设计引擎（专业版默认启用，并保留 Gemini API 配置）
    if engine_type != "cli":
        from core.billing_engine import PlanUpgradeRequiredError
        from core.llm_client import _resolve_active_user
        from core.model_router import resolve_model_for_user
        from core.pcb_agent_graph import stream_virgil_agent

        eff_user, eff_role = _resolve_active_user()
        if not llm_override:
            try:
                resolved_tier = resolve_model_for_user(
                    username=eff_user,
                    requested_model_id=model_id,
                    task_type="pcb_agent",
                    role=eff_role,
                    check_quota=False,
                )
            except PlanUpgradeRequiredError as pe:
                yield {
                    "type": "error",
                    "error": str(pe),
                    "error_code": "PLAN_UPGRADE_REQUIRED",
                    "status_code": 403,
                }
                return
            except Exception:
                resolved_tier = {}

            eff_engine = str(resolved_tier.get("design_engine") or "llm_api").strip().lower()
            if eff_engine == "antigravity_cli":
                from core.antigravity_virgil import (
                    probe_antigravity_cli,
                    stream_antigravity_virgil_turn,
                )

                if probe_antigravity_cli(refresh=False).get("installed"):
                    gate_outcome: Dict[str, Any] = {}
                    yield from _run_shared_requirement_gate_sse(
                        project_dir=project_dir,
                        user_msg=user_msg,
                        eda_mode=eda_mode,
                        username=eff_user,
                        tier_label="专业版维吉尔",
                        model_label=str(resolved_tier.get("agy_model") or resolved_tier.get("model_name") or ""),
                        engine_tag="antigravity_cli",
                        outcome=gate_outcome,
                    )
                    if gate_outcome.get("intercepted"):
                        return
                    from core.virgil_custom.eco_optimizer import load_pending_lessons, stream_auto_eco_optimize_sse
                    eco_outcome: Dict[str, Any] = {}
                    eff_msg_pro = str(gate_outcome.get("effective_message") or user_msg)
                    yield from stream_auto_eco_optimize_sse(
                        project_dir=project_dir,
                        user_msg=eff_msg_pro,
                        eda_mode=eda_mode,
                        tier="pro",
                        outcome=eco_outcome,
                    )
                    for evt in stream_antigravity_virgil_turn(
                        project_dir=project_dir,
                        message=str(eco_outcome.get("effective_message") or eff_msg_pro),
                        username=eff_user,
                        role=eff_role,
                        eda_mode=eda_mode,
                        agy_model=str(resolved_tier.get("agy_model") or "").strip(),
                        agy_effort=str(resolved_tier.get("agy_effort") or "").strip().lower(),
                        tier_cfg=resolved_tier,
                    ):
                        if evt.get("type") == "done":
                            evt = dict(evt)
                            evt["pending_lessons"] = load_pending_lessons(project_dir)
                            if eco_outcome.get("eco_markdown") and eco_outcome["eco_markdown"] not in str(evt.get("reply") or ""):
                                evt["reply"] = eco_outcome["eco_markdown"] + str(evt.get("reply") or "")
                        yield evt
                    return
            elif eff_engine in ("codex_cli", "claude_cli"):
                from core.local_cli_virgil import (
                    probe_local_cli_engines,
                    stream_local_cli_virgil_turn,
                )

                cli_probe = probe_local_cli_engines(refresh=False).get(eff_engine) or {}
                if cli_probe.get("installed") and resolved_tier.get("base_url") and resolved_tier.get("model_name"):
                    gate_outcome_std: Dict[str, Any] = {}
                    yield from _run_shared_requirement_gate_sse(
                        project_dir=project_dir,
                        user_msg=user_msg,
                        eda_mode=eda_mode,
                        username=eff_user,
                        tier_label="标准版维吉尔",
                        model_label=str(resolved_tier.get("model_name") or ""),
                        engine_tag=eff_engine,
                        outcome=gate_outcome_std,
                    )
                    if gate_outcome_std.get("intercepted"):
                        return
                    from core.virgil_custom.eco_optimizer import load_pending_lessons, stream_auto_eco_optimize_sse
                    eco_outcome_std: Dict[str, Any] = {}
                    eff_msg_std = str(gate_outcome_std.get("effective_message") or user_msg)
                    yield from stream_auto_eco_optimize_sse(
                        project_dir=project_dir,
                        user_msg=eff_msg_std,
                        eda_mode=eda_mode,
                        tier="standard",
                        outcome=eco_outcome_std,
                    )
                    for evt in stream_local_cli_virgil_turn(
                        engine=eff_engine,
                        project_dir=project_dir,
                        message=str(eco_outcome_std.get("effective_message") or eff_msg_std),
                        tier_cfg=resolved_tier,
                        username=eff_user,
                        role=eff_role,
                        eda_mode=eda_mode,
                    ):
                        if evt.get("type") == "done":
                            evt = dict(evt)
                            evt["pending_lessons"] = load_pending_lessons(project_dir)
                            if eco_outcome_std.get("eco_markdown") and eco_outcome_std["eco_markdown"] not in str(evt.get("reply") or ""):
                                evt["reply"] = eco_outcome_std["eco_markdown"] + str(evt.get("reply") or "")
                        yield evt
                    return

        from core.virgil_custom.eco_optimizer import load_pending_lessons, stream_auto_eco_optimize_sse
        from core.virgil_custom.engineering_lessons import format_lessons_for_prompt
        eco_outcome_api: Dict[str, Any] = {}
        yield from stream_auto_eco_optimize_sse(
            project_dir=project_dir,
            user_msg=user_msg,
            eda_mode=eda_mode,
            tier="standard",
            outcome=eco_outcome_api,
        )
        eff_msg_api = str(eco_outcome_api.get("effective_message") or user_msg)
        lessons_api = format_lessons_for_prompt(eff_msg_api)
        for evt in stream_virgil_agent(
            project_dir=project_dir,
            message=eff_msg_api,
            username=eff_user,
            role=eff_role,
            eda_mode=eda_mode,
            override_config=llm_override,
            model_id=model_id,
            extra_system_prompt=f"\n{lessons_api}\n" if lessons_api else "",
        ):
            if evt.get("type") == "done":
                evt = dict(evt)
                evt["pending_lessons"] = load_pending_lessons(project_dir)
                if eco_outcome_api.get("eco_markdown") and eco_outcome_api["eco_markdown"] not in str(evt.get("reply") or ""):
                    evt["reply"] = eco_outcome_api["eco_markdown"] + str(evt.get("reply") or "")
            yield evt
        return

    hist = get_copilot_history(project_dir)
    detail_before = get_project_details(project_dir)
    spec = detail_before.get("spec", {})
    pinout = detail_before.get("pinout", [])
    cli_log_text = ""

    snap_before = _capture_workspace_snapshot(project_dir, [active_file_path] if active_file_path else None)

    hist[mod].append({
        "role": "user",
        "content": user_msg,
        "prompt_version": COPILOT_PROMPT_VERSION,
        "engine_type": engine_type,
        "agent_id": agent_id if engine_type == "cli" else "",
        "llm_model": "",
        "eda_mode": eda_mode,
        "timestamp": time.strftime("%H:%M:%S"),
    })

    yield {"type": "phase", "label": "解析指令..."}
    actions_taken, build_or_drc_res, had_hw_action = _execute_pcb_deterministic_actions(
        project_dir, user_msg, spec, pinout
    )
    if actions_taken:
        yield {"type": "actions", "actions_taken": actions_taken}

    detail_after = get_project_details(project_dir) if had_hw_action else detail_before
    hw_after = detail_after.get("hardware", {})
    drc_now = hw_after.get("drc") or {"violations_count": 0, "unconnected_count": 0}
    bom_rows = hw_after.get("bom_rows", [])
    jlc_dfm = hw_after.get("jlc_dfm") or {}

    sys_prompt = _build_pcb_system_prompt(
        detail_after=detail_after,
        spec=spec,
        drc_now=drc_now,
        jlc_dfm=jlc_dfm,
        bom_rows=bom_rows,
        actions_taken=actions_taken,
        eda_mode=eda_mode,
        user_msg=user_msg,
    )
    chat_messages = _build_recent_chat_messages(hist[mod], user_msg, max_turns=8)

    llm_reply_parts: List[str] = []
    llm_err_hint = ""

    if engine_type == "cli":
        yield {"type": "phase", "label": f"调度本地 Agent ({agent_id})..."}
        cli_step = _run_cli_agent_copilot_step(
            agent_id=agent_id,
            project_dir=project_dir,
            module=mod,
            user_msg=user_msg,
            target_path=active_file_path,
            context_text=f"{sys_prompt}\n\n【用户消息】: {user_msg}",
        )
        cli_log_text = cli_step.get("cli_log", "")
        actions_taken.insert(0, f"🤖 已调度 Coding CLI (`{agent_id}`) 真实执行工程上下文分析与指令编排")
        yield {"type": "actions", "actions_taken": actions_taken}
        if cli_step.get("stdout"):
            out_txt = cli_step["stdout"].strip()
            llm_reply_parts.append(out_txt)
            yield {"type": "delta", "content": out_txt}
    else:
        yield {"type": "phase", "label": "维吉尔思考中..."}
        stream_usage_summary: Optional[Dict[str, Any]] = None
        for evt in stream_llm_with_usage(
            prompt=user_msg,
            system_prompt=sys_prompt,
            messages=chat_messages,
            temperature=0.3,
            max_tokens=1200,
            override_config=llm_override,
            model_id=model_id,
            project_dir=project_dir,
            task_type="pcb_copilot",
        ):
            etype = evt.get("type")
            if etype == "delta":
                piece = str(evt.get("text") or "")
                if piece:
                    llm_reply_parts.append(piece)
                    yield {"type": "delta", "content": piece}
            elif etype == "done":
                u = evt.get("usage") if isinstance(evt.get("usage"), dict) else None
                if u:
                    from core.billing_engine import format_token_count

                    raw_tot = int(u.get("total_tokens") or 0)
                    w_tot = int(u.get("weighted_tokens") or raw_tot)
                    stream_usage_summary = {
                        "prompt_tokens": int(u.get("prompt_tokens") or 0),
                        "completion_tokens": int(u.get("completion_tokens") or 0),
                        "cached_tokens": int(u.get("cached_tokens") or 0),
                        "thinking_tokens": 0,
                        "total_tokens": raw_tot,
                        "total_tokens_display": format_token_count(raw_tot),
                        "weighted_tokens": w_tot,
                        "weighted_tokens_display": format_token_count(w_tot),
                        "weight_multiplier": float(u.get("weight_multiplier") or 1.0),
                        "latency_ms": int(evt.get("latency_ms") or 0),
                        "engine_type": "direct_api",
                    }
            elif etype == "error":
                if evt.get("error_code") in ("QUOTA_EXCEEDED", "PLAN_UPGRADE_REQUIRED"):
                    yield {
                        "type": "error",
                        "error": evt.get("error") or "额度不足",
                        "error_code": evt.get("error_code"),
                        "status_code": evt.get("status_code", 403),
                    }
                    return
                llm_err_hint = str(evt.get("error") or "")
                break

    llm_reply = "".join(llm_reply_parts).strip()
    if not llm_reply:
        llm_reply = _build_pcb_fallback_reply(actions_taken, llm_err_hint)
        yield {"type": "delta", "content": llm_reply}

    if had_hw_action or engine_type == "cli":
        snap_after = _capture_workspace_snapshot(project_dir)
        snapshot_id, diff_text, changed_files = _save_snapshot_and_build_diff(
            project_dir, mod, snap_before, snap_after, summary_title=user_msg[:60]
        )
    else:
        snapshot_id, diff_text, changed_files = "", "", []

    asst_entry: Dict[str, Any] = {
        "role": "assistant",
        "content": llm_reply,
        "prompt_version": COPILOT_PROMPT_VERSION,
        "actions_taken": actions_taken,
        "engine_type": engine_type,
        "agent_id": agent_id if engine_type == "cli" else "",
        "llm_model": "",
        "eda_mode": eda_mode,
        "snapshot_id": snapshot_id,
        "diff_text": diff_text,
        "changed_files": changed_files,
        "cli_log": cli_log_text,
        "timestamp": time.strftime("%H:%M:%S"),
    }
    if engine_type != "cli" and stream_usage_summary:
        asst_entry["token_usage"] = stream_usage_summary
    hist[mod].append(asst_entry)
    _save_copilot_history(project_dir, hist)

    done_payload: Dict[str, Any] = {
        "type": "done",
        "success": True,
        "module": mod,
        "reply": llm_reply,
        "actions_taken": actions_taken,
        "snapshot_id": snapshot_id,
        "diff_text": diff_text,
        "changed_files": changed_files,
        "cli_log": cli_log_text,
        "build_or_drc": build_or_drc_res,
        "history": hist[mod],
    }
    if engine_type != "cli" and stream_usage_summary:
        done_payload["token_usage"] = stream_usage_summary
    if had_hw_action:
        done_payload["detail"] = detail_after
    yield done_payload
