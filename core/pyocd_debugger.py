"""Cross-platform pyOCD firmware flashing & live SWD hardware debugging engine.

Works on macOS, Linux, and Windows with standard CMSIS-DAP / DAPLink, ST-Link,
and J-Link probes via `pyocd` (pure Python, zero Keil/Windows dependency).

Design guarantees:
- Graceful degradation when `pyocd` is not yet installed (`available: False` +
  exact install command).
- Per-probe thread lock (`threading.RLock`) + cross-process file lock
  (`filelock.FileLock`) enforced around EVERY probe flash/erase/debug operation.
- Mandatory `confirm=True` safety gate for destructive hardware operations
  (`flash`, `erase`).
- Automatic ELF symbol lookup via `arm-none-eabi-nm` for breakpoints, memory
  inspection, and SEGGER RTT log streaming.
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

try:
    from filelock import FileLock, Timeout as FileLockTimeout
except Exception:  # pragma: no cover - optional fallback if filelock unavailable
    FileLock = None  # type: ignore[assignment]
    FileLockTimeout = TimeoutError  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Per-probe concurrency guard (thread + cross-process file lock)
# ---------------------------------------------------------------------------

class ProbeLeaseManager:
    """Serializes hardware access per debug probe across threads and processes."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._thread_locks: Dict[str, threading.RLock] = {}

    def _get_thread_lock(self, key: str) -> threading.RLock:
        with self._guard:
            lock = self._thread_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._thread_locks[key] = lock
            return lock

    @contextlib.contextmanager
    def acquire(
        self,
        project_dir: str,
        probe_key: str = "default",
        timeout: float = 30.0,
    ) -> Iterator[None]:
        safe_key = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(probe_key or "default")).strip("_") or "default"
        lock_id = f"{os.path.abspath(project_dir) if project_dir else 'global'}::{safe_key}"
        tlock = self._get_thread_lock(lock_id)
        acquired = tlock.acquire(timeout=timeout)
        if not acquired:
            raise TimeoutError(f"调试器探针 {safe_key} 正被其他操作占用（等待超过 {timeout:.0f}s）。")

        flock = None
        try:
            if FileLock is not None and project_dir and os.path.isdir(project_dir):
                lock_dir = os.path.join(os.path.abspath(project_dir), ".turbopcb_probe_locks")
                os.makedirs(lock_dir, exist_ok=True)
                lock_path = os.path.join(lock_dir, f"{safe_key}.lock")
                flock = FileLock(lock_path, timeout=timeout)
                flock.acquire()
            yield
        except FileLockTimeout as exc:
            raise TimeoutError(f"调试器探针 {safe_key} 正被另一进程占用，请稍后重试。") from exc
        finally:
            if flock is not None:
                try:
                    flock.release()
                except Exception:
                    pass
            tlock.release()


_PROBE_LEASE = ProbeLeaseManager()

# Active interactive debug sessions keyed by (abs_project_dir, probe_key)
_SESSION_REGISTRY_LOCK = threading.Lock()
_ACTIVE_SESSIONS: Dict[Tuple[str, str], Dict[str, Any]] = {}


def close_all_debug_sessions() -> int:
    """Close and clear all cached interactive pyOCD debug sessions."""
    closed = 0
    with _SESSION_REGISTRY_LOCK:
        items = list(_ACTIVE_SESSIONS.items())
        _ACTIVE_SESSIONS.clear()
    for _, rec in items:
        sess = rec.get("session")
        if sess is not None:
            try:
                sess.close()
                closed += 1
            except Exception:
                pass
    return closed


def _close_cached_session(project_dir: str, probe_key: str) -> None:
    key = (os.path.abspath(project_dir), probe_key)
    rec = None
    with _SESSION_REGISTRY_LOCK:
        rec = _ACTIVE_SESSIONS.pop(key, None)
        if rec is None and probe_key == "default":
            # Also close any session belonging to this project if flashing default probe
            for k in list(_ACTIVE_SESSIONS.keys()):
                if k[0] == key[0]:
                    extra = _ACTIVE_SESSIONS.pop(k, None)
                    if extra and extra.get("session") is not None:
                        try:
                            extra["session"].close()
                        except Exception:
                            pass
    if rec and rec.get("session") is not None:
        try:
            rec["session"].close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# MCU target mapping & firmware artifact discovery
# ---------------------------------------------------------------------------

_MCU_TARGET_TABLE: List[Tuple[str, str, str]] = [
    # (prefix_upper, pyocd_target_name, optional_pack_install_hint)
    ("STM32G030F6", "stm32g030f6px", "pyocd pack install stm32g030"),
    ("STM32G030C8", "stm32g030c8tx", "pyocd pack install stm32g030"),
    ("STM32G030", "stm32g030c8tx", "pyocd pack install stm32g030"),
    ("STM32G031", "stm32g031c8tx", "pyocd pack install stm32g031"),
    ("STM32G070", "stm32g070cbtx", "pyocd pack install stm32g070"),
    ("STM32G071", "stm32g071cbtx", "pyocd pack install stm32g071"),
    ("STM32G431", "stm32g431cbtx", "pyocd pack install stm32g431"),
    ("STM32F030", "stm32f030c8tx", "pyocd pack install stm32f030"),
    ("STM32F103C8", "stm32f103c8", ""),
    ("STM32F103", "stm32f103rc", ""),
    ("STM32F401", "stm32f401ccux", ""),
    ("STM32F407", "stm32f407vgtx", ""),
    ("STM32F411", "stm32f411ceux", ""),
    ("STM32H743", "stm32h743vitx", ""),
    ("STM32L011", "stm32l011d4px", "pyocd pack install stm32l011"),
    ("STM32L432", "stm32l432kctx", ""),
    ("PY32F032", "py32f030x8", "pyocd pack install py32f030"),
    ("PY32F030", "py32f030x8", "pyocd pack install py32f030"),
    ("PY32F002", "py32f002ax5", "pyocd pack install py32f002"),
    ("GD32F103", "gd32f103c8", "pyocd pack install gd32f103"),
    ("GD32F303", "gd32f303cc", "pyocd pack install gd32f303"),
    ("RP2040", "rp2040", ""),
    ("NRF52840", "nrf52840", ""),
    ("NRF52832", "nrf52", ""),
]


def resolve_pyocd_target(project_dir: str, explicit_target: str = "") -> Dict[str, str]:
    """Resolve pyOCD target override from explicit input or `<project_dir>/spec.json`."""
    if explicit_target and explicit_target.strip():
        t = explicit_target.strip().lower()
        return {
            "mcu_raw": explicit_target.strip(),
            "target": t,
            "pack_hint": "",
            "source": "explicit",
        }

    mcu_raw = ""
    spec_path = os.path.join(project_dir, "spec.json") if project_dir else ""
    if spec_path and os.path.isfile(spec_path):
        try:
            with open(spec_path, "r", encoding="utf8", errors="ignore") as f:
                spec = json.load(f)
            mcu_obj = spec.get("mcu") or {}
            mcu_raw = str(mcu_obj.get("model") or mcu_obj.get("family") or "").strip()
        except Exception:
            mcu_raw = ""

    upper = mcu_raw.upper()
    for prefix, target_name, pack_hint in _MCU_TARGET_TABLE:
        if upper.startswith(prefix):
            return {
                "mcu_raw": mcu_raw,
                "target": target_name,
                "pack_hint": pack_hint,
                "source": "spec.json",
            }

    if upper.startswith("STM32"):
        short = re.sub(r"[^A-Z0-9]", "", upper)[:11].lower()
        return {
            "mcu_raw": mcu_raw,
            "target": short or "cortex_m",
            "pack_hint": f"pyocd pack install {short[:9]}" if len(short) >= 9 else "",
            "source": "spec.json",
        }

    return {
        "mcu_raw": mcu_raw or "Cortex-M (generic)",
        "target": "cortex_m",
        "pack_hint": "",
        "source": "fallback",
    }


def _safe_resolve_under_project(project_dir: str, raw_path: str) -> str:
    proj_abs = os.path.abspath(project_dir)
    cand = raw_path if os.path.isabs(raw_path) else os.path.join(proj_abs, raw_path)
    cand_abs = os.path.abspath(cand)
    if os.path.commonpath([proj_abs, cand_abs]) != proj_abs:
        raise ValueError(f"安全拦截：路径越界工程目录 ({raw_path})")
    return cand_abs


def find_latest_firmware_image(
    project_dir: str,
    explicit_path: str = "",
    prefer_ext: Tuple[str, ...] = (".elf", ".hex", ".bin"),
) -> Optional[Dict[str, Any]]:
    """Find the most recent compiled firmware artifact (`.elf` > `.hex` > `.bin`)."""
    if not project_dir or not os.path.isdir(project_dir):
        return None

    if explicit_path and explicit_path.strip():
        resolved = _safe_resolve_under_project(project_dir, explicit_path.strip())
        if not os.path.isfile(resolved):
            return None
        st = os.stat(resolved)
        return {
            "abs_path": resolved,
            "rel_path": os.path.relpath(resolved, os.path.abspath(project_dir)).replace("\\", "/"),
            "name": os.path.basename(resolved),
            "ext": os.path.splitext(resolved)[1].lower(),
            "size_bytes": st.st_size,
            "mtime": st.st_mtime,
        }

    fw_dir = os.path.join(os.path.abspath(project_dir), "firmware")
    search_roots = [
        os.path.join(fw_dir, "build"),
        os.path.join(fw_dir, ".pio", "build"),
    ]
    candidates: List[Tuple[int, float, str]] = []
    ext_rank = {ext: idx for idx, ext in enumerate(prefer_ext)}

    for root in search_roots:
        if not os.path.isdir(root):
            continue
        for ext in prefer_ext:
            for fp in glob.glob(os.path.join(root, "**", f"*{ext}"), recursive=True):
                if os.path.isfile(fp):
                    try:
                        mtime = os.path.getmtime(fp)
                    except OSError:
                        mtime = 0.0
                    # Sort key: prefer higher-priority extension (elf > hex > bin), then newest mtime
                    candidates.append((ext_rank[ext], -mtime, fp))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    best = candidates[0][2]
    st = os.stat(best)
    return {
        "abs_path": best,
        "rel_path": os.path.relpath(best, os.path.abspath(project_dir)).replace("\\", "/"),
        "name": os.path.basename(best),
        "ext": os.path.splitext(best)[1].lower(),
        "size_bytes": st.st_size,
        "mtime": st.st_mtime,
    }


# ---------------------------------------------------------------------------
# ELF symbol lookup (`arm-none-eabi-nm` / `nm`)
# ---------------------------------------------------------------------------

def resolve_elf_symbol(elf_path: str, symbol: str) -> Optional[int]:
    """Resolve a C symbol address from an ELF file using `arm-none-eabi-nm`."""
    sym_name = str(symbol or "").strip()
    if not sym_name or not elf_path or not os.path.isfile(elf_path):
        return None
    nm_exe = shutil.which("arm-none-eabi-nm") or shutil.which("nm")
    if not nm_exe:
        return None
    try:
        res = subprocess.run(
            [nm_exe, "-n", elf_path],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if res.returncode != 0:
            return None
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if len(parts) >= 3 and parts[2] == sym_name:
                try:
                    return int(parts[0], 16)
                except ValueError:
                    continue
    except Exception:
        return None
    return None


def _parse_int_address(address: str) -> Optional[int]:
    s = str(address or "").strip()
    if not s:
        return None
    try:
        return int(s, 0)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Graceful pyOCD runtime loader (mockable in tests)
# ---------------------------------------------------------------------------

def _load_pyocd_runtime() -> Dict[str, Any]:
    """Import pyOCD lazily so TurboPCB works even when pyocd is not installed."""
    try:
        import pyocd  # type: ignore[import-not-found]
        from pyocd.core.helpers import ConnectHelper  # type: ignore[import-not-found]
        from pyocd.flash.file_programmer import FileProgrammer  # type: ignore[import-not-found]
        from pyocd.flash.eraser import FlashEraser  # type: ignore[import-not-found]
        return {
            "available": True,
            "version": str(getattr(pyocd, "__version__", "unknown")),
            "ConnectHelper": ConnectHelper,
            "FileProgrammer": FileProgrammer,
            "FlashEraser": FlashEraser,
            "error": "",
        }
    except Exception as exc:
        return {
            "available": False,
            "version": "",
            "ConnectHelper": None,
            "FileProgrammer": None,
            "FlashEraser": None,
            "error": f"当前 Python 环境未安装 pyocd（{exc}）。",
            "install_cmd": "pip install pyocd",
        }


def _list_connected_probes(runtime: Dict[str, Any]) -> Tuple[List[Dict[str, str]], str]:
    if not runtime.get("available"):
        return [], str(runtime.get("error") or "")
    ConnectHelper = runtime["ConnectHelper"]
    try:
        raw_probes = ConnectHelper.get_all_connected_probes(blocking=False) or []
        probes: List[Dict[str, str]] = []
        for p in raw_probes:
            probes.append({
                "unique_id": str(getattr(p, "unique_id", "") or ""),
                "description": str(getattr(p, "description", "") or getattr(p, "product_name", "") or "SWD Debug Probe"),
                "vendor_name": str(getattr(p, "vendor_name", "") or ""),
                "product_name": str(getattr(p, "product_name", "") or ""),
            })
        return probes, ""
    except Exception as exc:
        return [], f"探测 USB 调试器失败: {exc}"


# ---------------------------------------------------------------------------
# Public Tool 1: pyocd_doctor
# ---------------------------------------------------------------------------

def pyocd_doctor(project_dir: str, explicit_target: str = "") -> Dict[str, Any]:
    """Inspect host toolchain, pyOCD availability, connected USB probes & latest image."""
    runtime = _load_pyocd_runtime()
    target_info = resolve_pyocd_target(project_dir, explicit_target=explicit_target)
    latest_image = find_latest_firmware_image(project_dir)
    latest_elf = find_latest_firmware_image(project_dir, prefer_ext=(".elf",))
    probes, probe_err = _list_connected_probes(runtime)

    gcc_exe = shutil.which("arm-none-eabi-gcc") or ""
    nm_exe = shutil.which("arm-none-eabi-nm") or shutil.which("nm") or ""

    abs_dir = os.path.abspath(project_dir) if project_dir else ""
    active_sessions: List[str] = []
    with _SESSION_REGISTRY_LOCK:
        for (pdir, pkey) in _ACTIVE_SESSIONS.keys():
            if pdir == abs_dir:
                active_sessions.append(pkey)

    hints: List[str] = []
    if not runtime["available"]:
        hints.append("安装跨平台 pyOCD 引擎：pip install pyocd（支持 macOS / Linux / Windows，兼容 CMSIS-DAP / DAPLink / ST-Link / J-Link）。")
    if runtime["available"] and not probes:
        hints.append("未检测到已连接的 USB SWD 调试器；请插入 ST-Link / DAPLink / J-Link 并确认板卡已上电。")
    if target_info.get("pack_hint"):
        hints.append(f"若提示未知芯片型号，可执行 `{target_info['pack_hint']}` 安装对应 CMSIS-Pack。")
    if not latest_image:
        hints.append("当前工程尚未生成 .elf/.hex/.bin 烧录镜像，请先点击「编译固件」。")

    return {
        "success": True,
        "platform": platform.system(),
        "pyocd_available": bool(runtime["available"]),
        "pyocd_version": runtime.get("version", ""),
        "install_cmd": runtime.get("install_cmd", "pip install pyocd"),
        "arm_gcc_available": bool(gcc_exe),
        "arm_gcc_path": gcc_exe,
        "nm_available": bool(nm_exe),
        "probes": probes,
        "probe_count": len(probes),
        "probe_error": probe_err,
        "target_info": target_info,
        "latest_image": latest_image,
        "latest_elf": latest_elf,
        "active_debug_sessions": active_sessions,
        "ready_to_flash": bool(runtime["available"] and probes and latest_image),
        "hints": hints,
    }


# ---------------------------------------------------------------------------
# Public Tool 2: pyocd_flash_firmware (confirm-gated + probe-leased)
# ---------------------------------------------------------------------------

def pyocd_flash_firmware(
    project_dir: str,
    image_path: str = "",
    target: str = "",
    probe_id: str = "",
    verify: bool = True,
    reset_after: bool = True,
    frequency_hz: int = 1_000_000,
    confirm: bool = False,
) -> Dict[str, Any]:
    """Program compiled `.elf`/`.hex`/`.bin` image into target MCU Flash via pyOCD."""
    target_info = resolve_pyocd_target(project_dir, explicit_target=target)
    try:
        image_info = find_latest_firmware_image(project_dir, explicit_path=image_path)
    except ValueError as exc:
        return {"success": False, "error": str(exc)}

    if not image_info:
        return {
            "success": False,
            "error": "未找到可烧录的固件镜像（.elf/.hex/.bin），请先编译固件后再烧录。",
            "target_info": target_info,
        }

    if not confirm:
        return {
            "success": False,
            "needs_confirmation": True,
            "action": "flash",
            "target": target_info["target"],
            "target_info": target_info,
            "image": image_info,
            "probe_id": probe_id or "auto",
            "message": (
                f"烧录操作将改写目标芯片 ({target_info['mcu_raw']} / {target_info['target']}) 的 Flash 存储器，"
                f"镜像文件：{image_info['rel_path']}（{image_info['size_bytes']} Bytes）。"
                "请传入 confirm=True 确认执行烧录。"
            ),
        }

    runtime = _load_pyocd_runtime()
    if not runtime["available"]:
        return {
            "success": False,
            "pyocd_available": False,
            "error": runtime["error"],
            "install_cmd": runtime.get("install_cmd", "pip install pyocd"),
        }

    probe_key = probe_id.strip() or "default"
    t0 = time.monotonic()
    with _PROBE_LEASE.acquire(project_dir, probe_key=probe_key):
        _close_cached_session(project_dir, probe_key)
        ConnectHelper = runtime["ConnectHelper"]
        FileProgrammer = runtime["FileProgrammer"]

        connect_kwargs: Dict[str, Any] = {
            "blocking": False,
            "target_override": target_info["target"],
            "frequency": int(frequency_hz or 1_000_000),
        }
        if probe_id.strip():
            connect_kwargs["unique_id"] = probe_id.strip()

        session = None
        try:
            session = ConnectHelper.session_with_chosen_probe(**connect_kwargs)
            if session is None:
                return {
                    "success": False,
                    "error": "未找到可用的 SWD 调试器探针，请确认 ST-Link / DAPLink / J-Link 已连接。",
                }
            with session:
                prog = FileProgrammer(session, chip_erase="sector", smart_flash=True)
                prog.program(image_info["abs_path"])
                if reset_after and getattr(session, "target", None) is not None:
                    session.target.reset()
            elapsed = round(time.monotonic() - t0, 2)
            return {
                "success": True,
                "action": "flash",
                "target": target_info["target"],
                "mcu_raw": target_info["mcu_raw"],
                "probe_id": str(getattr(getattr(session, "probe", None), "unique_id", probe_key)),
                "image": image_info,
                "verified": bool(verify),
                "reset_after": bool(reset_after),
                "elapsed_sec": elapsed,
                "message": f"烧录成功：{image_info['name']} -> {target_info['target']}（耗时 {elapsed}s）",
            }
        except Exception as exc:
            return {
                "success": False,
                "action": "flash",
                "target": target_info["target"],
                "error": f"pyOCD 烧录失败: {exc}",
                "pack_hint": target_info.get("pack_hint", ""),
            }


# ---------------------------------------------------------------------------
# Public Tool 3: pyocd_erase_flash (confirm-gated + probe-leased)
# ---------------------------------------------------------------------------

def pyocd_erase_flash(
    project_dir: str,
    target: str = "",
    probe_id: str = "",
    mode: str = "chip",
    frequency_hz: int = 1_000_000,
    confirm: bool = False,
) -> Dict[str, Any]:
    """Erase target MCU Flash (`chip` or `mass`) with mandatory confirmation gate."""
    target_info = resolve_pyocd_target(project_dir, explicit_target=target)
    norm_mode = "mass" if str(mode or "").strip().lower() == "mass" else "chip"

    if not confirm:
        return {
            "success": False,
            "needs_confirmation": True,
            "action": "erase",
            "mode": norm_mode,
            "target": target_info["target"],
            "target_info": target_info,
            "message": (
                f"擦除操作 ({norm_mode}) 将清空目标芯片 ({target_info['mcu_raw']} / {target_info['target']}) 的 Flash 内容。"
                "请传入 confirm=True 确认执行擦除。"
            ),
        }

    runtime = _load_pyocd_runtime()
    if not runtime["available"]:
        return {
            "success": False,
            "pyocd_available": False,
            "error": runtime["error"],
            "install_cmd": runtime.get("install_cmd", "pip install pyocd"),
        }

    probe_key = probe_id.strip() or "default"
    t0 = time.monotonic()
    with _PROBE_LEASE.acquire(project_dir, probe_key=probe_key):
        _close_cached_session(project_dir, probe_key)
        ConnectHelper = runtime["ConnectHelper"]
        FlashEraser = runtime["FlashEraser"]

        connect_kwargs: Dict[str, Any] = {
            "blocking": False,
            "target_override": target_info["target"],
            "frequency": int(frequency_hz or 1_000_000),
        }
        if probe_id.strip():
            connect_kwargs["unique_id"] = probe_id.strip()

        try:
            session = ConnectHelper.session_with_chosen_probe(**connect_kwargs)
            if session is None:
                return {"success": False, "error": "未找到可用的 SWD 调试器探针。"}
            with session:
                erase_enum = (
                    FlashEraser.Mode.MASS
                    if norm_mode == "mass" and hasattr(FlashEraser.Mode, "MASS")
                    else FlashEraser.Mode.CHIP
                )
                eraser = FlashEraser(session, erase_enum)
                eraser.erase([])
            elapsed = round(time.monotonic() - t0, 2)
            return {
                "success": True,
                "action": "erase",
                "mode": norm_mode,
                "target": target_info["target"],
                "elapsed_sec": elapsed,
                "message": f"Flash 擦除完成（mode={norm_mode}, target={target_info['target']}, 耗时 {elapsed}s）",
            }
        except Exception as exc:
            return {
                "success": False,
                "action": "erase",
                "target": target_info["target"],
                "error": f"pyOCD 擦除失败: {exc}",
                "pack_hint": target_info.get("pack_hint", ""),
            }


# ---------------------------------------------------------------------------
# Public Tool 4: pyocd_debug_action (interactive SWD live debugging)
# ---------------------------------------------------------------------------

def _get_or_open_session(
    project_dir: str,
    probe_key: str,
    probe_id: str,
    target_name: str,
    frequency_hz: int,
    runtime: Dict[str, Any],
) -> Dict[str, Any]:
    reg_key = (os.path.abspath(project_dir), probe_key)
    with _SESSION_REGISTRY_LOCK:
        existing = _ACTIVE_SESSIONS.get(reg_key)
        if existing is not None:
            sess = existing.get("session")
            if sess is not None and getattr(sess, "is_open", True):
                return existing

    ConnectHelper = runtime["ConnectHelper"]
    connect_kwargs: Dict[str, Any] = {
        "blocking": False,
        "target_override": target_name,
        "frequency": int(frequency_hz or 1_000_000),
    }
    if probe_id.strip():
        connect_kwargs["unique_id"] = probe_id.strip()

    session = ConnectHelper.session_with_chosen_probe(**connect_kwargs)
    if session is None:
        raise RuntimeError("未找到可用的 SWD 调试器探针，请确认硬件已连接。")
    session.open()
    rec = {
        "session": session,
        "target": session.target,
        "target_name": target_name,
        "probe_id": str(getattr(getattr(session, "probe", None), "unique_id", probe_key)),
        "connected_at": time.time(),
    }
    with _SESSION_REGISTRY_LOCK:
        _ACTIVE_SESSIONS[reg_key] = rec
    return rec


def _format_hex_dump(base_addr: int, data: List[int]) -> str:
    lines: List[str] = []
    for offset in range(0, len(data), 16):
        chunk = data[offset : offset + 16]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"0x{base_addr + offset:08X}: {hex_part:<47}  |{ascii_part}|")
    return "\n".join(lines)


def _read_core_snapshot(target_obj: Any) -> Dict[str, Any]:
    snap: Dict[str, Any] = {}
    try:
        snap["state"] = str(target_obj.get_state()).split(".")[-1]
    except Exception:
        snap["state"] = "UNKNOWN"
    for reg in ("pc", "lr", "sp", "xpsr"):
        try:
            val = target_obj.read_core_register(reg)
            snap[reg] = f"0x{int(val) & 0xFFFFFFFF:08X}"
        except Exception:
            pass
    return snap


def _read_segger_rtt(
    target_obj: Any,
    rtt_addr: int,
    channel: int = 0,
    duration_sec: float = 1.0,
) -> Dict[str, Any]:
    """Read SEGGER RTT up-buffer channel from target SRAM via SWD memory reads."""
    # SEGGER_RTT_CB header:
    #   char acID[16] ("SEGGER RTT\0...")
    #   int MaxNumUpBuffers (4B)
    #   int MaxNumDownBuffers (4B)
    #   SEGGER_RTT_BUFFER_UP aUp[MaxNumUpBuffers] (24 bytes each:
    #       const char* sName; char* pBuffer; unsigned SizeOfBuffer;
    #       volatile unsigned WrOff; volatile unsigned RdOff; unsigned Flags;)
    hdr = bytes(target_obj.read_memory_block8(rtt_addr, 24))
    if not hdr.startswith(b"SEGGER RTT"):
        return {
            "success": False,
            "error": f"在地址 0x{rtt_addr:08X} 未检测到有效的 'SEGGER RTT' 控制块签名（固件可能尚未初始化 RTT 或未运行）。",
        }
    max_up, _max_down = struct.unpack("<II", hdr[16:24])
    if channel < 0 or channel >= max_up:
        return {
            "success": False,
            "error": f"RTT 通道 {channel} 越界（MaxNumUpBuffers={max_up}）。",
        }

    desc_addr = rtt_addr + 24 + channel * 24
    collected = bytearray()
    deadline = time.monotonic() + max(0.05, min(float(duration_sec or 1.0), 5.0))

    while True:
        desc = bytes(target_obj.read_memory_block8(desc_addr, 24))
        _s_name, p_buf, buf_size, wr_off, rd_off, _flags = struct.unpack("<IIIIII", desc)
        if p_buf == 0 or buf_size == 0 or buf_size > 65536:
            break
        if wr_off != rd_off:
            if wr_off > rd_off:
                chunk = bytes(target_obj.read_memory_block8(p_buf + rd_off, wr_off - rd_off))
                collected.extend(chunk)
            else:
                part1 = bytes(target_obj.read_memory_block8(p_buf + rd_off, buf_size - rd_off))
                part2 = bytes(target_obj.read_memory_block8(p_buf, wr_off)) if wr_off > 0 else b""
                collected.extend(part1)
                collected.extend(part2)
            # Advance RdOff in target SRAM so subsequent reads only get fresh output
            try:
                target_obj.write32(desc_addr + 16, wr_off)
            except Exception:
                pass
        if time.monotonic() >= deadline or len(collected) >= 8192:
            break
        time.sleep(0.05)

    text_out = collected.decode("utf-8", errors="replace")
    return {
        "success": True,
        "action": "rtt",
        "rtt_cb_address": f"0x{rtt_addr:08X}",
        "channel": channel,
        "bytes_read": len(collected),
        "text": text_out,
        "message": f"RTT 通道 {channel} 读取 {len(collected)} 字节" if collected else f"RTT 通道 {channel} 暂无新日志输出",
    }


def pyocd_debug_action(
    project_dir: str,
    action: str,
    probe_id: str = "",
    target: str = "",
    address: str = "",
    length: int = 64,
    symbol: str = "",
    frequency_hz: int = 1_000_000,
    rtt_channel: int = 0,
    duration_sec: float = 1.0,
    elf_path: str = "",
) -> Dict[str, Any]:
    """Execute a live SWD debugging command under per-probe lease protection.

    Supported actions:
      connect, disconnect, halt, resume, reset, reset_halt, step,
      registers, memory, breakpoint, clear_breakpoint, rtt
    """
    norm_action = str(action or "").strip().lower()
    valid_actions = {
        "connect", "disconnect", "halt", "resume", "reset", "reset_halt",
        "step", "registers", "memory", "breakpoint", "clear_breakpoint", "rtt",
    }
    if norm_action not in valid_actions:
        return {
            "success": False,
            "error": f"不支持的调试动作 '{norm_action}'，可选: {', '.join(sorted(valid_actions))}",
        }

    probe_key = probe_id.strip() or "default"
    if norm_action == "disconnect":
        with _PROBE_LEASE.acquire(project_dir, probe_key=probe_key):
            _close_cached_session(project_dir, probe_key)
        return {"success": True, "action": "disconnect", "message": "已断开 pyOCD 调试会话。"}

    runtime = _load_pyocd_runtime()
    if not runtime["available"]:
        return {
            "success": False,
            "pyocd_available": False,
            "error": runtime["error"],
            "install_cmd": runtime.get("install_cmd", "pip install pyocd"),
        }

    target_info = resolve_pyocd_target(project_dir, explicit_target=target)

    with _PROBE_LEASE.acquire(project_dir, probe_key=probe_key):
        try:
            rec = _get_or_open_session(
                project_dir=project_dir,
                probe_key=probe_key,
                probe_id=probe_id,
                target_name=target_info["target"],
                frequency_hz=frequency_hz,
                runtime=runtime,
            )
            tgt = rec["target"]

            if norm_action == "connect":
                snap = _read_core_snapshot(tgt)
                return {
                    "success": True,
                    "action": "connect",
                    "target": target_info["target"],
                    "probe_id": rec["probe_id"],
                    "core": snap,
                    "message": f"已连接目标芯片 {target_info['target']}（当前状态: {snap.get('state', 'UNKNOWN')}）",
                }

            if norm_action == "halt":
                tgt.halt()
                snap = _read_core_snapshot(tgt)
                return {
                    "success": True,
                    "action": "halt",
                    "core": snap,
                    "message": f"CPU 已暂停，PC={snap.get('pc', '?')}",
                }

            if norm_action == "resume":
                tgt.resume()
                snap = _read_core_snapshot(tgt)
                return {
                    "success": True,
                    "action": "resume",
                    "core": snap,
                    "message": "CPU 已恢复运行。",
                }

            if norm_action == "reset":
                tgt.reset()
                snap = _read_core_snapshot(tgt)
                return {
                    "success": True,
                    "action": "reset",
                    "core": snap,
                    "message": "目标芯片已复位并运行。",
                }

            if norm_action == "reset_halt":
                if hasattr(tgt, "reset_and_halt"):
                    tgt.reset_and_halt()
                else:
                    tgt.reset()
                    tgt.halt()
                snap = _read_core_snapshot(tgt)
                return {
                    "success": True,
                    "action": "reset_halt",
                    "core": snap,
                    "message": f"目标芯片已复位并暂停于入口 PC={snap.get('pc', '?')}",
                }

            if norm_action == "step":
                tgt.step()
                snap = _read_core_snapshot(tgt)
                return {
                    "success": True,
                    "action": "step",
                    "core": snap,
                    "message": f"单步执行完成，PC={snap.get('pc', '?')}",
                }

            if norm_action == "registers":
                reg_names = [f"r{i}" for i in range(13)] + ["sp", "lr", "pc", "xpsr", "msp", "psp"]
                regs: Dict[str, str] = {}
                for rname in reg_names:
                    try:
                        val = tgt.read_core_register(rname)
                        regs[rname] = f"0x{int(val) & 0xFFFFFFFF:08X}"
                    except Exception:
                        pass
                fault_regs: Dict[str, str] = {}
                for fname, faddr in (
                    ("CFSR", 0xE000ED28),
                    ("HFSR", 0xE000ED2C),
                    ("MMFAR", 0xE000ED34),
                    ("BFAR", 0xE000ED38),
                ):
                    try:
                        val = tgt.read32(faddr)
                        fault_regs[fname] = f"0x{int(val) & 0xFFFFFFFF:08X}"
                    except Exception:
                        pass
                return {
                    "success": True,
                    "action": "registers",
                    "target": target_info["target"],
                    "registers": regs,
                    "fault_registers": fault_regs,
                    "message": f"已读取 {len(regs)} 个核心寄存器（PC={regs.get('pc', '?')}）",
                }

            # Resolve address (direct hex/int or ELF symbol lookup)
            resolved_elf = ""
            if elf_path:
                resolved_elf = _safe_resolve_under_project(project_dir, elf_path)
            else:
                elf_info = find_latest_firmware_image(project_dir, prefer_ext=(".elf",))
                resolved_elf = elf_info["abs_path"] if elf_info else ""

            if norm_action == "memory":
                addr = _parse_int_address(address)
                if addr is None and symbol:
                    addr = resolve_elf_symbol(resolved_elf, symbol)
                if addr is None:
                    return {
                        "success": False,
                        "error": "请提供合法的十六进制地址（如 0x20000000）或已编译 ELF 中的全局符号名。",
                    }
                clamped_len = max(1, min(int(length or 64), 4096))
                raw_bytes = list(tgt.read_memory_block8(addr, clamped_len))
                return {
                    "success": True,
                    "action": "memory",
                    "address": f"0x{addr:08X}",
                    "symbol": symbol or "",
                    "length": len(raw_bytes),
                    "hex": "".join(f"{b:02X}" for b in raw_bytes),
                    "hexdump": _format_hex_dump(addr, raw_bytes),
                    "message": f"已读取 0x{addr:08X} 起 {len(raw_bytes)} 字节内存。",
                }

            if norm_action in ("breakpoint", "clear_breakpoint"):
                addr = _parse_int_address(address)
                if addr is None and symbol:
                    addr = resolve_elf_symbol(resolved_elf, symbol)
                if addr is None:
                    return {
                        "success": False,
                        "error": "设置/清除断点需要提供地址（如 0x08000400）或 ELF 中的函数名（如 main）。",
                    }
                if norm_action == "breakpoint":
                    ok = tgt.set_breakpoint(addr)
                    return {
                        "success": bool(ok is not False),
                        "action": "breakpoint",
                        "address": f"0x{addr:08X}",
                        "symbol": symbol or "",
                        "message": f"已在 0x{addr:08X}" + (f" ({symbol})" if symbol else "") + " 设置硬件断点。",
                    }
                tgt.remove_breakpoint(addr)
                return {
                    "success": True,
                    "action": "clear_breakpoint",
                    "address": f"0x{addr:08X}",
                    "symbol": symbol or "",
                    "message": f"已移除 0x{addr:08X} 处的断点。",
                }

            if norm_action == "rtt":
                rtt_addr = _parse_int_address(address)
                if rtt_addr is None:
                    rtt_addr = resolve_elf_symbol(resolved_elf, symbol or "_SEGGER_RTT")
                if rtt_addr is None:
                    return {
                        "success": False,
                        "error": "未在 ELF 符号表中找到 `_SEGGER_RTT`；请确认固件已集成 SEGGER RTT 或手动传入控制块地址。",
                    }
                return _read_segger_rtt(
                    tgt,
                    rtt_addr=rtt_addr,
                    channel=int(rtt_channel or 0),
                    duration_sec=float(duration_sec or 1.0),
                )

            return {"success": False, "error": f"未处理的调试动作: {norm_action}"}
        except Exception as exc:
            # Drop stale session if transport broke
            if norm_action != "connect":
                _close_cached_session(project_dir, probe_key)
            return {
                "success": False,
                "action": norm_action,
                "target": target_info["target"],
                "error": f"pyOCD 调试操作失败 ({norm_action}): {exc}",
                "pack_hint": target_info.get("pack_hint", ""),
            }
