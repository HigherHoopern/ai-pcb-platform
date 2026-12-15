"""Professional Virgil. The graph owns stage selection, approvals and evidence; the CLI edits a stage copy."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from core import pro_verification as verify
from core.copilot_run_control import checkpoint, controlled_node
from core.pro_cli import execute_stage
from core.pro_contract import (
    atomic_write,
    contract,
    digest,
    file_hash,
    impact,
    install_contract,
    json_bytes,
    read_json,
    validate,
)
from core.pro_eda_profile import (
    classify_layout_delta,
    is_kicad,
    stage_hardware_hashes,
    stage_task_directive,
    stage_toolchain_and_skills_guide,
)
from core.stackup_engine import get_stackup_template

TITLES = {
    "requirements": "需求与板级接口",
    "schematic": "原理图",
    "layout": "板框与关键布局",
    "pcb": "布线与制造检查",
    "firmware": "嵌入式 C 固件",
    "delivery": "联调与交付",
}
TASKS = {
    "requirements": "整理功能、接口、供电、尺寸、可检验的验收条件和待决项，阅读项目资料，指出矛盾。仅编写接口草案。",
    "schematic": "按模块完成原理图及 hardware/schematic_ir.json。列出器件 designator、package、pins(焊盘号到网络)。关键 IC 和外围设计依据写入 hardware/schematic_ir.json 中的 datasheet_refs 对象，按器件位号列出手册名、页码和用途。",
    "layout": "仅完成板框、连接器、关键器件布局。说明摆放理由和坐标。禁止布线。指出需要人工审图的区域。",
    "pcb": "在已确认布局上布线、铺铜。处理报告指出的具体网络；需要移动器件时先提出布局变更。说明每条适用规范的板上证据与偏差。",
    "firmware": "使用 firmware/Drivers/bsp_pinout.h 和 pinout.json。依次完成板级初始化、外设驱动和业务状态机，真实访问外设。写 firmware/driver_tests.json，按网络名列 normal、timeout、fault 验证方法。区分测试计划和实测结果。",
}
SCHEMA = (
    "项目根目录 spec.json 和 pinout.json 是两个工作台唯一接口定义。spec 包含 peripherals、power、mechanical"
    "（width_mm,height_mm,layers[限1/2/4/6],可选thickness_mm,stackup_code,outer_copper_oz,inner_copper_oz）、"
    "mcu、board_interfaces（非MCU核心芯片与接插件关键引脚/额定电流/手册页码，可选）、acceptance 和 open_questions。"
    "pinout 是数组，每行包含 pin,net_name,function,mcu_ref,pad,datasheet（手册与页码）,bus_address,interrupt_polarity,active_level。"
    "不适用的电气属性写 N/A。无 MCU 的板卡设置 no_programmable_mcu=true 并将接口登记于 spec.board_interfaces。"
    "spec.design_rules 给出以毫米计的 signal_trace_mm、clearance_mm、via_drill_mm、via_size_mm、power_trace_mm（高速差分可选 diff_90_pair_mm/diff_100_pair_mm）。"
    "影响引脚、用料或时钟的变更先单独改这一份草案并说明影响。"
)
IGNORE = {
    ".git",
    ".virgil-pro",
    "build",
    ".pio",
    "__pycache__",
    "node_modules",
    "out",
    "diagrams_cache",
}
INPUT_DIRS = ("hardware", "firmware", "docs", "references", "uploads", "datasheets")


def state_file(root):
    return root / ".virgil-pro/workflow.json"


def load(root):
    return read_json(state_file(root), {"reports": {}, "revision": "", "pending": None})


def save(root, st):
    delivery = st["reports"].get("delivery", {})
    manifest = root / "hardware/out/pro-release.json"
    if delivery.get("status") == "过期" and manifest.is_file():
        previous = read_json(manifest)
        if previous.get("status") != "过期":
            atomic_write(manifest, json_bytes({**previous, "status": "过期"}))
    atomic_write(state_file(root), json_bytes(st))


@contextmanager
def exclusive(root):
    folder = state_file(root).parent
    folder.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(folder / "lock.sqlite", timeout=0.25)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise ValueError("另一个工作台正在处理此项目，请稍后继续") from exc
        st = load(root)
        if st.get("installing"):
            finish_install(root, st)
        yield st
    finally:
        conn.close()


def finish_install(root, st):
    value = st["installing"]
    install_contract(root, value)
    st.update(confirmed=value, revision=digest(value), pending=None, installing=None)
    for report in st["reports"].values():
        report["status"] = "过期"
    save(root, st)


def files(root, directory):
    for folder, dirs, names in os.walk(root / directory):
        base = Path(folder)
        dirs[:] = [d for d in dirs if d not in IGNORE and not (base / d).is_symlink()]
        for name in sorted(names):
            p = base / name
            if (
                not p.is_symlink()
                and p.is_file()
                and not name.startswith(".")
                and not name.endswith((".lck", "-backups.zip"))
            ):
                yield p


def signature(root, stage, mode):
    if stage == "layout":
        try:
            return verify.layout_signature(verify.board(root, mode)[1])
        except (ValueError, OSError, KeyError, IndexError):
            return ""
    if stage == "delivery":
        return digest([signature(root, "pcb", mode), signature(root, "firmware", mode)])
    if stage == "firmware":
        hashes = {
            str(p.relative_to(root)): file_hash(p) for p in files(root, "firmware")
        }
        hashes["@schematic"] = signature(root, "schematic", mode)
        return digest(hashes)
    return digest(stage_hardware_hashes(root, files(root, "hardware"), stage, mode))


def artifact_hashes(root, stage, evidence):
    if stage == "firmware":
        return {evidence["elf"]: evidence["sha256"]}
    if stage == "delivery":
        fw = evidence["firmware"]
        return {
            **evidence["manufacturing"],
            **({fw["elf"]: fw["sha256"]} if fw else {}),
        }
    return {}


def refresh(root, st, mode):
    current = digest(contract(root))
    for stage in ("schematic", "layout", "pcb", "firmware", "delivery"):
        r = st["reports"].get(stage)
        if not r or r["status"] != "通过":
            continue
        prereqs = {
            "layout": ["schematic"],
            "pcb": ["schematic", "layout"],
            "firmware": ["schematic"],
            "delivery": ["pcb"]
            + (
                []
                if (st.get("confirmed") or {})
                .get("spec", {})
                .get("no_programmable_mcu")
                else ["firmware"]
            ),
        }
        cur_sig = signature(root, stage, mode)
        allow_passive_eco_hold = False
        if (
            stage == "layout"
            and cur_sig != r["source"]
            and st["reports"].get("pcb", {}).get("status") != "通过"
            and isinstance((r.get("evidence") or {}).get("layout_snapshot"), dict)
        ):
            try:
                _, cur_geom = verify.board(root, mode)
                allow_passive_eco_hold = classify_layout_delta(
                    r["evidence"]["layout_snapshot"], cur_geom
                )["allowed"]
            except Exception:
                allow_passive_eco_hold = False
        if (
            (
                stage in ("layout", "pcb", "delivery")
                and r.get("book_revision") != verify.book_revision()
            )
            or r["revision"] != current
            or r["eda"] != mode
            or (cur_sig != r["source"] and not allow_passive_eco_hold)
            or any(
                st["reports"].get(k, {}).get("status") != "通过"
                for k in prereqs.get(stage, [])
            )
            or any(
                not (root / k).is_file() or file_hash(root / k) != h
                for k, h in artifact_hashes(root, stage, r["evidence"]).items()
            )
        ):
            r["status"] = "过期"


def next_stage(st, module):
    def ok(s):
        return st["reports"].get(s, {}).get("status") == "通过"

    if not st["revision"]:
        return "requirements"
    if not ok("schematic"):
        return "schematic"
    firmware = not st["confirmed"]["spec"].get("no_programmable_mcu")
    if module == "firmware" and firmware and not ok("firmware"):
        return "firmware"
    for stage in ("layout", "pcb"):
        if not ok(stage):
            return stage
    if firmware and not ok("firmware"):
        return "firmware"
    return "delivery"


def status_text(root, st):
    lines = [f"板级接口版本 {st['revision'][:12] or '待确认'}"]
    if st.get("confirmed") and digest(contract(root)) != st["revision"]:
        lines.append("项目接口已改动，等待重新确认。")
    for key, title in TITLES.items():
        if key == "requirements":
            continue
        r = st["reports"].get(key, {})
        lines.append(
            title
            + " · "
            + r.get("status", "未检查")
            + (" · " + r["reason"] if r.get("reason") else "")
        )
    release = st["reports"].get("delivery", {})
    if release.get("status") == "通过":
        ev = release["evidence"]
        results = [
            r
            for r in st.get("physical_records", [])
            if r["interface_revision"] == st["revision"]
            and r["board_sha256"] == ev["board_sha256"]
            and r["elf_sha256"] == ev["firmware"].get("sha256")
        ]
        lines.append(
            "实板人工记录 · "
            + ("、".join(r["serial"] + " " + r["result"] for r in results) or "未验证")
        )
    return "\n".join(lines)


def pending(root, username):
    p = load(root).get("pending")
    return (
        {"thread_id": p["id"], "proposal": p["proposal"]}
        if p and p["user"] == username
        else None
    )


def review_snapshot(root, st, stage, mode):
    index = st.get("book_reviews", {}).get(stage, {})
    if index.get("scope") != [st["revision"], mode, verify.book_revision()]:
        return {}, {}
    key = index.get("latest", "")
    if not re.fullmatch("[0-9a-f]{64}", key):
        return {}, {}
    return index, read_json(
        state_file(root).parent / "book-reviews" / (key + ".json"), {}
    )


def archive_review(root, st, stage, mode, evidence):
    rows = evidence.get("book_findings", [])
    if not rows:
        return
    index, previous = review_snapshot(root, st, stage, mode)
    snapshot = {
        "board": evidence["board_sha256"],
        "stage": stage,
        "findings": rows,
        "scope": [st["revision"], mode, verify.book_revision()],
    }
    key = digest(snapshot)
    folder = state_file(root).parent / "book-reviews"
    if key == index.get("latest"):
        prev_key = index.get("previous")
        previous = read_json(folder / (prev_key + ".json"), {}) if prev_key else {}
    else:
        atomic_write(folder / (key + ".json"), json_bytes(snapshot))
        st.setdefault("book_reviews", {})[stage] = {
            "scope": snapshot["scope"],
            "latest": key,
            "previous": index.get("latest"),
        }
    prior = {r["title"]: r for r in previous.get("findings", [])}
    for r in rows:
        earlier = prior.get(r["title"])
        if earlier and (earlier["status"], earlier["text"]) != (r["status"], r["text"]):
            r["previous"] = {"status": earlier["status"], "text": earlier["text"]}


def propose(root, st, stage, value, summary, username, mode, evidence=None):
    mech = value["spec"].get("mechanical") or {}
    mcu = value["spec"].get("mcu") or {}
    layers = mech.get("layers")
    stack_tpl = (
        get_stackup_template(int(layers), str(mech.get("stackup_code") or ""))
        if isinstance(layers, int) and layers in (1, 2, 4, 6)
        else {}
    )
    has_eco = bool((evidence or {}).get("layout_adjustments"))
    board_ifaces = value["spec"].get("board_interfaces") or []
    proposal = {
        "title": "确认" + TITLES[stage],
        "summary": summary,
        "mcu_model": mcu.get("model")
        or ("纯硬件板 (无 MCU)" if value["spec"].get("no_programmable_mcu") else None),
        "mcu_package": mcu.get("package"),
        "layers": layers,
        "width_mm": mech.get("width_mm"),
        "height_mm": mech.get("height_mm"),
        "thickness_mm": mech.get("thickness_mm") or stack_tpl.get("thickness_mm", 1.6),
        "stackup_code": mech.get("stackup_code") or stack_tpl.get("code"),
        "pinout_count": len(value["pinout"]) + len(board_ifaces),
        "approval_label": (
            "确认布线与阻容微调" if (stage == "pcb" and has_eco) else "确认" + TITLES[stage]
        ),
        "pro_review": True,
        "book_findings": (evidence or {}).get("book_findings", []),
    }
    p = {
        "id": uuid.uuid4().hex,
        "stage": stage,
        "user": username,
        "eda": mode,
        "proposal": proposal,
        "value": value,
        "baseline": digest(contract(root)),
        "book_revision": verify.book_revision() if stage in ("layout", "pcb") else None,
        "source": signature(root, stage, mode) if stage != "requirements" else "",
        "evidence": evidence or {},
        "board_at_review": signature(root, "pcb", mode) if stage == "layout" else "",
    }
    st["pending"] = p
    save(root, st)
    return {
        "type": "approval_required",
        "thread_id": p["id"],
        "proposal": proposal,
        "success": True,
    }


STAGE_META_FILE = ".virgil-stage-meta.json"
EXPLICIT_READONLY_RE = re.compile(
    r"(暂时不要修改|不要修改|别修改|别改|不要改|不要动文件|只读|仅分析|只讨论|仅讨论)"
)
QUESTION_ONLY_RE = re.compile(r"(请解释|为什么|为何|如何理解|怎么理解)")
ACTION_EDIT_RE = re.compile(
    r"(修改|修复|重布|重画|重做|调整|优化|解决|补齐|更新|移动|更换|生成|处理|修正|删除|添加|增加|改一下|帮我改|请改)"
)
LAYOUT_ROUTE_CTX_RE = re.compile(
    r"(走线|布线|铺铜|覆铜|扇出|过孔|丝印|等长|线宽|线距|净距|摆位|摆放|坐标)"
)
REQ_CHANGE_RE = re.compile(
    r"(?:改|换|调整|更新|变更|重定).{0,18}(?:引脚分配|引脚映射|引脚定义|引脚|选型|主控|时钟树|时钟源|时钟频率|片选|接口定义|接口表|需求)"
    r"|(?:引脚分配|引脚映射|片选|主控选型|接口定义|需求|P[A-K]\d{1,2}).{0,24}(?:改到|改为|换成|换到|变更|更换|调整为|改|换)",
    re.IGNORECASE,
)


def stage_inputs(root, work):
    for name in ("spec.json", "pinout.json"):
        if (root / name).is_file():
            shutil.copyfile(root / name, work / name)
    for folder in INPUT_DIRS:
        for src in files(root, folder):
            dst = work / src.relative_to(root)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)


def staging_dir(root: Path, stage: str) -> Path:
    return state_file(root).parent / "staging" / stage


def cleanup_stage_sessions(work: Path, mode: str) -> None:
    if is_kicad(mode) or not work.exists():
        return
    from core.jlc_eda_cli import close_lceda_sessions_under

    close_lceda_sessions_under(str(work))


def _staging_respects_upstream_locks(work: Path, root: Path, stage: str, mode: str) -> bool:
    if stage in ("layout", "pcb") and signature(work, "schematic", mode) != signature(
        root, "schematic", mode
    ):
        return False
    if stage == "pcb" and signature(work, "layout", mode) != signature(
        root, "layout", mode
    ):
        return False
    return True


def prepare_stage_workspace(
    root: Path, stage: str, mode: str, before_contract: str, before_source: str
) -> tuple[Path, bool]:
    work = staging_dir(root, stage)
    cleanup_stage_sessions(work, mode)
    meta_path = work / STAGE_META_FILE
    meta = read_json(meta_path, {}) if work.is_dir() else {}
    resumable = (
        work.is_dir()
        and meta.get("status") == "interrupted"
        and meta.get("eda") == mode
        and meta.get("baseline_contract") == before_contract
        and meta.get("baseline_source") == before_source
        and _staging_respects_upstream_locks(work, root, stage, mode)
    )
    if resumable:
        for name in ("spec.json", "pinout.json"):
            if (root / name).is_file():
                shutil.copyfile(root / name, work / name)
        for folder in ("docs", "references", "uploads", "datasheets"):
            for src in files(root, folder):
                dst = work / src.relative_to(root)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
    else:
        if work.is_dir() and meta.get("status") == "interrupted":
            archive_rejected_workspace(
                root, work, stage, "主工程基线已变更或包含越界修改，归档上次中断副本"
            )
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        stage_inputs(root, work)
    atomic_write(
        meta_path,
        json_bytes(
            {
                "status": "running",
                "eda": mode,
                "baseline_contract": before_contract,
                "baseline_source": before_source,
                "updated_at": time.time(),
            }
        ),
    )
    return work, resumable


def mark_stage_interrupted(work: Path, error_text: str) -> None:
    if not work.is_dir():
        return
    meta_path = work / STAGE_META_FILE
    prev = read_json(meta_path, {}) or {}
    atomic_write(
        meta_path,
        json_bytes(
            {
                **prev,
                "status": "interrupted",
                "error": str(error_text)[:500],
                "updated_at": time.time(),
            }
        ),
    )


def archive_rejected_workspace(root: Path, work: Path, stage: str, reason: str) -> Path:
    rejected = state_file(root).parent / "staging" / f"{stage}-rejected"
    cleanup_stage_sessions(work, "jlc")
    cleanup_stage_sessions(rejected, "jlc")
    shutil.rmtree(rejected, ignore_errors=True)
    if work.is_dir():
        meta_path = work / STAGE_META_FILE
        prev = read_json(meta_path, {}) or {}
        atomic_write(
            meta_path,
            json_bytes(
                {
                    **prev,
                    "status": "rejected",
                    "reason": str(reason)[:500],
                    "updated_at": time.time(),
                }
            ),
        )
        rejected.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(work), str(rejected))
    return rejected


def sync_stage_edits(work, root, stage):
    folder = "firmware" if stage == "firmware" else "hardware"
    protected = "firmware/Drivers/bsp_pinout.h"
    work_rel_paths = set()
    for p in files(work, folder):
        relative = p.relative_to(work)
        if relative.as_posix() == protected:
            continue
        dst = root / relative
        if dst.resolve() != dst:
            continue
        work_rel_paths.add(relative)
        if dst.is_file() and file_hash(dst) == file_hash(p):
            continue
        atomic_write(dst, p.read_bytes())

    removed_parents = set()
    for existing in list(files(root, folder)):
        relative = existing.relative_to(root)
        if relative.as_posix() == protected or relative in work_rel_paths:
            continue
        if existing.resolve() != existing:
            continue
        existing.unlink(missing_ok=True)
        removed_parents.add(existing.parent)

    top = (root / folder).resolve()
    for parent in sorted(removed_parents, key=lambda p: len(p.parts), reverse=True):
        cur = parent
        while cur.exists() and cur.resolve() != top and top in cur.resolve().parents:
            try:
                cur.rmdir()
            except OSError:
                break
            cur = cur.parent


copy_edits = sync_stage_edits


def brief(work, stage, mode, message, st, *, resumed=False):
    from core.design_spec_engine import (
        format_design_spec_for_prompt,
        lookup_design_spec,
    )
    from core.virgil_custom.engineering_lessons import select_relevant_lessons

    value = contract(work)
    text = json.dumps(value, ensure_ascii=False) + " " + message
    bits = [
        f"维吉尔专业版，本次只承担{TITLES[stage]}。目标 EDA={mode}。在当前项目副本内工作。",
        stage_task_directive(stage, mode) or TASKS.get(stage, ""),
        stage_toolchain_and_skills_guide(stage, mode),
        SCHEMA,
        "对尚未提供的条件明确提问。不要假造测试、手册或页码。",
        message,
    ]
    if resumed:
        bits.append(
            "断点续跑提示：本阶段上次执行中断，当前工作副本已保留上次未完成的中间文件，请先检查已有进度并在此基础上继续完成，无需从零重做。"
        )
    prev = st["reports"].get(stage, {})
    if prev.get("reason"):
        bits.append("上次检查：" + prev["reason"])
    if stage in ("schematic", "layout", "pcb"):
        bits.append(
            format_design_spec_for_prompt(
                text,
                project_dir=str(work),
                stage={"layout": "placement", "pcb": "routing"}.get(stage, stage),
            )
        )
        lessons = select_relevant_lessons(text)
        bits.extend(
            "项目经验（需核实适用边界） " + l["id"] + " " + l["rule_summary"]
            for l in lessons
        )
        if stage in ("layout", "pcb"):
            ir = read_json(work / "hardware/schematic_ir.json", {})
            ctx = (text + json.dumps(ir, ensure_ascii=False)).lower()
            for pattern, pages in (
                (r"晶振|xtal|crystal|oscillator|\b[xy]1\b", [8]),
                (r"buck|降压|dcdc|dc-dc|开关电源", [44, 45, 46]),
                (r"type[ _-]?c|usb[ _-]?c", [63, 64, 193]),
            ):
                if re.search(pattern, ctx):
                    if 64 in pages:
                        from core.pcb_book_rules import type_c_prompt
                        bits.append(type_c_prompt())
                    for page in pages:
                        result = lookup_design_spec(
                            page_no=page, include_diagrams=True
                        )["results"][0]
                        for pic in result["rendered_diagrams"]:
                            target = work / "references" / f"design-spec-p{page}.png"
                            target.parent.mkdir(exist_ok=True)
                            shutil.copyfile(pic["image_path"], target)
                        bits.append(f"设计规范 p.{page} · {result['excerpt']}")
    return "\n".join(bits)


class Turn(TypedDict, total=False):
    stage: str
    outcome: dict
    reply: str


def _classify_free_chat_stage(st: dict, module: str, message: str) -> str:
    if EXPLICIT_READONLY_RE.search(message) or (
        QUESTION_ONLY_RE.search(message) and not ACTION_EDIT_RE.search(message)
    ):
        return "consult"

    def ok(s: str) -> bool:
        return st["reports"].get(s, {}).get("status") == "通过"

    stage = next_stage(st, module)
    if not st["revision"]:
        return stage

    has_firmware = not (st.get("confirmed") or {}).get("spec", {}).get(
        "no_programmable_mcu"
    )
    if not LAYOUT_ROUTE_CTX_RE.search(message) and REQ_CHANGE_RE.search(message):
        return "requirements"
    if re.search(r"(?:修改|调整|重做|重画|更换|修复|优化|更新).{0,12}原理图", message):
        return "schematic"
    if ok("schematic") and re.search(
        r"(?:调整|修改|移动|重新|重做|优化).{0,12}(?:布局|板框|器件位置|摆位|摆放)",
        message,
    ):
        return "layout"
    if ok("schematic") and ok("layout") and re.search(
        r"(?:调整|修改|修复|优化|重布|重新|重做|清理|处理).{0,16}(?:布线|走线|铺铜|覆铜|过孔|丝印|DRC|未连接|飞线|等长)",
        message,
        re.IGNORECASE,
    ):
        return "pcb"
    if ok("schematic") and has_firmware and (
        re.search(
            r"(?:修改|调整|修复|优化|重写|更新|重构).{0,16}(?:固件|驱动|代码|程序|状态机|寄存器|中断)",
            message,
        )
        or (
            module == "firmware"
            and stage == "delivery"
            and ACTION_EDIT_RE.search(message)
            and not re.search(r"(?:交付|导出|制造包|gerber|bom|发布)", message, re.IGNORECASE)
        )
    ):
        return "firmware"
    return stage


def run_graph(
    root, st, module, message, username, role, mode, forced_stage="", draft=None
):
    from core.copilot_engine import get_copilot_history
    from core.model_router import get_tier_model_config

    def plan(_):
        refresh(root, st, mode)
        save(root, st)
        if st.get("pending"):
            p = pending(root, username)
            if not p:
                raise ValueError("此项目有其他用户的待审提案")
            return {"outcome": {"type": "approval_required", **p}}
        if message.strip().startswith("记录实板测试"):
            release = st["reports"].get("delivery", {})
            if release.get("status") != "通过":
                raise ValueError("需先完成当前版本的联调交付，再关联实板记录")
            parts = [
                x.strip()
                for x in message.removeprefix("记录实板测试").strip().split("｜", 3)
            ]
            if len(parts) != 4 or not all(parts) or parts[2] not in ("通过", "失败"):
                raise ValueError(
                    "格式：记录实板测试 板卡序列号｜烧录信息｜通过或失败｜测试步骤与实测值"
                )
            record = {
                "operator": username,
                "time": time.time(),
                "serial": parts[0],
                "flash": parts[1],
                "result": parts[2],
                "observations": parts[3],
                "interface_revision": st["revision"],
                "board_sha256": release["evidence"]["board_sha256"],
                "elf_sha256": release["evidence"]["firmware"].get("sha256"),
            }
            st.setdefault("physical_records", []).append(record)
            save(root, st)
            atomic_write(
                root / "hardware/out/pro-board-tests.json",
                json_bytes(st["physical_records"]),
            )
            return {
                "outcome": {
                    "type": "done",
                    "success": True,
                    "reply": f"已登记 {username} 的实板测试记录：{parts[0]} · {parts[2]}",
                }
            }
        if message.strip().rstrip("？?。") in (
            "状态",
            "进度",
            "当前进度",
            "设计完了吗",
            "查看项目状态",
            "目前设计完了吗",
            "现在设计完了吗",
        ):
            return {
                "outcome": {
                    "type": "done",
                    "success": True,
                    "reply": status_text(root, st),
                }
            }
        v = contract(root)
        if st.get("revision") and digest(v) != st["revision"] and not forced_stage:
            validate(v)
            return {
                "outcome": propose(
                    root,
                    st,
                    "requirements",
                    v,
                    "\n".join(impact(st["confirmed"], v, root)),
                    username,
                    mode,
                )
            }
        if forced_stage:
            return {"stage": forced_stage}
        return {"stage": _classify_free_chat_stage(st, module, message)}

    def execute(state):
        stage = state["stage"]
        writer = get_stream_writer()
        if stage == "consult":
            with tempfile.TemporaryDirectory(prefix="virgil-consult-") as tmp:
                consult_work = Path(tmp)
                stage_inputs(root, consult_work)
                try:
                    reply = execute_stage(
                        consult_work,
                        root,
                        "只读分析当前项目，回答用户的问题。\n" + message,
                        message,
                        module,
                        username,
                        role,
                        get_tier_model_config("pro"),
                        writer,
                    )
                finally:
                    cleanup_stage_sessions(consult_work, mode)
            return {"outcome": {"type": "done", "success": True, "reply": reply}}
        writer({"type": "phase", "label": TITLES[stage]})
        if stage == "delivery":
            return {}
        before = signature(root, stage, mode)
        before_contract = digest(contract(root))
        work, resumed = prepare_stage_workspace(
            root, stage, mode, before_contract, before
        )
        if draft and stage == "requirements" and not resumed:
            for k in ("spec", "pinout"):
                atomic_write(work / (k + ".json"), json_bytes(draft[k]))
        prompt = brief(work, stage, mode, message, st, resumed=resumed)
        if stage in ("layout", "pcb"):
            _, last = review_snapshot(root, st, stage, mode)
            if last:
                dest = work / "references" / "last-board-review.json"
                atomic_write(dest, json_bytes(last))
                prompt += "\n上次同阶段审图证据见 references/last-board-review.json。按位号和网络逐项修复，再由维吉尔复测。"
        history = get_copilot_history(str(root)).get(module, [])
        prompt += "\n近期项目对话：\n" + "\n".join(
            str(x.get("content") or "")[:1800] for x in history[-5:]
        )
        try:
            reply = execute_stage(
                work,
                root,
                prompt,
                message,
                module,
                username,
                role,
                get_tier_model_config("pro"),
                writer,
            )
            checkpoint()
        except BaseException as exc:
            mark_stage_interrupted(work, str(exc))
            raise
        finally:
            cleanup_stage_sessions(work, mode)
        if (
            digest(contract(root)) != before_contract
            or signature(root, stage, mode) != before
        ):
            archive_rejected_workspace(root, work, stage, "工作期间主项目已被并发修改")
            raise ValueError("工作期间项目已被修改，请基于最新文件重试")
        v = contract(work)
        if stage == "requirements" or digest(v) != st["revision"]:
            try:
                validate(v)
            except (TypeError, ValueError) as exc:
                st["draft"] = v
                save(root, st)
                shutil.rmtree(work, ignore_errors=True)
                return {
                    "outcome": {
                        "type": "done",
                        "success": True,
                        "reply": f"{reply}\n\n需求待补充 · {exc}",
                    }
                }
            changes = impact(st.get("confirmed", {}), v, root)
            if stage == "requirements" and not changes and st.get("confirmed"):
                shutil.rmtree(work, ignore_errors=True)
                return {
                    "outcome": {
                        "type": "done",
                        "success": True,
                        "reply": reply or "接口表无变更",
                    }
                }
            summary = (
                reply
                + "\n"
                + "\n".join(changes)
                + "\n验收条件："
                + str(v["spec"]["acceptance"])
            )
            shutil.rmtree(work, ignore_errors=True)
            return {
                "outcome": propose(
                    root, st, "requirements", v, summary, username, mode
                )
            }
        if stage == "schematic":
            for pcb in list((work / "hardware").rglob("*.kicad_pcb")) + list(
                (work / "hardware").rglob("*.epcb2")
            ):
                original = root / pcb.relative_to(work)
                if original.is_file() and file_hash(pcb) == file_hash(original):
                    continue
                # Native EDA creates an empty PCB document alongside the first schematic.
                parser = (
                    verify._extract_epcb2_geometry
                    if pcb.suffix == ".epcb2"
                    else verify._extract_kicad_geometry
                )
                geom = parser(str(pcb))
                if original.exists() or any(
                    geom.get(k)
                    for k in (
                        "outline",
                        "components",
                        "tracks",
                        "vias",
                        "pour_nets",
                    )
                ):
                    archive_rejected_workspace(
                        root, work, stage, "原理图尚待确认，本阶段的 PCB 修改未应用"
                    )
                    raise ValueError("原理图尚待确认，本阶段的 PCB 修改未应用")
        # A later stage cannot silently change an approved schematic or layout.
        if stage in ("layout", "pcb") and signature(
            work, "schematic", mode
        ) != signature(root, "schematic", mode):
            archive_rejected_workspace(
                root, work, stage, "本次修改涉及已确认原理图"
            )
            return {
                "outcome": {
                    "type": "done",
                    "success": True,
                    "reply": "本次修改涉及已确认原理图，请先发起原理图变更。",
                }
            }
        if stage == "pcb" and signature(work, "layout", mode) != (
            st["reports"].get("layout", {}).get("evidence", {}).get("layout")
            or signature(root, "layout", mode)
        ):
            base_snap = (
                st["reports"]
                .get("layout", {})
                .get("evidence", {})
                .get("layout_snapshot")
            )
            if not base_snap:
                try:
                    base_snap = verify._layout_snapshot(verify.board(root, mode)[1])
                except ValueError:
                    base_snap = None
            new_geom = verify.board(work, mode)[1]
            delta = (
                classify_layout_delta(base_snap, new_geom)
                if base_snap
                else {"allowed": False, "reason": "缺少已确认布局快照"}
            )
            if not delta["allowed"]:
                archive_rejected_workspace(
                    root, work, stage, "布线修复涉及布局移动：" + delta["reason"]
                )
                raise ValueError(
                    f"布线修复涉及布局移动（{delta['reason']}），请先发送“调整布局”并确认新位置"
                )
            # Backup pre-nudge PCB so cancelling the joint proposal restores the frozen layout.
            try:
                orig_pcb, orig_g = verify.board(root, mode)
                if verify.layout_signature(orig_g) == (
                    st["reports"].get("layout", {}).get("evidence", {}).get("layout")
                ):
                    bkp_dir = state_file(root).parent / "approved-layout-backup"
                    shutil.rmtree(bkp_dir, ignore_errors=True)
                    bkp_file = bkp_dir / orig_pcb.relative_to(root)
                    bkp_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(orig_pcb, bkp_file)
            except Exception:
                pass
        if stage == "layout":
            old = None
            try:
                old = verify.board(root, mode)[1]
            except ValueError:
                pass
            new = verify.board(work, mode)[1]
            has_pours = bool(new.get("pour_nets")) and (
                not old or new.get("pour_nets") != old.get("pour_nets")
            )
            new_tracks = new.get("tracks") or []
            added_long_tracks = bool(new_tracks) and (
                not old or new_tracks != old.get("tracks")
            ) and any(
                (
                    float(t["length_mm"])
                    if "length_mm" in t
                    else ((float(t["x2_mm"]) - float(t["x1_mm"])) ** 2 + (float(t["y2_mm"]) - float(t["y1_mm"])) ** 2) ** 0.5
                )
                > 2.5
                for t in new_tracks
            )
            if has_pours or added_long_tracks:
                archive_rejected_workspace(
                    root, work, stage, "布局确认前新增了走线"
                )
                raise ValueError("布局确认前新增了走线，本次结果未应用")
        sync_stage_edits(work, root, stage)
        shutil.rmtree(work, ignore_errors=True)
        return {"reply": reply}

    def check(state):
        stage = state["stage"]
        value = st["confirmed"]
        inputs_before = signature(root, stage, mode)
        contract_before = digest(value)
        get_stream_writer()(
            {"type": "phase", "label": "维吉尔复查 · " + TITLES[stage]}
        )
        reply = state.get("reply", "")
        layout_ev = st["reports"].get("layout", {}).get("evidence", {})
        try:
            if stage == "schematic":
                evidence = verify.schematic(root, mode, value)
            elif stage == "layout":
                evidence = verify.verify_layout(root, mode, value)
            elif stage == "pcb":
                evidence = verify.verify_board(
                    root,
                    mode,
                    value,
                    layout_ev.get("layout", ""),
                    layout_ev.get("layout_snapshot"),
                )
            elif stage == "firmware":
                evidence = verify.firmware(root, value)
            else:
                evidence = verify.release(
                    root,
                    mode,
                    value,
                    layout_ev.get("layout", ""),
                    layout_ev.get("layout_snapshot"),
                )
        except (
            ValueError,
            OSError,
            KeyError,
            RuntimeError,
            subprocess.SubprocessError,
        ) as exc:
            st["reports"][stage] = {
                "status": "未通过",
                "revision": st["revision"],
                "reason": str(exc),
            }
            save(root, st)
            return {
                "outcome": {
                    "type": "done",
                    "success": True,
                    "reply": TITLES[stage] + "验收未通过 · " + str(exc),
                    "verification_passed": False,
                }
            }
        if (
            signature(root, stage, mode) != inputs_before
            or digest(contract(root)) != contract_before
        ):
            raise ValueError("验收执行期间输入已改变，请重新运行本阶段")
        if stage in ("layout", "pcb"):
            archive_review(root, st, stage, mode, evidence)
        if stage in ("schematic", "layout", "pcb"):
            if stage == "layout":
                summary = _format_layout_proposal_summary(reply, evidence)
            elif stage == "pcb":
                eco_lines = evidence.get("layout_adjustments") or []
                eco_header = (
                    f"\n【联合审批：含 {len(eco_lines)} 处受控阻容微调（≤2.5mm），确认后同步更新布局基线】"
                    if eco_lines
                    else ""
                )
                extra_reviews = [
                    t
                    for t in (evidence.get("review") or [])
                    if t
                    not in {
                        r["text"] for r in evidence.get("book_findings", [])
                    }
                ]
                summary = (
                    reply
                    + eco_header
                    + "\nDRC、未连线和网表一致性检查通过。请核对板上实测结果与预览后确认。"
                    + ("\n" + "\n".join(extra_reviews) if extra_reviews else "")
                )
            else:
                warn_lines = evidence.get("review_warnings") or []
                warn_block = (
                    "\n待关注项：\n" + "\n".join(f"- {w}" for w in warn_lines[:8])
                    if warn_lines
                    else ""
                )
                summary = (
                    reply
                    + f"\n原生 ERC：0 个错误、{evidence['erc_warnings']} 个警告。已核对 {evidence['ir_pads']} 个焊盘网络。"
                    + warn_block
                )
            return {
                "outcome": propose(
                    root, st, stage, value, summary, username, mode, evidence
                )
            }
        st["reports"][stage] = report(root, st, stage, mode, evidence)
        if stage == "delivery":
            atomic_write(
                root / "hardware/out/pro-release.json", json_bytes(evidence)
            )
        save(root, st)
        reply = _format_stage_completion_markdown(stage, evidence)
        return {
            "outcome": {
                "type": "done",
                "success": True,
                "reply": reply,
                "verified_stage": stage,
            }
        }

    g = StateGraph(Turn)
    for name, node in (("plan", plan), ("execute", execute), ("verify", check)):
        g.add_node(name, controlled_node(node))
    g.add_edge(START, "plan")
    g.add_conditional_edges(
        "plan", lambda s: END if s.get("outcome") else "execute"
    )
    g.add_conditional_edges(
        "execute", lambda s: END if s.get("outcome") else "verify"
    )
    g.add_edge("verify", END)
    for kind, data in g.compile().stream({}, stream_mode=["custom", "updates"]):
        if kind == "custom":
            yield data
        else:
            for change in data.values():
                if change and change.get("outcome"):
                    yield change["outcome"]


def _format_layout_proposal_summary(reply: str, evidence: dict) -> str:
    positions = evidence.get("positions") or []
    bsize = evidence.get("board_size_mm") or []
    lcnt = evidence.get("layer_count")
    header_bits = []
    if len(bsize) == 2:
        header_bits.append(f"实测板框 {bsize[0]:.2f}×{bsize[1]:.2f} mm")
    if lcnt:
        header_bits.append(f"{lcnt} 层")
    header_bits.append(f"已摆器件 {len(positions)} 颗")
    if len(positions) <= 18:
        shown = positions
        tail = ""
    else:
        key_rows = [
            row
            for row in positions
            if re.match(r"^(?:U|IC|J|P|CN|USB|Y|X|L|F|Q|SW)\d*", str(row[0]), re.I)
        ]
        shown = (key_rows or positions)[:18]
        tail = f"（其余 {len(positions) - len(shown)} 颗外围器件完整坐标见 hardware/out/pro-layout-positions.json）"
    pos_text = "、".join(
        f"{ref} ({x:.2f}, {y:.2f}) mm 层 {layer}" for ref, x, y, layer in shown
    )
    return f"{reply}\n实测布局（{' · '.join(header_bits)}）：{pos_text}{tail}"


def _format_stage_completion_markdown(stage: str, evidence: dict) -> str:
    if stage == "firmware":
        return (
            f"### {TITLES[stage]}验收通过\n"
            f"- **构建产物**：`{evidence.get('elf', '')}`（SHA-256: `{str(evidence.get('sha256', ''))[:16]}`）\n"
            f"- **构建方式**：{evidence.get('build', '干净目录编译链接通过')}\n"
            f"- **驱动测试计划**：已覆盖 {evidence.get('driver_test_plans', 0)} 条接口网络（正常 / 超时 / 故障）\n"
            f"- **实板状态**：{evidence.get('physical_tests', '实板未验证')}"
        )
    if stage == "delivery":
        fw = evidence.get("firmware") or {}
        fw_line = (
            f"`{fw.get('elf')}`（SHA-256: `{str(fw.get('sha256', ''))[:16]}`）"
            if fw.get("elf")
            else "纯硬件板（无可编程 MCU）"
        )
        mfg = evidence.get("manufacturing") or {}
        mfg_lines = "\n".join(
            f"  - `{rel}`（SHA-256: `{str(h)[:16]}`）"
            for rel, h in sorted(mfg.items())
        ) or "  - （已通过制造核验）"
        return (
            f"### {TITLES[stage]}复核通过\n"
            f"- **接口契约版本**：`{str(evidence.get('interface_revision', ''))[:12]}`\n"
            f"- **主板几何哈希**：`{str(evidence.get('board_sha256', ''))[:16]}`\n"
            f"- **固件构建产物**：{fw_line}\n"
            f"- **生产制造与贴片交付包**：\n{mfg_lines}\n"
            f"- **实板验证状态**：{evidence.get('physical_tests', '实板未验证')}\n\n"
            "可登记实板测量：`记录实板测试 板卡序列号｜烧录信息｜通过或失败｜测试步骤与实测值`"
        )
    return TITLES[stage] + " · " + json.dumps(evidence, ensure_ascii=False)


def report(root, st, stage, mode, evidence):
    return {
        "book_revision":verify.book_revision() if stage in ("layout","pcb","delivery") else None,
        "status": "通过",
        "revision": st["revision"],
        "eda": mode,
        "source": signature(root, stage, mode),
        "evidence": evidence,
    }


def reset_pro_session_state(
    project_dir, *, module: str = "all", full_reset: bool = False
) -> None:
    """Synchronize .virgil-pro state when chat sessions are archived/cleared."""
    if not project_dir or not os.path.isdir(project_dir):
        return
    root = Path(project_dir).resolve()
    pro_dir = state_file(root).parent
    if not pro_dir.is_dir():
        return
    staging = pro_dir / "staging"
    if staging.is_dir():
        cleanup_stage_sessions(staging, "jlc")
        shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(pro_dir / "approved-layout-backup", ignore_errors=True)
    if full_reset and module in ("pcb", "all"):
        state_file(root).unlink(missing_ok=True)
        shutil.rmtree(pro_dir / "book-reviews", ignore_errors=True)
        return
    if not state_file(root).is_file():
        return
    try:
        with exclusive(root) as st:
            st["pending"] = None
            st["draft"] = None
            st["installing"] = None
            if full_reset and module == "firmware":
                st.get("reports", {}).pop("firmware", None)
                st.get("reports", {}).pop("delivery", None)
            save(root, st)
    except Exception:
        pass


def on_workspace_rollback(project_dir, eda_mode: str = "") -> None:
    """Reconcile .virgil-pro staging & stage reports after a workspace snapshot rollback."""
    if not project_dir or not os.path.isdir(project_dir):
        return
    root = Path(project_dir).resolve()
    pro_dir = state_file(root).parent
    if not pro_dir.is_dir():
        return
    staging = pro_dir / "staging"
    if staging.is_dir():
        cleanup_stage_sessions(staging, "jlc")
        shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(pro_dir / "approved-layout-backup", ignore_errors=True)
    if not state_file(root).is_file():
        return
    try:
        if not eda_mode:
            from core.jlc_eda_cli import get_project_eda_engine

            eda_mode = get_project_eda_engine(str(root))
        with exclusive(root) as st:
            refresh(root, st, eda_mode)
            p = st.get("pending")
            if isinstance(p, dict):
                p_stage = p.get("stage", "")
                if p.get("baseline") != digest(contract(root)) or (
                    p_stage
                    and p_stage != "requirements"
                    and p.get("source") != signature(root, p_stage, eda_mode)
                ):
                    st["pending"] = None
            save(root, st)
    except Exception:
        pass


def _record_stream_trace_event(
    event: dict,
    tool_trace: list,
    trace_by_id: dict,
    cli_logs: list,
) -> None:
    etype = event.get("type")
    if etype == "cli_log" and event.get("line"):
        if len(cli_logs) < 260:
            cli_logs.append(str(event["line"]))
    elif etype == "tool_start":
        cid = str(event.get("call_id") or f"pro_{len(tool_trace)}")
        rec = {
            "call_id": cid,
            "tool": str(event.get("tool") or "tool"),
            "label": str(event.get("label") or event.get("tool") or "调用工具"),
            "status": "running",
            "summary": "",
        }
        if isinstance(event.get("detail"), str) and event["detail"]:
            rec["detail"] = event["detail"]
        tool_trace.append(rec)
        trace_by_id[cid] = rec
    elif etype == "tool_end":
        cid = str(event.get("call_id") or "")
        rec = trace_by_id.get(cid)
        if rec is not None:
            rec["status"] = "error" if event.get("ok") is False else "done"
            if event.get("summary"):
                rec["summary"] = str(event["summary"])
            if event.get("output"):
                rec["output"] = str(event["output"])


def stream_pro(
    project_dir,
    message,
    username,
    role,
    eda_mode,
    module="pcb",
    active_file_path="",
    decision=None,
):
    from core.billing_engine import PlanUpgradeRequiredError, QuotaExceededError
    from core.copilot_engine import (
        _capture_workspace_snapshot,
        _save_copilot_history,
        _save_snapshot_and_build_diff,
        get_copilot_history,
    )

    root = Path(project_dir).resolve()
    snap_before = _capture_workspace_snapshot(str(root)) if root.is_dir() else {}
    tool_trace: list[dict] = []
    trace_by_id: dict[str, dict] = {}
    cli_logs: list[str] = []
    try:
        with exclusive(root) as st:
            stage, draft = "", st.get("draft")
            if decision is not None:
                p = st.get("pending")
                if not p or p["id"] != decision["thread_id"] or p["user"] != username:
                    raise ValueError("提案已处理或已更新，请刷新审批卡片")
                stage = p["stage"]
                refresh(root, st, eda_mode)
                deps = {"layout": ["schematic"], "pcb": ["schematic", "layout"]}
                if (
                    (stage in ("layout","pcb") and p.get("book_revision")!=verify.book_revision())
                    or p["eda"] != eda_mode
                    or p["baseline"] != digest(contract(root))
                    or (
                        stage != "requirements"
                        and p["source"] != signature(root, stage, eda_mode)
                    )
                    or (
                        stage == "layout"
                        and p.get("board_at_review") != signature(root, "pcb", eda_mode)
                    )
                    or any(
                        st["reports"].get(k, {}).get("status") != "通过"
                        for k in deps.get(stage, [])
                    )
                ):
                    st["pending"] = None
                    save(root, st)
                    raise ValueError("审批期间设计已变更，旧提案已过期，请重新检查")
                if decision["approved"] and not decision["cancelled"]:
                    if stage == "requirements":
                        validate(p["value"])
                        st.update(installing=p["value"], draft=None)
                        save(root, st)
                        finish_install(root, st)
                    else:
                        if stage == "pcb" and (p.get("evidence") or {}).get(
                            "updated_layout"
                        ):
                            lay_rep = st["reports"].get("layout")
                            if isinstance(lay_rep, dict):
                                lay_rep["source"] = p["evidence"]["updated_layout"]
                                lay_rep["status"] = "通过"
                                lay_ev = lay_rep.setdefault("evidence", {})
                                lay_ev["layout"] = p["evidence"]["updated_layout"]
                                if p["evidence"].get("updated_layout_snapshot"):
                                    lay_ev["layout_snapshot"] = p["evidence"][
                                        "updated_layout_snapshot"
                                    ]
                        bkp_dir = state_file(root).parent / "approved-layout-backup"
                        shutil.rmtree(bkp_dir, ignore_errors=True)
                        st["reports"][stage] = report(
                            root, st, stage, eda_mode, p["evidence"]
                        )
                        st["reports"][stage]["reviewed_by"] = username
                        st["pending"] = None
                        save(root, st)
                    yield {
                        "type": "phase",
                        "label": f"{TITLES[stage]}已确认 · 接口版本 {st['revision'][:12]}",
                    }
                    message = f"继续完成{TITLES[next_stage(st, module)]}。"
                    stage, draft, result = "", None, None
                elif decision["cancelled"]:
                    if stage == "pcb" and (p.get("evidence") or {}).get(
                        "updated_layout"
                    ):
                        bkp_dir = state_file(root).parent / "approved-layout-backup"
                        if bkp_dir.is_dir():
                            for bkp_f in files(bkp_dir, "hardware"):
                                dst_f = root / bkp_f.relative_to(bkp_dir)
                                atomic_write(dst_f, bkp_f.read_bytes())
                        shutil.rmtree(bkp_dir, ignore_errors=True)
                    st.update(pending=None, draft=None)
                    save(root, st)
                    result = {
                        "type": "done",
                        "success": True,
                        "reply": "已取消本次提案。",
                    }
                else:
                    draft = p["value"]
                    st.update(pending=None, draft=draft)
                    save(root, st)
                    result = None
            else:
                result = None
            if not message.strip() and not decision:
                raise ValueError("请输入指令")
            if decision is None or (
                not decision["approved"] and not decision["cancelled"]
            ):
                hist = get_copilot_history(str(root))
                hist[module].append(
                    {
                        "role": "user",
                        "content": message,
                        "timestamp": time.strftime("%H:%M:%S"),
                    }
                )
                _save_copilot_history(str(root), hist, username=username)
            if result is None:
                for event in run_graph(
                    root, st, module, message, username, role, eda_mode, stage, draft
                ):
                    if event["type"] in ("done", "approval_required"):
                        result = event
                    else:
                        _record_stream_trace_event(
                            event, tool_trace, trace_by_id, cli_logs
                        )
                        yield event
            if (
                result
                and result.get("verified_stage") in ("pcb", "firmware")
                and next_stage(st, module) == "delivery"
            ):
                yield {
                    "type": "phase",
                    "label": TITLES[result["verified_stage"]] + "已通过，开始交付复核",
                }
                for event in run_graph(
                    root, st, module, "交付复核", username, role, eda_mode
                ):
                    if event["type"] == "done":
                        result = event
                    else:
                        _record_stream_trace_event(
                            event, tool_trace, trace_by_id, cli_logs
                        )
                        yield event
            if result:
                snap_after = (
                    _capture_workspace_snapshot(str(root)) if root.is_dir() else {}
                )
                snap_id, diff_txt, changed_files = (
                    _save_snapshot_and_build_diff(
                        str(root),
                        module,
                        snap_before,
                        snap_after,
                        summary_title=(message or "维吉尔专业版阶段更新")[:60],
                    )
                    if root.is_dir()
                    else ("", "", [])
                )
                cli_log_str = "\n".join(cli_logs)
                if tool_trace:
                    result["tool_trace"] = tool_trace
                if cli_log_str:
                    result["cli_log"] = cli_log_str
                if snap_id:
                    result["snapshot_id"] = snap_id
                    result["diff"] = diff_txt
                    result["changed_files"] = changed_files
                hist = get_copilot_history(str(root))
                content = result.get("reply") or result["proposal"]["summary"]
                msg_entry = {
                    "role": "assistant",
                    "content": content,
                    "timestamp": time.strftime("%H:%M:%S"),
                    "engine_type": "pro",
                }
                if tool_trace:
                    msg_entry["tool_trace"] = tool_trace
                if cli_log_str:
                    msg_entry["cli_log"] = cli_log_str
                if snap_id:
                    msg_entry["snapshot_id"] = snap_id
                    msg_entry["diff"] = diff_txt
                    msg_entry["changed_files"] = changed_files
                hist[module].append(msg_entry)
                _save_copilot_history(str(root), hist, username=username)
                if result["type"] == "done":
                    result["history"] = hist[module]
                yield result
    except Exception as exc:  # noqa: BLE001 - SSE clients require a terminal error event.
        yield {
            "type": "error",
            "error": str(exc),
            "status_code": 402
            if isinstance(exc, QuotaExceededError)
            else 403
            if isinstance(exc, PlanUpgradeRequiredError)
            else 409
            if isinstance(exc, ValueError)
            else 500,
        }
