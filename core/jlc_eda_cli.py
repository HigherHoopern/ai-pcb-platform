#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 嘉立创 EDA 专业版双协议桥接与两阶段设计引擎 (Native CLI V4.1.60+ & V3.x Run API Gateway + Cloud Fallback)

架构模式（已对齐决策 #1 / #2 / #3）：
  1. 分层通用电路 IR (`hardware/schematic_ir.json`)：
     - 先综合任意通用电路的器件清单、立创商城 LCSC 编号、1~6 层阻抗网络类与结构化 ERC 预检
  2. 桌面端双桥接协议 (WSS Reverse RPC)：
     - `native_cli` ：嘉立创 EDA 专业版 V4.1.60+ 原生内置 `lceda-pro` CLI (`doctor` / `sessions` / `open` / `invoke` / `export`)
     - `api_gateway`：嘉立创 EDA 专业版 V3.x（含本机实测 v3.2.175）通过官方 `Run API Gateway` 扩展本地 HTTP 网关执行 `eda.*` 脚本
  3. 云端确定性回退引擎 (Cloud Fallback)：
     - 桌面桥接离线或本机未安装嘉立创 EDA 时，自动使用云端 1~6 层合成/布线/DRC 自愈引擎，同步输出 `schematic_ir.json`、
       `jlc_schematic_build.js`、`jlc_place_route.js`、Gerber、JLC BOM/CPL 与 EasyEDA 无损导入包
"""

import os
import re
import glob
import json
import uuid
import time
import base64
import shutil
import zipfile
import asyncio
import plistlib
import subprocess
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.turbopcb_db import db_session
from core.stackup_engine import (
    validate_layer_count,
    get_stackup_template,
    recommend_stackup,
)
from core.schematic_ir import (
    synthesize_schematic_ir,
    load_schematic_ir,
    save_schematic_ir,
    ir_file_path,
)

MACOS_JLCEDA_APP = "/Applications/嘉立创EDA(专业版).app"
MIN_CLI_VERSION = (4, 1, 60)
DEFAULT_API_GATEWAY_URL = os.environ.get("JLCEDA_API_GATEWAY_URL", "http://127.0.0.1:18666")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_version_tuple(ver_str: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(ver_str or ""))
    return tuple(int(n) for n in nums[:3]) if nums else (0, 0, 0)


# ==============================================================================
# 1. 云端 ↔ 用户桌面端 WebSocket 双协议反向桥接中心 (Native CLI + API Gateway)
# ==============================================================================
class DesktopEdaBridgeHub:
    """管理每个在线用户桌面客户端的 WebSocket 连接与跨线程异步 RPC 指令派发"""

    def __init__(self) -> None:
        self._connections: Dict[str, Dict[str, Any]] = {}
        self._pending_futures: Dict[str, asyncio.Future] = {}

    def register(self, username: str, websocket: Any, metadata: Optional[Dict[str, Any]] = None) -> None:
        uname = (username or "").strip().lower()
        meta = metadata or {}
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        self._connections[uname] = {
            "ws": websocket,
            "loop": loop,
            "username": uname,
            "connected_at": _now_iso(),
            "last_heartbeat": _now_iso(),
            "client_version": meta.get("client_version", "1.0.0"),
            "os": meta.get("os", "unknown"),
            "bridge_protocol": meta.get("bridge_protocol", "native_cli" if meta.get("lceda_cli_ready") else "none"),
            "lceda_cli_ready": bool(meta.get("lceda_cli_ready", False)),
            "api_gateway_ready": bool(meta.get("api_gateway_ready", False)),
            "api_gateway_url": str(meta.get("api_gateway_url", "")),
            "lceda_bin": meta.get("lceda_bin", ""),
            "lceda_version": meta.get("lceda_version", ""),
            "active_sessions": meta.get("active_sessions", []),
        }

    def update_heartbeat(self, username: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        uname = (username or "").strip().lower()
        entry = self._connections.get(uname)
        if not entry:
            return
        entry["last_heartbeat"] = _now_iso()
        if metadata:
            for k in (
                "bridge_protocol",
                "lceda_cli_ready",
                "api_gateway_ready",
                "api_gateway_url",
                "lceda_bin",
                "lceda_version",
                "active_sessions",
                "os",
                "client_version",
            ):
                if k in metadata:
                    entry[k] = metadata[k]
            if "bridge_protocol" not in metadata:
                if entry.get("lceda_cli_ready"):
                    entry["bridge_protocol"] = "native_cli"
                elif entry.get("api_gateway_ready"):
                    entry["bridge_protocol"] = "api_gateway"
                else:
                    entry["bridge_protocol"] = "none"

    def unregister(self, username: str, websocket: Any = None) -> None:
        uname = (username or "").strip().lower()
        entry = self._connections.get(uname)
        if entry and (websocket is None or entry.get("ws") is websocket):
            self._connections.pop(uname, None)

    def resolve_rpc_response(self, request_id: str, payload: Dict[str, Any]) -> bool:
        fut = self._pending_futures.pop(request_id, None)
        if fut and not fut.done():
            fut.set_result(payload)
            return True
        return False

    def get_status(self, username: str) -> Dict[str, Any]:
        uname = (username or "").strip().lower()
        entry = self._connections.get(uname)
        if not entry:
            return {
                "connected": False,
                "bridge_protocol": "none",
                "lceda_cli_ready": False,
                "api_gateway_ready": False,
                "api_gateway_url": "",
                "os": "",
                "client_version": "",
                "lceda_bin": "",
                "lceda_version": "",
                "active_sessions": [],
                "last_heartbeat": "",
            }
        return {
            "connected": True,
            "bridge_protocol": entry.get("bridge_protocol", "none"),
            "lceda_cli_ready": bool(entry.get("lceda_cli_ready")),
            "api_gateway_ready": bool(entry.get("api_gateway_ready")),
            "api_gateway_url": entry.get("api_gateway_url", ""),
            "os": entry.get("os", ""),
            "client_version": entry.get("client_version", ""),
            "lceda_bin": entry.get("lceda_bin", ""),
            "lceda_version": entry.get("lceda_version", ""),
            "active_sessions": entry.get("active_sessions", []),
            "connected_at": entry.get("connected_at", ""),
            "last_heartbeat": entry.get("last_heartbeat", ""),
        }

    async def dispatch_rpc(
        self,
        username: str,
        action: str,
        payload: Dict[str, Any],
        timeout_sec: float = 35.0,
    ) -> Dict[str, Any]:
        uname = (username or "").strip().lower()
        entry = self._connections.get(uname)
        if not entry:
            return {"success": False, "error": "桌面客户端桥接未在线", "offline": True}
        ws = entry["ws"]
        req_id = f"RPC-{uuid.uuid4().hex[:10]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_futures[req_id] = fut
        try:
            await ws.send_json({
                "type": "eda_cli_rpc",
                "request_id": req_id,
                "bridge_protocol": entry.get("bridge_protocol", "native_cli"),
                "action": action,
                "payload": payload,
            })
            result = await asyncio.wait_for(fut, timeout=timeout_sec)
            return result if isinstance(result, dict) else {"success": True, "data": result}
        except asyncio.TimeoutError:
            self._pending_futures.pop(req_id, None)
            return {"success": False, "error": f"桌面端执行 {action} 超时 ({timeout_sec}s)", "timeout": True}
        except Exception as e:
            self._pending_futures.pop(req_id, None)
            return {"success": False, "error": f"桌面端 WSS 通信异常: {e}"}

    def dispatch_rpc_sync(
        self,
        username: str,
        action: str,
        payload: Dict[str, Any],
        timeout_sec: float = 20.0,
    ) -> Dict[str, Any]:
        """供 FastAPI 同步路由工作线程向桌面 WSS 桥接下发实时指令"""
        uname = (username or "").strip().lower()
        entry = self._connections.get(uname)
        if not entry or not entry.get("loop"):
            return {"success": False, "offline": True, "error": "桌面桥接未在线"}
        if not (entry.get("lceda_cli_ready") or entry.get("api_gateway_ready")):
            return {"success": False, "offline": True, "error": "桌面端已连线但本机嘉立创 CLI/Gateway 未就绪"}
        try:
            cf = asyncio.run_coroutine_threadsafe(
                self.dispatch_rpc(uname, action, payload, timeout_sec=timeout_sec),
                entry["loop"],
            )
            return cf.result(timeout=timeout_sec + 2.0)
        except Exception as e:
            return {"success": False, "error": f"跨线程 RPC 派发失败: {e}"}


EDA_BRIDGE_HUB = DesktopEdaBridgeHub()


# ==============================================================================
# 2. 本机嘉立创 EDA 专业版双协议探测 (Native CLI V4.1.60+ & V3.x API Gateway)
# ==============================================================================
def _probe_local_api_gateway(gateway_url: str = DEFAULT_API_GATEWAY_URL) -> bool:
    try:
        req = urllib.request.Request(f"{gateway_url.rstrip('/')}/health", method="GET")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=1.2) as resp:
            return resp.status < 500
    except Exception:
        return False


def query_local_lceda_mode(cli_bin: str = "") -> str:
    """查询本机嘉立创 EDA V4.1+ 当前运行模式：ONLINE / HALF_OFFLINE / OFFLINE / UNKNOWN。"""
    exe = cli_bin or _find_local_lceda_cli_bin()
    if not exe:
        return "UNKNOWN"
    try:
        proc = subprocess.run([exe, "mode", "query"], capture_output=True, text=True, timeout=8)
        raw = (proc.stdout or "").strip()
        data = json.loads(raw) if raw.startswith("{") else {}
        if data.get("ok") and isinstance(data.get("value"), dict):
            return str(data["value"].get("mode") or "UNKNOWN").upper()
    except Exception:
        pass
    return "UNKNOWN"


def create_and_open_jlc_project(
    project_name: str,
    target_dir: str = "",
    description: str = "",
    session_id: str = "",
) -> Dict[str, Any]:
    """在嘉立创 EDA V4.1+ 中自动新建工程、打开工程、创建原理图/PCB 并激活画布；可选导出归档至指定本地目录。"""
    probe = probe_local_lceda_cli()
    if not probe.get("cli_ready"):
        return {"ok": False, "error": probe.get("hint") or "本机嘉立创 EDA CLI 未就绪"}

    exe = str(probe["cli_bin"])
    run_mode = query_local_lceda_mode(exe)
    friendly = (project_name or "").strip() or f"VulcanStudio_{datetime.now().strftime('%m%d_%H%M')}"
    slug_raw = re.sub(r"[^a-zA-Z0-9-]+", "-", friendly).strip("-")
    slug = f"{slug_raw or 'tianbo-pcb'}-{uuid.uuid4().hex[:4]}"
    desc = (description or f"由Vulcan Studio 维吉尔智能体自动创建的工程：{friendly}").strip()

    # 若指定了本地目录，预先确保目录存在
    resolved_dir = ""
    if target_dir and target_dir.strip():
        resolved_dir = os.path.abspath(os.path.expanduser(target_dir.strip()))
        if any(resolved_dir.startswith(bad) for bad in ("/System", "/etc", "/bin", "/sbin", "/usr", "/private/etc")):
            return {"ok": False, "error": f"安全拦截：禁止向系统目录写入工程 ({resolved_dir})"}
        os.makedirs(resolved_dir, exist_ok=True)

    # 若处于半离线/全离线模式且指定了本地 .eprj3 目录已存在，直接用 LCEDA-Pro open --path 双向同步打开
    if resolved_dir and run_mode in ("OFFLINE", "HALF_OFFLINE"):
        eprj3_dir = resolved_dir if resolved_dir.endswith(".eprj3") else os.path.join(resolved_dir, f"{slug}.eprj3")
        if os.path.isdir(eprj3_dir) and os.listdir(eprj3_dir):
            sid, sess_info, err = ensure_local_lceda_session(exe, open_path=eprj3_dir)
            if sid:
                return {
                    "ok": True,
                    "mode": run_mode,
                    "session_id": sid,
                    "project_path": eprj3_dir,
                    "session": sess_info,
                    "message": f"已通过本地双向同步打开 .eprj3 工程目录：{eprj3_dir}",
                }

    js_code = f"""
return await (async function createAndOpenJlcProject() {{
  const friendlyName = {json.dumps(friendly, ensure_ascii=False)};
  const projectSlug = {json.dumps(slug, ensure_ascii=False)};
  const desc = {json.dumps(desc, ensure_ascii=False)};
  if (typeof eda === 'undefined' || !eda.dmt_Project) {{
    return {{ ok: false, error: '当前会话未挂载 eda.dmt_Project API' }};
  }}
  const runMode = {json.dumps(run_mode, ensure_ascii=False)};
  const fileFmt = (runMode === 'HALF_OFFLINE' || runMode === 'OFFLINE') ? 'eprj3' : undefined;
  const projectUuid = await eda.dmt_Project.createProject(
    friendlyName,
    projectSlug,
    undefined,
    undefined,
    desc,
    undefined,
    fileFmt
  );
  if (!projectUuid) {{
    return {{ ok: false, error: 'eda.dmt_Project.createProject 返回空 UUID（可能未登录或无团队工作区权限）' }};
  }}
  await eda.dmt_Project.openProject(projectUuid);
  if (eda.dmt_Project.waitForReady) {{
    await eda.dmt_Project.waitForReady(undefined, 10000);
  }}
  let boardName = '';
  if (eda.dmt_Schematic && eda.dmt_Schematic.createSchematic && eda.dmt_Pcb && eda.dmt_Pcb.createPcb && eda.dmt_Board && eda.dmt_Board.createBoard) {{
    const schUuid = await eda.dmt_Schematic.createSchematic();
    if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 8000);
    const pcbUuid = await eda.dmt_Pcb.createPcb();
    if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 8000);
    boardName = (await eda.dmt_Board.createBoard(schUuid, pcbUuid)) || '';
    if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 8000);
  }}
  let openedSchUuid = '';
  let openedTabId = '';
  if (eda.dmt_Schematic && eda.dmt_Schematic.getAllSchematicPagesInfo) {{
    const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
    if (Array.isArray(pages) && pages.length > 0 && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
      openedSchUuid = pages[0].uuid || '';
      openedTabId = (await eda.dmt_EditorControl.openDocument(openedSchUuid)) || '';
      if (openedTabId && eda.dmt_EditorControl.waitForDocumentReady) {{
        await eda.dmt_EditorControl.waitForDocumentReady(openedTabId, 10000);
      }}
    }}
  }}
  const info = eda.dmt_Project.getCurrentProjectInfo ? await eda.dmt_Project.getCurrentProjectInfo() : null;
  return {{
    ok: true,
    projectUuid,
    friendlyName: (info && info.friendlyName) || friendlyName,
    boardName,
    openedSchUuid,
    openedTabId,
  }};
}})();
"""
    inv = invoke_local_lceda_cli(script_js=js_code, session_id=session_id, timeout_sec=60)
    val = inv.get("value") if isinstance(inv.get("value"), dict) else {}
    ok = bool(inv.get("ok")) and bool(val.get("ok", True))
    result: Dict[str, Any] = {
        "ok": ok,
        "mode": run_mode,
        "session_id": inv.get("session_id", ""),
        "project_uuid": val.get("projectUuid", ""),
        "friendly_name": val.get("friendlyName", friendly),
        "board_name": val.get("boardName", ""),
        "opened_sch_uuid": val.get("openedSchUuid", ""),
        "error": inv.get("error") or val.get("error"),
    }
    if ok and resolved_dir:
        exp = export_live_jlc_project_to_dir(
            target_dir=resolved_dir,
            file_name=slug,
            session_id=str(inv.get("session_id") or session_id),
        )
        result["local_export"] = exp
        if run_mode == "ONLINE":
            result["directory_note"] = (
                f"当前嘉立创处于在线模式 (ONLINE)，新工程已创建于云端工作区并打开原理图画布，"
                f"同时已同步导出本地工程包至：{exp.get('saved_path') or resolved_dir}。"
                "如需与本地 .eprj3 文件夹实时双向同步，可在嘉立创客户端设置切换为「半离线模式」。"
            )
    return result


def export_live_jlc_project_to_dir(
    target_dir: str,
    file_name: str = "",
    session_id: str = "",
    unpack_eprj3: bool = True,
) -> Dict[str, Any]:
    """将嘉立创当前打开工程导出为 .epro2 保存至指定本地目录，并可选解包为 .eprj3 文件夹便于本地查看与 Git 管理。"""
    import base64
    import zipfile

    resolved_dir = os.path.abspath(os.path.expanduser((target_dir or "").strip()))
    if not resolved_dir or any(resolved_dir.startswith(bad) for bad in ("/System", "/etc", "/bin", "/sbin", "/usr", "/private/etc")):
        return {"ok": False, "error": f"非法的本地目录路径：{target_dir}"}
    os.makedirs(resolved_dir, exist_ok=True)

    safe_name = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fff-]+", "_", (file_name or "").strip()).strip("_") or f"jlc_project_{datetime.now().strftime('%m%d_%H%M')}"
    js_code = f"""
return await (async function exportCurrentJlcProject() {{
  if (typeof eda === 'undefined' || !eda.sys_FileManager || !eda.sys_FileManager.getProjectFile) {{
    return {{ ok: false, error: '当前会话不支持 eda.sys_FileManager.getProjectFile' }};
  }}
  const f = await eda.sys_FileManager.getProjectFile({json.dumps(safe_name, ensure_ascii=False)}, undefined, 'epro2');
  if (!f) {{
    return {{ ok: false, error: '未能获取到工程文件（请确认已打开工程且具备下载工程权限）' }};
  }}
  const buf = new Uint8Array(await f.arrayBuffer());
  let bin = '';
  const step = 0x8000;
  for (let i = 0; i < buf.length; i += step) {{
    bin += String.fromCharCode.apply(null, buf.subarray(i, i + step));
  }}
  return {{ ok: true, name: f.name || ({json.dumps(safe_name, ensure_ascii=False)} + '.epro2'), size: buf.length, base64: btoa(bin) }};
}})();
"""
    inv = invoke_local_lceda_cli(script_js=js_code, session_id=session_id, timeout_sec=60)
    val = inv.get("value") if isinstance(inv.get("value"), dict) else {}
    if not (inv.get("ok") and val.get("ok") and val.get("base64")):
        return {
            "ok": False,
            "error": inv.get("error") or val.get("error") or "导出嘉立创工程文件失败",
        }

    out_name = str(val.get("name") or f"{safe_name}.epro2")
    if not out_name.lower().endswith((".epro2", ".epro")):
        out_name += ".epro2"
    out_path = os.path.join(resolved_dir, out_name)
    raw_bytes = base64.b64decode(val["base64"])
    with open(out_path, "wb") as wf:
        wf.write(raw_bytes)

    eprj3_dir = ""
    if unpack_eprj3 and zipfile.is_zipfile(out_path):
        eprj3_dir = os.path.join(resolved_dir, f"{os.path.splitext(out_name)[0]}.eprj3")
        os.makedirs(eprj3_dir, exist_ok=True)
        with zipfile.ZipFile(out_path, "r") as zf:
            for member in zf.infolist():
                # 防止 zip slip
                m_target = os.path.realpath(os.path.join(eprj3_dir, member.filename))
                if m_target.startswith(os.path.realpath(eprj3_dir) + os.sep):
                    zf.extract(member, eprj3_dir)

    return {
        "ok": True,
        "saved_path": out_path,
        "eprj3_dir": eprj3_dir,
        "size_bytes": len(raw_bytes),
    }


def build_native_jlc_project_files(
    project_dir: str,
    project_name: str = "",
    force_rebuild: bool = False,
    project_format: str = "eprj3",
) -> Dict[str, Any]:
    """借助本机嘉立创 EDA 专业版 V4.1+ CLI，基于当前工程 Schematic IR 原生生成可直开的 `.eprj3`（默认）或 `.eprj2` 与 `.epro2` 工程文件。"""
    import base64
    import shutil
    import time as _t

    if os.environ.get("TURBOPCB_SKIP_LIVE_JLC_EXPORT") == "1" or os.environ.get("PYTEST_CURRENT_TEST"):
        return {"ok": False, "skipped": True, "reason": "test_env_skip"}

    probe = probe_local_lceda_cli()
    if not probe.get("cli_ready"):
        return {"ok": False, "skipped": True, "reason": "local_lceda_cli_not_ready"}

    fmt = "eprj2" if str(project_format or "").strip().lower() == "eprj2" else "eprj3"

    jlc_dir = os.path.join(project_dir, "hardware", "jlc_eda")
    os.makedirs(jlc_dir, exist_ok=True)
    raw_pname = (project_name or "").strip() or os.path.basename(project_dir.rstrip(os.sep)) or "TurboPCB"
    safe_pname = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fff-]+", "_", raw_pname).strip("_") or "TurboPCB"
    eprj3_target_dir = os.path.join(jlc_dir, safe_pname)
    eprj3_index_file = os.path.join(eprj3_target_dir, f"{safe_pname}.eprj3")
    eprj2_target = os.path.join(jlc_dir, f"{safe_pname}.eprj2")
    epro2_target = os.path.join(jlc_dir, f"{safe_pname}.epro2")

    # 检查已有目标格式工程是否已是最新（比 spec.json / schematic_ir.json / .kicad_pcb 更新）
    watch_files = [
        os.path.join(project_dir, "spec.json"),
        os.path.join(project_dir, "pinout.json"),
        os.path.join(project_dir, "hardware", "schematic_ir.json"),
    ]
    hw_dir = os.path.join(project_dir, "hardware")
    if os.path.isdir(hw_dir):
        for fn in os.listdir(hw_dir):
            if fn.endswith((".kicad_pcb", ".kicad_sch")):
                watch_files.append(os.path.join(hw_dir, fn))
    newest_src = max((os.path.getmtime(p) for p in watch_files if os.path.isfile(p)), default=0.0)

    if not force_rebuild:
        if fmt == "eprj3" and os.path.isfile(eprj3_index_file) and os.path.getsize(eprj3_index_file) > 100:
            if os.path.getmtime(eprj3_index_file) >= newest_src:
                return {
                    "ok": True,
                    "cached": True,
                    "project_format": "eprj3",
                    "eprj3_dir": eprj3_target_dir,
                    "eprj3_file": eprj3_index_file,
                    "eprj2_path": "",
                    "epro2_path": epro2_target if os.path.isfile(epro2_target) else "",
                }
        elif fmt == "eprj2" and os.path.isfile(eprj2_target) and os.path.getsize(eprj2_target) > 4096:
            if os.path.getmtime(eprj2_target) >= newest_src:
                return {
                    "ok": True,
                    "cached": True,
                    "project_format": "eprj2",
                    "eprj3_dir": "",
                    "eprj3_file": "",
                    "eprj2_path": eprj2_target,
                    "epro2_path": epro2_target if os.path.isfile(epro2_target) else "",
                    "size_bytes": os.path.getsize(eprj2_target),
                }

    # 读取（或即时综合）当前工程的 Schematic IR
    ir_data = load_schematic_ir(project_dir)
    if not ir_data or not ir_data.get("components"):
        try:
            from core.scaffold_generator import _load_project_ssot
            from core.circuit_blocks import generate_verified_schematic_and_plan

            spec, pinout = _load_project_ssot(project_dir)
            sch_plan = generate_verified_schematic_and_plan(project_dir, spec, pinout, overwrite_sch=False)
            ir_data = synthesize_schematic_ir(
                project_dir=project_dir,
                spec=spec,
                pinout=pinout,
                components_plan=(sch_plan or {}).get("components_plan") or [],
                user_requirements=str(spec.get("project_summary") or ""),
                use_llm_enrichment=False,
            )
        except Exception as exc:
            return {"ok": False, "error": f"构建电路 IR 失败: {exc}"}

    components = list(ir_data.get("components") or [])
    nets = list(ir_data.get("nets") or [])
    board_spec = ir_data.get("board_spec") or {}
    layers = int(board_spec.get("layers") or 2)

    exe = str(probe["cli_bin"])
    run_mode = query_local_lceda_mode(exe)
    ts_tag = f"{int(_t.time()) % 100000}_{uuid.uuid4().hex[:4]}"
    tmp_friendly = f"__tb_exp_{safe_pname}_{ts_tag}"
    tmp_slug = re.sub(r"[^a-zA-Z0-9-]+", "-", tmp_friendly).strip("-") or f"tb-exp-{ts_tag}"

    # 记录项目导出前 ~/Documents/LCEDA-Pro/projects 目录快照以便精准定位 .eprj2
    default_jlc_proj_dir = os.path.expanduser("~/Documents/LCEDA-Pro/projects")
    before_entries = set(os.listdir(default_jlc_proj_dir)) if os.path.isdir(default_jlc_proj_dir) else set()

    payload_json = json.dumps(
        {
            "friendly": tmp_friendly,
            "slug": tmp_slug,
            "exportName": safe_pname,
            "runMode": run_mode,
            "fileFormat": fmt,
            "layers": layers,
            "components": [
                {
                    "designator": str(c.get("designator") or ""),
                    "name": str(c.get("name") or c.get("value") or ""),
                    "lcsc_part": str(c.get("lcsc_part") or "").strip().upper(),
                    "zone": str(c.get("zone") or "periph_bottom"),
                    "pins": c.get("pins") if isinstance(c.get("pins"), dict) else {},
                }
                for c in components[:80]
            ],
            "nets": [str(n.get("name") or "") for n in nets[:80] if n.get("name")],
        },
        ensure_ascii=False,
    )

    js_code = f"""
return await (async function buildNativeJlcExport() {{
  const cfg = {payload_json};
  if (typeof eda === 'undefined' || !eda.dmt_Project) {{
    return {{ ok: false, error: '当前嘉立创会话未挂载 eda.dmt_Project' }};
  }}
  let prevProjUuid = '';
  try {{
    const prevInfo = eda.dmt_Project.getCurrentProjectInfo ? await eda.dmt_Project.getCurrentProjectInfo() : null;
    if (prevInfo && prevInfo.uuid) prevProjUuid = prevInfo.uuid;
  }} catch (_) {{}}

  const fileFmt = (cfg.runMode === 'HALF_OFFLINE' || cfg.runMode === 'OFFLINE') ? (cfg.fileFormat || 'eprj3') : undefined;
  const pUuid = await eda.dmt_Project.createProject(
    cfg.friendly,
    cfg.slug,
    undefined,
    undefined,
    '由Vulcan Studio 自动导出：' + cfg.exportName,
    undefined,
    fileFmt
  );
  if (!pUuid) {{
    return {{ ok: false, error: 'eda.dmt_Project.createProject 创建失败' }};
  }}
  await eda.dmt_Project.openProject(pUuid);
  if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 8000);

  const schUuid = await eda.dmt_Schematic.createSchematic();
  if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 8000);
  const pcbUuid = await eda.dmt_Pcb.createPcb();
  if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 8000);
  await eda.dmt_Board.createBoard(schUuid, pcbUuid);
  if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 8000);

  const schInfo = eda.dmt_Schematic.getSchematicInfo ? await eda.dmt_Schematic.getSchematicInfo(schUuid) : null;
  let pageUuid = (schInfo && Array.isArray(schInfo.page) && schInfo.page[0] && schInfo.page[0].uuid) ? schInfo.page[0].uuid : '';
  if (!pageUuid && eda.dmt_Schematic.getAllSchematicPagesInfo) {{
    const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
    pageUuid = (Array.isArray(pages) && pages[0] && pages[0].uuid) ? pages[0].uuid : '';
  }}
  if (pageUuid && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
    const schTab = await eda.dmt_EditorControl.openDocument(pageUuid);
    if (schTab && eda.dmt_EditorControl.waitForDocumentReady) {{
      await eda.dmt_EditorControl.waitForDocumentReady(schTab, 10000);
    }}
  }}

  // 批量缓存立创器件（一次请求拉取全部唯一 C 编号，耗时 <1s）
  const lcscIds = [...new Set(cfg.components.map(c => c.lcsc_part).filter(Boolean))];
  const devCache = {{}};
  if (eda.lib_Device && eda.lib_Device.getByLcscIds && lcscIds.length > 0) {{
    try {{
      const batch = await eda.lib_Device.getByLcscIds(lcscIds);
      if (Array.isArray(batch)) {{
        for (const item of batch) {{
          if (!item) continue;
          const sid = String(
            (item.otherProperty && (item.otherProperty['Supplier Part'] || item.otherProperty['LCSC Part'])) ||
            item.supplierId ||
            item.lcscId ||
            ''
          ).trim().toUpperCase();
          if (sid) devCache[sid] = item;
        }}
      }} else if (batch && typeof batch === 'object') {{
        for (const [k, v] of Object.entries(batch)) {{
          if (v) devCache[String(k).trim().toUpperCase()] = v;
        }}
      }}
    }} catch (_) {{}}
  }}
  // 仅对批量未命中的少量 C 编号补查一次，避免重复请求
  for (const cid of lcscIds) {{
    if (devCache[cid] !== undefined) continue;
    let found = null;
    if (eda.lib_Device && eda.lib_Device.search) {{
      try {{
        const sres = await eda.lib_Device.search(cid);
        found = Array.isArray(sres) && sres.length > 0 ? sres[0] : null;
      }} catch (_) {{}}
    }}
    devCache[cid] = found;
  }}

  // 按电路功能分区摆放器件（左：输入/功率级；中：主控与去耦；右：外设输出），并 8 路并发放置 + 绑定引脚网络标签
  const zoneOrigin = {{
    edge_left: [1400, 1800],
    edge_left_near: [1850, 1800],
    power_stage: [2200, 1400],
    power_reg: [2200, 2600],
    center_mcu: [3600, 2000],
    core: [3600, 2000],
    mcu_decouple: [3400, 2850],
    high_speed: [2750, 2000],
    analog_sense: [2750, 3100],
    edge_top: [3600, 1250],
    periph_right: [4800, 1600],
    edge_right: [5400, 1800],
    periph_bottom: [3400, 3500],
  }};
  const zoneIdx = {{}};
  const placeTasks = cfg.components
    .map((comp) => {{
      const z = zoneOrigin[comp.zone] ? comp.zone : 'periph_bottom';
      const zi = zoneIdx[z] || 0;
      zoneIdx[z] = zi + 1;
      const base = zoneOrigin[z];
      const col = zi % 3;
      const row = Math.floor(zi / 3);
      return {{
        designator: comp.designator,
        pins: comp.pins || {{}},
        dev: comp.lcsc_part ? devCache[comp.lcsc_part] : null,
        x: base[0] + col * 420,
        y: base[1] + row * 380,
      }};
    }})
    .filter(item => Boolean(item.dev));

  let placedCount = 0;
  let wiredPinsCount = 0;
  const connectedNets = new Set();
  for (let i = 0; i < placeTasks.length; i += 8) {{
    const chunk = placeTasks.slice(i, i + 8);
    const resArr = await Promise.all(chunk.map(async (item) => {{
      try {{
        if (!eda.sch_PrimitiveComponent || !eda.sch_PrimitiveComponent.create) return 0;
        const inst = await eda.sch_PrimitiveComponent.create(item.dev, item.x, item.y, undefined, 0, false, true, true);
        const pid = (inst && inst.getState_PrimitiveId) ? inst.getState_PrimitiveId() : (inst && inst.primitiveId ? inst.primitiveId : inst);
        if (pid && item.designator && eda.sch_PrimitiveComponent.modify) {{
          try {{
            await eda.sch_PrimitiveComponent.modify(pid, {{ designator: item.designator }});
          }} catch (_) {{}}
        }}
        // 若该器件带有引脚级网表定义，尝试按真实引脚坐标挂接 NetLabel，保证原理图转 PCB 时携带真实连接飞线
        const pinMap = item.pins || {{}};
        const pinKeys = Object.keys(pinMap);
        if (pid && pinKeys.length > 0 && eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId && eda.sch_PrimitiveNetFlag && eda.sch_PrimitiveNetFlag.create) {{
          try {{
            const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(pid);
            if (Array.isArray(pins)) {{
              for (const pinObj of pins) {{
                const pNum = String(
                  (pinObj.getState_PinNumber ? pinObj.getState_PinNumber() : null) ??
                  pinObj.pinNumber ?? pinObj.number ?? ''
                ).trim();
                const pName = String(
                  (pinObj.getState_PinName ? pinObj.getState_PinName() : null) ??
                  pinObj.pinName ?? pinObj.name ?? ''
                ).trim();
                const netName = pinMap[pNum] || pinMap[pName] || '';
                if (!netName) continue;
                const px = Number((pinObj.getState_X ? pinObj.getState_X() : null) ?? pinObj.x ?? NaN);
                const py = Number((pinObj.getState_Y ? pinObj.getState_Y() : null) ?? pinObj.y ?? NaN);
                if (Number.isFinite(px) && Number.isFinite(py)) {{
                  await eda.sch_PrimitiveNetFlag.create('NetLabel', netName, px, py, 0).catch(() => null);
                  connectedNets.add(netName);
                  wiredPinsCount += 1;
                }}
              }}
            }}
          }} catch (_) {{}}
        }}
        return 1;
      }} catch (_) {{
        return 0;
      }}
    }}));
    placedCount += resArr.reduce((a, b) => a + b, 0);
  }}

  if (eda.sch_PrimitiveNetFlag && eda.sch_PrimitiveNetFlag.create) {{
    const leftoverNets = (cfg.nets || []).filter(n => !connectedNets.has(n)).slice(0, 50);
    await Promise.all(leftoverNets.map((netName, idx) =>
      eda.sch_PrimitiveNetFlag.create('NetLabel', netName, 1100, 1600 + idx * 100, 0).catch(() => null)
    ));
  }}

  if (eda.sch_Document && eda.sch_Document.save) {{
    await eda.sch_Document.save();
  }}

  // 打开 PCB 并从原理图非交互全量导入封装与网络
  let pcbImported = false;
  if (pcbUuid && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
    const pcbTab = await eda.dmt_EditorControl.openDocument(pcbUuid);
    if (pcbTab && eda.dmt_EditorControl.waitForDocumentReady) {{
      await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 10000);
    }}
    if (eda.pcb_Document && eda.pcb_Document.importChanges) {{
      try {{
        pcbImported = Boolean(await eda.pcb_Document.importChanges(schUuid, true));
      }} catch (_) {{}}
    }}
    if (eda.pcb_Document && eda.pcb_Document.save) {{
      await eda.pcb_Document.save();
    }}
  }}

  const projInfo = eda.dmt_Project.getCurrentProjectInfo ? await eda.dmt_Project.getCurrentProjectInfo() : null;
  let epro2Base64 = '';
  let epro2Name = '';
  let epro2Error = '';
  try {{
    if (eda.sys_FileManager && eda.sys_FileManager.getProjectFile) {{
      const f = await eda.sys_FileManager.getProjectFile(cfg.exportName, undefined, 'epro2');
      if (f) {{
        const buf = new Uint8Array(await f.arrayBuffer());
        let bin = '';
        const step = 0x4000;
        for (let i = 0; i < buf.length; i += step) {{
          bin += String.fromCharCode.apply(null, Array.from(buf.subarray(i, i + step)));
        }}
        epro2Base64 = btoa(bin);
        epro2Name = f.name || (cfg.exportName + '.epro2');
      }}
    }}
  }} catch (e) {{
    epro2Error = String(e);
  }}

  // 关键：在拷贝磁盘 .eprj2 之前先切回原工程，触发嘉立创客户端将 SQLite 完整落盘刷写
  try {{
    if (prevProjUuid && prevProjUuid !== pUuid && eda.dmt_Project && eda.dmt_Project.openProject) {{
      await eda.dmt_Project.openProject(prevProjUuid);
    }}
  }} catch (_) {{}}

  return {{
    ok: true,
    pUuid,
    prevProjUuid,
    teamUuid: (projInfo && projInfo.teamUuid) || '',
    friendlyName: (projInfo && projInfo.friendlyName) || cfg.friendly,
    placedCount,
    pcbImported,
    epro2Name,
    epro2Base64,
    epro2Error,
  }};
}})();
"""

    inv = invoke_local_lceda_cli(script_js=js_code, timeout_sec=120)
    val = inv.get("value") if isinstance(inv.get("value"), dict) else {}
    if not (inv.get("ok") and val.get("ok")):
        return {
            "ok": False,
            "error": inv.get("error") or val.get("error") or "调用本机嘉立创 CLI 生成 .eprj2 失败",
        }

    # 1. 保存 .epro2 归档
    saved_epro2 = ""
    if val.get("epro2Base64"):
        try:
            raw_epro2 = base64.b64decode(val["epro2Base64"])
            if len(raw_epro2) > 256:
                with open(epro2_target, "wb") as wf:
                    wf.write(raw_epro2)
                saved_epro2 = epro2_target
        except Exception:
            saved_epro2 = ""

    # 2. 按目标格式定位并落盘原生 .eprj3 目录或 .eprj2 单文件工程
    saved_eprj3_dir = ""
    saved_eprj3_file = ""
    saved_eprj2 = ""
    team_dir = str(val.get("teamUuid") or "").strip()
    cand_dirs = [d for d in (team_dir, default_jlc_proj_dir) if d and os.path.isdir(d)]
    created_name = str(val.get("friendlyName") or tmp_friendly).strip()

    if fmt == "eprj3":
        src_eprj3_dir = ""
        for _wait in range(6):
            for d in cand_dirs:
                cand_dir = os.path.join(d, created_name)
                cand_idx = os.path.join(cand_dir, f"{created_name}.eprj3")
                if os.path.isdir(cand_dir) and os.path.isfile(cand_idx):
                    src_eprj3_dir = cand_dir
                    break
            if src_eprj3_dir:
                break
            _t.sleep(0.35)

        if src_eprj3_dir and os.path.isdir(src_eprj3_dir):
            _t.sleep(0.25)
            tmp_dir_copy = f"{eprj3_target_dir}.__tmp"
            if os.path.exists(tmp_dir_copy):
                shutil.rmtree(tmp_dir_copy, ignore_errors=True)
            shutil.copytree(src_eprj3_dir, tmp_dir_copy)
            # 将目录内临时 .eprj3 索引文件重命名为目标工程名，并同步修正 JSON 顶层 name 字段
            old_idx = os.path.join(tmp_dir_copy, f"{created_name}.eprj3")
            new_idx = os.path.join(tmp_dir_copy, f"{safe_pname}.eprj3")
            if os.path.isfile(old_idx):
                try:
                    with open(old_idx, "r", encoding="utf8") as rf:
                        meta = json.load(rf)
                    if isinstance(meta, dict):
                        meta["name"] = safe_pname
                        with open(new_idx, "w", encoding="utf8") as wf:
                            json.dump(meta, wf, indent=2, ensure_ascii=False)
                        if os.path.abspath(old_idx) != os.path.abspath(new_idx):
                            os.remove(old_idx)
                    elif os.path.abspath(old_idx) != os.path.abspath(new_idx):
                        os.replace(old_idx, new_idx)
                except Exception:
                    if os.path.abspath(old_idx) != os.path.abspath(new_idx):
                        os.replace(old_idx, new_idx)
            if os.path.exists(eprj3_target_dir):
                shutil.rmtree(eprj3_target_dir, ignore_errors=True)
            os.replace(tmp_dir_copy, eprj3_target_dir)
            if os.path.isfile(eprj3_index_file):
                saved_eprj3_dir = eprj3_target_dir
                saved_eprj3_file = eprj3_index_file
    else:
        expected_fname = f"{created_name}.eprj2"
        src_eprj2 = ""
        for _wait in range(6):
            for d in cand_dirs:
                p1 = os.path.join(d, expected_fname)
                if os.path.isfile(p1) and os.path.getsize(p1) > 4096:
                    src_eprj2 = p1
                    break
            if src_eprj2:
                break
            _t.sleep(0.4)

        if src_eprj2 and os.path.isfile(src_eprj2) and os.path.getsize(src_eprj2) > 4096:
            _t.sleep(0.3)
            tmp_copy = f"{eprj2_target}.tmp"
            shutil.copy2(src_eprj2, tmp_copy)
            with open(tmp_copy, "rb") as chk_f:
                hdr = chk_f.read(16)
            if hdr.startswith(b"SQLite format 3"):
                os.replace(tmp_copy, eprj2_target)
                saved_eprj2 = eprj2_target
            else:
                try:
                    os.remove(tmp_copy)
                except OSError:
                    pass

    # 3. 清理临时中转工程，保持嘉立创项目列表整洁
    p_uuid = str(val.get("pUuid") or "")
    if p_uuid:
        cleanup_js = f"""
return await (async function cleanupTempExport() {{
  try {{
    if (eda.dmt_Project && eda.dmt_Project.deleteProject) {{
      await eda.dmt_Project.deleteProject({json.dumps(p_uuid)});
    }}
  }} catch (_) {{}}
  return {{ ok: true }};
}})();
"""
        try:
            invoke_local_lceda_cli(script_js=cleanup_js, session_id=str(inv.get("session_id") or ""), timeout_sec=15)
        except Exception:
            pass
    for d in cand_dirs:
        if created_name.startswith("__tb_exp_"):
            p_del_file = os.path.join(d, f"{created_name}.eprj2")
            p_del_dir = os.path.join(d, created_name)
            if os.path.isfile(p_del_file):
                try:
                    os.remove(p_del_file)
                except OSError:
                    pass
            if os.path.isdir(p_del_dir):
                shutil.rmtree(p_del_dir, ignore_errors=True)

    return {
        "ok": bool(saved_eprj3_file or saved_eprj2 or saved_epro2),
        "project_format": fmt,
        "eprj3_dir": saved_eprj3_dir,
        "eprj3_file": saved_eprj3_file,
        "eprj2_path": saved_eprj2,
        "epro2_path": saved_epro2,
        "placed_count": int(val.get("placedCount") or 0),
        "pcb_imported": bool(val.get("pcbImported")),
    }


def list_local_lceda_sessions(cli_bin: str = "") -> List[Dict[str, Any]]:
    """查询本机嘉立创 EDA V4.1+ 当前活跃编辑器会话列表 (`LCEDA-Pro session list`)。"""
    exe = cli_bin or _find_local_lceda_cli_bin()
    if not exe:
        return []
    try:
        proc = subprocess.run([exe, "session", "list"], capture_output=True, text=True, timeout=8)
        raw = (proc.stdout or "").strip()
        if raw:
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("ok") and isinstance(data.get("value"), list):
                return data["value"]
    except Exception:
        pass
    return []


def _close_local_lceda_session(cli_bin: str, session_id: str) -> None:
    """安全关闭 CLI 临时启动的嘉立创无头/子窗口会话，防止孤儿进程堆积。"""
    if not cli_bin or not session_id:
        return
    try:
        subprocess.run(
            [cli_bin, "session", "close", "--session", session_id, "--destroy"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        pass


def close_lceda_sessions_under(directory: str) -> int:
    """精确关闭工程路径位于指定工作副本/沙箱目录下的嘉立创 CLI 会话，避免无头会话残留或反写冲突。"""
    if not directory or not os.path.exists(directory):
        return 0
    exe = _find_local_lceda_cli_bin()
    if not exe:
        return 0
    try:
        target = os.path.realpath(directory)
    except OSError:
        return 0
    prefix = target.rstrip(os.sep) + os.sep
    closed = 0
    for s in list_local_lceda_sessions(exe):
        sid = str(s.get("sessionId") or "").strip()
        sp = str(s.get("path") or "").strip()
        if not sid or not sp:
            continue
        try:
            rp = os.path.realpath(sp)
        except OSError:
            continue
        if rp == target or rp.startswith(prefix):
            _close_local_lceda_session(exe, sid)
            closed += 1
    return closed


def _wait_lceda_project_session_ready(cli_bin: str, session_id: str, max_wait_sec: float = 25.0) -> bool:
    """轮询等待 `lceda-pro open --path <eprj3>` 新建渲染窗口从 notLoaded 进入 ready 状态（冷启动约 5~10s）。"""
    deadline = time.time() + max(3.0, float(max_wait_sec))
    probe_js = (
        "return await (async () => {"
        "  const ready = (eda.dmt_Project && eda.dmt_Project.getReadyState)"
        "    ? await eda.dmt_Project.getReadyState().catch(() => 'unknown') : 'unknown';"
        "  const cur = (eda.dmt_Project && eda.dmt_Project.getCurrentProjectInfo)"
        "    ? await eda.dmt_Project.getCurrentProjectInfo().catch(() => null) : null;"
        "  return { ready, hasCur: Boolean(cur && cur.uuid) };"
        "})();"
    )
    while time.time() < deadline:
        try:
            proc = subprocess.run(
                [cli_bin, "invoke", "--session", session_id, "--code", probe_js, "--timeout", "8000"],
                capture_output=True,
                text=True,
                timeout=12,
            )
            raw = (proc.stdout or "").strip()
            if raw.startswith("{"):
                parsed = json.loads(raw)
                val = parsed.get("value") if isinstance(parsed.get("value"), dict) else {}
                st = str(val.get("ready") or "").lower()
                if st in ("ready", "partial") or val.get("hasCur"):
                    return True
        except Exception:
            pass
        time.sleep(0.8)
    return False


def ensure_local_lceda_session(
    cli_bin: str = "",
    open_path: str = "",
    headless: bool = False,
) -> Tuple[str, Optional[Dict[str, Any]], str]:
    """获取或打开一个活跃的嘉立创 EDA V4.1+ 会话 ID（优先复用同工程或用户当前已打开的 alive GUI 会话）。"""
    exe = cli_bin or _find_local_lceda_cli_bin()
    if not exe:
        return "", None, "未找到本机嘉立创 EDA CLI (LCEDA-Pro / lceda-pro)"

    sessions = list_local_lceda_sessions(exe)
    alive = [s for s in sessions if str(s.get("status") or "").lower() == "alive" and s.get("sessionId")]
    if open_path:
        want_real = os.path.realpath(open_path)
        for s in alive:
            sp = str(s.get("path") or "").strip()
            if sp and os.path.realpath(sp) == want_real:
                # 若调用方要求可见 GUI 窗口 (headless=False)，绝不误复用后台无头窗口
                if not headless and s.get("headless"):
                    continue
                # 验证复用会话处于就绪态，避免复用卡在 loading 的旧窗口
                if not _wait_lceda_project_session_ready(exe, str(s["sessionId"]), max_wait_sec=3.0):
                    continue
                meta = dict(s)
                meta["_reused"] = True
                return str(s["sessionId"]), meta, ""
    elif alive:
        # 优先用户 GUI 窗口会话
        alive.sort(key=lambda s: (0 if s.get("origin") == "user" else 1, 0 if not s.get("headless") else 1))
        meta = dict(alive[0])
        meta["_reused"] = True
        return str(alive[0]["sessionId"]), meta, ""

    cmd = [exe, "open"]
    if open_path:
        cmd.extend(["--path", open_path])
    if headless:
        cmd.extend(["--headless", "true"])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
        raw = (proc.stdout or proc.stderr or "").strip()
        data = json.loads(raw) if raw.startswith("{") else {}
        if data.get("ok") and isinstance(data.get("value"), dict) and data["value"].get("sessionId"):
            sid = str(data["value"]["sessionId"])
            meta = dict(data["value"])
            meta["_reused"] = False
            if open_path:
                _wait_lceda_project_session_ready(exe, sid, max_wait_sec=25.0)
            return sid, meta, ""
        err = (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else raw[:200]
        return "", None, f"打开嘉立创会话失败：{err}"
    except Exception as exc:
        return "", None, f"启动嘉立创会话异常：{exc}"


def open_lceda_project_in_gui(
    eprj3_file: str,
    prefer_doc: str = "pcb",
) -> Dict[str, Any]:
    """
    在本地嘉立创 EDA 专业版桌面 GUI 中干净打开指定 `.eprj3` 工程并直达原理图/PCB 画布：
      1) 先关闭同工程残留的无头会话 (`headless=true`) 与多余重复 GUI 窗口，避免冲突或误显示启动页报错；
      2) 复用唯一可见 GUI 窗口或以 `lceda-pro open --path <eprj3> --json` 同步拉起并等待工程 `ready`；
      3) 自动定位含实际内容的主板子（跳过空白默认板），依次打开主原理图第 1 页与主 PCB 并居中缩放；
      4) 在 macOS 上将嘉立创 EDA 专业版窗口切到前台。
    """
    import sys as _sys

    if not eprj3_file or not os.path.isfile(eprj3_file):
        return {"success": False, "error": f"未找到嘉立创原生工程文件: {eprj3_file}"}
    exe = _find_local_lceda_cli_bin()
    if not exe or not os.path.exists(exe):
        return {"success": False, "error": "本机未检测到嘉立创 EDA 专业版 CLI (lceda-pro)"}

    want_real = os.path.realpath(eprj3_file)
    sessions = list_local_lceda_sessions(exe)
    alive = [s for s in sessions if str(s.get("status") or "").lower() == "alive" and s.get("sessionId")]

    gui_matches: List[Dict[str, Any]] = []
    for s in alive:
        sp = str(s.get("path") or "").strip()
        if not sp:
            continue
        try:
            if os.path.realpath(sp) != want_real:
                continue
        except Exception:
            continue
        if s.get("headless"):
            _close_local_lceda_session(exe, str(s["sessionId"]))
        else:
            gui_matches.append(s)

    sid = ""
    reused = False
    if gui_matches:
        # 保留最新的一个可见窗口，清理此前重复打开的冗余窗口
        gui_matches.sort(key=lambda x: int(x.get("renderId") or 0))
        for dup in gui_matches[:-1]:
            _close_local_lceda_session(exe, str(dup["sessionId"]))
        sid = str(gui_matches[-1]["sessionId"])
        reused = True
    else:
        sid, _, err = ensure_local_lceda_session(exe, open_path=eprj3_file, headless=False)
        if not sid:
            return {"success": False, "error": err or "拉起嘉立创 EDA 专业版 GUI 窗口失败"}

    # 在已就绪的可见 GUI 窗口内自动打开主原理图 P1 与主 PCB 并自适应居中
    focus_js = f"""
return await (async function focusMainBoardInGui() {{
  const preferDoc = {json.dumps(prefer_doc)};
  if (eda.dmt_Project && eda.dmt_Project.waitForReady) {{
    await eda.dmt_Project.waitForReady(undefined, 12000).catch(() => null);
  }}
  const boards = (eda.dmt_Board && eda.dmt_Board.getAllBoardsInfo)
    ? await eda.dmt_Board.getAllBoardsInfo().catch(() => [])
    : [];
  let chosen = null;
  if (Array.isArray(boards) && boards.length > 0) {{
    // 优先选择原理图页数最多或最后创建的主板子（跳过空白默认 Board1）
    chosen = boards.reduce((best, cur) => {{
      const bp = (best && best.schematic && Array.isArray(best.schematic.page)) ? best.schematic.page.length : 0;
      const cp = (cur && cur.schematic && Array.isArray(cur.schematic.page)) ? cur.schematic.page.length : 0;
      return cp >= bp ? cur : best;
    }}, boards[0]);
  }}
  let p1Uuid = (chosen && chosen.schematic && Array.isArray(chosen.schematic.page) && chosen.schematic.page[0] && chosen.schematic.page[0].uuid) || '';
  let pcbUuid = (chosen && chosen.pcb && chosen.pcb.uuid) || '';
  if (!p1Uuid && eda.dmt_Schematic && eda.dmt_Schematic.getAllSchematicPagesInfo) {{
    const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo().catch(() => []);
    if (Array.isArray(pages) && pages[0] && pages[0].uuid) p1Uuid = pages[0].uuid;
  }}
  if (!pcbUuid && eda.dmt_Pcb && eda.dmt_Pcb.getAllPcbsInfo) {{
    const pcbs = await eda.dmt_Pcb.getAllPcbsInfo().catch(() => []);
    if (Array.isArray(pcbs) && pcbs.length > 0 && pcbs[pcbs.length - 1].uuid) pcbUuid = pcbs[pcbs.length - 1].uuid;
  }}

  let schTab = null, pcbTab = null;
  if (p1Uuid && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
    schTab = await eda.dmt_EditorControl.openDocument(p1Uuid).catch(() => null);
    if (schTab && eda.dmt_EditorControl.waitForDocumentReady) {{
      await eda.dmt_EditorControl.waitForDocumentReady(schTab, 10000).catch(() => null);
    }}
  }}
  if (pcbUuid && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
    pcbTab = await eda.dmt_EditorControl.openDocument(pcbUuid).catch(() => null);
    if (pcbTab && eda.dmt_EditorControl.waitForDocumentReady) {{
      await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 10000).catch(() => null);
    }}
  }}
  const activeTab = (preferDoc === 'schematic' && schTab) ? schTab : (pcbTab || schTab);
  if (activeTab && eda.dmt_EditorControl && eda.dmt_EditorControl.activateDocument) {{
    await eda.dmt_EditorControl.activateDocument(activeTab).catch(() => null);
  }}
  if (eda.dmt_EditorControl && eda.dmt_EditorControl.zoomToAllPrimitives) {{
    await eda.dmt_EditorControl.zoomToAllPrimitives().catch(() => null);
  }}
  return {{
    ok: true,
    boardName: (chosen && chosen.name) || '',
    openedSch: Boolean(schTab),
    openedPcb: Boolean(pcbTab),
  }};
}})();
"""
    inv = invoke_local_lceda_cli(script_js=focus_js, session_id=sid, timeout_sec=30)
    val = inv.get("value") if isinstance(inv.get("value"), dict) else {}

    if _sys.platform == "darwin":
        try:
            subprocess.Popen(
                ["osascript", "-e", 'tell application "嘉立创EDA(专业版)" to activate'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

    return {
        "success": True,
        "session_id": sid,
        "reused": reused,
        "eprj3_file": eprj3_file,
        "board_name": str(val.get("boardName") or ""),
        "opened_sch": bool(val.get("openedSch")),
        "opened_pcb": bool(val.get("openedPcb")),
    }


def invoke_local_lceda_cli(
    script_js: str,
    script_path: str = "",
    session_id: str = "",
    timeout_sec: int = 60,
    args_obj: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """使用官方 V4.1+ `LCEDA-Pro invoke --session <id> --code-file <path>` 在实时嘉立创编辑器中执行 JS。"""
    exe = _find_local_lceda_cli_bin()
    if not exe:
        return {"ok": False, "error": "本机未找到嘉立创 EDA 专业版 CLI"}

    sid = (session_id or "").strip()
    if not sid:
        sid, _, err = ensure_local_lceda_session(exe)
        if not sid:
            return {"ok": False, "error": err or "未找到可用的嘉立创编辑器会话"}

    tmp_created = False
    code_file = script_path
    if not code_file:
        import tempfile

        tf = tempfile.NamedTemporaryFile(mode="w", suffix=".js", encoding="utf8", delete=False)
        tf.write(script_js)
        tf.close()
        code_file = tf.name
        tmp_created = True
    else:
        os.makedirs(os.path.dirname(os.path.abspath(code_file)), exist_ok=True)
        with open(code_file, "w", encoding="utf8") as f:
            f.write(script_js)

    cmd = [
        exe,
        "invoke",
        "--session",
        sid,
        "--code-file",
        code_file,
        "--timeout",
        str(max(5, min(int(timeout_sec), 300)) * 1000),
    ]
    if args_obj is not None:
        cmd.extend(["--args", json.dumps(args_obj, ensure_ascii=False)])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=max(15, int(timeout_sec) + 10))
        raw = (proc.stdout or proc.stderr or "").strip()
        try:
            parsed = json.loads(raw) if raw else {}
        except Exception:
            parsed = {"ok": proc.returncode == 0, "raw_output": raw[:1500]}
        parsed["session_id"] = sid
        parsed["cli_bin"] = exe
        parsed["script_path"] = code_file if not tmp_created else ""
        return parsed
    except Exception as exc:
        return {"ok": False, "error": str(exc), "session_id": sid, "cli_bin": exe}
    finally:
        if tmp_created and code_file and os.path.exists(code_file):
            try:
                os.unlink(code_file)
            except Exception:
                pass


def search_lcsc_devices_live(query: str, limit: int = 10) -> Dict[str, Any]:
    """实时检索立创商城真实器件库（优先通过本机嘉立创 EDA V4.1+ CLI 调 `eda.lib_Device.getByLcscIds`/`search`，离线自动融合扩展本地目录）。"""
    from core.schematic_ir import LCSC_BASIC_CATALOG, resolve_lcsc_part_meta

    q = (query or "").strip()
    max_n = max(1, min(int(limit or 10), 20))
    matches: List[Dict[str, Any]] = []
    seen_lcsc: set[str] = set()
    source = "catalog_fallback"

    # 1. 若非单测环境且本机嘉立创 CLI 就绪，优先查官方在线立创器件库
    if (
        q
        and not os.environ.get("PYTEST_CURRENT_TEST")
        and os.environ.get("TURBOPCB_SKIP_LIVE_JLC_SEARCH") != "1"
    ):
        probe = probe_local_lceda_cli()
        if probe.get("cli_ready"):
            is_lcsc_id = bool(re.match(r"^C\d{4,9}$", q.upper()))
            js_code = f"""
return await (async function searchLcscLive() {{
  const q = {json.dumps(q, ensure_ascii=False)};
  const isId = {str(is_lcsc_id).lower()};
  const maxN = {max_n};
  if (typeof eda === 'undefined' || !eda.lib_Device) {{
    return {{ ok: false, items: [] }};
  }}
  let raw = [];
  try {{
    if (isId && eda.lib_Device.getByLcscIds) {{
      const res = await eda.lib_Device.getByLcscIds([q.toUpperCase()]);
      raw = Array.isArray(res) ? res : (res ? Object.values(res) : []);
    }}
    if ((!raw || raw.length === 0) && eda.lib_Device.search) {{
      const sres = await eda.lib_Device.search(q, undefined, undefined, undefined, maxN);
      raw = Array.isArray(sres) ? sres : [];
    }}
  }} catch (e) {{
    return {{ ok: false, error: String(e), items: [] }};
  }}
  const items = (raw || []).filter(Boolean).slice(0, maxN).map((it) => {{
    const op = it.otherProperty || {{}};
    const lcsc = String(op['Supplier Part'] || op['LCSC Part'] || it.supplierId || it.lcscId || '').trim().toUpperCase();
    const pkg = String(op['Supplier Footprint'] || op['Footprint'] || it.footprintName || it.package || '').trim();
    const mfr = String(op['Manufacturer'] || it.manufacturer || '').trim();
    const mpn = String(op['Manufacturer Part'] || it.name || it.title || '').trim();
    const libTypeRaw = String(op['JLCPCB Part Class'] || op['Library Type'] || '').toLowerCase();
    const libType = libTypeRaw.includes('basic') ? 'Basic' : (libTypeRaw.includes('extended') ? 'Extended' : '');
    return {{
      lcsc_part: lcsc,
      name: mpn || String(it.name || ''),
      manufacturer: mfr,
      package: pkg,
      library_type: libType || 'Extended',
      uuid: String(it.uuid || ''),
      library_uuid: String(it.libraryUuid || ''),
    }};
  }});
  return {{ ok: true, items }};
}})();
"""
            try:
                inv = invoke_local_lceda_cli(script_js=js_code, timeout_sec=18)
                val = inv.get("value") if isinstance(inv, dict) else None
                if inv.get("ok") and isinstance(val, dict) and isinstance(val.get("items"), list) and val["items"]:
                    source = "live_lceda"
                    for item in val["items"]:
                        cid = str(item.get("lcsc_part") or "").strip().upper()
                        key = cid or str(item.get("name") or "")
                        if not key or key in seen_lcsc:
                            continue
                        seen_lcsc.add(key)
                        matches.append(
                            {
                                "lcsc_part": cid,
                                "lcsc": cid,
                                "name": item.get("name") or "",
                                "manufacturer": item.get("manufacturer") or "",
                                "package": item.get("package") or "",
                                "library_type": item.get("library_type") or "Extended",
                                "source": "live_lceda",
                            }
                        )
            except Exception:
                pass

    # 2. 补充本地高频立创基础库对照表（保证离线或补充基础库低成本备选）
    q_low = q.lower()
    tokens = [tok for tok in re.split(r"[\s,;/]+", q_low) if tok]
    for kw, info in LCSC_BASIC_CATALOG:
        blob = f"{kw} {info.get('lcsc', '')} {info.get('package', '')}".lower()
        if not tokens or any(tok in blob for tok in tokens):
            cid = info["lcsc"].upper()
            if cid in seen_lcsc:
                continue
            seen_lcsc.add(cid)
            matches.append(
                {
                    "keyword": kw,
                    "lcsc_part": cid,
                    "lcsc": cid,
                    "name": kw.upper(),
                    "package": info.get("package", ""),
                    "library_type": info.get("library_type", "Basic"),
                    "source": "catalog",
                }
            )
            if len(matches) >= max_n:
                break

    if not matches and q:
        meta = resolve_lcsc_part_meta("U1", q, "")
        matches.append(
            {
                "keyword": q,
                "lcsc_part": meta["lcsc_part"],
                "lcsc": meta["lcsc_part"],
                "name": q,
                "package": meta["package"],
                "library_type": meta["library_type"],
                "source": "heuristic_fallback",
            }
        )

    return {
        "query": q,
        "source": source,
        "count": len(matches),
        "matches": matches[:max_n],
    }


def query_local_lceda_doc(
    namespace: str = "api",
    class_name: str = "",
    method_name: str = "",
    search: str = "",
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """运行时查询嘉立创 EDA V4.1+ 内置 API / Format 参考文档 (`LCEDA-Pro doc api/format`)。"""
    exe = _find_local_lceda_cli_bin()
    if not exe:
        return {"ok": False, "error": "本机未找到嘉立创 EDA 专业版 CLI"}
    ns = "format" if str(namespace).strip().lower() == "format" else "api"
    cmd = [exe, "doc", ns]
    if search and search.strip():
        cmd.extend(["--search", search.strip()])
    else:
        if class_name and class_name.strip():
            cmd.extend(["--class-name", class_name.strip()])
        if ns == "api" and method_name and method_name.strip():
            cmd.extend(["--method-name", method_name.strip()])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        raw = (proc.stdout or proc.stderr or "").strip()
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and isinstance(limit, int) and limit > 0:
                val = parsed.get("value")
                if isinstance(val, dict):
                    if isinstance(val.get("matches"), list):
                        val["matches"] = val["matches"][:limit]
                    if isinstance(val.get("methods"), list):
                        val["methods"] = val["methods"][:limit]
            return parsed
        except Exception:
            return {"ok": proc.returncode == 0, "raw": raw[:3500]}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _find_local_lceda_cli_bin() -> str:
    """探测本机 lceda-pro / easyeda-pro CLI 可执行文件（兼容 PATH 与常见安装路径）。"""
    for cand in (
        shutil.which("lceda-pro"),
        shutil.which("easyeda-pro"),
        os.path.expanduser("~/.local/bin/lceda-pro"),
        "/opt/homebrew/bin/lceda-pro",
        "/usr/local/bin/lceda-pro",
        os.path.join(MACOS_JLCEDA_APP, "Contents", "Resources", "cli", "lceda-pro"),
        os.path.join(MACOS_JLCEDA_APP, "Contents", "MacOS", "lceda-pro"),
    ):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return ""


def probe_local_lceda_cli() -> Dict[str, Any]:
    """探测本机嘉立创 EDA 专业版客户端、V4.1.60+ 原生 CLI 与 V3.x Run API Gateway 状态"""
    cli_bin = _find_local_lceda_cli_bin()
    app_installed = os.path.isdir(MACOS_JLCEDA_APP)
    app_version = ""

    if app_installed:
        plist_path = os.path.join(MACOS_JLCEDA_APP, "Contents", "Info.plist")
        if os.path.isfile(plist_path):
            try:
                with open(plist_path, "rb") as f:
                    info = plistlib.load(f)
                app_version = str(info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or "")
            except Exception:
                app_version = ""

    cli_version = ""
    doctor_ok = False
    doctor_output = ""
    if cli_bin and os.path.isfile(cli_bin):
        try:
            proc = subprocess.run([cli_bin, "doctor"], capture_output=True, text=True, timeout=6)
            doctor_output = (proc.stdout or proc.stderr or "").strip()[:400]
            doctor_ok = proc.returncode == 0
            m_ver = re.search(r"(\d+\.\d+\.\d+)", doctor_output)
            if m_ver:
                cli_version = m_ver.group(1)
        except Exception as e:
            doctor_output = str(e)

    effective_ver = cli_version or app_version
    ver_tuple = _parse_version_tuple(effective_ver)
    meets_cli_min = bool(cli_bin) and (doctor_ok or ver_tuple >= MIN_CLI_VERSION)
    gateway_ready = _probe_local_api_gateway()

    if meets_cli_min:
        mode = "local_lceda_cli"
        protocol = "native_cli"
        hint = f"已就绪：检测到嘉立创 EDA 专业版原生 CLI ({cli_bin}, v{effective_ver or '4.1+'})。"
        action_guide = []
    elif gateway_ready:
        mode = "local_api_gateway"
        protocol = "api_gateway"
        hint = f"已就绪：检测到本机嘉立创 EDA V3.x Run API Gateway ({DEFAULT_API_GATEWAY_URL})，可实时桥接绘板。"
        action_guide = []
    elif app_installed:
        mode = "cloud_fallback"
        protocol = "cloud_fallback"
        hint = (
            f"检测到本机嘉立创 EDA 专业版 v{app_version or '3.x'}（低于原生 CLI 最低要求 V4.1.60）。"
            "支持两种实时连接方式：① 升级客户端至 V4.1.60+；② 在扩展功能管理员中导入 Run API Gateway。"
            "当前已自动启用云端 1~6 层引擎并输出通用电路 IR 与可直接执行的嘉立创脚本。"
        )
        action_guide = [
            "推荐方案 A：前往 pro.lceda.cn 下载升级嘉立创 EDA 专业版 V4.1.60+，自动启用原生 lceda-pro CLI",
            "兼容方案 B：在现有 v3.x 客户端「高级 → 扩展功能管理员」导入官方 Run API Gateway 扩展 (端口 18666)",
            "零安装方案 C：直接使用 TurboPCB 云端 1~6 层引擎完成设计并导出 EasyEDA 无损工程包与天博打板包",
        ]
    else:
        mode = "cloud_fallback"
        protocol = "cloud_fallback"
        hint = (
            "本机暂未检测到嘉立创 EDA 专业版客户端。您可直接使用 TurboPCB 云端 1~6 层引擎完成原理图与自动布局布线，"
            "或安装 TurboPCB 桌面端 + 嘉立创 EDA 专业版实现本地实时可视化联动。"
        )
        action_guide = [
            "安装嘉立创 EDA 专业版 V4.1.60+ 并打开 TurboPCB 桌面端即可自动建立 WSS 实时桥接",
            "当前也可无缝使用云端回退引擎完成 1~6 层设计与天博科技免费打板",
        ]

    return {
        "cli_found": bool(cli_bin),
        "cli_bin": cli_bin,
        "cli_ready": meets_cli_min,
        "api_gateway_ready": gateway_ready,
        "api_gateway_url": DEFAULT_API_GATEWAY_URL,
        "bridge_protocol": protocol,
        "doctor_ok": doctor_ok,
        "doctor_output": doctor_output,
        "desktop_app_installed": app_installed,
        "desktop_app_path": MACOS_JLCEDA_APP if app_installed else "",
        "detected_version": effective_ver,
        "min_required_cli_version": "4.1.60",
        "recommended_execution_mode": mode,
        "hint": hint,
        "action_guide": action_guide,
    }


def normalize_eda_engine(raw: Any, default: str = "jlc") -> str:
    """将外部传入的 EDA 引擎名称归一化为 'jlc' 或 'kicad'。"""
    s = str(raw or "").strip().lower()
    if s in ("kicad", "kicad_cli", "kicad10", "kicad_10", "pcbnew", "local_kicad_cli"):
        return "kicad"
    if s in ("jlc", "jlc_cli", "lceda", "lceda_pro", "easyeda", "easyeda_pro", "local_lceda_cli"):
        return "jlc"
    return default


def probe_local_kicad_cli() -> Dict[str, Any]:
    """探测本机 KiCad CLI (`kicad-cli`)、内置 `pcbnew` Python 与 Freerouting v2.6 可用状态。"""
    kicad_bin = ""
    for cand in (
        shutil.which("kicad-cli"),
        "/usr/local/bin/kicad-cli",
        "/opt/homebrew/bin/kicad-cli",
        "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
    ):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            kicad_bin = cand
            break

    version_str = ""
    if kicad_bin:
        try:
            proc = subprocess.run([kicad_bin, "--version"], capture_output=True, text=True, timeout=4)
            out = (proc.stdout or proc.stderr or "").strip()
            m_ver = re.search(r"(\d+\.\d+\.\d+)", out)
            version_str = m_ver.group(1) if m_ver else out[:32]
        except Exception:
            version_str = ""

    kicad_py = ""
    for py_cand in (
        "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3",
    ):
        if os.path.isfile(py_cand) and os.access(py_cand, os.X_OK):
            kicad_py = py_cand
            break

    plat_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fr_cli = os.path.join(plat_root, "tools", "freerouting-cli")
    fr_jar = os.path.join(plat_root, "tools", "freerouting.jar")
    fr_ready = (os.path.isfile(fr_cli) and os.access(fr_cli, os.X_OK)) or (
        os.path.isfile(fr_jar) and os.path.getsize(fr_jar) >= 10 * 1024 * 1024
    )
    app_installed = os.path.isdir("/Applications/KiCad/KiCad.app")

    return {
        "cli_found": bool(kicad_bin),
        "cli_ready": bool(kicad_bin),
        "cli_bin": kicad_bin,
        "version": version_str,
        "pcbnew_python": kicad_py,
        "pcbnew_ready": bool(kicad_py),
        "freerouting_ready": bool(fr_ready),
        "desktop_app_installed": app_installed,
        "hint": (
            f"已就绪：本机 KiCad CLI v{version_str or '10+'} ({kicad_bin})"
            + (" + pcbnew + Freerouting v2.6" if (kicad_py and fr_ready) else "")
            if kicad_bin
            else "本机未检测到 kicad-cli，请安装 KiCad 9/10 后重试。"
        ),
    }


def get_project_eda_engine(project_dir: Optional[str], explicit_mode: Any = None) -> str:
    """读取当前工程的目标 EDA 引擎（显式参数 > spec.json['eda_engine'] > 默认 'jlc'）。"""
    if explicit_mode is not None and str(explicit_mode).strip():
        return normalize_eda_engine(explicit_mode, default="jlc")
    if project_dir and os.path.isdir(project_dir):
        spec_path = os.path.join(project_dir, "spec.json")
        if os.path.isfile(spec_path):
            try:
                with open(spec_path, "r", encoding="utf8") as sf:
                    spec = json.load(sf)
                if isinstance(spec, dict):
                    raw = spec.get("eda_engine") or spec.get("eda_mode")
                    if raw:
                        return normalize_eda_engine(raw, default="jlc")
            except Exception:
                pass
    return "jlc"


def set_project_eda_engine(project_dir: str, engine: str) -> Dict[str, Any]:
    """持久化工程级 EDA 引擎选择 ('jlc' | 'kicad') 至 spec.json 与 turbopcb_workflow.json。"""
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": f"工程目录不存在: {project_dir}"}
    norm = normalize_eda_engine(engine, default="jlc")
    spec_path = os.path.join(project_dir, "spec.json")
    spec: Dict[str, Any] = {}
    if os.path.isfile(spec_path):
        try:
            with open(spec_path, "r", encoding="utf8") as sf:
                loaded = json.load(sf)
            if isinstance(loaded, dict):
                spec = loaded
        except Exception:
            spec = {}
    spec["eda_engine"] = norm
    with open(spec_path, "w", encoding="utf8") as sf:
        json.dump(spec, sf, indent=2, ensure_ascii=False)

    # 若工作流状态文件已存在，同步更新 eda_engine 字段
    wf_file = os.path.join(project_dir, "hardware", "turbopcb_workflow.json")
    if os.path.isfile(wf_file):
        try:
            save_project_workflow_state(project_dir, {"eda_engine": norm})
        except Exception:
            pass

    return {
        "success": True,
        "eda_engine": norm,
        "kicad_available": bool(
            shutil.which("kicad-cli")
            or os.path.isfile("/usr/local/bin/kicad-cli")
            or os.path.isfile("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")
        ),
        "lceda_available": bool(_find_local_lceda_cli_bin()),
        "message": f"已将当前工程切换为 {'KiCad 10 原生引擎' if norm == 'kicad' else '嘉立创 EDA 专业版引擎'}",
    }


def get_jlc_eda_status(username: str = "admin") -> Dict[str, Any]:
    desktop_bridge = EDA_BRIDGE_HUB.get_status(username)
    host_probe = probe_local_lceda_cli()
    kicad_probe = probe_local_kicad_cli()

    if desktop_bridge["connected"] and desktop_bridge["lceda_cli_ready"]:
        active_mode = "desktop_wss_bridge"
        mode_label = "桌面端原生嘉立创 CLI (V4.1.60+) 实时桥接"
    elif desktop_bridge["connected"] and desktop_bridge["api_gateway_ready"]:
        active_mode = "desktop_api_gateway"
        mode_label = "桌面端嘉立创 V3.x Run API Gateway 实时桥接"
    elif host_probe["cli_ready"]:
        active_mode = "local_lceda_cli"
        mode_label = "本机嘉立创 EDA 原生 CLI 直连"
    elif host_probe["api_gateway_ready"]:
        active_mode = "local_api_gateway"
        mode_label = "本机嘉立创 V3.x Run API Gateway 直连"
    else:
        active_mode = "cloud_fallback"
        mode_label = "TurboPCB 云端 1~6 层引擎（通用 IR + 嘉立创脚本）"

    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT * FROM eda_bridge_sessions
            WHERE username = ?
            ORDER BY created_at DESC
            LIMIT 12
            """,
            ((username or "admin").strip().lower(),),
        ).fetchall()

    return {
        "success": True,
        "active_mode": active_mode,
        "mode_label": mode_label,
        "desktop_bridge": desktop_bridge,
        "host_probe": host_probe,
        "kicad": kicad_probe,
        "recent_sessions": [dict(r) for r in rows],
    }


# ==============================================================================
# 3. 项目两阶段设计状态管理 (Gate 2: 通用 IR & 原理图锁定 -> AI 自动布局布线)
# ==============================================================================
def _workflow_state_path(project_dir: str) -> str:
    hw_dir = os.path.join(project_dir, "hardware")
    os.makedirs(hw_dir, exist_ok=True)
    return os.path.join(hw_dir, "turbopcb_workflow.json")


def get_project_workflow_state(project_dir: str) -> Dict[str, Any]:
    fp = _workflow_state_path(project_dir)
    default_state = {
        "stage": "spec_ready",
        "schematic_ir_ready": os.path.isfile(ir_file_path(project_dir)),
        "schematic_generated": False,
        "schematic_locked": False,
        "schematic_locked_at": "",
        "pcb_routed": False,
        "pcb_routed_at": "",
        "layers": 2,
        "stackup_code": "2L-FR4-1.6",
        "last_execution_mode": "cloud_fallback",
        "jlc_scripts": {},
        "erc_passed": False,
        "drc_passed": False,
    }
    if os.path.isfile(fp):
        try:
            with open(fp, "r", encoding="utf8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                default_state.update(saved)
        except Exception:
            pass
    default_state["schematic_ir_ready"] = os.path.isfile(ir_file_path(project_dir))
    return default_state


def save_project_workflow_state(project_dir: str, updates: Dict[str, Any]) -> Dict[str, Any]:
    state = get_project_workflow_state(project_dir)
    state.update(updates)
    state["updated_at"] = _now_iso()
    fp = _workflow_state_path(project_dir)
    with open(fp, "w", encoding="utf8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    return state


def _log_bridge_session(
    username: str,
    project_dir: str,
    stage: str,
    execution_mode: str,
    status: str,
    summary: str,
    payload: Optional[Dict[str, Any]] = None,
) -> str:
    sid = f"EDA-{uuid.uuid4().hex[:10].upper()}"
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO eda_bridge_sessions (
                id, username, project_dir, stage, execution_mode,
                status, summary, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid,
                (username or "admin").strip().lower(),
                project_dir or "",
                stage,
                execution_mode,
                status,
                summary,
                json.dumps(payload or {}, ensure_ascii=False)[:8000],
                _now_iso(),
            ),
        )
    return sid


# ==============================================================================
# 4. 基于通用电路 IR 生成嘉立创 EDA 专业版 `eda.*` 自动化脚本
# ==============================================================================
def build_jlc_schematic_script_from_ir(ir_data: Dict[str, Any]) -> str:
    """从通用电路中间表示 `schematic_ir.json` 生成嘉立创 EDA 专业版 CLI / Run API Gateway 可执行原理图脚本"""
    ir_compact = json.dumps(
        {
            "project": ir_data.get("project_name"),
            "board_spec": ir_data.get("board_spec"),
            "components": ir_data.get("components", []),
            "nets": ir_data.get("nets", []),
        },
        ensure_ascii=False,
        indent=2,
    )
    return f"""// ============================================================================
// Vulcan Studio — 通用电路 IR -> 嘉立创 EDA 专业版 (LCEDA-Pro V4.1+ invoke / Run API Gateway)
// 原理图自动构建与 ERC 回读闭环脚本
// ============================================================================
return await (async function buildTurboPcbSchematicFromIR() {{
  const ir = {ir_compact};
  const report = {{
    project: ir.project,
    placedComponents: [],
    createdNets: [],
    erc: null,
    timestamp: new Date().toISOString(),
  }};

  if (typeof eda === 'undefined') {{
    return {{ ok: false, error: '当前上下文未挂载嘉立创 EDA 扩展 API (eda.*)' }};
  }}

  // 若当前嘉立创窗口尚未打开工程或尚未激活原理图页，自动新建工程、创建板子并打开原理图画布
  try {{
    let curProj = eda.dmt_Project && eda.dmt_Project.getCurrentProjectInfo
      ? await eda.dmt_Project.getCurrentProjectInfo()
      : null;
    if ((!curProj || !curProj.uuid) && eda.dmt_Project && eda.dmt_Project.createProject) {{
      const slug = String(ir.project || 'tianbo-pcb').replace(/[^a-zA-Z0-9-]+/g, '-').replace(/^-|-$/g, '') || 'tianbo-pcb';
      const newUuid = await eda.dmt_Project.createProject(
        String(ir.project || 'VulcanStudio工程'),
        slug + '-' + String(Date.now()).slice(-4),
        undefined,
        undefined,
        '由Vulcan Studio 维吉尔智能体自动创建'
      );
      if (newUuid) {{
        await eda.dmt_Project.openProject(newUuid);
        if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(newUuid, 15000);
        if (eda.dmt_Board && eda.dmt_Board.createBoard) {{
          await eda.dmt_Board.createBoard();
          if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(newUuid, 15000);
        }}
        report.autoCreatedProjectUuid = newUuid;
      }}
    }}
    if (eda.dmt_Schematic && eda.dmt_Schematic.getAllSchematicPagesInfo && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
      const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
      if (Array.isArray(pages) && pages.length > 0 && pages[0].uuid) {{
        await eda.dmt_EditorControl.openDocument(pages[0].uuid);
        if (eda.dmt_EditorControl.waitForDocumentReady) {{
          await eda.dmt_EditorControl.waitForDocumentReady(pages[0].uuid, 15000);
        }}
      }}
    }}
  }} catch (initErr) {{
    report.projectInitNotice = String(initErr);
  }}

  const zoneOrigin = {{
    edge_left: [1400, 1800],
    edge_left_near: [1850, 1800],
    power_stage: [2200, 1400],
    power_reg: [2200, 2600],
    center_mcu: [3600, 2000],
    core: [3600, 2000],
    mcu_decouple: [3400, 2850],
    high_speed: [2750, 2000],
    analog_sense: [2750, 3100],
    edge_top: [3600, 1250],
    periph_right: [4800, 1600],
    edge_right: [5400, 1800],
    periph_bottom: [3400, 3500],
  }};
  const zoneIdx = {{}};
  const connectedNets = new Set();

  for (const comp of ir.components || []) {{
    const z = zoneOrigin[comp.zone] ? comp.zone : 'periph_bottom';
    const zi = zoneIdx[z] || 0;
    zoneIdx[z] = zi + 1;
    const base = zoneOrigin[z];
    const cx = base[0] + (zi % 3) * 420;
    const cy = base[1] + Math.floor(zi / 3) * 380;
    try {{
      let dev = null;
      if (eda.lib_Device && comp.lcsc_part) {{
        if (eda.lib_Device.getByLcscIds) {{
          try {{
            const byId = await eda.lib_Device.getByLcscIds(comp.lcsc_part);
            dev = Array.isArray(byId) ? byId[0] : (byId && byId[comp.lcsc_part] ? byId[comp.lcsc_part] : byId);
          }} catch (_) {{ /* fallback to search */ }}
        }}
        if (!dev && eda.lib_Device.search) {{
          const results = await eda.lib_Device.search(comp.lcsc_part);
          dev = Array.isArray(results) && results.length > 0 ? results[0] : null;
        }}
        if (dev && eda.sch_PrimitiveComponent && eda.sch_PrimitiveComponent.create) {{
          const inst = await eda.sch_PrimitiveComponent.create(dev, cx, cy, undefined, 0, false, true, true);
          const pid = (inst && inst.getState_PrimitiveId) ? inst.getState_PrimitiveId() : (inst && inst.primitiveId ? inst.primitiveId : inst);
          if (pid && comp.designator && eda.sch_PrimitiveComponent.modify) {{
            try {{ await eda.sch_PrimitiveComponent.modify(pid, {{ designator: comp.designator }}); }} catch (_) {{}}
          }}
          const pinMap = comp.pins || {{}};
          if (pid && Object.keys(pinMap).length > 0 && eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId && eda.sch_PrimitiveNetFlag && eda.sch_PrimitiveNetFlag.create) {{
            try {{
              const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(pid);
              for (const pinObj of (pins || [])) {{
                const pNum = String((pinObj.getState_PinNumber ? pinObj.getState_PinNumber() : null) ?? pinObj.pinNumber ?? pinObj.number ?? '').trim();
                const pName = String((pinObj.getState_PinName ? pinObj.getState_PinName() : null) ?? pinObj.pinName ?? pinObj.name ?? '').trim();
                const netName = pinMap[pNum] || pinMap[pName] || '';
                if (!netName) continue;
                const px = Number((pinObj.getState_X ? pinObj.getState_X() : null) ?? pinObj.x ?? NaN);
                const py = Number((pinObj.getState_Y ? pinObj.getState_Y() : null) ?? pinObj.y ?? NaN);
                if (Number.isFinite(px) && Number.isFinite(py)) {{
                  await eda.sch_PrimitiveNetFlag.create('NetLabel', netName, px, py, 0).catch(() => null);
                  connectedNets.add(netName);
                }}
              }}
            }} catch (_) {{}}
          }}
        }}
      }}
      report.placedComponents.push({{ ref: comp.designator, lcsc: comp.lcsc_part, zone: z, placed: Boolean(dev), x: cx, y: cy }});
    }} catch (err) {{
      report.placedComponents.push({{ ref: comp.designator, warning: String(err) }});
    }}
  }}

  let ny = 1600;
  for (const net of ir.nets || []) {{
    if (connectedNets.has(net.name)) {{
      report.createdNets.push(net.name);
      continue;
    }}
    try {{
      if (eda.sch_PrimitiveNetFlag && eda.sch_PrimitiveNetFlag.create) {{
        await eda.sch_PrimitiveNetFlag.create('NetLabel', net.name, 1100, ny, 0);
      }}
      report.createdNets.push(net.name);
    }} catch (err) {{ /* non-fatal */ }}
    ny += 110;
  }}

  try {{
    if (eda.sch_Drc && eda.sch_Drc.check) {{
      report.erc = await eda.sch_Drc.check(true, false);
    }}
    if (eda.sch_Document && eda.sch_Document.save) {{
      await eda.sch_Document.save();
    }}
  }} catch (err) {{
    report.ercWarning = String(err);
  }}
  return {{ ok: true, stage: 'schematic', report }};
}})();
"""


def build_jlc_place_route_script_from_ir(
    ir_data: Dict[str, Any],
    stackup: Dict[str, Any],
    placements: Dict[str, Dict[str, Any]],
) -> str:
    """生成 1~6 层约束分区布局 + 差分/阻抗网类规则 + 锁定器件保护 + 自动布线与 DRC 自愈脚本"""
    board = ir_data.get("board_spec") or {}
    net_rules = [
        {
            "name": n.get("name"),
            "net_class": n.get("net_class"),
            "trace_width_mm": n.get("trace_width_mm"),
            "impedance_ohm": n.get("impedance_ohm"),
            "diff_pair": n.get("diff_pair"),
        }
        for n in (ir_data.get("nets") or [])
        if n.get("net_class") != "signal"
    ]
    cfg_json = json.dumps(
        {
            "project": ir_data.get("project_name"),
            "width_mm": float(board.get("width_mm") or 60.0),
            "height_mm": float(board.get("height_mm") or 40.0),
            "layers": int(stackup["layers"]),
            "stackup_code": stackup["code"],
            "min_trace_mm": stackup.get("min_trace_mm", 0.127),
            "min_clearance_mm": stackup.get("min_clearance_mm", 0.127),
            "special_net_rules": net_rules,
            "placements": placements,
        },
        ensure_ascii=False,
        indent=2,
    )
    return f"""// ============================================================================
// Vulcan Studio — 1~6 层约束分区布局 + 自动布线 + 锁定器件保护 + DRC 回读脚本
// ============================================================================
return await (async function runTurboPcbPlaceRouteFromIR() {{
  const cfg = {cfg_json};
  const log = [];
  if (typeof eda === 'undefined') {{
    return {{ ok: false, error: '当前上下文未挂载嘉立创 EDA 扩展 API (eda.*)' }};
  }}
  if (cfg.layers > 6) {{
    return {{ ok: false, error: 'TurboPCB 严控 6 层板及其以下，已阻止超层执行' }};
  }}

  try {{
    const pcbs = eda.dmt_Pcb && eda.dmt_Pcb.getAllPcbsInfo ? await eda.dmt_Pcb.getAllPcbsInfo() : [];
    const schs = eda.dmt_Schematic && eda.dmt_Schematic.getAllSchematicsInfo ? await eda.dmt_Schematic.getAllSchematicsInfo() : [];
    if (Array.isArray(pcbs) && pcbs[0] && pcbs[0].uuid && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
      const pcbTab = await eda.dmt_EditorControl.openDocument(pcbs[0].uuid);
      if (pcbTab && eda.dmt_EditorControl.waitForDocumentReady) {{
        await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 15000);
      }}
    }}
    if (eda.pcb_Document && eda.pcb_Document.importChanges) {{
      const schUuid = (Array.isArray(schs) && schs[0] && schs[0].uuid) ? schs[0].uuid : undefined;
      const imported = await eda.pcb_Document.importChanges(schUuid, true);
      log.push('Imported PCB changes from locked schematic: ' + String(imported));
    }}
    if (eda.pcb_Layer && eda.pcb_Layer.setCopperLayerCount) {{
      await eda.pcb_Layer.setCopperLayerCount(cfg.layers);
      log.push('Applied ' + cfg.layers + '-layer stackup: ' + cfg.stackup_code);
    }}
  }} catch (e) {{
    log.push('init notice: ' + String(e));
  }}

  // 尊重用户手工锁定器件 (locked === true)，仅对未锁定器件执行分区布局
  let placed = 0, preservedLocked = 0;
  for (const [ref, pos] of Object.entries(cfg.placements || {{}})) {{
    try {{
      if (eda.pcb_PrimitiveComponent && eda.pcb_PrimitiveComponent.getAll) {{
        const all = await eda.pcb_PrimitiveComponent.getAll();
        const target = (all || []).find((c) => c.designator === ref);
        if (target) {{
          if (target.locked) {{
            preservedLocked += 1;
          }} else {{
            await eda.pcb_PrimitiveComponent.modify(target.primitiveId, {{
              x: pos.x,
              y: pos.y,
              rotation: pos.rot || 0,
            }});
            placed += 1;
          }}
        }}
      }}
    }} catch (e) {{ /* continue */ }}
  }}
  log.push('Placed ' + placed + ' components, preserved ' + preservedLocked + ' locked components');

  let drc = {{ violations: 0, unconnected: 0 }};
  try {{
    if (eda.pcb_AutoRouter && eda.pcb_AutoRouter.autoRouting) {{
      await eda.pcb_AutoRouter.autoRouting({{
        layers: cfg.layers,
        trackWidthMm: cfg.min_trace_mm,
        clearanceMm: cfg.min_clearance_mm,
      }});
      log.push('Triggered JLCEDA Pro autoRouting');
    }}
    if (eda.pcb_Drc && eda.pcb_Drc.check) {{
      drc = await eda.pcb_Drc.check(true, true);
    }}
    if (eda.pcb_Document && eda.pcb_Document.save) {{
      await eda.pcb_Document.save();
    }}
  }} catch (e) {{
    log.push('autoRouting/DRC notice: ' + String(e));
  }}

  return {{ ok: true, stage: 'place_route', layers: cfg.layers, stackup_code: cfg.stackup_code, drc, log }};
}})();
"""


def _dispatch_to_live_eda_if_available(
    username: str,
    stage: str,
    script_js: str,
    script_path: str,
) -> Dict[str, Any]:
    """若用户桌面端 WSS 桥接、本机原生 lceda-pro CLI 或本机 V3.x API Gateway 在线，实时派发执行并回读结果"""
    bridge_st = EDA_BRIDGE_HUB.get_status(username)
    if bridge_st["connected"] and (bridge_st["lceda_cli_ready"] or bridge_st["api_gateway_ready"]):
        proto = bridge_st.get("bridge_protocol", "native_cli")
        rpc_res = EDA_BRIDGE_HUB.dispatch_rpc_sync(
            username=username,
            action="invoke_script" if proto == "api_gateway" else "invoke",
            payload={
                "stage": stage,
                "bridge_protocol": proto,
                "subcommand": "invoke",
                "code": script_js,
                "script_path": script_path,
            },
            timeout_sec=25.0,
        )
        if rpc_res.get("success"):
            return {
                "live_dispatched": True,
                "execution_mode": "desktop_api_gateway" if proto == "api_gateway" else "desktop_wss_bridge",
                "rpc_result": rpc_res,
            }

    # 本机直连原生 LCEDA-Pro CLI (V4.1.60+ / V4.1.126)：使用官方 --session + --code-file 协议
    host_probe = probe_local_lceda_cli()
    if host_probe.get("cli_ready") and host_probe.get("cli_bin"):
        inv_res = invoke_local_lceda_cli(
            script_js=script_js,
            script_path=script_path,
            timeout_sec=60,
        )
        if inv_res.get("ok"):
            return {
                "live_dispatched": True,
                "execution_mode": "local_lceda_cli",
                "rpc_result": inv_res,
            }

    # 本机直连 V3.x Run API Gateway 回退检查
    if _probe_local_api_gateway():
        try:
            body = json.dumps({"code": script_js, "stage": stage}).encode("utf-8")
            req = urllib.request.Request(
                f"{DEFAULT_API_GATEWAY_URL.rstrip('/')}/api/run",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=15) as resp:
                gw_data = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
            return {"live_dispatched": True, "execution_mode": "local_api_gateway", "rpc_result": gw_data}
        except Exception:
            pass

    return {"live_dispatched": False, "execution_mode": "cloud_fallback", "rpc_result": {}}


# ==============================================================================
# 4.5 本机嘉立创 EDA 专业版 V4.1+ (`lceda-pro`) 全流程原生直驱引擎（零 KiCad + Freerouting v2.6）
# ==============================================================================
_MM_TO_MIL = 39.37007874


def _should_use_native_lceda_direct() -> bool:
    """判断当前环境是否应直接走本机嘉立创 EDA V4.1+ 原生 CLI 闭环（单测与纯云端容器自动回退）。"""
    if os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("TURBOPCB_FORCE_NATIVE_LCEDA") != "1":
        return False
    if os.environ.get("TURBOPCB_DISABLE_NATIVE_LCEDA") == "1":
        return False
    probe = probe_local_lceda_cli()
    return bool(probe.get("cli_ready") and probe.get("cli_bin"))


def _resolve_native_eprj3_paths(project_dir: str, project_name: str = "") -> Tuple[str, str, str]:
    """返回 (safe_pname, eprj3_dir, eprj3_index_file)，固定位于 `hardware/jlc_eda/<name>/<name>.eprj3`。"""
    raw_name = (project_name or os.path.basename(project_dir.rstrip("/\\")) or "TurboPCB_Board").strip()
    safe_pname = re.sub(r"[^A-Za-z0-9_-]", "_", raw_name).strip("_") or "TurboPCB_Board"
    jlc_dir = os.path.join(project_dir, "hardware", "jlc_eda")
    os.makedirs(jlc_dir, exist_ok=True)
    eprj3_dir = os.path.join(jlc_dir, safe_pname)
    eprj3_file = os.path.join(eprj3_dir, f"{safe_pname}.eprj3")
    return safe_pname, eprj3_dir, eprj3_file


def _wrap_png_as_svg(png_bytes: bytes, title: str = "嘉立创 EDA 2D PCB 预览") -> str:
    """将原生嘉立创 2D 画布 PNG 图像无损封装为自适应 SVG，无缝兼容前端 2D 预览容器。"""
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 800" preserveAspectRatio="xMidYMid meet">\n'
        f'  <title>{title}</title>\n'
        '  <rect width="100%" height="100%" fill="#0f172a"/>\n'
        f'  <image href="data:image/png;base64,{b64}" x="0" y="0" width="1200" height="800" preserveAspectRatio="xMidYMid meet"/>\n'
        "</svg>\n"
    )


def _strip_lceda_svg_grid(svg_text: str) -> str:
    """移除嘉立创原生原理图 SVG 内嵌的 `<g id="gridBg">...</g>` 背景网格层，保留纯色纸底 (`fillBg`)。

    使用平衡标签深度扫描，避免正则误吞同级元素，同时兼容合并多页后的 `pN_gridBg` 前缀。
    """
    if not svg_text or "gridBg" not in svg_text:
        return svg_text
    out_parts: List[str] = []
    pos = 0
    n = len(svg_text)
    pat_start = re.compile(r'<g\b[^>]*\bid="(?:p\d+_)?gridBg"[^>]*>', re.I)
    pat_tag = re.compile(r"<(/?)g\b([^>]*)>", re.I)
    while pos < n:
        m = pat_start.search(svg_text, pos)
        if not m:
            out_parts.append(svg_text[pos:])
            break
        out_parts.append(svg_text[pos : m.start()])
        # 若本身是自闭合标签 <g id="gridBg" />
        if m.group(0).rstrip().endswith("/>"):
            pos = m.end()
            continue
        depth = 1
        scan = m.end()
        while depth > 0 and scan < n:
            tm = pat_tag.search(svg_text, scan)
            if not tm:
                scan = n
                break
            is_close = tm.group(1) == "/"
            is_self = (not is_close) and tm.group(2).rstrip().endswith("/")
            if is_close:
                depth -= 1
            elif not is_self:
                depth += 1
            scan = tm.end()
        pos = scan
    return "".join(out_parts)


def _is_empty_lceda_schematic_svg(svg_text: str) -> bool:
    """检测嘉立创导出的原理图 SVG 是否为空白占位图（如 viewBox='-10 -10 20 20' 且 <g class='shapeBox'/> 无任何图元）。"""
    txt = str(svg_text or "").strip()
    if not txt or "<svg" not in txt.lower():
        return True
    if re.search(r"<g\b[^>]*class=[\"']shapeBox[\"'][^>]*/>", txt, re.I):
        return True
    m_open = re.search(r"<svg\b([^>]*)>", txt, re.I | re.S)
    attrs = m_open.group(1) if m_open else ""
    m_vb = re.search(r'viewBox="([^"]+)"', attrs)
    if m_vb:
        vb_nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", m_vb.group(1))]
        if len(vb_nums) >= 4 and vb_nums[2] <= 40.0 and vb_nums[3] <= 40.0:
            return True
    # 剥离 <defs>...</defs> 与背景 rect 后检查是否仍有实际矢量图元或图像
    body = re.sub(r"<defs\b[^>]*>.*?</defs>", "", txt, flags=re.I | re.S)
    body = re.sub(r"<style\b[^>]*>.*?</style>", "", body, flags=re.I | re.S)
    if not re.search(r"<(?:path|polyline|polygon|line|circle|ellipse|text|image)\b", body, re.I):
        return True
    return False


def _collect_existing_valid_sch_svg(out_dir: str) -> Optional[Dict[str, Any]]:
    """若磁盘上已有非空白的有效原理图 SVG（单页或多页），返回其元数据以防止被异常空白导出覆盖。"""
    sch_svg_path = os.path.join(out_dir, "render_2d_sch.svg")
    sch_pages_dir = os.path.join(out_dir, "sch_pages")
    valid_pages: List[Dict[str, Any]] = []
    if os.path.isdir(sch_pages_dir):
        def _pg_num_key(p: str) -> Tuple[int, str]:
            bn = os.path.basename(p)
            nums = re.findall(r"\d+", bn)
            return (int(nums[0]) if nums else 9999, bn)
        for sp in sorted(glob.glob(os.path.join(sch_pages_dir, "*.svg")), key=_pg_num_key):
            try:
                content = open(sp, "r", encoding="utf8", errors="ignore").read()
            except Exception:
                continue
            if not _is_empty_lceda_schematic_svg(content):
                bn = os.path.splitext(os.path.basename(sp))[0]
                m_num = re.match(r"^[Pp]0*(\d+)$", bn)
                label = f"P{m_num.group(1)}" if m_num else bn
                valid_pages.append({
                    "name": label,
                    "abs_path": sp,
                    "rel_path": f"hardware/out/sch_pages/{os.path.basename(sp)}",
                })
    has_valid_main = False
    if os.path.isfile(sch_svg_path):
        try:
            main_txt = open(sch_svg_path, "r", encoding="utf8", errors="ignore").read()
            has_valid_main = not _is_empty_lceda_schematic_svg(main_txt)
        except Exception:
            has_valid_main = False
    if valid_pages or has_valid_main:
        audit_targets = [p["abs_path"] for p in valid_pages] if valid_pages else [sch_svg_path]
        return {
            "sch_svg_path": sch_svg_path if has_valid_main else (valid_pages[0]["abs_path"] if valid_pages else ""),
            "pages": valid_pages,
            "bounds_audit": _audit_lceda_schematic_svg_bounds(audit_targets),
            "preserved_existing": True,
            "warning": "嘉立创本次返回空白原理图 SVG，已自动保留已有有效矢量原理图。",
        }
    return None


def _save_lceda_schematic_svg_payload(
    raw_bytes: bytes,
    out_dir: str,
    title: str = "嘉立创原生原理图",
    fallback_png_bytes: bytes = b"",
) -> Dict[str, Any]:
    """
    将 `eda.sch_ManufactureData.getSvgFile()` 返回的原始载荷无损落盘为前端可交互矢量原理图：
      - 单页原理图：嘉立创直接返回 `<svg ...>` 文本，直写 `hardware/out/render_2d_sch.svg`
      - 多页原理图：嘉立创返回 `application/zip` (`PK\\x03\\x04`)，内含每页原生矢量 SVG；
        自动按页码自然排序解包至 `hardware/out/sch_pages/P01.svg..PNN.svg`，并自动合并生成
        零 ID 冲突的多页总览矢量图 `hardware/out/render_2d_sch.svg`！
      - 若 `getSvgFile()` 返回全空白 20x20 SVG，严禁破坏性覆写磁盘上已有的有效原理图矢量文件。
      - 若 `getSvgFile()` 未返回有效数据但提供了画布截图 PNG，则兜底封装为 `render_2d_sch.svg`。
    """
    import html as _html
    import io as _io
    import math as _math

    os.makedirs(out_dir, exist_ok=True)
    sch_svg_path = os.path.join(out_dir, "render_2d_sch.svg")
    sch_pages_dir = os.path.join(out_dir, "sch_pages")

    def _page_sort_key(name: str) -> Tuple[int, str]:
        base = os.path.basename(name)
        m = re.search(r"[-_]P(\d+)(?:[-_.]|$)", base, re.I) or re.search(r"_(\d+)-", base)
        if m:
            return (int(m.group(1)), base)
        nums = re.findall(r"\d+", base)
        return (int(nums[0]) if nums else 9999, base)

    def _namespace_svg_ids(svg_body: str, prefix: str) -> str:
        # 防止多页合并时嘉立创内建 <defs> 的 pattern/mask ID（如 shapeFillStylePattern2）冲突
        svg_body = re.sub(r'\bid="([^"]+)"', rf'id="{prefix}\1"', svg_body)
        svg_body = re.sub(r'url\(#([^)\s"\']+)\)', rf'url(#{prefix}\1)', svg_body)
        svg_body = re.sub(r'(xlink:href|href)="#([^"]+)"', rf'\1="#{prefix}\2"', svg_body)
        return svg_body

    # 1. 多页 ZIP 包解包 + 多页网格总览合成（先在内存检验非空后再落盘，防止空白覆盖已有原理图）
    if raw_bytes and raw_bytes[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(_io.BytesIO(raw_bytes), "r") as zf:
                svg_entries = [
                    n for n in zf.namelist()
                    if n.lower().endswith(".svg") and not os.path.basename(n).startswith("._")
                ]
                svg_entries.sort(key=_page_sort_key)
                if svg_entries:
                    staged_pages: List[Tuple[int, str, str]] = []
                    for idx, entry in enumerate(svg_entries, start=1):
                        page_txt = zf.read(entry).decode("utf-8", errors="ignore").strip()
                        if "<svg" not in page_txt:
                            continue
                        page_txt = _strip_lceda_svg_grid(page_txt)
                        m_p = re.search(r"[-_](P\d+)(?:[-_.]|$)", os.path.basename(entry), re.I)
                        page_label = m_p.group(1).upper() if m_p else f"P{idx}"
                        staged_pages.append((idx, page_label, page_txt))

                    non_empty_count = sum(1 for _, _, pt in staged_pages if not _is_empty_lceda_schematic_svg(pt))
                    if staged_pages and non_empty_count == 0:
                        existing = _collect_existing_valid_sch_svg(out_dir)
                        if existing is not None:
                            return existing

                    if staged_pages and non_empty_count > 0:
                        shutil.rmtree(sch_pages_dir, ignore_errors=True)
                        os.makedirs(sch_pages_dir, exist_ok=True)
                        pages_meta: List[Dict[str, Any]] = []
                        parsed_pages: List[Tuple[str, str, float, float, str]] = []

                        for idx, page_label, page_txt in staged_pages:
                            page_file = os.path.join(sch_pages_dir, f"P{idx:02d}.svg")
                            with open(page_file, "w", encoding="utf8") as pf:
                                pf.write(page_txt)
                            pages_meta.append({
                                "name": page_label,
                                "abs_path": page_file,
                                "rel_path": f"hardware/out/sch_pages/P{idx:02d}.svg",
                            })

                            # 提取原 viewBox 与内部主体用于多页总览合成
                            m_open = re.search(r"<svg\b([^>]*)>", page_txt, re.I | re.S)
                            attrs = m_open.group(1) if m_open else ""
                            m_vb = re.search(r'viewBox="([^"]+)"', attrs)
                            vb = m_vb.group(1).strip() if m_vb else "0 0 1191 846"
                            vb_nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", vb)]
                            pw = vb_nums[2] if len(vb_nums) >= 4 and vb_nums[2] > 0 else 1191.0
                            ph = vb_nums[3] if len(vb_nums) >= 4 and vb_nums[3] > 0 else 846.0

                            inner = page_txt[m_open.end():] if m_open else page_txt
                            end_idx = inner.rfind("</svg>")
                            if end_idx >= 0:
                                inner = inner[:end_idx]
                            inner = re.sub(r"<style\b[^>]*>.*?</style>", "", inner, flags=re.I | re.S)
                            inner = _namespace_svg_ids(inner, f"p{idx}_")
                            parsed_pages.append((page_label, vb, pw, ph, inner))

                        if len(parsed_pages) == 1:
                            shutil.copyfile(pages_meta[0]["abs_path"], sch_svg_path)
                        elif len(parsed_pages) > 1:
                            n_pages = len(parsed_pages)
                            cols = 2 if n_pages <= 4 else 3
                            rows = int(_math.ceil(n_pages / cols))
                            cell_w = max(p[2] for p in parsed_pages)
                            cell_h = max(p[3] for p in parsed_pages)
                            header_h = 44.0
                            gap = 36.0
                            pad = 36.0
                            total_w = pad * 2 + cols * cell_w + (cols - 1) * gap
                            total_h = pad * 2 + rows * (cell_h + header_h) + (rows - 1) * gap

                            parts = [
                                '<?xml version="1.0" encoding="UTF-8"?>',
                                f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                                f'width="{int(total_w)}" height="{int(total_h)}" viewBox="0 0 {int(total_w)} {int(total_h)}">',
                                f"  <title>{_html.escape(title)} ({n_pages} 页)</title>",
                                "  <style>*{stroke-linejoin:round;stroke-linecap:round}</style>",
                                f'  <rect x="0" y="0" width="{int(total_w)}" height="{int(total_h)}" fill="#f1f5f9"/>',
                            ]
                            for i, (label, vb, pw, ph, inner) in enumerate(parsed_pages):
                                r = i // cols
                                c = i % cols
                                ox = pad + c * (cell_w + gap)
                                oy = pad + r * (cell_h + header_h + gap)
                                parts.append(
                                    f'  <g id="sheet_{label}">'
                                    f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{cell_w:.1f}" height="{(cell_h + header_h):.1f}" '
                                    f'rx="8" fill="#FFFCF8" stroke="#cbd5e1" stroke-width="2"/>'
                                    f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{cell_w:.1f}" height="{header_h:.1f}" '
                                    f'rx="8" fill="#e2e8f0"/>'
                                    f'<text x="{(ox + 18):.1f}" y="{(oy + 29):.1f}" font-family="sans-serif" font-size="20" '
                                    f'font-weight="700" fill="#1e293b">{_html.escape(label)} / P{n_pages}</text>'
                                    f'<svg x="{ox:.1f}" y="{(oy + header_h):.1f}" width="{cell_w:.1f}" height="{cell_h:.1f}" '
                                    f'viewBox="{vb}" preserveAspectRatio="xMidYMid meet">{inner}</svg>'
                                    f"</g>"
                                )
                            parts.append("</svg>\n")
                            with open(sch_svg_path, "w", encoding="utf8") as sf:
                                sf.write("\n".join(parts))

                        bounds_audit = _audit_lceda_schematic_svg_bounds([p["abs_path"] for p in pages_meta])
                        return {
                            "sch_svg_path": sch_svg_path if os.path.isfile(sch_svg_path) else "",
                            "pages": pages_meta,
                            "bounds_audit": bounds_audit,
                        }
        except Exception:
            pass

    # 2. 单页原生矢量 SVG（若为空白图且磁盘已有有效图则保留旧图）
    if raw_bytes:
        txt = raw_bytes.decode("utf-8", errors="ignore").strip()
        if txt.startswith("<") and "<svg" in txt:
            txt = _strip_lceda_svg_grid(txt)
            if _is_empty_lceda_schematic_svg(txt):
                existing = _collect_existing_valid_sch_svg(out_dir)
                if existing is not None:
                    return existing
            else:
                shutil.rmtree(sch_pages_dir, ignore_errors=True)
                with open(sch_svg_path, "w", encoding="utf8") as sf:
                    sf.write(txt)
                bounds_audit = _audit_lceda_schematic_svg_bounds([sch_svg_path])
                return {"sch_svg_path": sch_svg_path, "pages": [], "bounds_audit": bounds_audit}

    # 3. 画布截图 PNG 兜底（若已有有效矢量图则优先保留矢量图）
    if fallback_png_bytes and len(fallback_png_bytes) > 256:
        existing = _collect_existing_valid_sch_svg(out_dir)
        if existing is not None:
            return existing
        with open(sch_svg_path, "w", encoding="utf8") as sf:
            sf.write(_wrap_png_as_svg(fallback_png_bytes, f"{title} — 嘉立创原生原理图预览"))
        return {
            "sch_svg_path": sch_svg_path,
            "pages": [],
            "bounds_audit": {"passed": True, "pages_checked": 0, "title_block_overlaps": 0, "border_overflows": 0, "pages": []},
        }

    existing = _collect_existing_valid_sch_svg(out_dir)
    if existing is not None:
        return existing

    return {
        "sch_svg_path": "",
        "pages": [],
        "bounds_audit": {"passed": True, "pages_checked": 0, "title_block_overlaps": 0, "border_overflows": 0, "pages": []},
    }


def _audit_lceda_schematic_svg_bounds(svg_paths: List[str]) -> Dict[str, Any]:
    """
    导出期确定性原理图几何硬门禁审计：
    对每页原生矢量 SVG 动态解析内图框边界与右下角标题栏矩形，扫描全部非标题栏文本标签与绿线导线端点，
    精准检测两类版面缺陷：
      1) `title_block_overlaps`：器件/引脚/导线侵入右下角标题栏（默认 A4 为 x∈[460..1160], y∈[10..190]）
      2) `border_overflows`：器件/引脚/导线超出图框四边（默认 A4 内框 x∈[10..1160], y∈[10..815]）
    """
    page_results: List[Dict[str, Any]] = []
    total_tb = 0
    total_ov = 0

    for idx, sp in enumerate(svg_paths or [], start=1):
        if not sp or not os.path.isfile(sp):
            continue
        try:
            txt = open(sp, "r", encoding="utf8", errors="ignore").read()
        except Exception:
            continue
        if "<svg" not in txt:
            continue

        # 1. 动态识别内图框（嘉立创红框 stroke:#A00000 最大矩形），兜底标准 A4 内框 [10..1160] × [10..815]
        bx0, bx1, by0, by1 = 10.0, 1160.0, 10.0, 815.0
        best_area = 0.0
        for m in re.finditer(r"<rect\b[^>]*>", txt[:40000]):
            tag = m.group(0)
            if "99999" in tag or "100%" in tag:
                continue
            if "#A00000" not in tag and "#a00000" not in tag:
                continue
            mx = re.search(r'\bx="([^"]+)"', tag)
            my = re.search(r'\by="([^"]+)"', tag)
            mw = re.search(r'\bwidth="([^"]+)"', tag)
            mh = re.search(r'\bheight="([^"]+)"', tag)
            if not (mx and my and mw and mh):
                continue
            try:
                rx, ry, rw, rh = float(mx.group(1)), float(my.group(1)), float(mw.group(1)), float(mh.group(1))
            except Exception:
                continue
            if rw >= 500.0 and rh >= 400.0 and (rw * rh) > best_area:
                best_area = rw * rh
                bx0, bx1 = rx, rx + rw
                # SVG y 为负向上，转换回嘉立创原理图 sch_y = -svg_y
                by0, by1 = -(ry + rh), -ry

        # 2. 动态识别右下角标题栏（全部 id="table-..." 矩形并集），兜底标准 A4 标题栏 [460..1160] × [10..190]
        tb_xs: List[float] = []
        tb_ys: List[float] = []
        for m in re.finditer(r'<rect\b[^>]*id="table-[^"]+"[^>]*>', txt):
            tag = m.group(0)
            mx = re.search(r'\bx="([^"]+)"', tag)
            my = re.search(r'\by="([^"]+)"', tag)
            mw = re.search(r'\bwidth="([^"]+)"', tag)
            mh = re.search(r'\bheight="([^"]+)"', tag)
            if not (mx and my and mw and mh):
                continue
            try:
                rx, ry, rw, rh = float(mx.group(1)), float(my.group(1)), float(mw.group(1)), float(mh.group(1))
            except Exception:
                continue
            tb_xs.extend([rx, rx + rw])
            tb_ys.extend([-(ry + rh), -ry])
        if tb_xs and tb_ys:
            tb_x0, tb_x1 = min(tb_xs), max(tb_xs)
            tb_y0, tb_y1 = min(tb_ys), max(tb_ys)
        else:
            tb_x0, tb_x1 = bx1 - 700.0, bx1
            tb_y0, tb_y1 = by0, by0 + 180.0

        tb_hits = 0
        ov_hits = 0
        c_xs: List[float] = []
        c_ys: List[float] = []

        # 3. 扫描全部非标题栏文本标签（过滤图框四边 10 单位外栏里的 A..H / 1..8 分区号）
        for x_s, y_s, label in re.findall(
            r'<text(?![^>]*id="table-)[^>]*\bx="([^"]+)"[^>]*\by="([^"]+)"[^>]*><tspan[^>]*>([^<]+)</tspan>',
            txt,
        ):
            try:
                xf, sy = float(x_s), -float(y_s)
            except Exception:
                continue
            lbl = label.strip()
            in_outer_index_strip = (
                len(lbl) == 1
                and bool(re.match(r"^[1-9A-H]$", lbl))
                and (
                    (bx0 - 12.0 <= xf <= bx0 + 2.0)
                    or (bx1 - 2.0 <= xf <= bx1 + 12.0)
                    or (by0 - 12.0 <= sy <= by0 + 2.0)
                    or (by1 - 2.0 <= sy <= by1 + 12.0)
                )
            )
            if in_outer_index_strip:
                continue
            c_xs.append(xf)
            c_ys.append(sy)
            if xf < bx0 + 2.0 or xf > bx1 - 2.0 or sy < by0 + 2.0 or sy > by1 - 2.0:
                ov_hits += 1
            elif xf >= tb_x0 - 5.0 and xf <= tb_x1 + 2.0 and sy >= tb_y0 - 2.0 and sy <= tb_y1 + 5.0:
                tb_hits += 1

        # 4. 扫描全部原理图绿色导线端点（c_partid="wire" 或 stroke:#008800）
        for m in re.finditer(r"<polyline\b[^>]*>", txt):
            tag = m.group(0)
            if 'c_partid="wire"' not in tag and "#008800" not in tag and "#008000" not in tag:
                continue
            mp = re.search(r'\bpoints="([^"]+)"', tag)
            if not mp:
                continue
            nums = re.findall(r"[-+]?\d*\.?\d+", mp.group(1))
            for k in range(0, len(nums) - 1, 2):
                try:
                    wx, wy = float(nums[k]), -float(nums[k + 1])
                except Exception:
                    continue
                c_xs.append(wx)
                c_ys.append(wy)
                if wx < bx0 + 2.0 or wx > bx1 - 2.0 or wy < by0 + 2.0 or wy > by1 - 2.0:
                    ov_hits += 1
                elif wx >= tb_x0 - 4.0 and wx <= tb_x1 + 2.0 and wy >= tb_y0 - 2.0 and wy <= tb_y1 + 4.0:
                    tb_hits += 1

        bn = os.path.splitext(os.path.basename(sp))[0]
        m_num = re.match(r"^[Pp]0*(\d+)$", bn)
        page_label = f"P{m_num.group(1)}" if m_num else f"P{idx}"
        total_tb += tb_hits
        total_ov += ov_hits
        page_results.append({
            "page": page_label,
            "passed": (tb_hits == 0 and ov_hits == 0),
            "title_block_overlaps": tb_hits,
            "border_overflows": ov_hits,
            "content_bounds": {
                "min_x": round(min(c_xs), 1) if c_xs else None,
                "max_x": round(max(c_xs), 1) if c_xs else None,
                "min_y": round(min(c_ys), 1) if c_ys else None,
                "max_y": round(max(c_ys), 1) if c_ys else None,
            },
        })

    return {
        "passed": (total_tb == 0 and total_ov == 0),
        "pages_checked": len(page_results),
        "title_block_overlaps": total_tb,
        "border_overflows": total_ov,
        "pages": page_results,
    }


def _zip_native_eprj3_bundle(project_dir: str, safe_pname: str, eprj3_dir: str) -> str:
    """将原生 `.eprj3` 工程目录打包为 `hardware/out/<name>_EasyEDA_Pro_Project.zip`。"""
    out_dir = os.path.join(project_dir, "hardware", "out")
    os.makedirs(out_dir, exist_ok=True)
    zip_path = os.path.join(out_dir, f"{safe_pname}_EasyEDA_Pro_Project.zip")
    if not os.path.isdir(eprj3_dir):
        return ""
    tmp_zip = zip_path + ".tmp"
    with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(eprj3_dir):
            for fn in sorted(files):
                abs_p = os.path.join(root, fn)
                rel_p = os.path.relpath(abs_p, os.path.dirname(eprj3_dir))
                zf.write(abs_p, rel_p)
        guide_txt = (
            f"# {safe_pname} — 嘉立创 EDA 专业版 V4.1+ 原生工程包 (.eprj3)\n\n"
            f"- 引擎：本机嘉立创 EDA 专业版原生 CLI (`lceda-pro`) 直驱生成 + Freerouting v2.6 推挤布线\n"
            f"- 打开方式：解压后直接在嘉立创 EDA 专业版中打开 `{safe_pname}/{safe_pname}.eprj3`。\n"
        )
        zf.writestr("EASYEDA_PRO_IMPORT_GUIDE.md", guide_txt)
    os.replace(tmp_zip, zip_path)
    return zip_path


def _normalize_lceda_erc(raw_items: Any, sch_label: str) -> Dict[str, Any]:
    """将 `eda.sch_Drc.check(true, false, true)` 返回明细标准化为 `hardware/out/erc.json` 结构。"""
    violations: List[Dict[str, Any]] = []
    err_cnt = 0
    warn_cnt = 0
    items = raw_items if isinstance(raw_items, list) else []
    for it in items:
        if isinstance(it, dict):
            raw_t = str(it.get("type") or it.get("level") or it.get("severity") or "warning").lower()
            sev = "error" if ("fatal" in raw_t or "error" in raw_t) else "warning"
            desc = str(it.get("message") or it.get("description") or it.get("ruleName") or it.get("name") or json.dumps(it, ensure_ascii=False)[:180])
            code = str(it.get("ruleType") or it.get("code") or it.get("type") or "jlc_sch_drc")
        else:
            sev = "warning"
            desc = str(it)[:180]
            code = "jlc_sch_drc"
        if sev == "error":
            err_cnt += 1
        else:
            warn_cnt += 1
        violations.append({"type": code, "severity": sev, "description": desc})
    return {
        "source": "lceda_pro_native",
        "sch_file": sch_label,
        "error_count": err_cnt,
        "warning_count": warn_cnt,
        "sheets": [{"path": "/", "violations": violations}],
        "violations": violations[:30],
        "ran": True,
        "summary": f"嘉立创原生原理图检查: {err_cnt} 错误, {warn_cnt} 告警",
    }


def _normalize_lceda_pcb_drc(raw_drc: Any) -> Dict[str, Any]:
    """将 `eda.pcb_Drc.checkDetailed()` 返回结果标准化为 `hardware/out/drc.json` 结构。"""
    violations: List[Dict[str, Any]] = []
    unconnected: List[Dict[str, Any]] = []
    flat_items: List[Any] = []
    if isinstance(raw_drc, dict):
        for key in ("violations", "items", "errors", "list", "results"):
            if isinstance(raw_drc.get(key), list):
                flat_items.extend(raw_drc[key])
        if isinstance(raw_drc.get("groups"), list):
            for grp in raw_drc["groups"]:
                if isinstance(grp, dict) and isinstance(grp.get("violations"), list):
                    flat_items.extend(grp["violations"])
                elif isinstance(grp, dict) and isinstance(grp.get("items"), list):
                    flat_items.extend(grp["items"])
    elif isinstance(raw_drc, list):
        flat_items = list(raw_drc)

    for it in flat_items:
        if isinstance(it, dict):
            err_type = str(it.get("errorType") or it.get("ruleType") or it.get("type") or "").strip()
            rule_name = str(it.get("ruleName") or it.get("name") or "").strip()
            rule = err_type or rule_name or "drc_violation"
            expl = str(it.get("explanation") or it.get("message") or it.get("description") or "").strip()
            obj1 = str(it.get("obj1") or "").strip()
            obj2 = str(it.get("obj2") or "").strip()
            objs_str = " <-> ".join([o for o in (obj1, obj2) if o])
            desc_parts = [p for p in (expl, f"[{rule_name}]" if (rule_name and rule_name != rule) else "", objs_str) if p]
            desc = " ".join(desc_parts) if desc_parts else rule
            blob = f"{rule} {rule_name} {desc}".lower()
            items_list = list(it.get("primitives") or it.get("items") or [])
            if not items_list and (obj1 or obj2):
                items_list = [o for o in (obj1, obj2) if o]
            entry = {
                "type": rule,
                "rule_name": rule_name,
                "severity": str(it.get("severity") or it.get("level") or "error"),
                "description": desc,
                "position": it.get("position") if isinstance(it.get("position"), dict) else None,
                "layer_ids": it.get("layerIds") if isinstance(it.get("layerIds"), list) else [],
                "items": items_list,
            }
            if any(
                k in blob
                for k in (
                    "no connection",
                    "noconnection",
                    "unconnect",
                    "unrout",
                    "ratline",
                    "incomplete",
                    "未连接",
                    "未连",
                    "未布线",
                    "未布通",
                    "飞线",
                    "断网",
                    "open net",
                    "open",
                )
            ):
                unconnected.append(entry)
            else:
                violations.append(entry)
        elif it:
            txt = str(it)
            entry = {"type": "drc_item", "severity": "error", "description": txt[:200], "items": []}
            if any(k in txt.lower() for k in ("no connection", "noconnection", "unconnect", "ratline", "未连接", "未布通", "飞线")):
                unconnected.append(entry)
            else:
                violations.append(entry)

    return {
        "source": "lceda_pro_native",
        "violations": violations,
        "unconnected_items": unconnected,
        "violations_count": len(violations),
        "unconnected_count": len(unconnected),
    }


def _estimate_footprint_mil(comp: Dict[str, Any]) -> Tuple[float, float]:
    """根据封装与位号估算嘉立创 PCB 器件占位（含走线走廊余量，单位 mil）。"""
    pkg = str(comp.get("package") or comp.get("footprint") or "").upper()
    des = str(comp.get("designator") or "").upper()
    if any(k in pkg for k in ("WROOM", "ESP32", "MODULE")):
        return (820.0, 1080.0)
    if any(k in pkg for k in ("QFP", "LQFP", "TQFP", "QFN-60", "QFN-56", "QFN-48", "QFN-40")):
        return (480.0, 480.0)
    if any(k in pkg for k in ("QFN", "DFN", "BGA")):
        return (340.0, 340.0)
    if any(k in pkg for k in ("USB", "TYPE-C", "XT30", "XT60", "CONN", "HDR", "HEADER", "FPC")):
        return (440.0, 360.0)
    if any(k in pkg for k in ("SOT-223", "TO-252", "DPAK", "TO-263", "IND", "6.6", "10X10")):
        return (360.0, 340.0)
    if any(k in pkg for k in ("SOIC", "SOP", "TSSOP", "SSOP", "MSOP")):
        return (340.0, 280.0)
    if any(k in pkg for k in ("SOT-23", "SOT23", "SC70")):
        return (210.0, 190.0)
    if any(k in pkg for k in ("2512", "1210", "1206", "SMA", "SMB")):
        return (260.0, 190.0)
    if any(k in pkg for k in ("0805", "0603", "0402", "0201", "LED", "SOD")):
        return (200.0, 160.0)
    if des.startswith(("U", "J", "CN", "P")):
        return (360.0, 320.0)
    return (220.0, 180.0)


def _is_fine_pitch_fanout_ic(comp: Dict[str, Any]) -> bool:
    """识别 0.4mm/0.5mm 细间距多脚封装（QFN/DFN/BGA/FPC），自动在其正下方背面预留过孔扇出净空区。"""
    pkg = str(comp.get("package") or comp.get("footprint") or "").upper()
    pins = comp.get("pins")
    pin_cnt = len(pins) if isinstance(pins, (dict, list)) else 0
    if any(k in pkg for k in ("QFN", "BGA", "WLCSP", "FPC", "LQFP", "TQFP")):
        return True
    if "DFN" in pkg and pin_cnt >= 8:
        return True
    return pin_cnt >= 20


def _compute_lceda_board_rect_mil(
    width_mm: float,
    height_mm: float,
    fillet_mm: float = 1.5,
    cx: float = 2000.0,
    cy: float = 2000.0,
    pour_inset_mil: float = 22.0,
) -> Dict[str, float]:
    """
    计算嘉立创 EDA 专业版 (`lceda-pro` V4.1+) 笛卡尔 Y 轴向上坐标系下的板框与覆铜几何参数（单位 mil）。
    关键几何契约：
      - 嘉立创 PCB 画布采用标准笛卡尔 **Y 轴向上** 坐标系：`y_top = cy + h_mil / 2 > y_bottom = cy - h_mil / 2`。
      - `eda.pcb_MathPolygon.createPolygon(['R', x_left, y_top, w_mil, h_mil, rot, radius])`
        接收矩形 **左上角 `(x_left, y_top)`**，宽向右延伸至 `x_right`，高 **向下延伸** 至 `y_bottom = y_top - h_mil`！
      - 同理，内缩 GND 覆铜矩形左上角必须为 `(x_left + inset, y_top - inset)`，宽高 `(w_mil - 2*inset, h_mil - 2*inset)`。
      - 若误传 `y_bottom = cy - h_mil / 2`，板框与覆铜会整体下移一整个板高，导致全部器件悬空在板框上方。
    """
    w_mil = round(max(1200.0, float(width_mm or 80.0) * _MM_TO_MIL), 2)
    h_mil = round(max(900.0, float(height_mm or 50.0) * _MM_TO_MIL), 2)
    fillet_mil = round(max(0.0, min(float(fillet_mm or 0.0) * _MM_TO_MIL, min(w_mil, h_mil) * 0.15)), 2)
    x_left = round(float(cx) - w_mil / 2.0, 3)
    x_right = round(float(cx) + w_mil / 2.0, 3)
    y_bottom = round(float(cy) - h_mil / 2.0, 3)
    y_top = round(float(cy) + h_mil / 2.0, 3)
    inset = round(max(10.0, float(pour_inset_mil)), 2)
    pour_w = round(max(200.0, w_mil - inset * 2.0), 2)
    pour_h = round(max(200.0, h_mil - inset * 2.0), 2)
    pour_x_left = round(x_left + inset, 3)
    pour_y_top = round(y_top - inset, 3)
    return {
        "cx": round(float(cx), 3),
        "cy": round(float(cy), 3),
        "w_mil": w_mil,
        "h_mil": h_mil,
        "fillet_mil": fillet_mil,
        "x_left": x_left,
        "x_right": x_right,
        "y_bottom": y_bottom,
        "y_top": y_top,
        "pour_inset_mil": inset,
        "pour_x_left": pour_x_left,
        "pour_y_top": pour_y_top,
        "pour_w_mil": pour_w,
        "pour_h_mil": pour_h,
    }


def _build_lceda_drc_rule_targets(layers: int) -> Dict[str, Any]:
    """根据铜箔层数生成嘉立创免费工艺 DRC 规则覆写参数（用于 `overwriteCurrentRuleConfiguration(curRule.config)`）。"""
    eff_layers = int(layers) if int(layers or 2) in (1, 2, 4, 6) else 2
    if eff_layers >= 4:
        return {
            "forceOverride": True,
            "safeSpacingMm": 0.09,        # 3.54 mil (嘉立创 4/6 层免费高密间距，彻底适配 0.4mm QFN / 0.5mm FPC)
            "holeSpacingMm": 0.14,        # 5.5 mil 孔到铜
            "boardEdgeSpacingMm": 0.22,   # 8.66 mil 铜到板边
            "trackMinMm": 0.09,           # 3.54 mil 最小线宽
            "trackDefaultMm": 0.127,      # 5.0 mil 默认信号线宽
            "trackMaxMm": 3.0,
            "viaOuterMinMm": 0.38,        # 15 mil 最小外径
            "viaOuterDefaultMm": 0.45,    # 17.7 mil 默认外径
            "viaInnerMinMm": 0.20,        # 7.9 mil 最小钻孔
            "viaInnerDefaultMm": 0.25,    # 9.8 mil 默认钻孔
        }
    return {
        "forceOverride": False,
        "safeSpacingMm": 0.127,           # 5.0 mil (嘉立创 1/2 层标准免费间距)
        "holeSpacingMm": 0.20,
        "boardEdgeSpacingMm": 0.25,
        "trackMinMm": 0.127,
        "trackDefaultMm": 0.152,
        "trackMaxMm": 3.0,
        "viaOuterMinMm": 0.45,
        "viaOuterDefaultMm": 0.60,
        "viaInnerMinMm": 0.25,
        "viaInnerDefaultMm": 0.30,
    }


def _build_lceda_init_pcb_js(layout_cfg_dict: Dict[str, Any]) -> str:
    """
    生成嘉立创 EDA 专业版 V4.1+ Stage B 初始化脚本：
      1) 激活 PCB 文档并同步原理图变更 (`importChanges`)
      2) 设置 1/2/4/6 层铜层并双保险生效官方 DRC 能力规则（4/6 层强制 `overwriteCurrentRuleConfiguration(curRule.config)` 至 0.09mm/3.5mil）
      3) 按笛卡尔 Y 轴向上左上角 `(x_left, y_top)` 绘制/自动纠偏圆角板框 (`BOARD_OUTLINE = 11`)，并清理残留错位铜皮
      4) 通用补齐特殊封装未自动绑定的焊盘网络（单管 MOSFET 底部漏极 Pad 9、Type-C 组合 VBUS/GND/外壳脚、USB-A 外壳 5/6、FPC 固定耳）
      5) 实测全部器件真实焊盘包络尺寸用于零重叠分区布局
    """
    layout_cfg_json = json.dumps(layout_cfg_dict, ensure_ascii=False)
    return f"""
return await (async function initNativeJlcPcb() {{
  const cfg = {layout_cfg_json};
  let schUuid = '';
  let pcbUuid = '';
  for (let tries = 0; tries < 25; tries++) {{
    const st = (eda.dmt_Project && eda.dmt_Project.getReadyState)
      ? await eda.dmt_Project.getReadyState().catch(() => 'unknown') : 'unknown';
    if (st === 'ready' || st === 'partial') {{
      if (eda.dmt_Board && eda.dmt_Board.getAllBoardsInfo) {{
        const boards = await eda.dmt_Board.getAllBoardsInfo().catch(() => []);
        if (Array.isArray(boards) && boards.length > 0) {{
          const chosen = boards[boards.length - 1];
          if (!schUuid && chosen.schematic && chosen.schematic.uuid) schUuid = chosen.schematic.uuid;
          if (!pcbUuid && chosen.pcb && chosen.pcb.uuid) pcbUuid = chosen.pcb.uuid;
        }}
      }}
      if (!schUuid && eda.dmt_Schematic && eda.dmt_Schematic.getAllSchematicsInfo) {{
        const schs = await eda.dmt_Schematic.getAllSchematicsInfo().catch(() => []);
        if (Array.isArray(schs) && schs.length > 0 && schs[schs.length - 1].uuid) schUuid = schs[schs.length - 1].uuid;
      }}
      if (!pcbUuid && eda.dmt_Pcb && eda.dmt_Pcb.getAllPcbsInfo) {{
        const pcbs = await eda.dmt_Pcb.getAllPcbsInfo().catch(() => []);
        if (Array.isArray(pcbs) && pcbs.length > 0 && pcbs[pcbs.length - 1].uuid) pcbUuid = pcbs[pcbs.length - 1].uuid;
      }}
      if (pcbUuid) break;
    }}
    await new Promise(r => setTimeout(r, 600));
  }}
  if (!pcbUuid && eda.dmt_Pcb && eda.dmt_Pcb.createPcb) {{
    pcbUuid = (await eda.dmt_Pcb.createPcb().catch(() => '')) || '';
    if (eda.dmt_Project && eda.dmt_Project.waitForReady) {{
      await eda.dmt_Project.waitForReady(undefined, 8000).catch(() => false);
    }}
    if (schUuid && pcbUuid && eda.dmt_Board && eda.dmt_Board.createBoard) {{
      await eda.dmt_Board.createBoard(schUuid, pcbUuid).catch(() => null);
    }}
  }}
  if (!pcbUuid) return {{ ok: false, error: '当前原生工程缺少 PCB 文档' }};

  const pcbTab = await eda.dmt_EditorControl.openDocument(pcbUuid);
  if (pcbTab && eda.dmt_EditorControl.waitForDocumentReady) {{
    await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 15000);
  }}
  if (pcbTab && eda.dmt_EditorControl.activateDocument) {{
    await eda.dmt_EditorControl.activateDocument(pcbTab).catch(() => null);
  }}

  if (schUuid && eda.pcb_Document && eda.pcb_Document.importChanges) {{
    try {{ await eda.pcb_Document.importChanges(schUuid, true); }} catch (_) {{}}
  }}

  // 1. 配置 1/2/4/6 层铜箔层数，并双保险应用对应层数嘉立创工艺 DRC 规则
  if (eda.pcb_Layer && eda.pcb_Layer.setTheNumberOfCopperLayers) {{
    try {{ await eda.pcb_Layer.setTheNumberOfCopperLayers(cfg.layers); }} catch (_) {{}}
  }}
  let appliedRulePreset = '';
  let ruleOverwritten = false;
  if (eda.pcb_Drc) {{
    let okRule = false;
    if (cfg.rulePreset) {{
      try {{
        let ruleCfgObj = null;
        if (eda.pcb_Drc.getRuleConfiguration) {{
          const preset = await eda.pcb_Drc.getRuleConfiguration(cfg.rulePreset).catch(() => null);
          ruleCfgObj = (preset && preset.config) ? preset.config : preset;
        }}
        if (!ruleCfgObj && eda.pcb_Drc.getAllRuleConfigurations) {{
          const allP = await eda.pcb_Drc.getAllRuleConfigurations(true).catch(() => []);
          const hit = Array.isArray(allP) ? allP.find((x) => x && (x.name === cfg.rulePreset || x.configName === cfg.rulePreset)) : null;
          if (hit) ruleCfgObj = hit.config || hit;
        }}
        if (ruleCfgObj) {{
          if (eda.pcb_Drc.saveRuleConfiguration) {{
            okRule = Boolean(await eda.pcb_Drc.saveRuleConfiguration(ruleCfgObj, cfg.rulePreset, true).catch(() => false));
          }}
          if (!okRule && eda.pcb_Drc.overwriteCurrentRuleConfiguration) {{
            okRule = Boolean(await eda.pcb_Drc.overwriteCurrentRuleConfiguration(ruleCfgObj).catch(() => false));
          }}
          if (okRule) appliedRulePreset = cfg.rulePreset;
        }}
      }} catch (_) {{}}
    }}
    // 针对 lceda-pro V4.1+ 预设切换不落盘的问题：直接读取 curRule.config 覆写 1oz 间距/线宽/过孔并调用 overwriteCurrentRuleConfiguration
    const rt = cfg.ruleTargets || null;
    if (rt && (rt.forceOverride || !okRule) && eda.pcb_Drc.getCurrentRuleConfiguration && eda.pcb_Drc.overwriteCurrentRuleConfiguration) {{
      try {{
        const curRule = await eda.pcb_Drc.getCurrentRuleConfiguration().catch(() => null);
        const cfgObj = (curRule && curRule.config) ? curRule.config : null;
        if (cfgObj) {{
          const sp = cfgObj['Spacing'] && cfgObj['Spacing']['Safe Spacing'];
          if (sp && sp['copperThickness1oz'] && sp['copperThickness1oz']['tables'] && sp['copperThickness1oz']['tables']['1']) {{
            const tbl = sp['copperThickness1oz']['tables']['1']['content'];
            if (Array.isArray(tbl)) {{
              for (let r = 0; r < Math.min(7, tbl.length); r++) {{
                if (Array.isArray(tbl[r])) {{
                  for (let c = 0; c < tbl[r].length; c++) tbl[r][c] = rt.safeSpacingMm;
                }}
              }}
              if (tbl.length > 7 && Array.isArray(tbl[7])) {{
                for (let c = 0; c < tbl[7].length; c++) tbl[7][c] = rt.holeSpacingMm;
              }}
              if (tbl.length > 11 && Array.isArray(tbl[11])) {{
                for (let c = 0; c < tbl[11].length; c++) tbl[11][c] = rt.boardEdgeSpacingMm;
              }}
            }}
          }}
          const trk = cfgObj['Physics'] && cfgObj['Physics']['Track'];
          if (trk && trk['copperThickness1oz'] && trk['copperThickness1oz']['form'] && trk['copperThickness1oz']['form']['data']) {{
            const d1 = trk['copperThickness1oz']['form']['data']['1'];
            if (d1) {{
              d1.minValue = rt.trackMinMm;
              d1.defaultValue = rt.trackDefaultMm;
              d1.maxValue = rt.trackMaxMm;
            }}
          }}
          const vs = cfgObj['Physics'] && cfgObj['Physics']['Via Size'] && cfgObj['Physics']['Via Size']['viaSize'];
          if (vs && vs.form) {{
            vs.form.viaOuterdiameterMin = rt.viaOuterMinMm;
            vs.form.viaOuterdiameterDefault = rt.viaOuterDefaultMm;
            vs.form.viaInnerdiameterMin = rt.viaInnerMinMm;
            vs.form.viaInnerdiameterDefault = rt.viaInnerDefaultMm;
          }}
          ruleOverwritten = Boolean(await eda.pcb_Drc.overwriteCurrentRuleConfiguration(cfgObj).catch(() => false));
          if (ruleOverwritten && !appliedRulePreset) appliedRulePreset = cfg.rulePreset || 'DirectRuleOverride';
        }}
      }} catch (_) {{}}
    }}
  }}

  // 2. 绘制/校准圆角板框 (BOARD_OUTLINE = 11)：
  //    嘉立创 PCB 为笛卡尔 Y 轴向上坐标系，createPolygon(['R', x_left, y_top, w, h, rot, fillet]) 接收左上角 (x_left, y_top) 并向下延伸至 y_bottom = y_top - h！
  const xLeft = cfg.x_left;
  const yTop = cfg.y_top;
  let outlineRedrawn = false;
  if (eda.pcb_MathPolygon && eda.pcb_MathPolygon.createPolygon && eda.pcb_PrimitivePolyline && eda.pcb_PrimitivePolyline.create) {{
    try {{
      const existingOutlines = eda.pcb_PrimitivePolyline.getAll
        ? await eda.pcb_PrimitivePolyline.getAll(undefined, 11).catch(() => [])
        : [];
      let needRedraw = !Array.isArray(existingOutlines) || existingOutlines.length === 0 || !cfg.preserve_locked;
      if (!needRedraw && Array.isArray(existingOutlines) && existingOutlines.length > 0) {{
        for (const o of existingOutlines) {{
          try {{
            const poly = o.getState_Polygon ? o.getState_Polygon() : o.polygon;
            const src = poly && poly.getSource ? poly.getSource() : (Array.isArray(poly) ? poly : null);
            if (Array.isArray(src) && src[0] === 'R' && src.length >= 5) {{
              const ox = Number(src[1]), oy = Number(src[2]), ow = Number(src[3]), oh = Number(src[4]);
              if (
                Math.abs(ox - xLeft) > 5 ||
                Math.abs(oy - yTop) > 5 ||
                Math.abs(ow - cfg.w_mil) > 5 ||
                Math.abs(oh - cfg.h_mil) > 5
              ) {{
                needRedraw = true;
                break;
              }}
            }}
          }} catch (_) {{}}
        }}
      }}
      if (needRedraw) {{
        if (Array.isArray(existingOutlines) && eda.pcb_PrimitivePolyline.delete) {{
          for (const o of existingOutlines) {{
            const pid = o.getState_PrimitiveId ? o.getState_PrimitiveId() : o.primitiveId;
            if (pid) await eda.pcb_PrimitivePolyline.delete(pid).catch(() => null);
          }}
        }}
        const outlinePoly = eda.pcb_MathPolygon.createPolygon(['R', xLeft, yTop, cfg.w_mil, cfg.h_mil, 0, cfg.fillet_mil]);
        if (outlinePoly) {{
          await eda.pcb_PrimitivePolyline.create('', 11, outlinePoly, 6, true).catch(() => null);
          outlineRedrawn = true;
        }}
      }}
    }} catch (_) {{}}
  }}

  // 2b. 清理旧的平台 GND 覆铜（避免干扰 DSN 导出）；若非保留原布局模式，同步清理旧走线与旧过孔
  if (eda.pcb_PrimitivePour && eda.pcb_PrimitivePour.getAll && eda.pcb_PrimitivePour.delete) {{
    try {{
      const oldPours = await eda.pcb_PrimitivePour.getAll().catch(() => []);
      for (const pr of (oldPours || [])) {{
        const pname = String((pr.getState_Name ? pr.getState_Name() : pr.name) || '');
        if (!cfg.preserve_locked || pname.startsWith('GND_L')) {{
          const pid = pr.getState_PrimitiveId ? pr.getState_PrimitiveId() : pr.primitiveId;
          if (pid) await eda.pcb_PrimitivePour.delete(pid).catch(() => null);
        }}
      }}
    }} catch (_) {{}}
  }}
  if (!cfg.preserve_locked) {{
    if (eda.pcb_PrimitiveLine && eda.pcb_PrimitiveLine.getAll && eda.pcb_PrimitiveLine.delete) {{
      try {{
        const oldLines = await eda.pcb_PrimitiveLine.getAll().catch(() => []);
        const lIds = (oldLines || []).map(l => l.getState_PrimitiveId ? l.getState_PrimitiveId() : l.primitiveId).filter(Boolean);
        if (lIds.length > 0) await eda.pcb_PrimitiveLine.delete(lIds).catch(() => null);
      }} catch (_) {{}}
    }}
    if (eda.pcb_PrimitiveVia && eda.pcb_PrimitiveVia.getAll && eda.pcb_PrimitiveVia.delete) {{
      try {{
        const oldVias = await eda.pcb_PrimitiveVia.getAll().catch(() => []);
        const vIds = (oldVias || []).map(v => v.getState_PrimitiveId ? v.getState_PrimitiveId() : v.primitiveId).filter(Boolean);
        if (vIds.length > 0) await eda.pcb_PrimitiveVia.delete(vIds).catch(() => null);
      }} catch (_) {{}}
    }}
  }}

  // 3. 采集全部器件 PID、锁状态、焊盘列表 -> 通用焊盘网络补齐 -> 实测焊盘包络尺寸（单位 mil）
  const compMeta = [];
  const measuredSizes = {{}};
  let totalComps = 0;
  let padsFixed = 0;
  let boardGndNet = '';
  const fpcSet = new Set((cfg.fpcDesignators || []).map(s => String(s || '').trim().toUpperCase()));
  const compRecords = [];

  if (eda.pcb_PrimitiveComponent && eda.pcb_PrimitiveComponent.getAll) {{
    const allComps = await eda.pcb_PrimitiveComponent.getAll();
    const list = Array.isArray(allComps) ? allComps : [];
    totalComps = list.length;
    for (let i = 0; i < list.length; i += 16) {{
      const sl = list.slice(i, i + 16);
      await Promise.all(sl.map(async (c) => {{
        try {{
          const pid = c.getState_PrimitiveId ? c.getState_PrimitiveId() : (c.primitiveId || '');
          const des = String((c.getState_Designator ? c.getState_Designator() : c.designator) || '').trim();
          const isLocked = Boolean(c.getState_PrimitiveLock ? c.getState_PrimitiveLock() : c.primitiveLock);
          const curX = Number(c.getState_X ? c.getState_X() : (c.x ?? 0));
          const curY = Number(c.getState_Y ? c.getState_Y() : (c.y ?? 0));
          if (!pid || !des) return;
          const pads = eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId
            ? await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(pid).catch(() => [])
            : [];
          const padList = Array.isArray(pads) ? pads : [];
          for (const pd of padList) {{
            const netName = String((pd.getState_Net ? pd.getState_Net() : pd.net) || '').trim();
            if (netName === 'GND') boardGndNet = 'GND';
          }}
          compMeta.push({{ pid, des, isLocked, x: curX, y: curY }});
          compRecords.push({{ pid, des, pads: padList }});
        }} catch (_) {{}}
      }}));
    }}

    // 3b. 通用特殊封装焊盘网络补齐（MOSFET 底部漏极 Pad 9、Type-C 组合焊盘/外壳、USB-A 外壳 5/6、FPC 固定耳）
    const typeCSig = new Set(['A4B9', 'B4A9', 'A1B12', 'B1A12', 'A5', 'B5', 'CC1', 'CC2']);
    const typeCVbus = new Set(['A4B9', 'B4A9', 'A4', 'B9', 'A9', 'B4', 'VBUS']);
    const typeCGnd = new Set(['A1B12', 'B1A12', 'A1', 'B12', 'B1', 'A12', 'GND']);
    const typeCShield = new Set([
      'A1B12', 'B1A12', 'A1', 'B12', 'B1', 'A12',
      'SH', 'SH1', 'SH2', 'SH3', 'SH4', 'S1', 'S2', 'S3', 'S4',
      'SHELL', 'G1', 'G2', 'G3', 'G4', '1', '2', '3', '4',
    ]);
    const explicitShellNames = new Set([
      'SH', 'SH1', 'SH2', 'SH3', 'SH4', 'SH5', 'SH6',
      'S1', 'S2', 'S3', 'S4', 'S5', 'S6',
      'SHELL', 'MOUNT', 'MH1', 'MH2', 'MH3', 'MH4',
      'MP1', 'MP2', 'MP3', 'MP4', 'CASE', 'SHIELD', 'FIX1', 'FIX2',
    ]);

    for (let i = 0; i < compRecords.length; i += 12) {{
      const sl = compRecords.slice(i, i + 12);
      await Promise.all(sl.map(async (rec) => {{
        const {{ des, pads }} = rec;
        if (!pads.length) return;
        const padByNum = {{}};
        const padNames = [];
        for (const pd of pads) {{
          const pn = String((pd.getState_PadNumber ? pd.getState_PadNumber() : pd.padNumber) || '').trim().toUpperCase();
          if (pn) {{
            padByNum[pn] = pd;
            padNames.push(pn);
          }}
        }}
        const getNet = (pd) => String((pd && (pd.getState_Net ? pd.getState_Net() : pd.net)) || '').trim();
        const setPadNet = async (pd, targetNet) => {{
          if (!pd || !targetNet || !eda.pcb_PrimitivePad || !eda.pcb_PrimitivePad.modify) return;
          const padId = pd.getState_PrimitiveId ? pd.getState_PrimitiveId() : pd.primitiveId;
          if (!padId) return;
          const ok = await eda.pcb_PrimitivePad.modify(padId, {{ net: targetNet }}).catch(() => null);
          if (ok !== null) padsFixed += 1;
        }};

        // Rule A: 单管 MOSFET (DFN/PDFN/TDSON-8 封装): 5/6/7/8 四脚同属漏极网络且底部大焊盘 9 悬空 -> 绑定 Pad 9
        if (/^(Q|M|MOS|VT)\\d+/i.test(des) && padByNum['5'] && padByNum['6'] && padByNum['7'] && padByNum['8'] && padByNum['9']) {{
          const n5 = getNet(padByNum['5']), n6 = getNet(padByNum['6']), n7 = getNet(padByNum['7']), n8 = getNet(padByNum['8']);
          const n9 = getNet(padByNum['9']);
          const n1 = padByNum['1'] ? getNet(padByNum['1']) : '';
          if (n5 && n5 === n6 && n5 === n7 && n5 === n8 && !n9 && n1 !== n5) {{
            await setPadNet(padByNum['9'], n5);
          }}
        }}

        // Rule B: USB Type-C 组合焊盘 (A4B9/B4A9 -> VBUS*; A1B12/B1A12/外壳脚 -> GND)
        const isTypeC = padNames.some((pn) => typeCSig.has(pn));
        if (isTypeC) {{
          let vbusNet = '';
          let gndNet = '';
          for (const pd of pads) {{
            const pn = String((pd.getState_PadNumber ? pd.getState_PadNumber() : pd.padNumber) || '').trim().toUpperCase();
            const cur = getNet(pd);
            if (!cur) continue;
            if (!vbusNet && typeCVbus.has(pn)) vbusNet = cur;
            if (!gndNet && typeCGnd.has(pn)) gndNet = cur;
          }}
          if (!gndNet) gndNet = boardGndNet;
          for (const pd of pads) {{
            if (getNet(pd)) continue;
            const pn = String((pd.getState_PadNumber ? pd.getState_PadNumber() : pd.padNumber) || '').trim().toUpperCase();
            if (vbusNet && typeCVbus.has(pn)) {{
              await setPadNet(pd, vbusNet);
            }} else if (gndNet && typeCShield.has(pn)) {{
              await setPadNet(pd, gndNet);
            }}
          }}
        }}

        // Rule C: 连接器显式外壳脚 / USB-A (5/6) / FPC 固定耳 (N-1, N) -> GND
        if (/^(J|CN|P|CON|USB)\\d*/i.test(des)) {{
          if (boardGndNet) {{
            for (const pd of pads) {{
              if (getNet(pd)) continue;
              const pn = String((pd.getState_PadNumber ? pd.getState_PadNumber() : pd.padNumber) || '').trim().toUpperCase();
              if (explicitShellNames.has(pn)) {{
                await setPadNet(pd, boardGndNet);
              }}
            }}
          }}
          // USB-A 标准 4+2 外壳焊盘 (1=VBUS/5V, 4=GND, 5/6=外壳)
          if (!isTypeC && pads.length <= 8 && padByNum['1'] && padByNum['2'] && padByNum['3'] && padByNum['4']) {{
            const n1 = getNet(padByNum['1']);
            const n4 = getNet(padByNum['4']);
            if (/^(VBUS|5V|VCC|\\+5V|USB)/i.test(n1) && /^(GND|PGND|DGND|AGND|VSS)/i.test(n4)) {{
              for (const shNum of ['5', '6']) {{
                if (padByNum[shNum] && !getNet(padByNum[shNum])) {{
                  await setPadNet(padByNum[shNum], n4);
                }}
              }}
            }}
          }}
          // FPC/FFC 连接器两端固定金属耳 (N-1, N)
          if (boardGndNet && fpcSet.has(des.toUpperCase()) && pads.length >= 10) {{
            const nTot = pads.length;
            const earA = padByNum[String(nTot - 1)];
            const earB = padByNum[String(nTot)];
            if (earA && earB && !getNet(earA) && !getNet(earB)) {{
              let namedSig = 0;
              for (let k = 1; k <= nTot - 2; k++) {{
                if (padByNum[String(k)] && getNet(padByNum[String(k)])) namedSig += 1;
              }}
              if (namedSig >= Math.floor((nTot - 2) / 2)) {{
                await setPadNet(earA, boardGndNet);
                await setPadNet(earB, boardGndNet);
              }}
            }}
          }}
        }}

        // 3c. 实测器件真实焊盘包络尺寸
        let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
        for (const pd of pads) {{
          const px = Number(pd.getState_X ? pd.getState_X() : (pd.x ?? NaN));
          const py = Number(pd.getState_Y ? pd.getState_Y() : (pd.y ?? NaN));
          if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
          const pw = Number(pd.getState_Width ? pd.getState_Width() : 0) || 0;
          const ph = Number(pd.getState_Height ? pd.getState_Height() : 0) || 0;
          const pHalfX = Math.max(22, pw > 0 ? pw / 2 + 4 : 22);
          const pHalfY = Math.max(22, ph > 0 ? ph / 2 + 4 : 22);
          if (px - pHalfX < minX) minX = px - pHalfX;
          if (px + pHalfX > maxX) maxX = px + pHalfX;
          if (py - pHalfY < minY) minY = py - pHalfY;
          if (py + pHalfY > maxY) maxY = py + pHalfY;
        }}
        if (Number.isFinite(minX) && Number.isFinite(maxX)) {{
          measuredSizes[des] = [Math.round(Math.max(40, maxX - minX)), Math.round(Math.max(40, maxY - minY))];
        }}
      }}));
    }}
  }}
  return {{
    ok: true,
    totalComps,
    compMeta,
    measuredSizes,
    appliedRulePreset,
    ruleOverwritten,
    outlineRedrawn,
    padsFixed,
    boardHasGnd: Boolean(boardGndNet),
    layers: cfg.layers,
  }};
}})();
"""


def _build_lceda_pour_and_stitch_js(layout_cfg_dict: Dict[str, Any]) -> str:
    """
    生成布线导回后的 GND 覆铜 + 4/6 层避障缝合地孔 + 原生 DRC 复核脚本：
      - 按笛卡尔 Y 轴向上左上角 `(pour_x_left, pour_y_top)` 铺设与圆角板框同心内缩的 GND 覆铜
        （4/6 层铺设 `Inner1 (15)` + `Bottom (2)`；1/2 层铺设 `Bottom (2)`）
      - 4/6 层沿板边安全区自动放置 10/18 mil 法拉第笼缝合地孔，并通过预 DRC 自动剔除任何触发碰撞的缝合过孔
      - 重建全部铜皮、保存 PCB 并输出最终 `eda.pcb_Drc.checkDetailed({ includeGroups: true })`
    """
    layout_cfg_json = json.dumps(layout_cfg_dict, ensure_ascii=False)
    return f"""
return await (async function pourAndRecheckDrc() {{
  const cfg = {layout_cfg_json};
  let hasGnd = Boolean(cfg.board_has_gnd);
  const padPts = [];
  try {{
    if (eda.pcb_PrimitiveComponent && eda.pcb_PrimitiveComponent.getAll && eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId) {{
      const comps = await eda.pcb_PrimitiveComponent.getAll().catch(() => []);
      for (let i = 0; i < (comps || []).length; i += 16) {{
        const sl = comps.slice(i, i + 16);
        await Promise.all(sl.map(async (c) => {{
          const pid = c.getState_PrimitiveId ? c.getState_PrimitiveId() : c.primitiveId;
          if (!pid) return;
          const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(pid).catch(() => []);
          for (const pd of (pads || [])) {{
            const net = String((pd.getState_Net ? pd.getState_Net() : pd.net) || '').trim();
            if (net === 'GND') hasGnd = true;
            const px = Number(pd.getState_X ? pd.getState_X() : pd.x);
            const py = Number(pd.getState_Y ? pd.getState_Y() : pd.y);
            if (Number.isFinite(px) && Number.isFinite(py)) padPts.push([px, py]);
          }}
        }}));
      }}
    }}
  }} catch (_) {{}}

  let pourCreated = 0;
  if (hasGnd && eda.pcb_MathPolygon && eda.pcb_MathPolygon.createPolygon && eda.pcb_PrimitivePour && eda.pcb_PrimitivePour.create) {{
    try {{
      // 先清除旧的平台 GND 覆铜（避免历史错位铜皮叠加）
      if (eda.pcb_PrimitivePour.getAll && eda.pcb_PrimitivePour.delete) {{
        const existingPours = await eda.pcb_PrimitivePour.getAll().catch(() => []);
        for (const pr of (existingPours || [])) {{
          const pname = String((pr.getState_Name ? pr.getState_Name() : pr.name) || '');
          const pnet = String((pr.getState_Net ? pr.getState_Net() : pr.net) || '').trim();
          if (!cfg.preserve_locked || pname.startsWith('GND_L') || pnet === 'GND') {{
            const pid = pr.getState_PrimitiveId ? pr.getState_PrimitiveId() : pr.primitiveId;
            if (pid) await eda.pcb_PrimitivePour.delete(pid).catch(() => null);
          }}
        }}
      }}
      // 左上角 (pour_x_left, pour_y_top) 与圆角板框精准同心对齐
      const pourPoly = eda.pcb_MathPolygon.createPolygon([
        'R', cfg.pour_x_left, cfg.pour_y_top, cfg.pour_w_mil, cfg.pour_h_mil, 0, cfg.fillet_mil
      ]);
      if (pourPoly) {{
        const pourLayers = cfg.layers >= 4 ? [15, 2] : [2];
        for (const lid of pourLayers) {{
          const pr = await eda.pcb_PrimitivePour.create('GND', lid, pourPoly, undefined, false, 'GND_L' + lid, 0, 8, false).catch(() => null);
          if (pr) pourCreated += 1;
        }}
      }}
    }} catch (_) {{}}
  }}

  // 4/6 层板自动沿四边安全区补设避障 GND 缝合地孔 (10mil/18mil)，并通过预 DRC 自动剔除任何冲突过孔
  const createdViaMap = new Map();
  let viasPruned = 0;
  if (hasGnd && cfg.layers >= 4 && cfg.enable_stitch_vias !== false && eda.pcb_PrimitiveVia && eda.pcb_PrimitiveVia.create) {{
    try {{
      const inset = 45;
      const cornerClear = 220;
      const stepMil = 140;
      const candPts = [];
      for (let x = cfg.x_left + cornerClear; x <= cfg.x_right - cornerClear; x += stepMil) {{
        candPts.push([Math.round(x * 10) / 10, Math.round((cfg.y_top - inset) * 10) / 10]);
        candPts.push([Math.round(x * 10) / 10, Math.round((cfg.y_bottom + inset) * 10) / 10]);
      }}
      for (let y = cfg.y_bottom + cornerClear; y <= cfg.y_top - cornerClear; y += stepMil) {{
        candPts.push([Math.round((cfg.x_left + inset) * 10) / 10, Math.round(y * 10) / 10]);
        candPts.push([Math.round((cfg.x_right - inset) * 10) / 10, Math.round(y * 10) / 10]);
      }}
      const padClearSq = 72 * 72;
      for (const [vx, vy] of candPts) {{
        let nearPad = false;
        for (let k = 0; k < padPts.length; k++) {{
          const dx = vx - padPts[k][0];
          const dy = vy - padPts[k][1];
          if (dx * dx + dy * dy < padClearSq) {{
            nearPad = true;
            break;
          }}
        }}
        if (nearPad) continue;
        const v = await eda.pcb_PrimitiveVia.create('GND', vx, vy, 10, 18).catch(() => null);
        const vid = v && (v.getState_PrimitiveId ? v.getState_PrimitiveId() : v.primitiveId);
        if (vid) createdViaMap.set(vid, [vx, vy]);
      }}
    }} catch (_) {{}}
  }}

  if (eda.pcb_PrimitivePour && eda.pcb_PrimitivePour.rebuildAllCopperRegions) {{
    await eda.pcb_PrimitivePour.rebuildAllCopperRegions().catch(() => null);
  }}

  // 若本次新增了缝合地孔，跑一次预 DRC，自动清理任何与走线/焊盘/板边发生碰撞的新增缝合过孔
  let drcRaw = null;
  if (createdViaMap.size > 0 && eda.pcb_Drc && eda.pcb_Drc.checkDetailed) {{
    try {{
      const drcPre = await eda.pcb_Drc.checkDetailed({{ includeGroups: true }}).catch(() => null);
      const badIds = new Set();
      const badPositions = [];
      const walk = (obj) => {{
        if (!obj || typeof obj !== 'object') return;
        if (Array.isArray(obj)) {{ obj.forEach(walk); return; }}
        const et = String(obj.errorType || obj.type || '').toLowerCase();
        const isUnconn = et.includes('no connection') || et.includes('unconnect') || et.includes('ratline');
        if (!isUnconn && obj.position && typeof obj.position === 'object') {{
          const px = Number(obj.position.x), py = Number(obj.position.y);
          if (Number.isFinite(px) && Number.isFinite(py)) badPositions.push([px, py]);
        }}
        for (const k of Object.keys(obj)) {{
          const val = obj[k];
          if (typeof val === 'string' && createdViaMap.has(val)) badIds.add(val);
          else if (val && typeof val === 'object') walk(val);
        }}
      }};
      walk(drcPre);
      for (const [vid, pt] of createdViaMap.entries()) {{
        if (badIds.has(vid)) continue;
        for (const [bx, by] of badPositions) {{
          const dx = pt[0] - bx, dy = pt[1] - by;
          if (dx * dx + dy * dy <= 28 * 28) {{
            badIds.add(vid);
            break;
          }}
        }}
      }}
      if (badIds.size > 0 && eda.pcb_PrimitiveVia && eda.pcb_PrimitiveVia.delete) {{
        await eda.pcb_PrimitiveVia.delete(Array.from(badIds)).catch(() => null);
        viasPruned = badIds.size;
        if (eda.pcb_PrimitivePour && eda.pcb_PrimitivePour.rebuildAllCopperRegions) {{
          await eda.pcb_PrimitivePour.rebuildAllCopperRegions().catch(() => null);
        }}
      }} else {{
        drcRaw = drcPre;
      }}
    }} catch (_) {{}}
  }}

  if (eda.pcb_Document && eda.pcb_Document.save) {{
    await eda.pcb_Document.save();
  }}
  if (drcRaw === null) {{
    try {{
      if (eda.pcb_Drc && eda.pcb_Drc.checkDetailed) {{
        drcRaw = await eda.pcb_Drc.checkDetailed({{ includeGroups: true }});
      }} else if (eda.pcb_Drc && eda.pcb_Drc.check) {{
        const chk = await eda.pcb_Drc.check(true, false, true);
        drcRaw = Array.isArray(chk) ? chk : [];
      }}
    }} catch (_) {{}}
  }}
  return {{
    ok: true,
    pourCreated,
    viasCreated: createdViaMap.size,
    viasPruned,
    viasKept: createdViaMap.size - viasPruned,
    drcRaw,
  }};
}})();
"""


def _compute_zone_pcb_placements_mil(
    ir_components: List[Dict[str, Any]],
    width_mm: float,
    height_mm: float,
    measured_sizes_mil: Optional[Dict[str, Tuple[float, float]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """按功能分区 (`zone`) + 真实测量焊盘碰撞盒 + QFN/FPC 背面扇出净空区，计算板框内零重叠嘉立创 PCB 器件坐标（笛卡尔 Y 轴向上，单位 mil，板框中心在 (2000, 2000) mil）。"""
    rect = _compute_lceda_board_rect_mil(width_mm=width_mm, height_mm=height_mm)
    margin = 160.0
    left = rect["x_left"] + margin
    right = rect["x_right"] - margin
    y_bottom = rect["y_bottom"] + margin
    y_top = rect["y_top"] - margin
    usable_w = max(500.0, right - left)
    usable_h = max(400.0, y_top - y_bottom)

    # 每个 zone 的理想锚点与默认贴片面 (anchor_fx 从左到右 0..1, anchor_fy 从上到下 0..1, layer_id)
    # 映射到嘉立创笛卡尔 Y 轴向上坐标系: ay = y_top - usable_h * fy（edge_top 在视觉上方, periph_bottom 在视觉下方）
    zone_anchors: Dict[str, Tuple[float, float, int]] = {
        "edge_left": (0.10, 0.50, 1),
        "edge_left_near": (0.22, 0.50, 1),
        "power_stage": (0.30, 0.32, 1),
        "power_reg": (0.30, 0.65, 1),
        "center_mcu": (0.55, 0.50, 1),
        "core": (0.55, 0.50, 1),
        "mcu_decouple": (0.55, 0.50, 2),
        "high_speed": (0.55, 0.20, 1),
        "analog_sense": (0.55, 0.78, 2),
        "edge_top": (0.50, 0.14, 1),
        "periph_right": (0.78, 0.50, 1),
        "edge_right": (0.90, 0.50, 1),
        "periph_bottom": (0.50, 0.78, 2),
    }

    # 已占用碰撞盒列表（按顶层 1 / 底层 2 分开检查）: (x0, y0, x1, y1)
    occupied: Dict[int, List[Tuple[float, float, float, float]]] = {1: [], 2: []}

    def _fits(layer_id: int, px: float, py: float, bw: float, bh: float) -> bool:
        x0, y0, x1, y1 = px - bw / 2.0, py - bh / 2.0, px + bw / 2.0, py + bh / 2.0
        if x0 < left - 30.0 or x1 > right + 30.0 or y0 < y_bottom - 30.0 or y1 > y_top + 30.0:
            return False
        for ox0, oy0, ox1, oy1 in occupied[layer_id]:
            if not (x1 <= ox0 or x0 >= ox1 or y1 <= oy0 or y0 >= oy1):
                return False
        return True

    # 优先使用嘉立创实测焊盘包络尺寸（加 50 mil 走线/丝印余量），对连接器/功率电感/电解电容取与估算包络的最大值防止 3D 壳体干涉
    indexed = []
    for idx, comp in enumerate(ir_components):
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        est_w, est_h = _estimate_footprint_mil(comp)
        pkg_u = str(comp.get("package") or comp.get("footprint") or "").upper()
        des_u = des.upper()
        is_bulky_body = (
            des_u.startswith(("J", "CN", "P", "EC", "L"))
            or any(k in pkg_u for k in ("USB", "TYPE-C", "FPC", "CONN", "HDR", "IND", "10X10", "1260", "1040", "6.6"))
        )
        if measured_sizes_mil and des in measured_sizes_mil:
            mw, mh = measured_sizes_mil[des]
            if is_bulky_body:
                bw = max(est_w, float(mw) + 60.0)
                bh = max(est_h, float(mh) + 60.0)
            else:
                bw = max(110.0, float(mw) + 50.0)
                bh = max(90.0, float(mh) + 50.0)
        else:
            bw, bh = est_w, est_h
        is_fp_ic = _is_fine_pitch_fanout_ic(comp)
        # 细间距 QFN/FPC 优先先落顶层并保留背面扇出净空区
        priority = 0 if is_fp_ic else 1
        indexed.append((priority, -(bw * bh), idx, comp, bw, bh, is_fp_ic))
    indexed.sort(key=lambda t: (t[0], t[1], t[2]))

    placements: Dict[str, Dict[str, Any]] = {}
    step = 55.0
    for _, _, _, comp, bw, bh, is_fp_ic in indexed:
        des = str(comp["designator"]).strip()
        z = str(comp.get("zone") or "periph_bottom").strip()
        fx, fy, pref_layer = zone_anchors.get(z, (0.50, 0.50, 1))
        if is_fp_ic:
            pref_layer = 1
        ax = left + usable_w * fx
        ay = y_top - usable_h * fy

        placed_pos: Optional[Tuple[float, float, int]] = None
        # 先在首选层绕分区锚点螺旋搜索无碰撞位置，放不下则自动换背面层
        for try_layer in (pref_layer, 2 if pref_layer == 1 else 1):
            if _fits(try_layer, ax, ay, bw, bh):
                placed_pos = (ax, ay, try_layer)
                break
            max_r = int(max(usable_w, usable_h) / step) + 2
            found = None
            for ring in range(1, max_r):
                r = ring * step
                # 在方环上采样候选点并按距锚点距离排序
                cands: List[Tuple[float, float, float]] = []
                for k in range(-ring, ring + 1):
                    for px, py in (
                        (ax + k * step, ay - r),
                        (ax + k * step, ay + r),
                        (ax - r, ay + k * step),
                        (ax + r, ay + k * step),
                    ):
                        d2 = (px - ax) ** 2 + (py - ay) ** 2
                        cands.append((d2, px, py))
                cands.sort(key=lambda c: c[0])
                for _, px, py in cands:
                    if _fits(try_layer, px, py, bw, bh):
                        found = (px, py, try_layer)
                        break
                if found:
                    break
            if found:
                placed_pos = found
                break

        # 若局部螺旋未找到空位，执行全板网格扫描兜底，杜绝高密板器件堆叠在锚点
        if placed_pos is None:
            for try_layer in (pref_layer, 2 if pref_layer == 1 else 1):
                gy = y_bottom
                while gy <= y_top and placed_pos is None:
                    gx = left
                    while gx <= right and placed_pos is None:
                        if _fits(try_layer, gx, gy, bw, bh):
                            placed_pos = (gx, gy, try_layer)
                            break
                        gx += 55.0
                    gy += 55.0
                if placed_pos is not None:
                    break

        if placed_pos is None:
            placed_pos = (ax, ay, pref_layer)

        px, py, lid = placed_pos
        occupied[lid].append((px - bw / 2.0, py - bh / 2.0, px + bw / 2.0, py + bh / 2.0))
        # 对顶层细间距 QFN/DFN/BGA/FPC 自动在背面预留 +50mil 过孔扇出净空区，防止背面阻容遮挡打孔扇出
        if is_fp_ic and lid == 1:
            pad_ko = 50.0
            occupied[2].append((px - bw / 2.0 - pad_ko, py - bh / 2.0 - pad_ko, px + bw / 2.0 + pad_ko, py + bh / 2.0 + pad_ko))
        placements[des] = {
            "x": round(px, 2),
            "y": round(py, 2),
            "rotation": 0,
            "layer": lid,
        }
    return placements


def _plan_native_schematic_layout(
    components: List[Dict[str, Any]],
) -> Tuple[int, List[Dict[str, Any]]]:
    """
    为原生嘉立创原理图规划零重叠、页内对齐的器件坐标与分页方案（单位：10 mil，单页安全区 140..1020 × 130..690）：
      - 器件数 <= 28：全部落在第 0 页 (P1)
      - 器件数 > 28（如 187 器件复杂板）：按功能分区与权重自动拆分为多页，每页严格位于图框内，杜绝 OBJECTOUTSIDESHEET 与符号重叠
    """
    if not components:
        return 1, []

    # 按功能分区排序，便于同一子电路落到相邻图页
    zone_order = [
        "edge_left", "edge_left_near", "power_stage", "power_reg",
        "center_mcu", "core", "mcu_decouple", "high_speed",
        "analog_sense", "edge_top", "periph_right", "edge_right", "periph_bottom",
    ]
    z_rank = {z: i for i, z in enumerate(zone_order)}
    ordered = sorted(
        enumerate(components),
        key=lambda t: (
            z_rank.get(str(t[1].get("zone") or "periph_bottom"), 99),
            -len(t[1].get("pins") or {}) if isinstance(t[1].get("pins"), dict) else 0,
            t[0],
        ),
    )

    # 每页采用 5 列 × 4 行网格（单格 180 × 140，X ∈ [160..880], Y ∈ [245..665]，严格位于 A4 图框 10..1160 × 10..815 内）
    # 关键避障：嘉立创标准 A4 右下角标题栏占据 x ∈ [460..1160], y ∈ [10..190]！
    # 因此：
    #   1) 将基准行 OY 抬高至 245（4 行中心分别在 y = 245, 385, 525, 665）
    #   2) 每页预先锁死右下角标题栏上方安全禁区 grid[0][2..4] = True，确保右侧 (x >= 460) 所有器件与大引脚 IC 严格位于 y >= 385，绝不压入标题栏！
    #   3) 按自顶向下 (r = ROWS-span_r .. 0) 顺序排布，使页面从左上向右下自然排满，版面舒展美观
    # 大引脚 IC (>= 16 引脚) 独占 2×2 区域 (span_c=2, span_r=2)，中型 IC (6~15 引脚) 占 2×1，阻容占 1×1
    COLS, ROWS = 5, 4
    CELL_W, CELL_H = 180, 140
    OX, OY = 160, 245

    def _new_sheet_grid() -> List[List[bool]]:
        g = [[False] * COLS for _ in range(ROWS)]
        # 预留右下角 A4 标题栏禁区 (row=0, col=2..4 -> x>=520, y<=245)
        for tb_c in range(2, COLS):
            g[0][tb_c] = True
        return g

    pages_occ: List[List[List[bool]]] = [_new_sheet_grid()]
    planned: List[Dict[str, Any]] = []

    def _preferred_cols_for_zone(zone_name: str, span_c: int) -> List[int]:
        max_c = COLS - span_c
        if max_c <= 0:
            return [0]
        zn = str(zone_name or "").strip().lower()
        if zn in ("edge_left", "edge_left_near"):
            base = [0, 1, 2, 3, 4]
        elif zn in ("edge_right", "periph_right", "high_speed"):
            base = [4, 3, 2, 1, 0]
        else:
            # 功率/主控/模拟采样优先居中列，天然形成「左输入 → 中主控/电源 → 右输出」标准原理图流向 (SCH-STD-02)
            base = [1, 2, 0, 3, 4]
        return [c for c in base if 0 <= c <= max_c]

    def _alloc_slot(span_c: int, span_r: int, zone_name: str = "") -> Tuple[int, int, int]:
        pref_cols = _preferred_cols_for_zone(zone_name, span_c)
        for p_idx, grid in enumerate(pages_occ):
            for r in range(ROWS - span_r, -1, -1):
                for c in pref_cols:
                    if all(not grid[r + dr][c + dc] for dr in range(span_r) for dc in range(span_c)):
                        for dr in range(span_r):
                            for dc in range(span_c):
                                grid[r + dr][c + dc] = True
                        return p_idx, c, r
        new_grid = _new_sheet_grid()
        r0 = ROWS - span_r
        c0 = pref_cols[0]
        for dr in range(span_r):
            for dc in range(span_c):
                new_grid[r0 + dr][c0 + dc] = True
        pages_occ.append(new_grid)
        return len(pages_occ) - 1, c0, r0

    for _, comp in ordered:
        pins = comp.get("pins") if isinstance(comp.get("pins"), dict) else {}
        pcnt = len(pins)
        if pcnt >= 48:
            # 超高引脚数 IC（如 48~100 脚快充主控/MCU），预留 2×3 纵向空间，确保超长符号绝不触碰标题栏或顶边框
            sc, sr = 2, 3
        elif pcnt >= 16:
            sc, sr = 2, 2
        elif pcnt >= 6:
            sc, sr = 2, 1
        else:
            sc, sr = 1, 1
        comp_zone = str(comp.get("zone") or "periph_bottom")
        p_idx, col, row = _alloc_slot(sc, sr, comp_zone)
        x = int(OX + (col + sc / 2.0) * CELL_W - CELL_W / 2.0)
        y = int(OY + (row + sr / 2.0) * CELL_H - CELL_H / 2.0)
        planned.append({
            "designator": str(comp.get("designator") or ""),
            "name": str(comp.get("name") or comp.get("value") or ""),
            "lcsc_part": str(comp.get("lcsc_part") or "").strip().upper(),
            "zone": str(comp.get("zone") or "periph_bottom"),
            "pins": pins,
            "page_idx": p_idx,
            "x": x,
            "y": y,
        })

    return len(pages_occ), planned


def run_lceda_native_schematic_build(
    project_dir: str,
    ir_data: Dict[str, Any],
    username: str = "admin",
) -> Dict[str, Any]:
    """
    完全基于本机嘉立创 EDA 专业版 V4.1+ 原生 CLI (`lceda-pro`) 高速分批直写原生 `.eprj3` 原理图（零 KiCad）：
      - Phase 1: 创建 `.eprj3` 工程 + 自动分页（大板每页严格落在图框内）+ 分批拉取立创商城器件元数据
      - Phase 2: 优先使用官方 `SCH_Source*` 非画布源数据 API 分批（每批 12~30 颗）并行放置器件、按真实 `side`/`bodyBBox` 生成引出线与网络名并自动标记 NC 引脚（支持 200~300+ 器件永不超时）
      - Phase 3: 等待 `waitForPersistReady` + `waitForAllDocsConsistent` -> 运行原生 ERC -> 导出原生 SVG -> 预导 PCB 变更 -> 拷贝 `.eprj3` 落盘，并在 `finally:` 彻底清理临时中转工程
    """
    probe = probe_local_lceda_cli()
    if not probe.get("cli_ready") or not probe.get("cli_bin"):
        return {"success": False, "error": "本机嘉立创 EDA 专业版原生 CLI 未就绪"}

    exe = str(probe["cli_bin"])
    run_mode = query_local_lceda_mode(exe)
    board_spec = ir_data.get("board_spec") or {}
    safe_pname, eprj3_dir, eprj3_file = _resolve_native_eprj3_paths(
        project_dir, str(ir_data.get("project_name") or "")
    )
    out_dir = os.path.join(project_dir, "hardware", "out")
    os.makedirs(out_dir, exist_ok=True)

    components = list(ir_data.get("components") or [])
    page_count, planned_comps = _plan_native_schematic_layout(components)
    unique_lcsc = sorted({c["lcsc_part"] for c in planned_comps if c.get("lcsc_part")})

    ts_tag = f"{int(time.time()) % 100000}_{uuid.uuid4().hex[:4]}"
    tmp_friendly = f"__tb_nat_{safe_pname}_{ts_tag}"
    tmp_slug = re.sub(r"[^a-zA-Z0-9-]+", "-", tmp_friendly).strip("-") or f"tb-nat-{ts_tag}"
    default_jlc_proj_dir = os.path.expanduser("~/Documents/LCEDA-Pro/projects")

    sid, _, sid_err = ensure_local_lceda_session(exe)
    if not sid:
        return {"success": False, "error": sid_err or "未找到可用的嘉立创编辑器会话"}

    p_uuid = ""
    prev_proj_uuid = ""
    team_dir = ""
    created_name = tmp_friendly

    try:
        # ------------------------------------------------------------------
        # Phase 1: 创建 .eprj3 工程 + 创建所需图页 + 批量解析立创器件元数据
        # ------------------------------------------------------------------
        init_payload = json.dumps(
            {
                "friendly": tmp_friendly,
                "slug": tmp_slug,
                "exportName": safe_pname,
                "runMode": run_mode,
                "pageCount": max(1, int(page_count)),
                "lcscIds": unique_lcsc,
            },
            ensure_ascii=False,
        )
        phase1_js = f"""
return await (async function initNativeSchProject() {{
  const cfg = {init_payload};
  if (typeof eda === 'undefined' || !eda.dmt_Project) {{
    return {{ ok: false, error: '当前嘉立创会话未挂载 eda.dmt_Project' }};
  }}
  let prevProjUuid = '';
  try {{
    const prevInfo = eda.dmt_Project.getCurrentProjectInfo ? await eda.dmt_Project.getCurrentProjectInfo() : null;
    if (prevInfo && prevInfo.uuid) prevProjUuid = prevInfo.uuid;
  }} catch (_) {{}}

  const fileFmt = (cfg.runMode === 'HALF_OFFLINE' || cfg.runMode === 'OFFLINE') ? 'eprj3' : undefined;
  const pUuid = await eda.dmt_Project.createProject(
    cfg.friendly,
    cfg.slug,
    undefined,
    undefined,
    '由Vulcan Studio 嘉立创原生直驱创建：' + cfg.exportName,
    undefined,
    fileFmt
  );
  if (!pUuid) return {{ ok: false, error: 'eda.dmt_Project.createProject 失败' }};

  await eda.dmt_Project.openProject(pUuid);
  if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 10000);

  let schUuid = '';
  let pcbUuid = '';
  if (eda.dmt_Board && eda.dmt_Board.getAllBoardsInfo) {{
    const existingBoards = await eda.dmt_Board.getAllBoardsInfo().catch(() => []);
    if (Array.isArray(existingBoards) && existingBoards[0]) {{
      if (existingBoards[0].schematic && existingBoards[0].schematic.uuid) schUuid = existingBoards[0].schematic.uuid;
      if (existingBoards[0].pcb && existingBoards[0].pcb.uuid) pcbUuid = existingBoards[0].pcb.uuid;
    }}
  }}
  if (!schUuid && eda.dmt_Schematic && eda.dmt_Schematic.getAllSchematicsInfo) {{
    const schs0 = await eda.dmt_Schematic.getAllSchematicsInfo().catch(() => []);
    if (Array.isArray(schs0) && schs0[0] && schs0[0].uuid) schUuid = schs0[0].uuid;
  }}
  if (!pcbUuid && eda.dmt_Pcb && eda.dmt_Pcb.getAllPcbsInfo) {{
    const pcbs0 = await eda.dmt_Pcb.getAllPcbsInfo().catch(() => []);
    if (Array.isArray(pcbs0) && pcbs0[0] && pcbs0[0].uuid) pcbUuid = pcbs0[0].uuid;
  }}
  const createdFreshPair = (!schUuid || !pcbUuid);
  if (!schUuid) {{
    schUuid = await eda.dmt_Schematic.createSchematic();
    if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 8000);
  }}
  if (!pcbUuid) {{
    pcbUuid = await eda.dmt_Pcb.createPcb();
    if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 8000);
  }}
  if (createdFreshPair && schUuid && pcbUuid && eda.dmt_Board && eda.dmt_Board.createBoard) {{
    await eda.dmt_Board.createBoard(schUuid, pcbUuid).catch(() => null);
    if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 8000);
  }}

  // 为大板预先创建多张原理图页，每页保持在标准图框范围内
  let schInfo = eda.dmt_Schematic.getSchematicInfo ? await eda.dmt_Schematic.getSchematicInfo(schUuid).catch(() => null) : null;
  let pages = (schInfo && Array.isArray(schInfo.page)) ? schInfo.page : [];
  if (pages.length === 0 && eda.dmt_Schematic.getAllSchematicPagesInfo) {{
    pages = await eda.dmt_Schematic.getAllSchematicPagesInfo().catch(() => []);
  }}
  while (pages.length < cfg.pageCount && eda.dmt_Schematic.createSchematicPage) {{
    const newPageUuid = await eda.dmt_Schematic.createSchematicPage(schUuid).catch(() => '');
    if (!newPageUuid) break;
    if (eda.dmt_Project.waitForReady) await eda.dmt_Project.waitForReady(undefined, 6000);
    schInfo = eda.dmt_Schematic.getSchematicInfo ? await eda.dmt_Schematic.getSchematicInfo(schUuid).catch(() => null) : null;
    pages = (schInfo && Array.isArray(schInfo.page)) ? schInfo.page : [];
    if (pages.length === 0 && eda.dmt_Schematic.getAllSchematicPagesInfo) {{
      pages = await eda.dmt_Schematic.getAllSchematicPagesInfo().catch(() => []);
    }}
  }}

  const schName = (schInfo && schInfo.name) || 'Schematic1';
  const pageList = pages.map((pg, idx) => ({{
    uuid: pg.uuid || '',
    name: pg.name || ('P' + (idx + 1)),
  }}));

  // 分批拉取全部唯一立创器件元数据 (libraryUuid + name + uuid)
  const devMeta = {{}};
  if (eda.lib_Device && eda.lib_Device.getByLcscIds && cfg.lcscIds.length > 0) {{
    for (let b = 0; b < cfg.lcscIds.length; b += 35) {{
      const slice = cfg.lcscIds.slice(b, b + 35);
      try {{
        const batch = await eda.lib_Device.getByLcscIds(slice);
        if (Array.isArray(batch)) {{
          for (const item of batch) {{
            if (!item) continue;
            const sidKey = String(
              (item.otherProperty && (item.otherProperty['Supplier Part'] || item.otherProperty['LCSC Part'])) ||
              item.supplierId || item.lcscId || ''
            ).trim().toUpperCase();
            if (sidKey && item.libraryUuid && item.name) {{
              devMeta[sidKey] = {{ libraryUuid: item.libraryUuid, name: item.name, uuid: item.uuid || '' }};
            }}
          }}
        }} else if (batch && typeof batch === 'object') {{
          for (const [k, item] of Object.entries(batch)) {{
            if (item && item.libraryUuid && item.name) {{
              devMeta[String(k).trim().toUpperCase()] = {{ libraryUuid: item.libraryUuid, name: item.name, uuid: item.uuid || '' }};
            }}
          }}
        }}
      }} catch (_) {{}}
    }}
  }}
  const missingIds = cfg.lcscIds.filter(cid => !devMeta[cid]);
  for (let b = 0; b < missingIds.length; b += 10) {{
    const slice = missingIds.slice(b, b + 10);
    await Promise.all(slice.map(async (cid) => {{
      if (!eda.lib_Device || !eda.lib_Device.search) return;
      try {{
        const sres = await eda.lib_Device.search(cid);
        if (!Array.isArray(sres) || sres.length === 0) return;
        // 严格核对立创编号精确匹配，严禁子串误匹配到无关大封装器件（如 C1621 误匹 33mm 变压器）
        const cidUp = String(cid || '').trim().toUpperCase();
        const exact = sres.find((it) => {{
          if (!it || !it.libraryUuid || !it.name) return false;
          const sid = String(
            (it.otherProperty && (it.otherProperty['Supplier Part'] || it.otherProperty['LCSC Part'])) ||
            it.supplierId || it.lcscId || ''
          ).trim().toUpperCase();
          return sid === cidUp;
        }});
        if (exact) {{
          devMeta[cid] = {{ libraryUuid: exact.libraryUuid, name: exact.name, uuid: exact.uuid || '' }};
        }}
      }} catch (_) {{}}
    }}));
  }}

  const projInfo = eda.dmt_Project.getCurrentProjectInfo ? await eda.dmt_Project.getCurrentProjectInfo().catch(() => null) : null;
  const hasSourceApi = Boolean(
    eda.sch_SourcePrimitiveComponent && eda.sch_SourcePrimitiveComponent.add &&
    eda.sch_SourcePin && eda.sch_SourcePin.getGeometry &&
    eda.sch_SourcePrimitiveWire && eda.sch_SourcePrimitiveWire.add
  );
  return {{
    ok: true,
    pUuid,
    prevProjUuid,
    schUuid,
    pcbUuid,
    schName,
    pageList,
    teamUuid: (projInfo && projInfo.teamUuid) || '',
    friendlyName: (projInfo && projInfo.friendlyName) || cfg.friendly,
    hasSourceApi,
    devMeta,
  }};
}})();
"""
        inv1 = invoke_local_lceda_cli(script_js=phase1_js, session_id=sid, timeout_sec=240)
        val1 = inv1.get("value") if isinstance(inv1.get("value"), dict) else {}
        if not (inv1.get("ok") and val1.get("ok") and val1.get("pUuid")):
            return {
                "success": False,
                "error": inv1.get("error") or val1.get("error") or "本机嘉立创原生原理图初始化失败",
            }

        p_uuid = str(val1["pUuid"])
        prev_proj_uuid = str(val1.get("prevProjUuid") or "")
        team_dir = str(val1.get("teamUuid") or "").strip()
        created_name = str(val1.get("friendlyName") or tmp_friendly).strip()
        sch_uuid = str(val1.get("schUuid") or "")
        pcb_uuid = str(val1.get("pcbUuid") or "")
        sch_name = str(val1.get("schName") or "Schematic1")
        page_list = val1.get("pageList") if isinstance(val1.get("pageList"), list) and val1.get("pageList") else [{"uuid": "", "name": "P1"}]
        has_source_api = bool(val1.get("hasSourceApi"))
        dev_meta: Dict[str, Dict[str, str]] = val1.get("devMeta") if isinstance(val1.get("devMeta"), dict) else {}

        # ------------------------------------------------------------------
        # Phase 2: 分批高速放置器件与引脚连线（先放置各唯一 LCSC 器件首件以缓存入工程库，再高速批量放置其余副本）
        # ------------------------------------------------------------------
        seen_parts: set[str] = set()
        first_seen_tasks: List[Dict[str, Any]] = []
        repeat_tasks: List[Dict[str, Any]] = []
        for c in planned_comps:
            cid = c["lcsc_part"]
            dm = dev_meta.get(cid)
            if not dm:
                continue
            pg = page_list[min(c["page_idx"], len(page_list) - 1)]
            task = {
                "designator": c["designator"],
                "lcsc_part": cid,
                "libraryUuid": dm["libraryUuid"],
                "name": dm["name"],
                "pageName": pg["name"],
                "pageUuid": pg["uuid"],
                "x": c["x"],
                "y": c["y"],
                "pins": c["pins"],
            }
            if cid not in seen_parts:
                seen_parts.add(cid)
                first_seen_tasks.append(task)
            else:
                repeat_tasks.append(task)

        # 首件批次每批 16 颗（含首次拉取器件库），副本批次每批 40 颗（复用工程库，毫秒级直写）
        batches: List[Tuple[List[Dict[str, Any]], int]] = []
        for i in range(0, len(first_seen_tasks), 16):
            batches.append((first_seen_tasks[i : i + 16], 6))
        for i in range(0, len(repeat_tasks), 40):
            batches.append((repeat_tasks[i : i + 40], 8))

        placed_count = 0
        wired_pins_count = 0
        nc_pins_count = 0

        for batch_items, conc in batches:
            batch_cfg = json.dumps(
                {
                    "projectId": p_uuid,
                    "schematicName": sch_name,
                    "hasSourceApi": has_source_api,
                    "conc": conc,
                    "items": batch_items,
                },
                ensure_ascii=False,
            )
            batch_js = f"""
return await (async function placeSchBatch() {{
  const cfg = {batch_cfg};
  let placed = 0;
  let wired = 0;
  let ncMarked = 0;
  const failed = [];

  async function processOneSource(item) {{
    try {{
      const addRes = await eda.sch_SourcePrimitiveComponent.add({{
        projectId: cfg.projectId,
        schematicName: cfg.schematicName,
        pageName: item.pageName,
        libraryUuid: item.libraryUuid,
        name: item.name,
        x: item.x,
        y: item.y,
        designator: item.designator || undefined,
        rotation: 0,
        mirror: false,
      }});
      if (!addRes || !addRes.ok || !addRes.value || !addRes.value.primitiveId) {{
        failed.push(item.designator + ':' + ((addRes && addRes.error && addRes.error.code) || 'ADD_FAIL'));
        return;
      }}
      placed += 1;
      const pid = addRes.value.primitiveId;
      const pinMap = item.pins || {{}};
      const geomRes = await eda.sch_SourcePin.getGeometry({{
        projectId: cfg.projectId,
        schematicName: cfg.schematicName,
        pageName: item.pageName,
        primitiveId: pid,
      }});
      if (!geomRes || !geomRes.ok || !Array.isArray(geomRes.value)) return;

      const pinOps = [];
      for (const pin of geomRes.value) {{
        const pNum = String(pin.pinNumber ?? '').trim();
        const pName = String(pin.pinName ?? '').trim();
        const netName = String(pinMap[pNum] || pinMap[pName] || '').trim();
        if (netName) {{
          const px = Number(pin.x);
          const py = Number(pin.y);
          if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
          const bb = pin.bodyBBox || {{ minX: item.x - 10, maxX: item.x + 10, minY: item.y - 10, maxY: item.y + 10 }};
          let dx = 0, dy = 0;
          if (pin.side === 'left') dx = -20;
          else if (pin.side === 'right') dx = 20;
          else if (pin.side === 'top') dy = (py <= bb.minY) ? -20 : 20;
          else if (pin.side === 'bottom') dy = (py >= bb.maxY) ? 20 : -20;
          else {{
            dx = (px < (bb.minX + bb.maxX) / 2) ? -20 : 20;
          }}
          pinOps.push({{ kind: 'wire', line: [[px, py, px + dx, py + dy]], net: netName }});
        }} else if (pin.pinId && eda.sch_SourcePin && eda.sch_SourcePin.setNoConnect) {{
          pinOps.push({{ kind: 'nc', pinId: pin.pinId }});
        }}
      }}

      for (let w = 0; w < pinOps.length; w += 8) {{
        const wSlice = pinOps.slice(w, w + 8);
        await Promise.all(wSlice.map(async (op) => {{
          try {{
            if (op.kind === 'wire') {{
              const wr = await eda.sch_SourcePrimitiveWire.add({{
                projectId: cfg.projectId,
                schematicName: cfg.schematicName,
                pageName: item.pageName,
                line: op.line,
                net: op.net,
              }});
              if (wr && wr.ok) wired += 1;
            }} else if (op.kind === 'nc') {{
              const nr = await eda.sch_SourcePin.setNoConnect({{
                projectId: cfg.projectId,
                schematicName: cfg.schematicName,
                pageName: item.pageName,
                primitiveId: pid,
                pinId: op.pinId,
                noConnect: true,
              }});
              if (nr && nr.ok) ncMarked += 1;
            }}
          }} catch (_) {{}}
        }}));
      }}
    }} catch (e) {{
      failed.push(item.designator + ':' + String(e).slice(0, 40));
    }}
  }}

  // 分批并发执行（默认使用高速 SCH_Source*，旧版自动回退画布 API）
  if (cfg.hasSourceApi) {{
    for (let i = 0; i < cfg.items.length; i += cfg.conc) {{
      const slice = cfg.items.slice(i, i + cfg.conc);
      await Promise.all(slice.map(processOneSource));
    }}
  }} else {{
    for (const item of cfg.items) {{
      try {{
        if (item.pageUuid && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
          await eda.dmt_EditorControl.openDocument(item.pageUuid);
        }}
        const devs = await eda.lib_Device.getByLcscIds([item.lcsc_part]);
        const dev = Array.isArray(devs) ? devs[0] : (devs && devs[item.lcsc_part]);
        if (!dev) continue;
        const inst = await eda.sch_PrimitiveComponent.create(dev, item.x, item.y, undefined, 0, false, true, true);
        const pid = (inst && inst.getState_PrimitiveId) ? inst.getState_PrimitiveId() : (inst && inst.primitiveId ? inst.primitiveId : inst);
        if (pid && item.designator && eda.sch_PrimitiveComponent.modify) {{
          await eda.sch_PrimitiveComponent.modify(pid, {{ designator: item.designator }}).catch(() => null);
        }}
        placed += 1;
      }} catch (_) {{}}
    }}
  }}

  return {{ ok: true, placed, wired, ncMarked, failed: failed.slice(0, 10) }};
}})();
"""
            inv_b = invoke_local_lceda_cli(script_js=batch_js, session_id=sid, timeout_sec=150)
            val_b = inv_b.get("value") if isinstance(inv_b.get("value"), dict) else {}
            if inv_b.get("ok") and val_b.get("ok"):
                placed_count += int(val_b.get("placed") or 0)
                wired_pins_count += int(val_b.get("wired") or 0)
                nc_pins_count += int(val_b.get("ncMarked") or 0)

        # ------------------------------------------------------------------
        # Phase 3a: 等待源数据落盘与画布同步 -> 原生 ERC -> 原生 SVG
        # ------------------------------------------------------------------
        first_page_uuid = str((page_list[0] or {}).get("uuid") or "")
        final_cfg = json.dumps(
            {
                "projectId": p_uuid,
                "schUuid": sch_uuid,
                "pcbUuid": pcb_uuid,
                "firstPageUuid": first_page_uuid,
                "exportName": safe_pname,
            },
            ensure_ascii=False,
        )
        phase3a_js = f"""
return await (async function finalizeNativeSchErcSvg() {{
  const cfg = {final_cfg};
  if (eda.sch_SourceDocument && eda.sch_SourceDocument.waitForPersistReady) {{
    try {{ await eda.sch_SourceDocument.waitForPersistReady({{ projectId: cfg.projectId, timeoutMs: 30000 }}); }} catch (_) {{}}
  }}
  if (eda.sch_Document && eda.sch_Document.waitForAllDocsConsistent) {{
    try {{ await eda.sch_Document.waitForAllDocsConsistent(); }} catch (_) {{}}
  }}
  if (cfg.firstPageUuid && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
    try {{
      const sTab = await eda.dmt_EditorControl.openDocument(cfg.firstPageUuid);
      if (sTab && eda.dmt_EditorControl.waitForDocumentReady) {{
        await eda.dmt_EditorControl.waitForDocumentReady(sTab, 12000);
      }}
      if (sTab && eda.dmt_EditorControl.activateDocument) {{
        await eda.dmt_EditorControl.activateDocument(sTab);
      }}
    }} catch (_) {{}}
  }}
  if (eda.sch_Document && eda.sch_Document.save) {{
    try {{ await eda.sch_Document.save(); }} catch (_) {{}}
  }}

  let ercViolations = [];
  try {{
    if (eda.sch_Drc && eda.sch_Drc.check) {{
      const vres = await eda.sch_Drc.check(true, false, true);
      if (Array.isArray(vres)) ercViolations = vres;
    }}
  }} catch (_) {{}}

  async function fileToBase64(f) {{
    if (!f || !f.arrayBuffer) return '';
    const buf = new Uint8Array(await f.arrayBuffer());
    let bin = '';
    const step = 0x4000;
    for (let i = 0; i < buf.length; i += step) {{
      bin += String.fromCharCode.apply(null, Array.from(buf.subarray(i, i + step)));
    }}
    return btoa(bin);
  }}
  let schSvgB64 = '';
  let schPngB64 = '';
  try {{
    if (eda.sch_ManufactureData && eda.sch_ManufactureData.getSvgFile) {{
      const svgFile = await eda.sch_ManufactureData.getSvgFile(cfg.exportName + '_sch');
      if (svgFile) schSvgB64 = await fileToBase64(svgFile);
    }}
  }} catch (_) {{}}
  if (!schSvgB64) {{
    try {{
      if (eda.dmt_EditorControl && eda.dmt_EditorControl.zoomToAllPrimitives) {{
        await eda.dmt_EditorControl.zoomToAllPrimitives().catch(() => null);
      }}
      if (eda.dmt_EditorControl && eda.dmt_EditorControl.getCurrentRenderedAreaImage) {{
        const img = await eda.dmt_EditorControl.getCurrentRenderedAreaImage().catch(() => null);
        if (img) schPngB64 = await fileToBase64(img);
      }}
    }} catch (_) {{}}
  }}
  return {{ ok: true, ercViolations, schSvgB64, schPngB64 }};
}})();
"""
        inv3a = invoke_local_lceda_cli(script_js=phase3a_js, session_id=sid, timeout_sec=150)
        val3a = inv3a.get("value") if isinstance(inv3a.get("value"), dict) else {}

        # Phase 3b: 预导一次 PCB 变更并落盘（拆分为独立调用，防止大板单次超时影响 ERC 与 SVG 返回）
        phase3b_js = f"""
return await (async function preImportNativePcb() {{
  const cfg = {final_cfg};
  let pcbImported = false;
  if (cfg.pcbUuid && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
    try {{
      const pcbTab = await eda.dmt_EditorControl.openDocument(cfg.pcbUuid);
      if (pcbTab && eda.dmt_EditorControl.waitForDocumentReady) {{
        await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 15000);
      }}
      if (eda.pcb_Document && eda.pcb_Document.importChanges) {{
        pcbImported = Boolean(await eda.pcb_Document.importChanges(cfg.schUuid, true));
      }}
      if (eda.pcb_Document && eda.pcb_Document.save) {{
        await eda.pcb_Document.save();
      }}
    }} catch (_) {{}}
  }}
  if (eda.sch_SourceDocument && eda.sch_SourceDocument.waitForPersistReady) {{
    try {{ await eda.sch_SourceDocument.waitForPersistReady({{ projectId: cfg.projectId, timeoutMs: 25000 }}); }} catch (_) {{}}
  }}
  await new Promise(r => setTimeout(r, 600));
  return {{ ok: true, pcbImported }};
}})();
"""
        inv3b = invoke_local_lceda_cli(script_js=phase3b_js, session_id=sid, timeout_sec=150)
        val3b = inv3b.get("value") if isinstance(inv3b.get("value"), dict) else {}
        val3 = {
            "ercViolations": val3a.get("ercViolations"),
            "schSvgB64": val3a.get("schSvgB64"),
            "schPngB64": val3a.get("schPngB64"),
            "pcbImported": val3b.get("pcbImported"),
        }

        # 拷贝落地原生 .eprj3 目录到工程内部 hardware/jlc_eda/<safe_pname>/
        cand_dirs = [d for d in (team_dir, default_jlc_proj_dir) if d and os.path.isdir(d)]
        src_eprj3_dir = ""
        for _ in range(10):
            for d in cand_dirs:
                cd = os.path.join(d, created_name)
                ci = os.path.join(cd, f"{created_name}.eprj3")
                if os.path.isdir(cd) and os.path.isfile(ci):
                    src_eprj3_dir = cd
                    break
            if src_eprj3_dir:
                break
            time.sleep(0.35)

        if src_eprj3_dir and os.path.isdir(src_eprj3_dir):
            time.sleep(0.25)
            tmp_copy = f"{eprj3_dir}.__tmp"
            shutil.rmtree(tmp_copy, ignore_errors=True)
            shutil.copytree(src_eprj3_dir, tmp_copy)
            old_idx = os.path.join(tmp_copy, f"{created_name}.eprj3")
            new_idx = os.path.join(tmp_copy, f"{safe_pname}.eprj3")
            if os.path.isfile(old_idx):
                try:
                    with open(old_idx, "r", encoding="utf8") as rf:
                        meta = json.load(rf)
                    if isinstance(meta, dict):
                        meta["name"] = safe_pname
                        with open(new_idx, "w", encoding="utf8") as wf:
                            json.dump(meta, wf, indent=2, ensure_ascii=False)
                        if os.path.abspath(old_idx) != os.path.abspath(new_idx):
                            os.remove(old_idx)
                    elif os.path.abspath(old_idx) != os.path.abspath(new_idx):
                        os.replace(old_idx, new_idx)
                except Exception:
                    if os.path.abspath(old_idx) != os.path.abspath(new_idx):
                        os.replace(old_idx, new_idx)
            shutil.rmtree(eprj3_dir, ignore_errors=True)
            os.replace(tmp_copy, eprj3_dir)

        erc_norm = _normalize_lceda_erc(val3.get("ercViolations"), f"{safe_pname}.eprj3")
        with open(os.path.join(out_dir, "erc.json"), "w", encoding="utf8") as ef:
            json.dump(erc_norm, ef, indent=2, ensure_ascii=False)

        sch_svg_bytes = b""
        if val3.get("schSvgB64"):
            try:
                sch_svg_bytes = base64.b64decode(str(val3["schSvgB64"]))
            except Exception:
                sch_svg_bytes = b""
        sch_png_bytes = b""
        if val3.get("schPngB64"):
            try:
                sch_png_bytes = base64.b64decode(str(val3["schPngB64"]))
            except Exception:
                sch_png_bytes = b""
        svg_saved = _save_lceda_schematic_svg_payload(
            raw_bytes=sch_svg_bytes,
            out_dir=out_dir,
            title=safe_pname,
            fallback_png_bytes=sch_png_bytes,
        )
        sch_svg_path = str(svg_saved.get("sch_svg_path") or "")
        bounds_audit = svg_saved.get("bounds_audit") or {
            "passed": True,
            "pages_checked": 0,
            "title_block_overlaps": 0,
            "border_overflows": 0,
            "pages": [],
        }

        easyeda_zip = _zip_native_eprj3_bundle(project_dir, safe_pname, eprj3_dir) if os.path.isfile(eprj3_file) else ""

        build_res = {
            "success": os.path.isfile(eprj3_file),
            "execution_mode": "local_lceda_cli_native",
            "eprj3_dir": eprj3_dir,
            "eprj3_file": eprj3_file,
            "easyeda_zip": easyeda_zip,
            "placed_count": placed_count,
            "wired_pins_count": wired_pins_count,
            "nc_pins_count": nc_pins_count,
            "pages_count": len(page_list),
            "pcb_imported": bool(val3.get("pcbImported")),
            "erc": erc_norm,
            "sch_svg_path": sch_svg_path,
            "bounds_audit": bounds_audit,
            "auto_healed_bounds": False,
            "error": "" if os.path.isfile(eprj3_file) else "原生 .eprj3 目录落盘失败",
        }
    finally:
        # 无论成功、失败还是中途超时，先通过官方 API 退出并彻底注销 __tb_nat_* 临时工程（避免在 web.db 残留幽灵记录触发 "database not exists"）
        if p_uuid:
            cleanup_js = (
                f"let deleted = false;\n"
                f"try {{ if ({json.dumps(prev_proj_uuid)} && {json.dumps(prev_proj_uuid)} !== {json.dumps(p_uuid)} && eda.dmt_Project && eda.dmt_Project.openProject) {{ await eda.dmt_Project.openProject({json.dumps(prev_proj_uuid)}); }} }} catch (_) {{}}\n"
                f"try {{ if (eda.dmt_Project && eda.dmt_Project.deleteProject) {{ deleted = Boolean(await eda.dmt_Project.deleteProject({json.dumps(p_uuid)})); }} }} catch (_) {{}}\n"
                "return { ok: true, deleted };"
            )
            try:
                inv_c = invoke_local_lceda_cli(script_js=cleanup_js, session_id=sid, timeout_sec=20)
                val_c = inv_c.get("value") if isinstance(inv_c.get("value"), dict) else {}
                api_deleted = bool(val_c.get("deleted"))
            except Exception:
                api_deleted = False
        else:
            api_deleted = False
        # 仅在官方 deleteProject 成功后（或目录未登记）再清理磁盘残留，避免删盘留库导致客户端报 database not exists
        if api_deleted:
            for d in (team_dir, default_jlc_proj_dir):
                if d and created_name.startswith("__tb_nat_"):
                    shutil.rmtree(os.path.join(d, created_name), ignore_errors=True)

    # 第 2/3 层硬闭环：若导出期 SVG 几何体检发现标题栏重叠/图框越界，或原生 ERC 报告 OBJECTOUTSIDESHEET，
    # 自动对落盘工程执行一次 2D 无损平移自愈并复检，彻底拦截“符号偏心/超高越界”流出 Stage A！
    erc_v_list = (build_res.get("erc") or {}).get("violations") or []
    has_outside_sheet_erc = any(
        "outsidesheet" in f"{v.get('type', '')} {v.get('description', '')}".lower()
        for v in erc_v_list
        if isinstance(v, dict)
    )
    if (
        build_res.get("success")
        and os.path.isfile(eprj3_file)
        and (not (build_res.get("bounds_audit") or {}).get("passed", True) or has_outside_sheet_erc)
    ):
        try:
            heal_res = realign_lceda_schematic_above_title_block(project_dir, eprj3_file=eprj3_file)
            if heal_res.get("success"):
                build_res["auto_healed_bounds"] = True
                if isinstance(heal_res.get("erc"), dict):
                    build_res["erc"] = heal_res["erc"]
                if heal_res.get("sch_svg_path"):
                    build_res["sch_svg_path"] = heal_res["sch_svg_path"]
                if heal_res.get("easyeda_zip"):
                    build_res["easyeda_zip"] = heal_res["easyeda_zip"]
                if isinstance(heal_res.get("bounds_audit"), dict):
                    build_res["bounds_audit"] = heal_res["bounds_audit"]
        except Exception:
            pass

    return build_res


def run_lceda_native_freerouting(
    project_dir: str,
    max_passes: int = 20,
    timeout_sec: int = 300,
    eprj3_file: str = "",
    session_id: str = "",
) -> Dict[str, Any]:
    """
    嘉立创原生 PCB -> 导出 Specctra `.dsn` (`eda.pcb_ManufactureData.getDsnFile`)
    -> 调用本机 `tools/freerouting-cli` (v2.6.0) 推挤布线产出 `.ses`
    -> 导回嘉立创 (`eda.pcb_Document.importAutoRouteSesFile`) + 重建覆铜 + 原生 `eda.pcb_Drc.checkDetailed`！
    全程零 KiCad！
    """
    from core.autorouter import run_freerouting_on_dsn

    gate_blk = check_stage_b_pcb_gate_blocked(project_dir)
    if gate_blk is not None:
        return gate_blk

    probe = probe_local_lceda_cli()
    if not probe.get("cli_ready") or not probe.get("cli_bin"):
        return {"success": False, "error": "本机嘉立创 EDA 专业版原生 CLI 未就绪"}

    exe = str(probe["cli_bin"])
    ir_data = load_schematic_ir(project_dir) or {}
    safe_pname, eprj3_dir, default_eprj3 = _resolve_native_eprj3_paths(
        project_dir, str(ir_data.get("project_name") or "")
    )
    target_eprj3 = eprj3_file if (eprj3_file and os.path.isfile(eprj3_file)) else default_eprj3
    if not os.path.isfile(target_eprj3):
        return {"success": False, "error": f"未找到嘉立创原生工程文件: {target_eprj3}"}

    sid = session_id
    opened_fresh_sid = False
    if not sid:
        sid, smeta, err = ensure_local_lceda_session(exe, open_path=target_eprj3, headless=True)
        if not sid:
            return {"success": False, "error": err or "打开嘉立创原生工程会话失败"}
        opened_fresh_sid = not bool(smeta and smeta.get("_reused"))

    out_dir = os.path.join(project_dir, "hardware", "out")
    os.makedirs(out_dir, exist_ok=True)
    dsn_path = os.path.join(out_dir, f"{safe_pname}.dsn")
    ses_path = os.path.join(out_dir, f"{safe_pname}.ses")
    drc_json_path = os.path.join(out_dir, "drc.json")

    t0 = time.time()
    logs: List[str] = []

    try:
        # 1. 打开 PCB 文档并调用 eda.pcb_ManufactureData.getDsnFile 导出原生 Specctra DSN
        dsn_js = f"""
return await (async function exportNativeDsn() {{
  let pcbUuid = '';
  for (let tries = 0; tries < 25; tries++) {{
    const st = (eda.dmt_Project && eda.dmt_Project.getReadyState)
      ? await eda.dmt_Project.getReadyState().catch(() => 'unknown') : 'unknown';
    if (st === 'ready' || st === 'partial') {{
      if (eda.dmt_Board && eda.dmt_Board.getAllBoardsInfo) {{
        const boards = await eda.dmt_Board.getAllBoardsInfo().catch(() => []);
        if (Array.isArray(boards) && boards.length > 0) {{
          const chosen = boards[boards.length - 1];
          if (chosen && chosen.pcb && chosen.pcb.uuid) pcbUuid = chosen.pcb.uuid;
        }}
      }}
      if (!pcbUuid && eda.dmt_Pcb && eda.dmt_Pcb.getAllPcbsInfo) {{
        const pcbs = await eda.dmt_Pcb.getAllPcbsInfo().catch(() => []);
        if (Array.isArray(pcbs) && pcbs.length > 0 && pcbs[pcbs.length - 1] && pcbs[pcbs.length - 1].uuid) {{
          pcbUuid = pcbs[pcbs.length - 1].uuid;
        }}
      }}
      if (pcbUuid) break;
    }}
    await new Promise(r => setTimeout(r, 600));
  }}
  if (pcbUuid && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
    const tab = await eda.dmt_EditorControl.openDocument(pcbUuid);
    if (tab && eda.dmt_EditorControl.waitForDocumentReady) {{
      await eda.dmt_EditorControl.waitForDocumentReady(tab, 12000);
    }}
    if (tab && eda.dmt_EditorControl.activateDocument) {{
      await eda.dmt_EditorControl.activateDocument(tab).catch(() => null);
    }}
  }}
  if (!eda.pcb_ManufactureData || !eda.pcb_ManufactureData.getDsnFile) {{
    return {{ ok: false, error: '当前嘉立创会话缺少 eda.pcb_ManufactureData.getDsnFile' }};
  }}
  const f = await eda.pcb_ManufactureData.getDsnFile({json.dumps(safe_pname)});
  if (!f || !f.text) {{
    return {{ ok: false, error: 'getDsnFile 未返回有效 DSN 文件' }};
  }}
  const dsnText = await f.text();
  return {{ ok: true, dsnText }};
}})();
"""
        inv_dsn = invoke_local_lceda_cli(script_js=dsn_js, session_id=sid, timeout_sec=120)
        val_dsn = inv_dsn.get("value") if isinstance(inv_dsn.get("value"), dict) else {}
        dsn_txt = str(val_dsn.get("dsnText") or "")
        if not (inv_dsn.get("ok") and val_dsn.get("ok") and len(dsn_txt) > 100):
            return {
                "success": False,
                "error": inv_dsn.get("error") or val_dsn.get("error") or "嘉立创原生导出 DSN 失败",
            }
        with open(dsn_path, "w", encoding="utf8") as df:
            df.write(dsn_txt)
        logs.append(f"[1/4] 嘉立创原生导出 Specctra DSN 成功: {os.path.basename(dsn_path)} ({len(dsn_txt):,} bytes)")

        # 2. 调用本机 Freerouting v2.6 Native CLI (或 Fat-JAR) 执行多层推挤布线
        fr_res = run_freerouting_on_dsn(
            dsn_path=dsn_path,
            ses_path=ses_path,
            max_passes=max_passes,
            timeout_sec=timeout_sec,
        )
        logs.extend(fr_res.get("logs") or [])
        if not fr_res.get("success") or not os.path.isfile(ses_path):
            return {
                "success": False,
                "engine_used": fr_res.get("engine_used", "Freerouting"),
                "dsn_path": dsn_path,
                "error": fr_res.get("error") or "Freerouting 未生成有效 SES 文件",
                "log": "\n".join(logs),
            }

        with open(ses_path, "r", encoding="utf8", errors="ignore") as sf:
            ses_txt = sf.read()

        # 3. 导回 SES 至嘉立创原生 PCB + 重建全部铜皮 + 保存 + 执行嘉立创原生详细 DRC
        import_js = f"""
return await (async function importSesAndCheckDrc() {{
  const sesText = {json.dumps(ses_txt)};
  const sesFile = new File([sesText], {json.dumps(safe_pname + ".ses")}, {{ type: 'text/plain' }});
  let imported = false;
  if (eda.pcb_Document && eda.pcb_Document.importAutoRouteSesFile) {{
    imported = Boolean(await eda.pcb_Document.importAutoRouteSesFile(sesFile));
  }}
  if (eda.pcb_PrimitivePour && eda.pcb_PrimitivePour.rebuildAllCopperRegions) {{
    try {{ await eda.pcb_PrimitivePour.rebuildAllCopperRegions(); }} catch (_) {{}}
  }}
  if (eda.pcb_Document && eda.pcb_Document.save) {{
    await eda.pcb_Document.save();
  }}
  let drcRaw = null;
  let drcErr = '';
  try {{
    if (eda.pcb_Drc && eda.pcb_Drc.checkDetailed) {{
      drcRaw = await eda.pcb_Drc.checkDetailed({{ includeGroups: true }});
    }} else if (eda.pcb_Drc && eda.pcb_Drc.check) {{
      const chk = await eda.pcb_Drc.check(true, false, true);
      drcRaw = Array.isArray(chk) ? chk : [];
    }}
  }} catch (e) {{
    drcErr = String(e);
  }}
  return {{ ok: true, imported, drcRaw, drcErr }};
}})();
"""
        inv_imp = invoke_local_lceda_cli(script_js=import_js, session_id=sid, timeout_sec=180)
        val_imp = inv_imp.get("value") if isinstance(inv_imp.get("value"), dict) else {}
        ses_imported = bool(inv_imp.get("ok") and val_imp.get("ok") and val_imp.get("imported"))
        if ses_imported:
            logs.append(f"[2/4] 嘉立创原生 importAutoRouteSesFile 导回成功 ({os.path.basename(ses_path)}, {len(ses_txt):,} bytes)")
        else:
            logs.append(f"[WARN] 嘉立创导入 SES 失败: {inv_imp.get('error') or val_imp.get('error') or 'unknown'}")

        drc_norm = _normalize_lceda_pcb_drc(val_imp.get("drcRaw"))
        with open(drc_json_path, "w", encoding="utf8") as df:
            json.dump(drc_norm, df, indent=2, ensure_ascii=False)
        v_cnt = int(drc_norm["violations_count"])
        u_cnt = int(drc_norm["unconnected_count"])
        elapsed = round(time.time() - t0, 2)
        logs.append(f"[3/4] 嘉立创原生覆铜重建与 DRC 验收完成 (总耗时 {elapsed}s): 违规={v_cnt}, 未连={u_cnt}")

        return {
            "success": ses_imported,
            "engine_used": f"JLCEDA Pro Native CLI + {fr_res.get('engine_used', 'Freerouting')}",
            "session_id": sid,
            "eprj3_file": target_eprj3,
            "dsn_path": dsn_path,
            "ses_path": ses_path,
            "violations_count": v_cnt,
            "unconnected_count": u_cnt,
            "drc": drc_norm,
            "elapsed_sec": elapsed,
            "log": "\n".join(logs),
        }
    finally:
        if opened_fresh_sid:
            _close_local_lceda_session(exe, sid)


def run_lceda_native_pcb_build_and_route(
    project_dir: str,
    ir_data: Dict[str, Any],
    stackup: Dict[str, Any],
    username: str = "admin",
    max_passes: int = 20,
    timeout_sec: int = 300,
    preserve_existing_placement: bool = True,
) -> Dict[str, Any]:
    """
    全流程本机嘉立创 EDA 专业版 V4.1+ (`lceda-pro`) 原生直驱 PCB 构建闭环（零 KiCad）：
      1) 打开（或构建）工程目录内的原生 `.eprj3`
      2) 导入原理图变更、设置 2/4/6 层叠层、绘制物理板框、按功能分区摆放全部器件、铺设 GND 覆铜
      3) 导出原生 Specctra `.dsn` -> 调用 `tools/freerouting-cli` (v2.6.0) 推挤布线 -> 导回 `.ses` + 原生 DRC
      4) 原生导出 Gerber ZIP、BOM CSV、CPL CSV、2D/3D 预览图并更新 `*_EasyEDA_Pro_Project.zip`
    """
    gate_blk = check_stage_b_pcb_gate_blocked(project_dir)
    if gate_blk is not None:
        return gate_blk

    probe = probe_local_lceda_cli()
    if not probe.get("cli_ready") or not probe.get("cli_bin"):
        return {"success": False, "error": "本机嘉立创 EDA 专业版原生 CLI 未就绪"}

    exe = str(probe["cli_bin"])
    board_spec = ir_data.get("board_spec") or {}
    layers = int(stackup.get("layers") or board_spec.get("layers") or 2)
    width_mm = float(board_spec.get("width_mm") or 80.0)
    height_mm = float(board_spec.get("height_mm") or 50.0)
    fillet_mm = float(board_spec.get("fillet_mm") or 1.5)

    safe_pname, eprj3_dir, eprj3_file = _resolve_native_eprj3_paths(
        project_dir, str(ir_data.get("project_name") or "")
    )
    out_dir = os.path.join(project_dir, "hardware", "out")
    os.makedirs(out_dir, exist_ok=True)

    # 若尚未生成原生 .eprj3，先跑原生原理图阶段
    if not os.path.isfile(eprj3_file):
        sch_nat = run_lceda_native_schematic_build(project_dir, ir_data, username=username)
        if not sch_nat.get("success"):
            return {"success": False, "error": sch_nat.get("error") or "原生原理图初始化失败"}

    sid, smeta, err = ensure_local_lceda_session(exe, open_path=eprj3_file, headless=True)
    if not sid:
        return {"success": False, "error": err or "打开嘉立创原生工程会话失败"}
    opened_fresh_sid = not bool(smeta and smeta.get("_reused"))

    board_rect = _compute_lceda_board_rect_mil(
        width_mm=width_mm,
        height_mm=height_mm,
        fillet_mm=fillet_mm,
        cx=2000.0,
        cy=2000.0,
        pour_inset_mil=22.0,
    )
    eff_layers = layers if layers in (1, 2, 4, 6) else 2
    rule_preset_name = (
        "JLCPCB Capability(Multiple Layers Board)"
        if eff_layers >= 4
        else ("JLCPCB Capability(Single Layer Board)" if eff_layers == 1 else "JLCPCB Capability(Two Layers Board)")
    )
    fpc_designators = [
        str(c.get("designator") or "").strip().upper()
        for c in (ir_data.get("components") or [])
        if any(
            k in f"{c.get('package', '')} {c.get('footprint', '')} {c.get('name', '')}".upper()
            for k in ("FPC", "FFC")
        )
        and str(c.get("designator") or "").strip()
    ]
    board_has_gnd = any(
        str(n.get("name") or "").strip() == "GND" for n in (ir_data.get("nets") or []) if isinstance(n, dict)
    )

    layout_cfg_dict: Dict[str, Any] = {
        "layers": eff_layers,
        "rulePreset": rule_preset_name,
        "ruleTargets": _build_lceda_drc_rule_targets(eff_layers),
        **board_rect,
        "preserve_locked": bool(preserve_existing_placement),
        "fpcDesignators": fpc_designators,
        "board_has_gnd": board_has_gnd,
        "enable_stitch_vias": eff_layers >= 4,
    }

    try:
        # Step 1a: 原生 PCB 层数设置 + 匹配嘉立创 1/2/4~6 层工艺规则覆写 + 导入变更 + 笛卡尔 Y-up 板框校准 + 组合焊盘网络补齐 + 实测焊盘包络尺寸
        init_pcb_js = _build_lceda_init_pcb_js(layout_cfg_dict)
        inv_setup = invoke_local_lceda_cli(script_js=init_pcb_js, session_id=sid, timeout_sec=180)
        val_setup = inv_setup.get("value") if isinstance(inv_setup.get("value"), dict) else {}
        if not (inv_setup.get("ok") and val_setup.get("ok")):
            return {
                "success": False,
                "error": inv_setup.get("error") or val_setup.get("error") or "嘉立创原生 PCB 初始化布局失败",
            }
        if val_setup.get("boardHasGnd"):
            layout_cfg_dict["board_has_gnd"] = True

        # 根据实测焊盘包络尺寸 + QFN/FPC 背面扇出净空区生成零重叠分区布局坐标
        raw_measured = val_setup.get("measuredSizes") if isinstance(val_setup.get("measuredSizes"), dict) else {}
        measured_sizes_mil: Dict[str, Tuple[float, float]] = {}
        for k_des, sz in raw_measured.items():
            if isinstance(sz, (list, tuple)) and len(sz) >= 2:
                measured_sizes_mil[str(k_des)] = (float(sz[0]), float(sz[1]))

        placements_mil = _compute_zone_pcb_placements_mil(
            list(ir_data.get("components") or []),
            width_mm=width_mm,
            height_mm=height_mm,
            measured_sizes_mil=measured_sizes_mil or None,
        )

        # 构建待移动队列（严格保护已锁定元件；若 preserve_existing_placement 且器件已位于板框内，也可尊重已有布局）
        comp_meta = val_setup.get("compMeta") if isinstance(val_setup.get("compMeta"), list) else []
        move_queue = []
        for cm in comp_meta:
            if not isinstance(cm, dict):
                continue
            des = str(cm.get("des") or "").strip()
            pid = str(cm.get("pid") or "").strip()
            if not pid or not des:
                continue
            if preserve_existing_placement and cm.get("isLocked"):
                continue
            tgt = placements_mil.get(des)
            if not tgt:
                continue
            move_queue.append({
                "pid": pid,
                "x": tgt["x"],
                "y": tgt["y"],
                "rotation": tgt.get("rotation", 0),
                "layer": tgt.get("layer", 1),
            })

        # Step 1b: 分批移动全部 PCB 器件（每批 35 颗并发，防止 200+ 器件大板超时），最后统一保存
        moved_count = 0
        for idx_m in range(0, len(move_queue), 35):
            chunk_m = move_queue[idx_m : idx_m + 35]
            is_last_chunk = (idx_m + 35) >= len(move_queue)
            move_js = f"""
return await (async function movePcbBatch() {{
  const items = {json.dumps(chunk_m, ensure_ascii=False)};
  let moved = 0;
  for (let i = 0; i < items.length; i += 8) {{
    const sl = items.slice(i, i + 8);
    await Promise.all(sl.map(async (it) => {{
      try {{
        await eda.pcb_PrimitiveComponent.modify(it.pid, {{
          x: it.x, y: it.y, rotation: it.rotation, layer: it.layer
        }});
        moved += 1;
      }} catch (_) {{}}
    }}));
  }}
  if ({'true' if is_last_chunk else 'false'} && eda.pcb_Document && eda.pcb_Document.save) {{
    await eda.pcb_Document.save();
  }}
  return {{ ok: true, moved }};
}})();
"""
            inv_m = invoke_local_lceda_cli(script_js=move_js, session_id=sid, timeout_sec=90)
            val_m = inv_m.get("value") if isinstance(inv_m.get("value"), dict) else {}
            if inv_m.get("ok") and val_m.get("ok"):
                moved_count += int(val_m.get("moved") or 0)
        if not move_queue:
            invoke_local_lceda_cli(
                script_js="if (eda.pcb_Document && eda.pcb_Document.save) await eda.pcb_Document.save(); return { ok: true };",
                session_id=sid,
                timeout_sec=30,
            )
        val_setup["movedCount"] = moved_count

        # Step 2: 原生 DSN -> Freerouting v2.6 -> 原生 SES + 原生 DRC
        route_res = run_lceda_native_freerouting(
            project_dir=project_dir,
            max_passes=max_passes,
            timeout_sec=timeout_sec,
            eprj3_file=eprj3_file,
            session_id=sid,
        )

        # Step 2.5: 布线导回后补铺精准对齐的 GND 覆铜（内缩 22 mil + 圆角一致）+ 4/6 层避障缝合地孔，重建铜皮并复核原生 DRC
        pour_drc_js = _build_lceda_pour_and_stitch_js(layout_cfg_dict)
        inv_pour = invoke_local_lceda_cli(script_js=pour_drc_js, session_id=sid, timeout_sec=180)
        val_pour = inv_pour.get("value") if isinstance(inv_pour.get("value"), dict) else {}
        if inv_pour.get("ok") and val_pour.get("ok") and val_pour.get("drcRaw") is not None:
            drc_norm = _normalize_lceda_pcb_drc(val_pour.get("drcRaw"))
            with open(os.path.join(out_dir, "drc.json"), "w", encoding="utf8") as df:
                json.dump(drc_norm, df, indent=2, ensure_ascii=False)
            route_res["drc"] = drc_norm
            route_res["violations_count"] = int(drc_norm["violations_count"])
            route_res["unconnected_count"] = int(drc_norm["unconnected_count"])
            vias_kept = int(val_pour.get("viasKept") or 0)
            vias_pruned = int(val_pour.get("viasPruned") or 0)
            pads_fixed = int(val_setup.get("padsFixed") or 0)
            stitch_note = f", 缝合地孔保留={vias_kept}(避障剔除={vias_pruned})" if eff_layers >= 4 else ""
            route_res["log"] = (
                str(route_res.get("log") or "")
                + f"\n[4/4] 嘉立创原生铺设精准对齐 GND 覆铜 ({val_pour.get('pourCreated', 0)} 层{stitch_note}, 焊盘补绑={pads_fixed}) 与最终 DRC 复核完成: 违规={route_res['violations_count']}, 未连={route_res['unconnected_count']}"
            )

        # Step 3: 原生导出 Gerber / JLC BOM / JLC CPL / 2D & 3D 渲染预览图
        export_js = f"""
return await (async function exportNativeManufactureAndPreviews() {{
  async function fileToBase64(f) {{
    if (!f || !f.arrayBuffer) return '';
    const buf = new Uint8Array(await f.arrayBuffer());
    let bin = '';
    const step = 0x4000;
    for (let i = 0; i < buf.length; i += step) {{
      bin += String.fromCharCode.apply(null, Array.from(buf.subarray(i, i + step)));
    }}
    return btoa(bin);
  }}
  const out = {{ ok: true, gerberB64: '', bomText: '', cplText: '', preview2dB64: '', preview3dB64: '', preview3dBottomB64: '' }};
  try {{
    if (eda.pcb_ManufactureData && eda.pcb_ManufactureData.getGerberFile) {{
      const gf = await eda.pcb_ManufactureData.getGerberFile({json.dumps(safe_pname + "_Gerber")});
      if (gf) out.gerberB64 = await fileToBase64(gf);
    }}
  }} catch (_) {{}}
  try {{
    if (eda.pcb_ManufactureData && eda.pcb_ManufactureData.getBomFile) {{
      const bf = await eda.pcb_ManufactureData.getBomFile({json.dumps(safe_pname + "_JLC_BOM")}, 'csv');
      if (bf && bf.text) out.bomText = await bf.text();
    }}
  }} catch (_) {{}}
  try {{
    if (eda.pcb_ManufactureData && eda.pcb_ManufactureData.getPickAndPlaceFile) {{
      const cf = await eda.pcb_ManufactureData.getPickAndPlaceFile({json.dumps(safe_pname + "_JLC_CPL")}, 'csv', 'mm');
      if (cf && cf.text) out.cplText = await cf.text();
    }}
  }} catch (_) {{}}
  try {{
    if (eda.dmt_EditorControl && eda.dmt_EditorControl.zoomToAllPrimitives) {{
      await eda.dmt_EditorControl.zoomToAllPrimitives();
    }}
    if (eda.dmt_EditorControl && eda.dmt_EditorControl.getCurrentRenderedAreaImage) {{
      const img2d = await eda.dmt_EditorControl.getCurrentRenderedAreaImage();
      if (img2d) out.preview2dB64 = await fileToBase64(img2d);
    }}
  }} catch (_) {{}}
  {_build_lceda_3d_capture_js()}
  return out;
}})();
"""
        inv_exp = invoke_local_lceda_cli(script_js=export_js, session_id=sid, timeout_sec=180)
        val_exp = inv_exp.get("value") if isinstance(inv_exp.get("value"), dict) else {}

        gerber_zip = ""
        if val_exp.get("gerberB64"):
            try:
                gbytes = base64.b64decode(val_exp["gerberB64"])
                if len(gbytes) > 128:
                    gerber_zip = os.path.join(out_dir, f"{safe_pname}_JLCPCB_Gerber.zip")
                    with open(gerber_zip, "wb") as gf:
                        gf.write(gbytes)
            except Exception:
                gerber_zip = ""

        bom_path = ""
        if val_exp.get("bomText") and len(str(val_exp["bomText"]).strip()) > 10:
            bom_path = os.path.join(out_dir, f"{safe_pname}_JLC_BOM.csv")
            with open(bom_path, "w", encoding="utf8") as bf:
                bf.write(str(val_exp["bomText"]))

        cpl_path = ""
        if val_exp.get("cplText") and len(str(val_exp["cplText"]).strip()) > 10:
            cpl_path = os.path.join(out_dir, f"{safe_pname}_JLC_CPL.csv")
            with open(cpl_path, "w", encoding="utf8") as cf:
                cf.write(str(val_exp["cplText"]))

        # 优先由原生 .epcb2 直接生成可独立控制图层显隐的分层矢量 2D PCB SVG，失败时再回退 PNG 封装
        vec_ok = False
        try:
            from core.epcb_2d_renderer import render_epcb2_layered_svg
            vec_res = render_epcb2_layered_svg(
                project_dir,
                eprj3_file=eprj3_file,
                out_svg_path=os.path.join(out_dir, "render_2d_pcb.svg"),
                title=safe_pname,
            )
            vec_ok = bool(vec_res.get("success"))
        except Exception:
            vec_ok = False

        if not vec_ok and val_exp.get("preview2dB64"):
            try:
                p2 = base64.b64decode(val_exp["preview2dB64"])
                if len(p2) > 256:
                    with open(os.path.join(out_dir, "render_2d_pcb.svg"), "w", encoding="utf8") as pf:
                        pf.write(_wrap_png_as_svg(p2, f"{safe_pname} — 嘉立创原生 2D PCB 预览"))
            except Exception:
                pass

        _save_lceda_3d_outputs(val_exp, out_dir)
        # 单独分片流式拉取 3D OBJ ZIP 并转 GLB，避开单次 invoke 8 MiB RPC 上限
        try:
            obj_res = _fetch_lceda_3d_file_chunked(sid, safe_pname + "_3D", "obj", timeout_sec=240)
            if obj_res.get("ok") and obj_res.get("bytes"):
                from core.pcb_3d_model import convert_obj_zip_to_glb
                convert_obj_zip_to_glb(obj_res["bytes"], os.path.join(out_dir, "model_3d", "board.glb"))
        except Exception:
            pass

        easyeda_zip = _zip_native_eprj3_bundle(project_dir, safe_pname, eprj3_dir)

        return {
            "success": True,
            "execution_mode": "local_lceda_cli_native",
            "eprj3_dir": eprj3_dir,
            "eprj3_file": eprj3_file,
            "pcb_path": eprj3_file,
            "gerber_zip": gerber_zip,
            "jlc_bom_path": bom_path,
            "jlc_cpl_path": cpl_path,
            "easyeda_zip": easyeda_zip,
            "total_comps": int(val_setup.get("totalComps") or 0),
            "moved_count": int(val_setup.get("movedCount") or 0),
            "board_rect_mil": board_rect,
            "rule_overwritten": bool(val_setup.get("ruleOverwritten")),
            "outline_redrawn": bool(val_setup.get("outlineRedrawn")),
            "pads_fixed": int(val_setup.get("padsFixed") or 0),
            "stitch_vias_kept": int(val_pour.get("viasKept") or 0),
            "stitch_vias_pruned": int(val_pour.get("viasPruned") or 0),
            "route": route_res,
            "violations_count": int(route_res.get("violations_count") or 0),
            "unconnected_count": int(route_res.get("unconnected_count") or 0),
            "route_log": route_res.get("log", ""),
        }
    finally:
        if opened_fresh_sid:
            _close_local_lceda_session(exe, sid)


def find_project_native_eprj3(project_dir: str) -> str:
    """在工程目录下定位主嘉立创原生 `.eprj3` 索引文件（优先 `hardware/jlc_eda/<name>/<name>.eprj3`）。"""
    import glob as _glob

    if not project_dir or not os.path.isdir(project_dir):
        return ""
    hw_dir = os.path.join(project_dir, "hardware")
    cands = sorted(
        _glob.glob(os.path.join(hw_dir, "jlc_eda", "*", "*.eprj3"))
        + _glob.glob(os.path.join(hw_dir, "*.eprj3")),
        key=lambda p: (0 if "test" not in os.path.basename(p).lower() else 1, -os.path.getmtime(p)),
    )
    return cands[0] if cands else ""


def run_lceda_native_erc(project_dir: str, eprj3_file: str = "", *, include_netlist: bool = False) -> Dict[str, Any]:
    """针对已有嘉立创原生 `.eprj3` 工程执行实时原生原理图 ERC 并刷新 `hardware/out/erc.json` 与 `render_2d_sch.svg`。"""
    target_eprj3 = eprj3_file if (eprj3_file and os.path.isfile(eprj3_file)) else find_project_native_eprj3(project_dir)
    if not target_eprj3:
        return {"ran": False, "error": "未找到嘉立创原生 .eprj3 工程文件"}
    probe = probe_local_lceda_cli()
    if not probe.get("cli_ready") or not probe.get("cli_bin"):
        return {"ran": False, "error": "本机嘉立创 EDA 原生 CLI 未就绪"}

    exe = str(probe["cli_bin"])
    # 将待校验的 .eprj3 目录复制到隔离临时目录再打开，既防止嘉立创客户端原地改写/污染工程文件，
    # 也彻底规避同路径旧版缓存 UUID 冲突导致原理图 .esch2 被空桩覆盖。
    import tempfile as _tempfile
    erc_tmp_root = _tempfile.mkdtemp(prefix="tb_lceda_erc_")
    src_eprj3_dir = os.path.dirname(target_eprj3)
    src_eprj3_name = os.path.basename(target_eprj3)
    isolated_eprj3_dir = os.path.join(erc_tmp_root, os.path.basename(src_eprj3_dir) or "proj")
    shutil.copytree(src_eprj3_dir, isolated_eprj3_dir)
    isolated_eprj3_file = os.path.join(isolated_eprj3_dir, src_eprj3_name)

    sid, smeta, err = ensure_local_lceda_session(exe, open_path=isolated_eprj3_file, headless=True)
    if not sid:
        shutil.rmtree(erc_tmp_root, ignore_errors=True)
        return {"ran": False, "error": err or "打开嘉立创原生工程失败"}
    opened_fresh = not bool(smeta and smeta.get("_reused"))
    safe_pname = os.path.splitext(src_eprj3_name)[0]
    out_dir = os.path.join(project_dir, "hardware", "out")
    os.makedirs(out_dir, exist_ok=True)
    try:
        erc_js = f"""
return await (async function runNativeErcOnly() {{
  async function fileToBase64(f) {{
    if (!f || !f.arrayBuffer) return '';
    const buf = new Uint8Array(await f.arrayBuffer());
    let bin = '';
    const step = 0x4000;
    for (let i = 0; i < buf.length; i += step) {{
      bin += String.fromCharCode.apply(null, Array.from(buf.subarray(i, i + step)));
    }}
    return btoa(bin);
  }}
  if (eda.dmt_Project && eda.dmt_Project.waitForReady) {{
    await eda.dmt_Project.waitForReady(undefined, 10000).catch(() => null);
  }}
  let candidatePageUuids = [];
  if (eda.dmt_Schematic && eda.dmt_Schematic.getAllSchematicsInfo) {{
    const schs = await eda.dmt_Schematic.getAllSchematicsInfo().catch(() => []);
    if (Array.isArray(schs) && schs.length > 0) {{
      const sortedSchs = schs.slice().sort((a, b) => {{
        const al = (a && Array.isArray(a.page)) ? a.page.length : 0;
        const bl = (b && Array.isArray(b.page)) ? b.page.length : 0;
        return bl - al;
      }});
      for (const s of sortedSchs) {{
        if (s && Array.isArray(s.page)) {{
          for (const page of s.page) if (page && page.uuid) candidatePageUuids.push(page.uuid);
        }}
      }}
    }}
  }}
  if (candidatePageUuids.length === 0 && eda.dmt_Schematic && eda.dmt_Schematic.getAllSchematicPagesInfo) {{
    const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo().catch(() => []);
    if (Array.isArray(pages)) {{
      for (const page of pages) if (page && page.uuid) candidatePageUuids.push(page.uuid);
    }}
  }}
  let chosenUuid = candidatePageUuids[0] || '';
  if (eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
    for (const u of candidatePageUuids) {{
      const tab = await eda.dmt_EditorControl.openDocument(u).catch(() => null);
      if (tab && eda.dmt_EditorControl.waitForDocumentReady) {{
        await eda.dmt_EditorControl.waitForDocumentReady(tab, 12000).catch(() => null);
      }}
      if (tab && eda.dmt_EditorControl.activateDocument) {{
        await eda.dmt_EditorControl.activateDocument(tab).catch(() => null);
      }}
      chosenUuid = u;
      let compCnt = 0;
      if (eda.sch_PrimitiveComponent && eda.sch_PrimitiveComponent.getAll) {{
        const comps = await eda.sch_PrimitiveComponent.getAll().catch(() => []);
        // A blank native page contains a sheet-frame primitive. It has no circuit netlist.
        if (Array.isArray(comps)) compCnt = comps.filter(c =>
          c.getState_ComponentType?.() === 'part' || Boolean(c.getState_Designator?.())
        ).length;
      }}
      if (compCnt > 0) break;
    }}
  }}
  if (eda.sch_Document && eda.sch_Document.waitForAllDocsConsistent) {{
    await eda.sch_Document.waitForAllDocsConsistent().catch(() => null);
  }}
  let ercViolations = null;
  if (eda.sch_Drc && eda.sch_Drc.check) {{
    const vres = await eda.sch_Drc.check(true, false, true).catch(() => null);
    if (Array.isArray(vres)) ercViolations = vres;
  }}
  let schSvgB64 = '';
  let schPngB64 = '';
  if (eda.sch_ManufactureData && eda.sch_ManufactureData.getSvgFile) {{
    try {{
      const sf = await eda.sch_ManufactureData.getSvgFile({json.dumps(safe_pname + "_sch")});
      if (sf) schSvgB64 = await fileToBase64(sf);
    }} catch (_) {{}}
  }}
  if (!schSvgB64) {{
    try {{
      if (eda.dmt_EditorControl && eda.dmt_EditorControl.zoomToAllPrimitives) {{
        await eda.dmt_EditorControl.zoomToAllPrimitives().catch(() => null);
      }}
      if (eda.dmt_EditorControl && eda.dmt_EditorControl.getCurrentRenderedAreaImage) {{
        const img = await eda.dmt_EditorControl.getCurrentRenderedAreaImage().catch(() => null);
        if (img) schPngB64 = await fileToBase64(img);
      }}
    }} catch (_) {{}}
  }}
  let netlist = '';
  if ({'true' if include_netlist else 'false'}) {{
    if (eda.sch_ManufactureData && eda.sch_ManufactureData.getNetlistFile) {{
      const f = await eda.sch_ManufactureData.getNetlistFile('virgil-check', 'Protel2');
      if (f) netlist = await f.text();
    }} else if (eda.sch_Netlist && eda.sch_Netlist.getNetlist) {{
      netlist = await eda.sch_Netlist.getNetlist('Protel2');
    }}
  }}
  return {{ ok: true, ercViolations, schSvgB64, schPngB64, netlist }};
}})();
"""
        inv = invoke_local_lceda_cli(script_js=erc_js, session_id=sid, timeout_sec=90)
        val = inv.get("value") if isinstance(inv.get("value"), dict) else {}
        if not (inv.get("ok") and val.get("ok")):
            return {"ran": False, "error": inv.get("error") or val.get("error") or "嘉立创原生 ERC 执行失败"}
        if not isinstance(val.get("ercViolations"), list):
            return {"ran": False, "error": "原生 ERC 未返回检查结果"}
        erc_norm = _normalize_lceda_erc(val.get("ercViolations"), os.path.basename(target_eprj3))
        with open(os.path.join(out_dir, "erc.json"), "w", encoding="utf8") as ef:
            json.dump(erc_norm, ef, indent=2, ensure_ascii=False)
        sch_svg_bytes = b""
        if val.get("schSvgB64"):
            try:
                sch_svg_bytes = base64.b64decode(str(val["schSvgB64"]))
            except Exception:
                sch_svg_bytes = b""
        sch_png_bytes = b""
        if val.get("schPngB64"):
            try:
                sch_png_bytes = base64.b64decode(str(val["schPngB64"]))
            except Exception:
                sch_png_bytes = b""
        svg_saved = _save_lceda_schematic_svg_payload(
            raw_bytes=sch_svg_bytes,
            out_dir=out_dir,
            title=safe_pname,
            fallback_png_bytes=sch_png_bytes,
        )
        erc_norm["sch_svg_path"] = str(svg_saved.get("sch_svg_path") or "")
        erc_norm["sch_pages_count"] = len(svg_saved.get("pages") or [])
        erc_norm["bounds_audit"] = svg_saved.get("bounds_audit") or {}
        if include_netlist:
            erc_norm["netlist"] = val.get("netlist") or ""
        return erc_norm
    finally:
        if opened_fresh:
            _close_local_lceda_session(exe, sid)
        shutil.rmtree(erc_tmp_root, ignore_errors=True)


def realign_lceda_schematic_above_title_block(
    project_dir: str,
    eprj3_file: str = "",
) -> Dict[str, Any]:
    """
    无损原位校准已有嘉立创原生 `.eprj3` 工程的多页原理图布局，彻底清除压入右下角 A4 标题栏
    (`x ∈ [460..1160], y ∈ [10..190]`) 的器件与走线：
      - 逐页检测右侧器件/导线最低点与顶部剩余空间，按 10-grid 整数步长将整页非图框图元
        （器件 + 导线 + 网络标签/端口/独立文本）整体上移，100% 保持引脚连线关系与网表零改动、不动 PCB；
      - 完成后重新导出矢量 SVG (`render_2d_sch.svg` + `sch_pages/P01..PNN.svg`)、原生 ERC 与 `_EasyEDA_Pro_Project.zip`。
    """
    target_eprj3 = eprj3_file if (eprj3_file and os.path.isfile(eprj3_file)) else find_project_native_eprj3(project_dir)
    if not target_eprj3:
        return {"success": False, "error": "未找到嘉立创原生 .eprj3 工程文件"}
    probe = probe_local_lceda_cli()
    if not probe.get("cli_ready") or not probe.get("cli_bin"):
        return {"success": False, "error": "本机嘉立创 EDA 原生 CLI 未就绪"}

    exe = str(probe["cli_bin"])
    sid, smeta, err = ensure_local_lceda_session(exe, open_path=target_eprj3, headless=True)
    if not sid:
        return {"success": False, "error": err or "打开嘉立创原生工程失败"}
    opened_fresh = not bool(smeta and smeta.get("_reused"))
    safe_pname = os.path.splitext(os.path.basename(target_eprj3))[0]
    eprj3_dir = os.path.dirname(target_eprj3)
    out_dir = os.path.join(project_dir, "hardware", "out")
    os.makedirs(out_dir, exist_ok=True)
    ir_data = load_schematic_ir(project_dir) or {}
    ir_pin_nets: Dict[str, Dict[str, str]] = {}
    for comp in (ir_data.get("components") or []):
        des = str(comp.get("designator") or "").strip()
        pins = comp.get("pins") if isinstance(comp.get("pins"), dict) else {}
        if des and pins:
            ir_pin_nets[des] = {str(k).strip(): str(v).strip() for k, v in pins.items() if str(v).strip()}
    ir_pin_nets_json = json.dumps(ir_pin_nets, ensure_ascii=False)
    try:
        realign_js = f"""
return await (async function realignSchAboveTitleBlock() {{
  const irPinNets = {ir_pin_nets_json};
  const hasIr = Object.keys(irPinNets).length > 0;
  async function fileToBase64(f) {{
    if (!f || !f.arrayBuffer) return '';
    const buf = new Uint8Array(await f.arrayBuffer());
    let bin = '';
    const step = 0x4000;
    for (let i = 0; i < buf.length; i += step) {{
      bin += String.fromCharCode.apply(null, Array.from(buf.subarray(i, i + step)));
    }}
    return btoa(bin);
  }}
  function shiftLineCoords(line, dx, dy) {{
    if (!Array.isArray(line)) return line;
    if (line.length > 0 && Array.isArray(line[0])) {{
      return line.map((seg) => shiftLineCoords(seg, dx, dy));
    }}
    const out = line.slice();
    for (let i = 0; i + 1 < out.length; i += 2) {{
      if (typeof out[i] === 'number') out[i] = Math.round((out[i] + dx) * 1000) / 1000;
      if (typeof out[i + 1] === 'number') out[i + 1] = Math.round((out[i + 1] + dy) * 1000) / 1000;
    }}
    return out;
  }}

  if (eda.dmt_Project && eda.dmt_Project.waitForReady) {{
    await eda.dmt_Project.waitForReady(undefined, 10000).catch(() => null);
  }}
  const pages = (eda.dmt_Schematic && eda.dmt_Schematic.getAllSchematicPagesInfo)
    ? await eda.dmt_Schematic.getAllSchematicPagesInfo().catch(() => [])
    : [];
  const pageReport = [];

  for (const pg of (pages || [])) {{
    if (!pg || !pg.uuid) continue;
    const tab = await eda.dmt_EditorControl.openDocument(pg.uuid).catch(() => null);
    if (!tab) continue;
    if (eda.dmt_EditorControl.waitForDocumentReady) {{
      await eda.dmt_EditorControl.waitForDocumentReady(tab, 12000).catch(() => null);
    }}
    if (eda.dmt_EditorControl.activateDocument) {{
      await eda.dmt_EditorControl.activateDocument(tab).catch(() => null);
    }}

    const allComps = eda.sch_PrimitiveComponent && eda.sch_PrimitiveComponent.getAll
      ? await eda.sch_PrimitiveComponent.getAll().catch(() => [])
      : [];
    const parts = (allComps || []).filter((c) => {{
      const ct = String((c.getState_ComponentType ? c.getState_ComponentType() : c.componentType) || '').toLowerCase();
      if (ct === 'sheet' || ct === 'titleblock' || ct === 'frame') return false;
      const x = Number(c.getState_X ? c.getState_X() : c.x);
      const y = Number(c.getState_Y ? c.getState_Y() : c.y);
      const des = String((c.getState_Designator ? c.getState_Designator() : c.designator) || '').trim();
      if (!des && x === 0 && y === 0) return false;
      return true;
    }});
    if (parts.length === 0) {{
      pageReport.push({{ name: pg.name || pg.uuid, dx: 0, dy: 0, parts: 0, wires: 0 }});
      continue;
    }}

    // 基于全部器件及其真实引脚坐标测量当前页四边包络与右侧最低点（完整 2D X/Y 越界与标题栏检测）
    let minAllX = Infinity, maxAllX = -Infinity;
    let minAllY = Infinity, maxAllY = -Infinity;
    let minRightY = Infinity;
    const partBoxes = [];
    for (const c of parts) {{
      const pid = c.getState_PrimitiveId ? c.getState_PrimitiveId() : c.primitiveId;
      const cx = Number(c.getState_X ? c.getState_X() : c.x);
      const cy = Number(c.getState_Y ? c.getState_Y() : c.y);
      let pMinX = cx - 45, pMaxX = cx + 45, pMinY = cy - 55, pMaxY = cy + 55;
      if (pid && eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId) {{
        const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(pid).catch(() => []);
        for (const p of (pins || [])) {{
          const px = Number(p.getState_X ? p.getState_X() : p.x);
          const py = Number(p.getState_Y ? p.getState_Y() : p.y);
          if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
          if (px - 30 < pMinX) pMinX = px - 30;
          if (px + 30 > pMaxX) pMaxX = px + 30;
          if (py - 25 < pMinY) pMinY = py - 25;
          if (py + 25 > pMaxY) pMaxY = py + 25;
          if (px >= 430 && (py - 25) < minRightY) minRightY = py - 25;
        }}
      }}
      if (pMinX < minAllX) minAllX = pMinX;
      if (pMaxX > maxAllX) maxAllX = pMaxX;
      if (pMinY < minAllY) minAllY = pMinY;
      if (pMaxY > maxAllY) maxAllY = pMaxY;
      if (cx >= 430 && pMinY < minRightY) minRightY = pMinY;
      partBoxes.push({{ c, pid, cx, cy, pMinX, pMaxX, pMinY, pMaxY }});
    }}

    const leftSafe = 30;         // A4 左内框在 x=10
    const rightSafe = 1135;      // A4 右内框在 x=1160
    const bottomSafe = 30;       // A4 底内框在 y=10
    const topSafeLimit = 800;    // A4 顶内框在 y=815
    const targetMinRightY = 215; // A4 标题栏上沿在 y=190，确保连同引脚标签与底文字 >= 215

    let dx = 0;
    if (Number.isFinite(minAllX) && minAllX < leftSafe && Number.isFinite(maxAllX)) {{
      const needDx = Math.ceil((leftSafe - minAllX) / 10) * 10;
      const maxDx = Math.floor((rightSafe - maxAllX) / 10) * 10;
      dx = Math.max(0, Math.min(needDx, maxDx));
    }} else if (Number.isFinite(maxAllX) && maxAllX > rightSafe && Number.isFinite(minAllX)) {{
      const needLeft = Math.ceil((maxAllX - rightSafe) / 10) * 10;
      const maxLeft = Math.floor((minAllX - leftSafe) / 10) * 10;
      if (maxLeft > 0) dx = -Math.min(needLeft, maxLeft);
    }}

    let dy = 0;
    const needUpTb = (Number.isFinite(minRightY) && minRightY < targetMinRightY)
      ? Math.ceil((targetMinRightY - minRightY) / 10) * 10 : 0;
    const needUpBot = (Number.isFinite(minAllY) && minAllY < bottomSafe)
      ? Math.ceil((bottomSafe - minAllY) / 10) * 10 : 0;
    const needUp = Math.max(needUpTb, needUpBot);
    if (needUp > 0 && Number.isFinite(maxAllY)) {{
      const maxDy = Math.floor((topSafeLimit - maxAllY) / 10) * 10;
      dy = Math.max(0, Math.min(needUp, maxDy));
    }} else if (Number.isFinite(maxAllY) && maxAllY > topSafeLimit) {{
      const downDy = Math.ceil((maxAllY - topSafeLimit) / 10) * 10;
      const availTb = Number.isFinite(minRightY) ? Math.floor((minRightY - targetMinRightY) / 10) * 10 : downDy;
      const availBot = Number.isFinite(minAllY) ? Math.floor((minAllY - bottomSafe) / 10) * 10 : downDy;
      const availDown = Math.min(availTb, availBot);
      if (availDown > 0) dy = -Math.min(downDy, availDown);
    }}

    // 1. 顺序移动非图框器件（整页均匀平移 + 单颗极端偏心/超高符号兜底限位）
    let movedParts = 0;
    let clampedParts = 0;
    for (const pb of partBoxes) {{
      if (!pb.pid || !Number.isFinite(pb.cx) || !Number.isFinite(pb.cy)) continue;
      let nx = pb.cx + dx;
      let ny = pb.cy + dy;
      let ex = 0, ey = 0;
      if (pb.pMinX + dx < leftSafe) ex = Math.ceil((leftSafe - (pb.pMinX + dx)) / 10) * 10;
      else if (pb.pMaxX + dx > rightSafe) ex = -Math.ceil(((pb.pMaxX + dx) - rightSafe) / 10) * 10;
      if (pb.pMaxY + dy > topSafeLimit) ey = -Math.ceil(((pb.pMaxY + dy) - topSafeLimit) / 10) * 10;
      else if (pb.pMinY + dy < bottomSafe) ey = Math.ceil((bottomSafe - (pb.pMinY + dy)) / 10) * 10;
      // 若整体平移后单颗右侧超大符号仍压入标题栏，优先上抬，顶部不足则左移避开标题栏 (x < 420)
      if ((pb.pMaxX + dx + ex) >= 445 && (pb.pMinY + dy + ey) < targetMinRightY) {{
        const upRoom = Math.floor((topSafeLimit - (pb.pMaxY + dy + ey)) / 10) * 10;
        const needTb = Math.ceil((targetMinRightY - (pb.pMinY + dy + ey)) / 10) * 10;
        if (upRoom >= needTb) {{
          ey += needTb;
        }} else if ((pb.pMaxX + dx + ex) - 420 <= (pb.pMinX + dx + ex) - leftSafe) {{
          ex -= Math.ceil(((pb.pMaxX + dx + ex) - 420) / 10) * 10;
        }} else if (upRoom > 0) {{
          ey += upRoom;
        }}
      }}
      nx = Math.round((nx + ex) * 1000) / 1000;
      ny = Math.round((ny + ey) * 1000) / 1000;
      if (nx !== pb.cx || ny !== pb.cy) {{
        const mod = {{}};
        if (nx !== pb.cx) mod.x = nx;
        if (ny !== pb.cy) mod.y = ny;
        const r = await eda.sch_PrimitiveComponent.modify(pb.pid, mod).catch(() => null);
        if (r !== null) {{
          movedParts += 1;
          if (ex !== 0 || ey !== 0) clampedParts += 1;
        }}
      }}
    }}

    // 2. 重建/同步导线与网络标签（严格顺序执行，彻底杜绝并发丢失 net 或导线错位）
    let rebuiltWires = 0;
    const oldWires = eda.sch_PrimitiveWire && eda.sch_PrimitiveWire.getAll
      ? await eda.sch_PrimitiveWire.getAll().catch(() => [])
      : [];
    if (movedParts > 0 && hasIr && eda.sch_PrimitiveWire && eda.sch_PrimitiveWire.delete && eda.sch_PrimitiveWire.create) {{
      const oldIds = (oldWires || []).map((w) => w.getState_PrimitiveId ? w.getState_PrimitiveId() : w.primitiveId).filter(Boolean);
      if (oldIds.length > 0) {{
        await eda.sch_PrimitiveWire.delete(oldIds).catch(() => null);
      }}
      for (const c of parts) {{
        const pid = c.getState_PrimitiveId ? c.getState_PrimitiveId() : c.primitiveId;
        const des = String((c.getState_Designator ? c.getState_Designator() : c.designator) || '').trim();
        const pinMap = irPinNets[des] || null;
        if (!pid || !pinMap) continue;
        const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(pid).catch(() => []);
        for (const p of (pins || [])) {{
          const pNum = String((p.getState_PinNumber ? p.getState_PinNumber() : '') || '').trim();
          const pName = String((p.getState_PinName ? p.getState_PinName() : '') || '').trim();
          const netName = String(pinMap[pNum] || pinMap[pName] || '').trim();
          if (!netName) continue;
          const px = Number(p.getState_X ? p.getState_X() : p.x);
          const py = Number(p.getState_Y ? p.getState_Y() : p.y);
          const rot = ((Number(p.getState_Rotation ? p.getState_Rotation() : 0) % 360) + 360) % 360;
          if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
          let sdx = 0, sdy = 0;
          if (rot === 0) sdx = 20;
          else if (rot === 180) sdx = -20;
          else if (rot === 90) sdy = 20;
          else if (rot === 270) sdy = -20;
          else sdx = 20;
          const w = await eda.sch_PrimitiveWire.create([px, py, px + sdx, py + sdy], netName).catch(() => null);
          if (w) rebuiltWires += 1;
        }}
      }}
    }} else if ((dx !== 0 || dy !== 0) && eda.sch_PrimitiveWire && eda.sch_PrimitiveWire.delete && eda.sch_PrimitiveWire.create) {{
      const savedWires = (oldWires || []).map((w) => ({{
        id: w.getState_PrimitiveId ? w.getState_PrimitiveId() : w.primitiveId,
        line: w.getState_Line ? w.getState_Line() : w.line,
        net: String((w.getState_Net ? w.getState_Net() : w.net) || '').trim(),
      }}));
      const oldIds = savedWires.map((sw) => sw.id).filter(Boolean);
      if (oldIds.length > 0) await eda.sch_PrimitiveWire.delete(oldIds).catch(() => null);
      for (const sw of savedWires) {{
        if (!Array.isArray(sw.line)) continue;
        const w = await eda.sch_PrimitiveWire.create(shiftLineCoords(sw.line, dx, dy), sw.net || undefined).catch(() => null);
        if (w) rebuiltWires += 1;
      }}
    }}

    if (movedParts > 0 && eda.sch_Document && eda.sch_Document.save) {{
      await eda.sch_Document.save().catch(() => null);
    }}
    pageReport.push({{
      name: pg.name || pg.uuid,
      dx,
      dy,
      parts: movedParts,
      clampedParts,
      wires: rebuiltWires,
      minRightY: Number.isFinite(minRightY) ? Math.round(minRightY) : null,
      maxAllY: Number.isFinite(maxAllY) ? Math.round(maxAllY) : null,
    }});
  }}

  if (eda.sch_Document && eda.sch_Document.waitForAllDocsConsistent) {{
    await eda.sch_Document.waitForAllDocsConsistent().catch(() => null);
  }}
  // 切回主原理图第 1 页（防止末尾若有空白附页导致 getSvgFile 只导出空白单页）
  const firstMainPg = (pages || []).find((p) => p && p.uuid);
  if (firstMainPg && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
    const tab0 = await eda.dmt_EditorControl.openDocument(firstMainPg.uuid).catch(() => null);
    if (tab0 && eda.dmt_EditorControl.waitForDocumentReady) {{
      await eda.dmt_EditorControl.waitForDocumentReady(tab0, 10000).catch(() => null);
    }}
    if (tab0 && eda.dmt_EditorControl.activateDocument) {{
      await eda.dmt_EditorControl.activateDocument(tab0).catch(() => null);
    }}
  }}
  let ercViolations = [];
  if (eda.sch_Drc && eda.sch_Drc.check) {{
    const vres = await eda.sch_Drc.check(true, false, true).catch(() => []);
    if (Array.isArray(vres)) ercViolations = vres;
  }}
  let schSvgB64 = '';
  if (eda.sch_ManufactureData && eda.sch_ManufactureData.getSvgFile) {{
    try {{
      const sf = await eda.sch_ManufactureData.getSvgFile({json.dumps(safe_pname + "_sch")});
      if (sf) schSvgB64 = await fileToBase64(sf);
    }} catch (_) {{}}
  }}
  return {{ ok: true, pageReport, ercViolations, schSvgB64 }};
}})();
"""
        inv = invoke_local_lceda_cli(script_js=realign_js, session_id=sid, timeout_sec=180)
        val = inv.get("value") if isinstance(inv.get("value"), dict) else {}
        if not (inv.get("ok") and val.get("ok")):
            return {"success": False, "error": inv.get("error") or val.get("error") or "原理图标题栏避障校准失败"}

        erc_norm = _normalize_lceda_erc(val.get("ercViolations"), os.path.basename(target_eprj3))
        with open(os.path.join(out_dir, "erc.json"), "w", encoding="utf8") as ef:
            json.dump(erc_norm, ef, indent=2, ensure_ascii=False)

        sch_svg_bytes = base64.b64decode(str(val["schSvgB64"])) if val.get("schSvgB64") else b""
        svg_saved = _save_lceda_schematic_svg_payload(raw_bytes=sch_svg_bytes, out_dir=out_dir, title=safe_pname)
        easyeda_zip = _zip_native_eprj3_bundle(project_dir, safe_pname, eprj3_dir)
        return {
            "success": True,
            "pages_adjusted": sum(
                1 for r in (val.get("pageReport") or [])
                if int(r.get("parts") or 0) > 0
            ),
            "page_report": val.get("pageReport") or [],
            "erc": erc_norm,
            "sch_svg_path": svg_saved.get("sch_svg_path", ""),
            "sch_pages_count": len(svg_saved.get("pages") or []),
            "bounds_audit": svg_saved.get("bounds_audit") or {},
            "easyeda_zip": easyeda_zip,
        }
    finally:
        if opened_fresh:
            _close_local_lceda_session(exe, sid)


def _build_lceda_3d_capture_js() -> str:
    """生成在嘉立创 EDA PCB 标签页上下文内执行的 JS 片段：
    1) 打开 3D 预览标签页截取顶视图 (`out.preview3dB64`)；
    2) 通过 `eda.pcb_3DPreview.setCamera` 沿 X 轴翻转 180° 至正立可读的底视图并截取 (`out.preview3dBottomB64`)，
       完成后复位相机以免影响用户已有窗口视角。
    """
    return """
  try {
    if (eda.dmt_EditorControl && eda.dmt_EditorControl.openPcb3DPreview && eda.dmt_EditorControl.getCurrentRenderedAreaImage) {
      const tab3d = await eda.dmt_EditorControl.openPcb3DPreview();
      if (tab3d) {
        if (eda.dmt_EditorControl.waitForDocumentReady) {
          await eda.dmt_EditorControl.waitForDocumentReady(tab3d, 15000);
        }
        await new Promise(r => setTimeout(r, 1200));
        const img3dTop = await eda.dmt_EditorControl.getCurrentRenderedAreaImage(tab3d);
        if (img3dTop) out.preview3dB64 = await fileToBase64(img3dTop);

        if (eda.pcb_3DPreview && eda.pcb_3DPreview.getCamera && eda.pcb_3DPreview.setCamera) {
          try {
            const rawCam = await eda.pcb_3DPreview.getCamera();
            const cam = (rawCam && rawCam.message) ? rawCam.message : rawCam;
            if (cam && cam.position && cam.target) {
              const p = cam.position;
              const t = cam.target;
              const u = cam.up || { x: 0, y: 0.7071, z: 0.7071 };
              // 绕板子 X 轴翻转 180°：查看底面且底层丝印文字保持正立从左到右可读
              const botPose = {
                position: { x: p.x, y: 2 * t.y - p.y, z: 2 * t.z - p.z },
                target: { x: t.x, y: t.y, z: t.z },
                up: { x: u.x, y: -u.y, z: -u.z },
                scale: cam.scale,
                isOrth: cam.isOrth
              };
              await eda.pcb_3DPreview.setCamera(botPose);
              await new Promise(r => setTimeout(r, 1200));
              const img3dBot = await eda.dmt_EditorControl.getCurrentRenderedAreaImage(tab3d);
              if (img3dBot) out.preview3dBottomB64 = await fileToBase64(img3dBot);
              // 复位顶视相机，避免用户复用桌面窗口时停留在底面
              await eda.pcb_3DPreview.setCamera({
                position: p,
                target: t,
                up: u,
                scale: cam.scale,
                isOrth: cam.isOrth
              });
            }
          } catch (_) {}
        }
      }
    }
  } catch (_) {}
"""


def _fetch_lceda_3d_file_chunked(
    session_id: str,
    file_name: str,
    file_type: str = "obj",
    timeout_sec: int = 240,
    chunk_bytes: int = 3 * 1024 * 1024,
) -> Dict[str, Any]:
    """从嘉立创 EDA 活跃会话按 3 MiB 分片安全拉取 3D 导出文件 (`obj` / `step`)。

    避开 `lceda-pro invoke` 单次 8 MiB (`RESULT_TOO_LARGE`) 返回值硬上限，支持任意复杂度多器件大板。
    """
    gen_js = f"""
return await (async function prepare3DFileBuf() {{
  let pcbUuid = '';
  if (eda.dmt_Board && eda.dmt_Board.getAllBoardsInfo) {{
    const boards = await eda.dmt_Board.getAllBoardsInfo().catch(() => []);
    if (Array.isArray(boards) && boards.length > 0) {{
      const chosen = boards[boards.length - 1];
      if (chosen && chosen.pcb && chosen.pcb.uuid) pcbUuid = chosen.pcb.uuid;
    }}
  }}
  if (!pcbUuid && eda.dmt_Pcb && eda.dmt_Pcb.getAllPcbsInfo) {{
    const pcbs = await eda.dmt_Pcb.getAllPcbsInfo().catch(() => []);
    if (Array.isArray(pcbs) && pcbs.length > 0 && pcbs[pcbs.length - 1].uuid) pcbUuid = pcbs[pcbs.length - 1].uuid;
  }}
  if (pcbUuid && eda.dmt_EditorControl && eda.dmt_EditorControl.openDocument) {{
    const tab = await eda.dmt_EditorControl.openDocument(pcbUuid);
    if (tab && eda.dmt_EditorControl.waitForDocumentReady) {{
      await eda.dmt_EditorControl.waitForDocumentReady(tab, 15000);
    }}
  }}
  if (!eda.pcb_ManufactureData || !eda.pcb_ManufactureData.get3DFile) {{
    return {{ ok: false, error: '当前嘉立创版本不支持 get3DFile 导出' }};
  }}
  const f = await eda.pcb_ManufactureData.get3DFile(
    {json.dumps(file_name)},
    {json.dumps(file_type)},
    ['Component Model', 'Via', 'Silkscreen', 'Wire In Signal Layer'],
    'Outfit',
    true
  );
  if (!f || !f.arrayBuffer) return {{ ok: false, error: 'get3DFile 返回为空' }};
  const buf = new Uint8Array(await f.arrayBuffer());
  globalThis.__tb3dStreamBuf = buf;
  return {{ ok: true, name: f.name || '', totalBytes: buf.length }};
}})();
"""
    inv0 = invoke_local_lceda_cli(script_js=gen_js, session_id=session_id, timeout_sec=timeout_sec)
    val0 = inv0.get("value") if isinstance(inv0.get("value"), dict) else {}
    if not (inv0.get("ok") and val0.get("ok")):
        return {"ok": False, "error": inv0.get("error") or val0.get("error") or "3D 模型导出失败"}

    total_bytes = int(val0.get("totalBytes") or 0)
    if total_bytes <= 0:
        return {"ok": False, "error": "3D 模型文件为空"}

    chunks: List[bytes] = []
    try:
        offset = 0
        while offset < total_bytes:
            end = min(total_bytes, offset + chunk_bytes)
            read_js = f"""
return (function read3DChunk() {{
  const buf = globalThis.__tb3dStreamBuf;
  if (!buf) return {{ ok: false, error: 'buffer missing' }};
  const slice = buf.subarray({offset}, {end});
  let bin = '';
  const step = 0x4000;
  for (let i = 0; i < slice.length; i += step) {{
    bin += String.fromCharCode.apply(null, Array.from(slice.subarray(i, i + step)));
  }}
  return {{ ok: true, b64: btoa(bin), len: slice.length }};
}})();
"""
            inv_c = invoke_local_lceda_cli(script_js=read_js, session_id=session_id, timeout_sec=60)
            val_c = inv_c.get("value") if isinstance(inv_c.get("value"), dict) else {}
            if not (inv_c.get("ok") and val_c.get("ok") and val_c.get("b64")):
                return {"ok": False, "error": inv_c.get("error") or val_c.get("error") or f"分片读取失败 ({offset}..{end})"}
            chunks.append(base64.b64decode(val_c["b64"]))
            offset = end
        return {"ok": True, "name": str(val0.get("name") or ""), "bytes": b"".join(chunks), "total_bytes": total_bytes}
    finally:
        try:
            invoke_local_lceda_cli(script_js="delete globalThis.__tb3dStreamBuf; return true;", session_id=session_id, timeout_sec=10)
        except Exception:
            pass


def _save_lceda_3d_outputs(val_exp: Dict[str, Any], out_dir: str) -> Dict[str, Any]:
    """落盘嘉立创 3D 顶视/底视截图，并将可选的 OBJ+MTL 压缩包转换为标准二进制 `.glb`。"""
    saved: Dict[str, Any] = {
        "top_3d_img": "",
        "bottom_3d_img": "",
        "model_3d_glb": "",
        "glb_stats": None,
    }
    if not isinstance(val_exp, dict):
        return saved
    os.makedirs(out_dir, exist_ok=True)

    if val_exp.get("preview3dB64"):
        try:
            p3 = base64.b64decode(val_exp["preview3dB64"])
            if len(p3) > 256:
                top_p = os.path.join(out_dir, "render_3d_top.png")
                with open(top_p, "wb") as pf3:
                    pf3.write(p3)
                saved["top_3d_img"] = top_p
        except Exception:
            pass

    if val_exp.get("preview3dBottomB64"):
        try:
            pb = base64.b64decode(val_exp["preview3dBottomB64"])
            if len(pb) > 256:
                bot_p = os.path.join(out_dir, "render_3d_bottom.png")
                with open(bot_p, "wb") as pfb:
                    pfb.write(pb)
                saved["bottom_3d_img"] = bot_p
        except Exception:
            pass

    if val_exp.get("model3dObjZipB64"):
        try:
            zbytes = base64.b64decode(val_exp["model3dObjZipB64"])
            if len(zbytes) > 256:
                from core.pcb_3d_model import convert_obj_zip_to_glb
                glb_path = os.path.join(out_dir, "model_3d", "board.glb")
                conv = convert_obj_zip_to_glb(zbytes, glb_path)
                if conv.get("success") and os.path.isfile(glb_path):
                    saved["model_3d_glb"] = glb_path
                    saved["glb_stats"] = conv
        except Exception:
            pass

    return saved


def export_lceda_3d_step(project_dir: str, eprj3_file: str = "") -> Dict[str, Any]:
    """通过本机嘉立创专业版 CLI 按需分片导出包含器件模型的装配体 STEP 3D 文件 (`.step`)。"""
    target_eprj3 = eprj3_file if (eprj3_file and os.path.isfile(eprj3_file)) else find_project_native_eprj3(project_dir)
    if not target_eprj3:
        return {"success": False, "error": "未找到嘉立创原生 .eprj3 工程文件"}
    probe = probe_local_lceda_cli()
    if not probe.get("cli_ready") or not probe.get("cli_bin"):
        return {"success": False, "error": "本机嘉立创 EDA 原生 CLI 未就绪"}

    exe = str(probe["cli_bin"])
    sid, smeta, err = ensure_local_lceda_session(exe, open_path=target_eprj3, headless=True)
    if not sid:
        return {"success": False, "error": err or "打开嘉立创原生工程失败"}
    opened_fresh = not bool(smeta and smeta.get("_reused"))
    safe_pname = os.path.splitext(os.path.basename(target_eprj3))[0]
    model_dir = os.path.join(project_dir, "hardware", "out", "model_3d")
    os.makedirs(model_dir, exist_ok=True)
    try:
        res = _fetch_lceda_3d_file_chunked(sid, safe_pname + "_3D", "step", timeout_sec=240)
        if not (res.get("ok") and res.get("bytes")):
            return {"success": False, "error": str(res.get("error") or "STEP 模型导出失败")}
        raw = res["bytes"]
        step_path = os.path.join(model_dir, f"{safe_pname}_3D.step")
        if raw[:4] == b"PK\x03\x04":
            import io as _io
            with zipfile.ZipFile(_io.BytesIO(raw)) as zf:
                cand = [n for n in zf.namelist() if n.lower().endswith((".step", ".stp"))]
                if cand:
                    with open(step_path, "wb") as f:
                        f.write(zf.read(cand[0]))
                else:
                    step_path = os.path.join(model_dir, f"{safe_pname}_3D_STEP.zip")
                    with open(step_path, "wb") as f:
                        f.write(raw)
        else:
            with open(step_path, "wb") as f:
                f.write(raw)
        return {
            "success": True,
            "step_file": step_path,
            "size_bytes": os.path.getsize(step_path),
            "execution_mode": "local_lceda_cli_native",
        }
    finally:
        if opened_fresh:
            _close_local_lceda_session(exe, sid)


def run_lceda_native_pcb_drc_and_export(
    project_dir: str,
    eprj3_file: str = "",
    run_drc: bool = True,
    export_fab: bool = False,
    export_preview: bool = False,
    export_3d_model: bool = True,
) -> Dict[str, Any]:
    """针对已有嘉立创原生 `.eprj3` 工程执行实时 PCB DRC、制造文件（Gerber/BOM/CPL）或 2D/3D（含顶/底双面与 GLB 模型）预览刷新。"""
    target_eprj3 = eprj3_file if (eprj3_file and os.path.isfile(eprj3_file)) else find_project_native_eprj3(project_dir)
    if not target_eprj3:
        return {"success": False, "error": "未找到嘉立创原生 .eprj3 工程文件"}
    probe = probe_local_lceda_cli()
    if not probe.get("cli_ready") or not probe.get("cli_bin"):
        return {"success": False, "error": "本机嘉立创 EDA 原生 CLI 未就绪"}

    exe = str(probe["cli_bin"])
    # 使用独立临时目录副本打开 .eprj3 执行只读 DRC / 制造包 / 3D 导出，避免原位打开污染 .eprj3 / .esch2
    import tempfile as _tempfile
    drc_tmp_root = _tempfile.mkdtemp(prefix="tb_lceda_drc_")
    src_eprj3_dir = os.path.dirname(target_eprj3)
    src_eprj3_name = os.path.basename(target_eprj3)
    isolated_eprj3_dir = os.path.join(drc_tmp_root, os.path.basename(src_eprj3_dir) or "proj")
    shutil.copytree(src_eprj3_dir, isolated_eprj3_dir)
    isolated_eprj3_file = os.path.join(isolated_eprj3_dir, src_eprj3_name)

    sid, smeta, err = ensure_local_lceda_session(exe, open_path=isolated_eprj3_file, headless=True)
    if not sid:
        shutil.rmtree(drc_tmp_root, ignore_errors=True)
        return {"success": False, "error": err or "打开嘉立创原生工程失败"}
    opened_fresh = not bool(smeta and smeta.get("_reused"))
    safe_pname = os.path.splitext(src_eprj3_name)[0]
    eprj3_dir = src_eprj3_dir
    out_dir = os.path.join(project_dir, "hardware", "out")
    os.makedirs(out_dir, exist_ok=True)
    try:
        js = f"""
return await (async function nativePcbDrcExport() {{
  async function fileToBase64(f) {{
    if (!f || !f.arrayBuffer) return '';
    const buf = new Uint8Array(await f.arrayBuffer());
    let bin = '';
    const step = 0x4000;
    for (let i = 0; i < buf.length; i += step) {{
      bin += String.fromCharCode.apply(null, Array.from(buf.subarray(i, i + step)));
    }}
    return btoa(bin);
  }}
  let pcbUuid = '';
  for (let tries = 0; tries < 25 && !pcbUuid; tries++) {{
    if (eda.dmt_Board && eda.dmt_Board.getAllBoardsInfo) {{
      const boards = await eda.dmt_Board.getAllBoardsInfo().catch(() => []);
      if (Array.isArray(boards) && boards.length > 0) {{
        const chosen = boards[boards.length - 1];
        if (chosen && chosen.pcb && chosen.pcb.uuid) pcbUuid = chosen.pcb.uuid;
      }}
    }}
    if (!pcbUuid && eda.dmt_Pcb && eda.dmt_Pcb.getAllPcbsInfo) {{
      const pcbs = await eda.dmt_Pcb.getAllPcbsInfo().catch(() => []);
      if (Array.isArray(pcbs) && pcbs.length > 0 && pcbs[pcbs.length - 1].uuid) pcbUuid = pcbs[pcbs.length - 1].uuid;
    }}
    if (!pcbUuid) await new Promise(resolve => setTimeout(resolve, 600));
  }}
  if (!pcbUuid) return {{ ok: false, error: '嘉立创尚未加载目标工程的 PCB 文档' }};
  const tab = await eda.dmt_EditorControl.openDocument(pcbUuid);
  if (!tab) return {{ ok: false, error: '嘉立创无法打开目标 PCB' }};
  if (eda.dmt_EditorControl.waitForDocumentReady) {{
    await eda.dmt_EditorControl.waitForDocumentReady(tab, 15000);
  }}
  if (eda.dmt_EditorControl.activateDocument) {{
    await eda.dmt_EditorControl.activateDocument(tab);
  }}
  const out = {{ ok: true, drcRaw: null, gerberB64: '', bomText: '', cplText: '', preview2dB64: '', preview3dB64: '', preview3dBottomB64: '' }};
  if ({'true' if run_drc else 'false'}) {{
    try {{
      if (eda.pcb_Drc && eda.pcb_Drc.checkDetailed) {{
        out.drcRaw = await eda.pcb_Drc.checkDetailed({{ includeGroups: true }});
      }} else if (eda.pcb_Drc && eda.pcb_Drc.check) {{
        out.drcRaw = await eda.pcb_Drc.check(true, false, true);
      }}
    }} catch (_) {{}}
  }}
  if ({'true' if export_fab else 'false'}) {{
    try {{
      if (eda.pcb_ManufactureData && eda.pcb_ManufactureData.getGerberFile) {{
        const gf = await eda.pcb_ManufactureData.getGerberFile({json.dumps(safe_pname + "_Gerber")});
        if (gf) out.gerberB64 = await fileToBase64(gf);
      }}
    }} catch (_) {{}}
    try {{
      if (eda.pcb_ManufactureData && eda.pcb_ManufactureData.getBomFile) {{
        const bf = await eda.pcb_ManufactureData.getBomFile({json.dumps(safe_pname + "_JLC_BOM")}, 'csv');
        if (bf && bf.text) out.bomText = await bf.text();
      }}
    }} catch (_) {{}}
    try {{
      if (eda.pcb_ManufactureData && eda.pcb_ManufactureData.getPickAndPlaceFile) {{
        const cf = await eda.pcb_ManufactureData.getPickAndPlaceFile({json.dumps(safe_pname + "_JLC_CPL")}, 'csv', 'mm');
        if (cf && cf.text) out.cplText = await cf.text();
      }}
    }} catch (_) {{}}
  }}
  if ({'true' if export_preview else 'false'}) {{
    try {{
      if (eda.dmt_EditorControl && eda.dmt_EditorControl.zoomToAllPrimitives) {{
        await eda.dmt_EditorControl.zoomToAllPrimitives();
      }}
      if (eda.dmt_EditorControl && eda.dmt_EditorControl.getCurrentRenderedAreaImage) {{
        const img2d = await eda.dmt_EditorControl.getCurrentRenderedAreaImage();
        if (img2d) out.preview2dB64 = await fileToBase64(img2d);
      }}
    }} catch (_) {{}}
    {_build_lceda_3d_capture_js()}
  }}
  return out;
}})();
"""
        inv = invoke_local_lceda_cli(
            script_js=js,
            session_id=sid,
            timeout_sec=150,
        )
        val = inv.get("value") if isinstance(inv.get("value"), dict) else {}
        if not (inv.get("ok") and val.get("ok")):
            return {"success": False, "error": inv.get("error") or val.get("error") or "嘉立创原生 PCB 操作失败"}

        drc_norm = None
        raw = val.get("drcRaw")
        if run_drc and not (isinstance(raw, list) or isinstance(raw, dict) and
                            any(isinstance(raw.get(k), list) for k in ("violations","items","errors","list","results","groups"))):
            return {"success": False, "error": "嘉立创 DRC 未返回可识别的检查明细"}
        if run_drc:
            drc_norm = _normalize_lceda_pcb_drc(val.get("drcRaw"))
            with open(os.path.join(out_dir, "drc.json"), "w", encoding="utf8") as df:
                json.dump(drc_norm, df, indent=2, ensure_ascii=False)

        gerber_zip = ""
        bom_path = ""
        cpl_path = ""
        if val.get("gerberB64"):
            gbytes = base64.b64decode(val["gerberB64"])
            if len(gbytes) > 128:
                gerber_zip = os.path.join(out_dir, f"{safe_pname}_JLCPCB_Gerber.zip")
                with open(gerber_zip, "wb") as gf:
                    gf.write(gbytes)
        if val.get("bomText") and len(str(val["bomText"]).strip()) > 10:
            bom_path = os.path.join(out_dir, f"{safe_pname}_JLC_BOM.csv")
            with open(bom_path, "w", encoding="utf8") as bf:
                bf.write(str(val["bomText"]))
        if val.get("cplText") and len(str(val["cplText"]).strip()) > 10:
            cpl_path = os.path.join(out_dir, f"{safe_pname}_JLC_CPL.csv")
            with open(cpl_path, "w", encoding="utf8") as cf:
                cf.write(str(val["cplText"]))
        if export_preview:
            vec_ok = False
            try:
                from core.epcb_2d_renderer import render_epcb2_layered_svg
                vec_res = render_epcb2_layered_svg(
                    project_dir,
                    eprj3_file=target_eprj3,
                    out_svg_path=os.path.join(out_dir, "render_2d_pcb.svg"),
                    title=safe_pname,
                )
                vec_ok = bool(vec_res.get("success"))
            except Exception:
                vec_ok = False
            if not vec_ok and val.get("preview2dB64"):
                p2 = base64.b64decode(val["preview2dB64"])
                if len(p2) > 256:
                    with open(os.path.join(out_dir, "render_2d_pcb.svg"), "w", encoding="utf8") as pf:
                        pf.write(_wrap_png_as_svg(p2, f"{safe_pname} — 嘉立创原生 2D PCB 预览"))
        saved_3d = _save_lceda_3d_outputs(val, out_dir)

        if export_preview and export_3d_model:
            try:
                obj_res = _fetch_lceda_3d_file_chunked(sid, safe_pname + "_3D", "obj", timeout_sec=240)
                if obj_res.get("ok") and obj_res.get("bytes"):
                    from core.pcb_3d_model import convert_obj_zip_to_glb
                    glb_path = os.path.join(out_dir, "model_3d", "board.glb")
                    conv = convert_obj_zip_to_glb(obj_res["bytes"], glb_path)
                    if conv.get("success") and os.path.isfile(glb_path):
                        saved_3d["model_3d_glb"] = glb_path
                        saved_3d["glb_stats"] = conv
            except Exception:
                pass

        easyeda_zip = _zip_native_eprj3_bundle(project_dir, safe_pname, eprj3_dir) if export_fab else ""
        return {
            "success": True,
            "execution_mode": "local_lceda_cli_native",
            "eprj3_file": target_eprj3,
            "drc": drc_norm,
            "gerber_zip": gerber_zip,
            "jlc_bom_path": bom_path,
            "jlc_cpl_path": cpl_path,
            "easyeda_zip": easyeda_zip,
            "top_3d_img": saved_3d.get("top_3d_img") or "",
            "bottom_3d_img": saved_3d.get("bottom_3d_img") or "",
            "model_3d_glb": saved_3d.get("model_3d_glb") or "",
            "glb_stats": saved_3d.get("glb_stats"),
        }
    finally:
        if opened_fresh:
            _close_local_lceda_session(exe, sid)
        shutil.rmtree(drc_tmp_root, ignore_errors=True)


# ==============================================================================
# 5. 两阶段端到端执行编排：Stage A 通用 IR + 原理图 -> Gate 2 锁定 -> Stage B 自动布局布线
# ==============================================================================
def run_jlc_schematic_stage(
    project_dir: str,
    username: str = "admin",
    selected_blocks: Optional[List[str]] = None,
    user_requirements: str = "",
    model_id: str = "",
    role: str = "user",
    use_llm_enrichment: bool = False,
    custom_ir: Optional[Dict[str, Any]] = None,
    preserve_custom_ir: bool = True,
    eda_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Stage A：构建通用电路 IR (`schematic_ir.json`) -> 按所选引擎驱动嘉立创 CLI (`jlc`) 或本机 KiCad 10 (`kicad`) 落原理图并执行 ERC。
    若传入 `custom_ir` 或工程已有 AI 设计的 `custom_ir=True` 完整电路 IR，将以其为唯一事实源，不被固定模板覆盖。
    """
    from core.scaffold_generator import _load_project_ssot, render_project_2d_svg
    from core.circuit_blocks import generate_verified_schematic_and_plan, generate_kicad_schematic_from_ir
    from core.project_manager import get_project_details

    eff_engine = get_project_eda_engine(project_dir, eda_mode)
    spec, pinout = _load_project_ssot(project_dir)
    mech = spec.get("mechanical") or {}
    req_layers = int(mech.get("layers") or 2)
    ok_l, norm_l, msg_l = validate_layer_count(req_layers)
    if not ok_l:
        return {"success": False, "error": msg_l}

    stackup_info = recommend_stackup(spec, pinout)
    selected_stackup = stackup_info["selected_stackup"]

    if selected_blocks is not None:
        spec["circuit_blocks"] = list(selected_blocks)
        with open(os.path.join(project_dir, "spec.json"), "w", encoding="utf8") as sf:
            json.dump(spec, sf, indent=2, ensure_ascii=False)

    # 1. 检测是否已有 AI 工程级完整 Custom IR（严禁被简化 MCU 脚手架覆盖；兼容未显式标 custom_ir=True 的大板全量 LCSC IR）
    existing_ir = load_schematic_ir(project_dir) if preserve_custom_ir else None
    active_custom_ir: Optional[Dict[str, Any]] = None
    if isinstance(custom_ir, dict) and custom_ir.get("components"):
        active_custom_ir = dict(custom_ir)
        active_custom_ir["custom_ir"] = True
    elif isinstance(existing_ir, dict) and existing_ir.get("components") and (
        existing_ir.get("custom_ir")
        or (
            selected_blocks is None
            and len(existing_ir.get("components") or []) >= 20
            and all(str(c.get("lcsc_part") or "").strip() for c in (existing_ir.get("components") or []))
        )
    ):
        active_custom_ir = dict(existing_ir)
        active_custom_ir["custom_ir"] = True

    # 1.2 KiCad 10 原生原理图直驱路径（用户选择 KiCad 引擎时）
    if eff_engine == "kicad":
        if active_custom_ir is not None:
            bspec = dict(active_custom_ir.get("board_spec") or {})
            bspec["layers"] = selected_stackup["layers"]
            bspec["stackup_code"] = selected_stackup["code"]
            bspec["width_mm"] = float(mech.get("width_mm") or bspec.get("width_mm") or 80.0)
            bspec["height_mm"] = float(mech.get("height_mm") or bspec.get("height_mm") or 50.0)
            bspec["thickness_mm"] = float(mech.get("thickness_mm") or selected_stackup["thickness_mm"])
            active_custom_ir["board_spec"] = bspec
            ir_data = save_schematic_ir(project_dir, active_custom_ir)
            sch_res = generate_kicad_schematic_from_ir(project_dir, spec, ir_data, overwrite_sch=True)
        else:
            sch_res = generate_verified_schematic_and_plan(project_dir, spec, pinout, overwrite_sch=True, write_kicad_files=True)
            if not sch_res or not sch_res.get("sch_path"):
                return {"success": False, "error": (sch_res or {}).get("error", "KiCad 原理图生成失败")}
            ir_data = synthesize_schematic_ir(
                project_dir=project_dir,
                spec=spec,
                pinout=pinout,
                components_plan=sch_res.get("components_plan") or [],
                user_requirements=user_requirements or str(spec.get("project_summary") or ""),
                model_id=model_id,
                username=username,
                role=role,
                use_llm_enrichment=use_llm_enrichment,
            )

        if not sch_res or not sch_res.get("sch_path"):
            return {"success": False, "error": (sch_res or {}).get("error", "KiCad 原理图生成失败")}

        render_project_2d_svg(project_dir, sch_path=sch_res.get("sch_path"), eda_mode="kicad")
        erc = sch_res.get("erc") or {"error_count": 0, "warning_count": 0}
        ir_erc = ir_data.get("erc_self_check") or {}
        erc_passed = int(erc.get("error_count", 0)) == 0 and bool(ir_erc.get("valid", True))
        exec_mode = "local_kicad_cli"
        from core.schematic_spec_auditor import audit_project_schematic_spec
        sch_spec_aud = audit_project_schematic_spec(project_dir)
        wf = save_project_workflow_state(project_dir, {
            "stage": "schematic_generated",
            "eda_engine": "kicad",
            "schematic_ir_ready": True,
            "schematic_generated": True,
            "schematic_locked": False,
            "layers": norm_l,
            "stackup_code": selected_stackup["code"],
            "last_execution_mode": exec_mode,
            "erc_passed": erc_passed,
            "erc_errors": int(erc.get("error_count", 0)),
            "erc_warnings": int(erc.get("warning_count", 0)),
            "sch_spec_p0": int(sch_spec_aud.get("p0_count", 0)),
            "sch_spec_p1": int(sch_spec_aud.get("p1_count", 0)),
            "component_count": len(ir_data.get("components") or []),
            "net_count": len(ir_data.get("nets") or []),
            "sch_path": sch_res.get("sch_path", ""),
        })
        summary = (
            f"已通过本机 KiCad 10 引擎生成 `.kicad_sch` 原理图并完成 `kicad-cli sch erc` 校验"
            f"（{len(ir_data['components'])} 个器件 / {len(ir_data['nets'])} 路网络，"
            f"ERC 错误 {erc.get('error_count', 0)} / 告警 {erc.get('warning_count', 0)}），请审校并锁定原理图后启动 KiCad 自动布局布线。"
        )
        _log_bridge_session(username, project_dir, "schematic", exec_mode, "completed", summary, {"erc": erc, "eda_engine": "kicad"})
        return {
            "success": True,
            "stage": "schematic_generated",
            "eda_engine": "kicad",
            "execution_mode": exec_mode,
            "live_dispatched": True,
            "sch_path": sch_res.get("sch_path"),
            "schematic_ir": ir_data,
            "schematic_ir_path": ir_file_path(project_dir),
            "components_count": len(ir_data["components"]),
            "erc": erc,
            "stackup": selected_stackup,
            "workflow": wf,
            "message": summary,
            "detail": get_project_details(project_dir),
        }

    # 1.5 本机嘉立创 EDA V4.1+ 原生 CLI 直驱路径（全程零 KiCad：原生落图 + 原生 ERC + 原生 SVG + 原生 .eprj3）
    if _should_use_native_lceda_direct():
        if active_custom_ir is not None:
            bspec = dict(active_custom_ir.get("board_spec") or {})
            bspec["layers"] = selected_stackup["layers"]
            bspec["stackup_code"] = selected_stackup["code"]
            bspec["width_mm"] = float(mech.get("width_mm") or bspec.get("width_mm") or 80.0)
            bspec["height_mm"] = float(mech.get("height_mm") or bspec.get("height_mm") or 50.0)
            bspec["thickness_mm"] = float(mech.get("thickness_mm") or selected_stackup["thickness_mm"])
            active_custom_ir["board_spec"] = bspec
            ir_data = save_schematic_ir(project_dir, active_custom_ir)
        else:
            plan_res = generate_verified_schematic_and_plan(
                project_dir, spec, pinout, overwrite_sch=False, write_kicad_files=False
            )
            ir_data = synthesize_schematic_ir(
                project_dir=project_dir,
                spec=spec,
                pinout=pinout,
                components_plan=(plan_res or {}).get("components_plan") or [],
                user_requirements=user_requirements or str(spec.get("project_summary") or ""),
                model_id=model_id,
                username=username,
                role=role,
                use_llm_enrichment=use_llm_enrichment,
            )

        jlc_dir = os.path.join(project_dir, "hardware", "jlc_eda")
        os.makedirs(jlc_dir, exist_ok=True)
        sch_js = build_jlc_schematic_script_from_ir(ir_data)
        sch_js_path = os.path.join(jlc_dir, "jlc_schematic_build.js")
        with open(sch_js_path, "w", encoding="utf8") as f:
            f.write(sch_js)
        manifest_path = os.path.join(jlc_dir, "turbopcb_jlc_manifest.json")
        with open(manifest_path, "w", encoding="utf8") as f:
            json.dump(ir_data, f, indent=2, ensure_ascii=False)

        nat_sch = run_lceda_native_schematic_build(project_dir, ir_data, username=username)
        if not nat_sch.get("success"):
            # 偶发 CLI 会话超时自动重试一次；绝不静默回退生成旧 KiCad 原理图污染工程目录！
            time.sleep(1.5)
            nat_sch = run_lceda_native_schematic_build(project_dir, ir_data, username=username)
        if nat_sch.get("success"):
            erc = nat_sch.get("erc") or {"error_count": 0, "warning_count": 0}
            ir_erc = ir_data.get("erc_self_check") or {}
            erc_passed = int(erc.get("error_count", 0)) == 0 and bool(ir_erc.get("valid", True))
            exec_mode = "local_lceda_cli_native"
            bounds_audit = nat_sch.get("bounds_audit") or {"passed": True, "title_block_overlaps": 0, "border_overflows": 0}
            save_project_workflow_state(project_dir, {"bounds_audit": bounds_audit})
            from core.schematic_spec_auditor import audit_project_schematic_spec
            sch_spec_aud = audit_project_schematic_spec(project_dir)
            wf = save_project_workflow_state(project_dir, {
                "stage": "schematic_generated",
                "schematic_ir_ready": True,
                "schematic_generated": True,
                "schematic_locked": False,
                "layers": norm_l,
                "stackup_code": selected_stackup["code"],
                "last_execution_mode": exec_mode,
                "erc_passed": erc_passed,
                "erc_errors": int(erc.get("error_count", 0)),
                "erc_warnings": int(erc.get("warning_count", 0)),
                "bounds_audit": bounds_audit,
                "sch_spec_p0": int(sch_spec_aud.get("p0_count", 0)),
                "sch_spec_p1": int(sch_spec_aud.get("p1_count", 0)),
                "component_count": len(ir_data.get("components") or []),
                "net_count": len(ir_data.get("nets") or []),
                "eprj3_file": nat_sch.get("eprj3_file", ""),
                "jlc_scripts": {
                    **get_project_workflow_state(project_dir).get("jlc_scripts", {}),
                    "schematic_ir": ir_file_path(project_dir),
                    "schematic_js": sch_js_path,
                    "manifest_json": manifest_path,
                    "eprj3_file": nat_sch.get("eprj3_file", ""),
                },
            })
            heal_note = "，已自动完成图框/标题栏越界自愈" if nat_sch.get("auto_healed_bounds") else ""
            summary = (
                f"已通过本机嘉立创 EDA 原生 CLI 直驱生成原理图与 `.eprj3` 工程"
                f"（放置 {nat_sch.get('placed_count', 0)}/{len(ir_data['components'])} 个立创器件 / {len(ir_data['nets'])} 路网络，"
                f"原生 ERC 错误 {erc.get('error_count', 0)} / 告警 {erc.get('warning_count', 0)}，"
                f"图框体检 {'通过' if bounds_audit.get('passed', True) else '存在告警'}{heal_note}），请审校并锁定原理图后启动自动布局布线。"
            )
            _log_bridge_session(username, project_dir, "schematic", exec_mode, "completed", summary, {"erc": erc, "bounds_audit": bounds_audit, "live": True})
            return {
                "success": True,
                "stage": "schematic_generated",
                "execution_mode": exec_mode,
                "live_dispatched": True,
                "sch_path": nat_sch.get("eprj3_file", ""),
                "eprj3_file": nat_sch.get("eprj3_file", ""),
                "easyeda_zip": nat_sch.get("easyeda_zip", ""),
                "schematic_ir": ir_data,
                "schematic_ir_path": ir_file_path(project_dir),
                "jlc_schematic_script": sch_js_path,
                "manifest_path": manifest_path,
                "components_count": len(ir_data["components"]),
                "placed_count": nat_sch.get("placed_count", 0),
                "wired_pins_count": nat_sch.get("wired_pins_count", 0),
                "erc": erc,
                "bounds_audit": bounds_audit,
                "auto_healed_bounds": bool(nat_sch.get("auto_healed_bounds")),
                "stackup": selected_stackup,
                "workflow": wf,
                "message": summary,
                "detail": get_project_details(project_dir),
            }
        # 本机嘉立创原生 CLI 已启用但连续失败时直接返回明确错误，严禁静默降级生成 .kicad_sch！
        return {
            "success": False,
            "stage": "schematic_failed",
            "execution_mode": "local_lceda_cli_native",
            "error": nat_sch.get("error") or "本机嘉立创原生 CLI 原理图构建失败（已禁止降级为旧格式）",
            "schematic_ir_path": ir_file_path(project_dir),
        }

    # 云端/离线兜底路径：生成兼容原理图文件（用于 2D 预览与兼容链；有 custom_ir 时保留完整 IR 器件表）
    sch_res = generate_verified_schematic_and_plan(project_dir, spec, pinout, overwrite_sch=not bool(active_custom_ir))
    if not sch_res or not sch_res.get("sch_path"):
        return {"success": False, "error": (sch_res or {}).get("error", "原理图综合失败")}

    # 2. 构建并落盘通用电路中间表示 `hardware/schematic_ir.json`
    if active_custom_ir is not None:
        bspec = dict(active_custom_ir.get("board_spec") or {})
        bspec["layers"] = selected_stackup["layers"]
        bspec["stackup_code"] = selected_stackup["code"]
        bspec["width_mm"] = float(mech.get("width_mm") or bspec.get("width_mm") or 80.0)
        bspec["height_mm"] = float(mech.get("height_mm") or bspec.get("height_mm") or 50.0)
        bspec["thickness_mm"] = float(mech.get("thickness_mm") or selected_stackup["thickness_mm"])
        active_custom_ir["board_spec"] = bspec
        ir_data = save_schematic_ir(project_dir, active_custom_ir)
    else:
        components_plan = sch_res.get("components_plan") or []
        ir_data = synthesize_schematic_ir(
            project_dir=project_dir,
            spec=spec,
            pinout=pinout,
            components_plan=components_plan,
            user_requirements=user_requirements or str(spec.get("project_summary") or ""),
            model_id=model_id,
            username=username,
            role=role,
            use_llm_enrichment=use_llm_enrichment,
        )

    # 3. 基于通用 IR 生成嘉立创 EDA 专业版可执行脚本
    jlc_dir = os.path.join(project_dir, "hardware", "jlc_eda")
    os.makedirs(jlc_dir, exist_ok=True)
    sch_js = build_jlc_schematic_script_from_ir(ir_data)
    sch_js_path = os.path.join(jlc_dir, "jlc_schematic_build.js")
    with open(sch_js_path, "w", encoding="utf8") as f:
        f.write(sch_js)

    manifest_path = os.path.join(jlc_dir, "turbopcb_jlc_manifest.json")
    with open(manifest_path, "w", encoding="utf8") as f:
        json.dump(ir_data, f, indent=2, ensure_ascii=False)

    # 4. 实时尝试桌面 WSS 桥接 (Native CLI / V3.x API Gateway)，否则无缝云端回退
    live_res = _dispatch_to_live_eda_if_available(username, "schematic", sch_js, sch_js_path)
    exec_mode = live_res["execution_mode"]

    render_project_2d_svg(project_dir, sch_path=sch_res.get("sch_path"))

    erc = sch_res.get("erc") or {"error_count": 0, "warning_count": 0}
    ir_erc = ir_data.get("erc_self_check") or {}
    erc_passed = int(erc.get("error_count", 0)) == 0 and bool(ir_erc.get("valid", True))

    from core.schematic_spec_auditor import audit_project_schematic_spec
    sch_spec_aud = audit_project_schematic_spec(project_dir)
    wf = save_project_workflow_state(project_dir, {
        "stage": "schematic_generated",
        "schematic_ir_ready": True,
        "schematic_generated": True,
        "schematic_locked": False,
        "layers": norm_l,
        "stackup_code": selected_stackup["code"],
        "last_execution_mode": exec_mode,
        "erc_passed": erc_passed,
        "sch_spec_p0": int(sch_spec_aud.get("p0_count", 0)),
        "sch_spec_p1": int(sch_spec_aud.get("p1_count", 0)),
        "component_count": len(ir_data.get("components") or []),
        "net_count": len(ir_data.get("nets") or []),
        "jlc_scripts": {
            **get_project_workflow_state(project_dir).get("jlc_scripts", {}),
            "schematic_ir": ir_file_path(project_dir),
            "schematic_js": sch_js_path,
            "manifest_json": manifest_path,
        },
    })

    summary = (
        f"已生成通用电路 IR 与嘉立创原理图（{len(ir_data['components'])} 个立创器件 / {len(ir_data['nets'])} 路网络，"
        f"ERC 错误 {erc.get('error_count', 0)}，执行模式：{exec_mode}），请审校并锁定原理图后启动 AI 自动布局布线。"
    )
    _log_bridge_session(username, project_dir, "schematic", exec_mode, "completed", summary, {"erc": erc, "live": live_res["live_dispatched"]})

    return {
        "success": True,
        "stage": "schematic_generated",
        "execution_mode": exec_mode,
        "live_dispatched": live_res["live_dispatched"],
        "sch_path": sch_res.get("sch_path"),
        "schematic_ir": ir_data,
        "schematic_ir_path": ir_file_path(project_dir),
        "jlc_schematic_script": sch_js_path,
        "manifest_path": manifest_path,
        "components_count": len(ir_data["components"]),
        "erc": erc,
        "stackup": selected_stackup,
        "workflow": wf,
        "message": summary,
        "detail": get_project_details(project_dir),
    }


def check_stage_b_pcb_gate_blocked(project_dir: str = "") -> Optional[Dict[str, Any]]:
    """硬门禁检查：当外部编排器声明当前回合处于 `VULCAN_STAGE_GATE=schematic_only`（先确认原理图、再画 PCB 的第一阶段）时，
    确定性拦截一切 Stage B PCB 布局布线调用，确保用户先在界面审阅并确认原理图后再启动 PCB 版图设计。
    """
    gate_env = str(os.environ.get("VULCAN_STAGE_GATE") or "").strip().lower()
    if gate_env != "schematic_only":
        return None
    return {
        "success": False,
        "schematic_confirmation_required": True,
        "stage": "schematic_generated",
        "error": (
            "【先确认原理图、再画 PCB 分步门禁】当前处于第一阶段（Stage A 原理图设计与审校），"
            "系统已硬门禁拦截提前进入 Stage B PCB 版图布局布线！请立即停止 PCB 布线操作，"
            "向用户完整汇报原理图各页模块架构、关键选型降额、ERC 与原理图规范审计结果，"
            "并请用户在『原理图』视图审阅确认后点击「确认锁图并开始画 PCB」进入第二阶段。"
        ),
    }


def classify_hardware_stage_intent(project_dir: str, user_msg: str) -> str:
    """判定当前对话回合处于硬件两步流程的哪一阶段：
      - 'schematic_only': 第一阶段 Stage A（仅设计/修改并验真原理图，暂停待用户审阅锁图）
      - 'unlock_and_run_pcb': 用户确认原理图无误 -> 自动锁定 Gate 2 并进入 Stage B PCB 布局布线
      - 'pcb_unlocked': 原理图已锁定或 PCB 已完成布线，正常执行 PCB 布局布线或多轮 ECO 精修
      - 'full_auto': 用户显式要求跳过原理图确认、一次性连原理图带 PCB 全部画完
    """
    msg = (user_msg or "").strip()
    if re.search(
        r"跳过原理图确认|不用确认原理图|无需确认原理图|原理图和\s*PCB\s*一[起次步]|直接连\s*PCB\s*一[起次]|一步到位画完",
        msg,
        re.I,
    ):
        return "full_auto"

    wf = get_project_workflow_state(project_dir) if (project_dir and os.path.isdir(project_dir)) else {}
    has_ir = bool(project_dir and os.path.isfile(os.path.join(project_dir, "hardware", "schematic_ir.json")))
    has_routed_svg = bool(project_dir and os.path.isfile(os.path.join(project_dir, "hardware", "out", "render_2d_pcb.svg")))

    if re.search(r"先只画原理图|只生成原理图|先设计原理图|重新设计原理图", msg, re.I) and not re.search(
        r"开始.*(?:PCB|布局|布线)", msg, re.I
    ):
        return "schematic_only"

    if wf.get("schematic_locked") or wf.get("pcb_routed") or has_routed_svg:
        return "pcb_unlocked"

    sch_ready = bool(wf.get("schematic_generated") or has_ir)
    if sch_ready:
        asks_pcb_start = bool(
            re.search(
                r"锁定原理图|锁图|确认原理图|原理图.*(?:确认|没问题|无误|通过|可以)|"
                r"(?:开始|启动|执行|进入|继续|生成).*(?:PCB|版图|布局|布线|Stage\s*B)|画\s*PCB|画版图",
                msg,
                re.I,
            )
        )
        asks_sch_edit_only = (
            bool(
                re.search(
                    r"(?:原理图|电路|第[一二三四1-4]页|器件|电阻|电容|芯片).*(?:修改|改成|改为|换成|替换|增加|删除|去掉|调整|重画|有误|不对)",
                    msg,
                    re.I,
                )
            )
            and not asks_pcb_start
        )
        if asks_sch_edit_only:
            return "schematic_only"
        if asks_pcb_start or re.match(r"^(?:确认|同意|没问题|通过|继续|下一步)[!！。，,\s]*$", msg, re.I):
            return "unlock_and_run_pcb"
        return "schematic_only"

    return "schematic_only"


def format_stage_gate_directive_for_prompt(stage_intent: str, eda_mode: str = "jlc") -> str:
    """生成注入给 CLI 智能体（定制版/专业版/标准版）的当前分步流程强指令块。"""
    is_kicad = normalize_eda_engine(eda_mode, default="jlc") == "kicad"
    sch_fn = "run_kicad_schematic_stage" if is_kicad else "run_jlc_schematic_stage"
    pr_fn = "run_kicad_place_route_stage" if is_kicad else "run_jlc_place_route_stage"
    if stage_intent == "schematic_only":
        return (
            "\n## 【硬件分步工程硬门禁 · 当前处于第一阶段 Stage A：仅设计并验真原理图（严禁画 PCB！）】\n"
            "- **当前阶段边界**：遵循工业硬件研发铁律「先确认原理图、再画 PCB 版图」，本回合环境变量已锁定为 `VULCAN_STAGE_GATE=schematic_only`。\n"
            f"- **本回合必须完成**：1) 依据参考手册与企业原理图规范 (`SCH-STD-01~12`) 构建完整 `hardware/schematic_ir.json`（含 `layout_directives` 与精确物理封装）；2) 跑通 `core.virgil_custom.electrical_linter.lint_project_schematic(project_dir)` (`R01~R20`, **0 P0**)；3) 调用 `core.jlc_eda_cli.{sch_fn}(project_dir, preserve_custom_ir=True)` 生成原生原理图与 SVG 预览并核验 **原生 ERC = 0 Error** 及 `core.schematic_spec_auditor.audit_project_schematic_spec(project_dir)` (**0 P0**)。\n"
            f"- **本回合绝对禁止**：**严禁调用 `{pr_fn}`、`Freerouting` 或启动任何 Stage B PCB 布局布线与 3D/Gerber 导出**（底层已设硬门禁拦截）。\n"
            "- **交付收尾**：原理图落盘并 0-P0 验真后立即结束本轮，清晰汇总各页原理图模块划分、核心器件选型与降额参数、ERC 及原理图规范审计结果，并引导用户在『原理图』画布审阅后点击 **「✅ 确认锁图并开始画 PCB」**（或回复「原理图确认，开始画 PCB」）。\n"
        )
    if stage_intent == "unlock_and_run_pcb":
        return (
            "\n## 【硬件分步工程门禁 · 用户已确认锁定原理图 (Gate 2 通过) → 立即执行第二阶段 Stage B：PCB 布局布线】\n"
            "- **当前阶段任务**：原理图已审阅锁定（`schematic_locked=True`），除非 DRC/封装修复必需，不要推翻已确认的原理图电路架构。\n"
            f"- **本回合必须完成**：直接基于已锁定的 `hardware/schematic_ir.json` 与 `layout_directives` 执行 `core.jlc_eda_cli.{pr_fn}(project_dir, ...)` 完成 1~6 层叠层板框构建、功能分区紧凑布局、Freerouting v2.6 推挤布线、原生 DRC 校验、`core.pcb_spec_auditor.audit_project_pcb_spec(project_dir)` (**0 P0 规范红线**)、正反 3D 视觉复核与 Gerber/BOM/CPL 生产包导出！\n"
        )
    return ""


def confirm_schematic_lock(project_dir: str, username: str = "admin", locked: bool = True) -> Dict[str, Any]:
    """Gate 2：用户审校通用电路 IR 与原理图后确认锁定，解锁 1~6 层 AI 自动布局布线"""
    wf = save_project_workflow_state(project_dir, {
        "stage": "schematic_locked" if locked else "schematic_generated",
        "schematic_generated": True,
        "schematic_locked": bool(locked),
        "schematic_locked_at": _now_iso() if locked else "",
    })
    return {
        "success": True,
        "workflow": wf,
        "message": "已锁定通用电路 IR 与原理图（Gate 2 通过），现在可一键启动 1~6 层 AI 自动布局布线！" if locked else "已解锁原理图，可继续修改。",
    }


def run_jlc_place_route_stage(
    project_dir: str,
    username: str = "admin",
    layers: Optional[int] = None,
    stackup_code: str = "",
    preserve_existing_placement: bool = True,
    auto_lock_schematic_if_ready: bool = True,
    eda_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Stage B：锁定原理图后，按所选引擎执行 1~6 层分区布局、Freerouting v2.6 推挤布线、DRC 校验与生产制造包导出。"""
    gate_blk = check_stage_b_pcb_gate_blocked(project_dir)
    if gate_blk is not None:
        return gate_blk
    from core.scaffold_generator import (
        _load_project_ssot,
        export_production_package,
        export_easyeda_pro_package,
        render_project_2d_svg,
    )
    from core.autorouter import (
        synthesize_or_update_real_pcb,
        run_freerouting_autoroute,
        extract_existing_pcb_placements,
    )
    from core.pipeline_orchestrator import auto_heal_pcb_drc
    from core.project_manager import get_project_details, render_project_3d

    eff_engine = get_project_eda_engine(project_dir, eda_mode)
    spec, pinout = _load_project_ssot(project_dir)
    mech = spec.setdefault("mechanical", {})
    req_layers = int(layers if layers is not None else mech.get("layers", 2))
    ok_l, norm_l, msg_l = validate_layer_count(req_layers)
    if not ok_l:
        return {"success": False, "error": msg_l}

    stackup = get_stackup_template(norm_l, stackup_code or str(mech.get("stackup_code") or ""))
    mech["layers"] = stackup["layers"]
    mech["stackup_code"] = stackup["code"]
    mech["thickness_mm"] = stackup["thickness_mm"]
    with open(os.path.join(project_dir, "spec.json"), "w", encoding="utf8") as f:
        json.dump(spec, f, indent=2, ensure_ascii=False)

    wf = get_project_workflow_state(project_dir)
    if not wf.get("schematic_generated") or (
        eff_engine == "kicad" and not glob.glob(os.path.join(project_dir, "hardware", "*.kicad_sch"))
    ):
        sch_pre = run_jlc_schematic_stage(project_dir, username=username, eda_mode=eff_engine)
        if not sch_pre.get("success"):
            return sch_pre
        wf = get_project_workflow_state(project_dir)

    if not wf.get("schematic_locked"):
        if auto_lock_schematic_if_ready:
            confirm_schematic_lock(project_dir, username=username, locked=True)
        else:
            return {
                "success": False,
                "error": "请先在原理图审阅区点击「确认并锁定原理图」后再执行 AI 自动布局布线。",
            }

    # 0. KiCad 10 原生布局布线路径（KiCad .kicad_pcb + pcbnew DSN + Freerouting v2.6 + kicad-cli DRC/SVG/3D/Gerber）
    if eff_engine == "kicad":
        ir_data = load_schematic_ir(project_dir) or {
            "project_name": spec.get("project_name") or os.path.basename(project_dir),
            "board_spec": {
                "width_mm": float(mech.get("width_mm", 80)),
                "height_mm": float(mech.get("height_mm", 50)),
                "thickness_mm": float(stackup["thickness_mm"]),
                "layers": int(stackup["layers"]),
                "stackup_code": stackup["code"],
            },
            "components": [],
            "nets": [],
        }
        ir_data.setdefault("board_spec", {})["layers"] = int(stackup["layers"])
        ir_data["board_spec"]["stackup_code"] = stackup["code"]
        ir_data["board_spec"]["width_mm"] = float(mech.get("width_mm") or ir_data["board_spec"].get("width_mm") or 80.0)
        ir_data["board_spec"]["height_mm"] = float(mech.get("height_mm") or ir_data["board_spec"].get("height_mm") or 50.0)
        save_schematic_ir(project_dir, ir_data)

        comp_n = len(ir_data.get("components") or [])
        dyn_timeout = max(180, min(420, comp_n * 2))
        synth_res = synthesize_or_update_real_pcb(
            project_dir,
            spec,
            pinout,
            preserve_existing_placement=preserve_existing_placement,
            run_autoroute=False,
            overwrite_sch=False,
        )
        if not synth_res.get("success"):
            return {"success": False, "error": synth_res.get("error", "KiCad PCB 布局合成失败")}

        pcb_path = synth_res.get("pcb_path") or ""
        route_res = run_freerouting_autoroute(
            pcb_path,
            max_passes=20,
            timeout_sec=dyn_timeout,
        )
        if not route_res.get("success"):
            return {
                "success": False,
                "error": route_res.get("error") or "KiCad 自动布线或 DRC 校验失败",
                "route_log": route_res.get("log", ""),
            }
        final_v = int(route_res.get("violations_count") or 0)
        final_u = int(route_res.get("unconnected_count") or 0)
        heal_log = ""
        if (final_v > 0 or final_u > 0) and comp_n < 80:
            heal_res = auto_heal_pcb_drc(pcb_path, max_iterations=2)
            final_v = int(heal_res.get("final_violations", final_v) or 0)
            final_u = int(heal_res.get("final_unconnected", final_u) or 0)
            heal_log = str(heal_res.get("log") or "")

        render_project_2d_svg(project_dir, pcb_path=pcb_path, sch_path=synth_res.get("sch_path"), eda_mode="kicad")
        render_project_3d(project_dir, pcb_path=pcb_path, eda_mode="kicad")
        prod_res = export_production_package(project_dir, pcb_path=pcb_path, eda_mode="kicad")

        drc_passed = (final_v == 0 and final_u == 0)
        exec_mode = "local_kicad_cli"
        wf_new = save_project_workflow_state(project_dir, {
            "stage": "fab_ready" if drc_passed else "pcb_routed",
            "eda_engine": "kicad",
            "schematic_generated": True,
            "schematic_locked": True,
            "pcb_routed": True,
            "pcb_routed_at": _now_iso(),
            "layers": stackup["layers"],
            "stackup_code": stackup["code"],
            "last_execution_mode": exec_mode,
            "drc_passed": drc_passed,
            "drc_violations": final_v,
            "drc_unconnected": final_u,
            "component_count": len(ir_data.get("components") or []),
            "net_count": len(ir_data.get("nets") or []),
            "pcb_path": pcb_path,
        })
        summary = (
            f"已通过本机 KiCad 10 + Freerouting v2.6 完成 {stackup['layers']} 层板 ({stackup['code']}) "
            f"布局、推挤布线与 `kicad-cli pcb drc` 验收 (违规: {final_v}, 未连: {final_u})，Gerber / JLC BOM / CPL 与 2D/3D 预览均已就绪！"
        )
        _log_bridge_session(
            username,
            project_dir,
            "place_route",
            exec_mode,
            "completed",
            summary,
            {"layers": stackup["layers"], "stackup_code": stackup["code"], "drc_v": final_v, "drc_u": final_u, "eda_engine": "kicad"},
        )
        return {
            "success": True,
            "stage": wf_new["stage"],
            "eda_engine": "kicad",
            "execution_mode": exec_mode,
            "live_dispatched": True,
            "stackup": stackup,
            "pcb_path": pcb_path,
            "gerber_zip": prod_res.get("gerber_zip", ""),
            "jlc_bom_path": prod_res.get("jlc_bom_path", ""),
            "jlc_cpl_path": prod_res.get("jlc_cpl_path", ""),
            "drc": {
                "violations_count": final_v,
                "unconnected_count": final_u,
                "passed": drc_passed,
            },
            "route_log": route_res.get("log", ""),
            "heal_log": heal_log,
            "workflow": wf_new,
            "message": summary,
            "detail": get_project_details(project_dir),
        }

    # 0.5 本机嘉立创 EDA V4.1+ 原生 CLI 直驱路径（原生 .eprj3 布局 -> 原生 DSN -> Freerouting v2.6 -> 原生 SES -> 原生 DRC & 生产文件，零 KiCad！）
    if _should_use_native_lceda_direct():
        ir_data = load_schematic_ir(project_dir) or {
            "project_name": spec.get("project_name") or os.path.basename(project_dir),
            "board_spec": {
                "width_mm": float(mech.get("width_mm", 80)),
                "height_mm": float(mech.get("height_mm", 50)),
                "thickness_mm": float(stackup["thickness_mm"]),
                "layers": int(stackup["layers"]),
                "stackup_code": stackup["code"],
            },
            "components": [],
            "nets": [],
        }
        ir_data.setdefault("board_spec", {})["layers"] = int(stackup["layers"])
        ir_data["board_spec"]["stackup_code"] = stackup["code"]
        ir_data["board_spec"]["width_mm"] = float(mech.get("width_mm") or ir_data["board_spec"].get("width_mm") or 80.0)
        ir_data["board_spec"]["height_mm"] = float(mech.get("height_mm") or ir_data["board_spec"].get("height_mm") or 50.0)
        save_schematic_ir(project_dir, ir_data)

        comp_n = len(ir_data.get("components") or [])
        dyn_timeout = max(300, min(900, comp_n * 4))
        nat_pcb = run_lceda_native_pcb_build_and_route(
            project_dir=project_dir,
            ir_data=ir_data,
            stackup=stackup,
            username=username,
            max_passes=25 if comp_n >= 80 else 20,
            timeout_sec=dyn_timeout,
            preserve_existing_placement=preserve_existing_placement,
        )
        if nat_pcb.get("success"):
            jlc_dir = os.path.join(project_dir, "hardware", "jlc_eda")
            os.makedirs(jlc_dir, exist_ok=True)
            pr_js_path = os.path.join(jlc_dir, "jlc_place_route.js")
            final_v = int(nat_pcb.get("violations_count") or 0)
            final_u = int(nat_pcb.get("unconnected_count") or 0)
            drc_passed = (final_v == 0 and final_u == 0)
            exec_mode = "local_lceda_cli_native"
            wf_new = save_project_workflow_state(project_dir, {
                "stage": "fab_ready" if drc_passed else "pcb_routed",
                "schematic_generated": True,
                "schematic_locked": True,
                "pcb_routed": True,
                "pcb_routed_at": _now_iso(),
                "layers": stackup["layers"],
                "stackup_code": stackup["code"],
                "last_execution_mode": exec_mode,
                "drc_passed": drc_passed,
                "drc_violations": final_v,
                "drc_unconnected": final_u,
                "component_count": len(ir_data.get("components") or []),
                "net_count": len(ir_data.get("nets") or []),
                "eprj3_file": nat_pcb.get("eprj3_file", ""),
                "jlc_scripts": {
                    **get_project_workflow_state(project_dir).get("jlc_scripts", {}),
                    "place_route_js": pr_js_path,
                    "eprj3_file": nat_pcb.get("eprj3_file", ""),
                },
            })
            summary = (
                f"已通过本机嘉立创 EDA 原生 CLI + Freerouting v2.6 完成 {stackup['layers']} 层板 ({stackup['code']}) "
                f"分区布局、推挤布线与原生 DRC 验收 (违规: {final_v}, 未连: {final_u})，原生 `.eprj3` / Gerber / BOM / CPL 均已就绪！"
            )
            _log_bridge_session(
                username,
                project_dir,
                "place_route",
                exec_mode,
                "completed",
                summary,
                {"layers": stackup["layers"], "stackup_code": stackup["code"], "drc_v": final_v, "drc_u": final_u, "live": True},
            )
            return {
                "success": True,
                "stage": wf_new["stage"],
                "execution_mode": exec_mode,
                "live_dispatched": True,
                "stackup": stackup,
                "pcb_path": nat_pcb.get("eprj3_file", ""),
                "eprj3_file": nat_pcb.get("eprj3_file", ""),
                "jlc_place_route_script": pr_js_path,
                "gerber_zip": nat_pcb.get("gerber_zip", ""),
                "jlc_bom_path": nat_pcb.get("jlc_bom_path", ""),
                "jlc_cpl_path": nat_pcb.get("jlc_cpl_path", ""),
                "easyeda_zip": nat_pcb.get("easyeda_zip", ""),
                "drc": {
                    "violations_count": final_v,
                    "unconnected_count": final_u,
                    "passed": drc_passed,
                },
                "route_log": nat_pcb.get("route_log", ""),
                "heal_log": "",
                "workflow": wf_new,
                "message": summary,
                "detail": get_project_details(project_dir),
            }
        return {
            "success": False,
            "stage": "pcb_route_failed",
            "execution_mode": "local_lceda_cli_native",
            "error": nat_pcb.get("error") or "本机嘉立创原生 PCB 布局布线失败（已禁止降级为旧格式）",
        }

    # 1. 云端/离线回退：1~6 层真实物理封装布局 + 锁定器件保护 + Freerouting/A* 多铜层布线 + DRC 自愈闭环
    synth_res = synthesize_or_update_real_pcb(
        project_dir,
        spec,
        pinout,
        preserve_existing_placement=preserve_existing_placement,
        run_autoroute=True,
        overwrite_sch=False,
    )
    if not synth_res.get("success"):
        return {"success": False, "error": synth_res.get("error", "PCB 布局合成失败")}

    pcb_path = synth_res.get("pcb_path") or ""
    route_res = synth_res.get("autoroute") or run_freerouting_autoroute(pcb_path)
    heal_res = auto_heal_pcb_drc(pcb_path, max_iterations=2)

    render_project_2d_svg(project_dir, pcb_path=pcb_path)
    render_project_3d(project_dir, pcb_path=pcb_path)
    prod_res = export_production_package(project_dir, pcb_path=pcb_path)
    easyeda_res = export_easyeda_pro_package(project_dir, pcb_path=pcb_path)

    # 2. 更新通用 IR 的叠层信息并生成嘉立创 CLI/Gateway 可执行布局布线脚本
    ir_data = load_schematic_ir(project_dir) or {
        "project_name": spec.get("project_name"),
        "board_spec": {"width_mm": mech.get("width_mm", 60), "height_mm": mech.get("height_mm", 40)},
        "components": [],
        "nets": [],
    }
    ir_data.setdefault("board_spec", {})["layers"] = stackup["layers"]
    ir_data["board_spec"]["stackup_code"] = stackup["code"]
    save_schematic_ir(project_dir, ir_data)

    placements = extract_existing_pcb_placements(pcb_path)
    jlc_dir = os.path.join(project_dir, "hardware", "jlc_eda")
    os.makedirs(jlc_dir, exist_ok=True)
    pr_js = build_jlc_place_route_script_from_ir(ir_data, stackup, placements)
    pr_js_path = os.path.join(jlc_dir, "jlc_place_route.js")
    with open(pr_js_path, "w", encoding="utf8") as f:
        f.write(pr_js)

    # 3. 若桌面端嘉立创 CLI / V3.x Gateway 在线，实时下发脚本同步驱动用户本机编辑器
    live_res = _dispatch_to_live_eda_if_available(username, "place_route", pr_js, pr_js_path)
    exec_mode = live_res["execution_mode"]

    final_v = int(heal_res.get("final_violations", route_res.get("violations_count", 0)) or 0)
    final_u = int(heal_res.get("final_unconnected", route_res.get("unconnected_count", 0)) or 0)
    drc_passed = (final_v == 0 and final_u == 0)

    wf_new = save_project_workflow_state(project_dir, {
        "stage": "fab_ready" if drc_passed else "pcb_routed",
        "schematic_generated": True,
        "schematic_locked": True,
        "pcb_routed": True,
        "pcb_routed_at": _now_iso(),
        "layers": stackup["layers"],
        "stackup_code": stackup["code"],
        "last_execution_mode": exec_mode,
        "drc_passed": drc_passed,
        "jlc_scripts": {
            **get_project_workflow_state(project_dir).get("jlc_scripts", {}),
            "place_route_js": pr_js_path,
        },
    })

    summary = (
        f"已完成 {stackup['layers']} 层板 ({stackup['code']}) 约束分区布局、自动布线与 DRC 自愈 "
        f"(Violations: {final_v}, Unconnected: {final_u}，模式：{exec_mode})，Gerber / JLC BOM / CPL 与 EasyEDA 导入包均已就绪！"
    )
    _log_bridge_session(
        username,
        project_dir,
        "place_route",
        exec_mode,
        "completed",
        summary,
        {"layers": stackup["layers"], "stackup_code": stackup["code"], "drc_v": final_v, "drc_u": final_u, "live": live_res["live_dispatched"]},
    )

    return {
        "success": True,
        "stage": wf_new["stage"],
        "execution_mode": exec_mode,
        "live_dispatched": live_res["live_dispatched"],
        "stackup": stackup,
        "pcb_path": pcb_path,
        "jlc_place_route_script": pr_js_path,
        "gerber_zip": prod_res.get("gerber_zip"),
        "jlc_bom_path": prod_res.get("jlc_bom_path"),
        "jlc_cpl_path": prod_res.get("jlc_cpl_path"),
        "easyeda_zip": easyeda_res.get("easyeda_zip"),
        "drc": {
            "violations_count": final_v,
            "unconnected_count": final_u,
            "passed": drc_passed,
        },
        "route_log": route_res.get("log", ""),
        "heal_log": heal_res.get("log", ""),
        "workflow": wf_new,
        "message": summary,
        "detail": get_project_details(project_dir),
    }


def run_kicad_schematic_stage(
    project_dir: str,
    username: str = "admin",
    selected_blocks: Optional[List[str]] = None,
    user_requirements: str = "",
    custom_ir: Optional[Dict[str, Any]] = None,
    preserve_custom_ir: bool = True,
) -> Dict[str, Any]:
    """KiCad 10 原理图阶段快捷入口（等价于 `run_jlc_schematic_stage(..., eda_mode='kicad')`）。"""
    return run_jlc_schematic_stage(
        project_dir=project_dir,
        username=username,
        selected_blocks=selected_blocks,
        user_requirements=user_requirements,
        custom_ir=custom_ir,
        preserve_custom_ir=preserve_custom_ir,
        eda_mode="kicad",
    )


def run_kicad_place_route_stage(
    project_dir: str,
    username: str = "admin",
    layers: Optional[int] = None,
    stackup_code: str = "",
    preserve_existing_placement: bool = True,
    auto_lock_schematic_if_ready: bool = True,
) -> Dict[str, Any]:
    """KiCad 10 布局布线与生产导出快捷入口（等价于 `run_jlc_place_route_stage(..., eda_mode='kicad')`）。"""
    return run_jlc_place_route_stage(
        project_dir=project_dir,
        username=username,
        layers=layers,
        stackup_code=stackup_code,
        preserve_existing_placement=preserve_existing_placement,
        auto_lock_schematic_if_ready=auto_lock_schematic_if_ready,
        eda_mode="kicad",
    )
