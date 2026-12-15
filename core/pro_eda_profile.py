"""Dual-engine (JLCPCB EasyEDA Pro CLI vs KiCad 10) stage profile, semantic container signatures and DRC rule floor checks."""

import json
import math
import os
import re
from pathlib import Path

from core.pcb_review_geometry import MIL
from core.pro_contract import digest, file_hash, read_json

PLATFORM_ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = PLATFORM_ROOT / "skills"

CRITICAL_KICAD_SEVERITIES = (
    "annular_width",
    "clearance",
    "copper_edge_clearance",
    "drill_out_of_range",
    "hole_clearance",
    "invalid_outline",
    "shorting_items",
    "track_width",
    "tracks_crossing",
    "unconnected_items",
)

KICAD_PCB_CONTAINER_KEYS = {"board", "net_settings", "cvpcb", "pcbnew"}


def is_kicad(mode: str) -> bool:
    return str(mode or "").strip().lower() == "kicad"


def stage_task_directive(stage: str, mode: str) -> str:
    """Return engine-adapted engineering sub-steps while keeping top-level stage gates unified."""
    kicad = is_kicad(mode)
    if stage == "requirements":
        eda_hint = (
            "目标为 KiCad 10 原生工程，封装与制造规则需兼顾真实物理焊盘及最小间距边界。"
            if kicad
            else "目标为嘉立创 EDA 专业版（.eprj3），选型与制造规则需兼顾立创商城真实封装及多层板工艺边界。"
        )
        return (
            "整理功能、接口、供电、尺寸、叠层/铜厚（layers 限 1/2/4/6，可选 stackup_code/thickness_mm/outer_copper_oz/inner_copper_oz）、"
            "可检验的验收条件和待决项，阅读项目资料，指出矛盾。非 MCU 核心芯片与电源/高速连接器关键引脚及额定电流写入 spec.board_interfaces。仅编写接口草案。"
            + eda_hint
        )
    if stage == "schematic":
        base = (
            "按模块完成原理图及 hardware/schematic_ir.json。列出器件 designator、package、pins(焊盘号到网络)。"
            "关键 IC 和外围设计依据写入 hardware/schematic_ir.json 中的 datasheet_refs 对象，按器件位号列出手册名、页码和用途。"
        )
        if kicad:
            return (
                base
                + "\n【KiCad 10 阶段子步骤】1) 主原理图 hardware/<工程名>.kicad_sch 与 .kicad_pro 同目录同名，维护 sym-lib-table 与 fp-lib-table；"
                "2) 符号与封装分离绑定：逐脚核对 .kicad_sym 引脚号与实际 .kicad_mod 焊盘号（注意 MOS 管 G/S/D、二极管极性、QFN 散热焊盘 EP 及异形多端器件），并在器件属性中回填真实 MPN / LCSC 编号；"
                "3) 显式悬空引脚放置 KiCad no_connect 标记并在 schematic_ir.json 同步登记（切勿将多个空脚短接至同一网络），运行 kicad-cli sch erc 与 kicadxml 网表导出确保 0 错误、0 漏脚。"
            )
        return (
            base
            + "\n【嘉立创 CLI 阶段子步骤】1) 优先检索立创商城实库 C 编号（阻容优先 Basic 基础库），在 .eprj3 工程中绑定官方四合一 Device（符号+封装+3D+贴片极性），仅无现成库器件才自建 Device 并逐脚核对原厂焊盘；"
            "2) 按功能模块组织 .esch2 图页，悬空引脚保持独立不连（schematic_ir.json 可标 NC，严禁将多个空脚连到同一 NC 网名）；"
            "3) 通过本机 lceda-pro 执行原生 ERC 与 Protel2 网表自检确保 0 错误且与 schematic_ir.json 双向一致，结束前关闭临时无头会话。"
        )
    if stage == "layout":
        base = (
            "完成板框、定位孔、连接器、关键器件及原理图全部外围器件的分区布局。说明摆放理由和坐标。禁止布线与铺铜。指出需要人工审图的区域。"
        )
        if kicad:
            return (
                base
                + "\n【KiCad 10 阶段子步骤】1) 主 PCB 必须与主原理图同目录同名（hardware/<工程名>.kicad_pcb），并在 .kicad_pro / .kicad_dru 中写入符合 spec.design_rules 的 Netclasses 与最小间距/线宽/过孔规则；"
                "2) KiCad 坐标为 Y 轴向下、单位 mm，确保全部器件位于闭合 Edge.Cuts 板框内、图板网表 0 差异且无焊盘/定位孔间距冲突。"
            )
        return (
            base
            + "\n【嘉立创 CLI 阶段子步骤】1) 在 lceda-pro 中先加载全部 .esch2 等待文档一致，再对主 .epcb2 调用原生 importChanges 导入器件与网表，严禁手拼游离 .epcb2；"
            "2) 同步多层板工艺规则预设以匹配 spec.design_rules；3) 嘉立创原生坐标为 Y 轴向上、单位 mil，核对全部器件位于闭合板框内且无同封装/异封装孔距冲突，保存后关闭临时会话。"
        )
    if stage == "pcb":
        base = (
            "在已确认布局上布线、铺铜。处理报告指出的具体网络；需要移动器件时先提出布局变更。说明每条适用规范的板上证据与偏差。"
        )
        if kicad:
            return (
                base
                + "\n【KiCad 10 阶段子步骤】1) 严禁在 .kicad_pro / .kicad_dru 中添加 drc_exclusions 或将电气规则降级为 ignore；"
                "2) 优先约束高速差分、时钟、栅极驱动与 Kelvin 采样短路径，再执行推挤布线；"
                "3) 布线铺铜后运行 kicad-cli pcb drc --refill-zones --save-board --schematic-parity --all-track-errors 确保 0 违规、0 未连接。"
            )
        return (
            base
            + "\n【嘉立创 CLI 阶段子步骤】1) 严禁在 .epcb2 中关闭或调低已确认的最小安全间距/线宽 DRC 规则；"
            "2) 优先约束高速差分、时钟、栅极驱动与 Kelvin 采样短路径，再经 getDsnFile → Freerouting → importAutoRouteSesFile 推挤布线；"
            "3) 布线后必须显式重建铺铜（Rebuild Copper Pour）、保存并重开 PCB 后运行 checkDetailed() 确保 0 违规、0 未连接，结束前关闭临时会话。"
        )
    if stage == "firmware":
        return (
            "使用 firmware/Drivers/bsp_pinout.h 和 pinout.json。依次完成板级初始化、外设驱动和业务状态机，真实访问外设。"
            "写 firmware/driver_tests.json，按网络名列 normal、timeout、fault 验证方法。区分测试计划和实测结果。"
        )
    return ""


def stage_toolchain_and_skills_guide(stage: str, mode: str) -> str:
    """Provide stage-scoped platform Python helpers, Freerouting/EDA binaries and mounted skills without crossing stage gates."""
    kicad = is_kicad(mode)
    venv_py = PLATFORM_ROOT / ".venv/bin/python"
    py_bin = str(venv_py) if venv_py.is_file() else "python3"
    freerouting_bin = PLATFORM_ROOT / "tools/freerouting-cli"
    py_prefix = f'PYTHONPATH="{PLATFORM_ROOT}" "{py_bin}" -c'

    lines = [
        f"【平台内置工具链与技能库（仅限在当前阶段职责边界内调用，Python 调用前缀：{py_prefix} \"...\"）】"
    ]
    if stage == "requirements":
        lines.extend(
            [
                "- 立创商城实库选型与封装核查：`core.jlc_eda_cli.search_lcsc_devices_live(query, limit=8)`",
                "- 1/2/4/6 层标准叠层与阻抗推荐：`core.stackup_engine.recommend_stackup(spec, pinout)`",
                "- 芯片手册关键页高清渲染：`core.pcb_agent_tools.render_pdf_pages_to_png(abs_pdf_path, pages=[...], dpi=180, out_dir='references')`",
                f"- 参考技能规范：`{SKILLS_ROOT / 'pcb-design-skill/SKILL.md'}`",
            ]
        )
    elif stage == "schematic":
        lines.extend(
            [
                "- 立创实库检索：`core.jlc_eda_cli.search_lcsc_devices_live(query, limit=10)`",
                "- 手册附图渲染：`core.pcb_agent_tools.render_pdf_pages_to_png(abs_pdf_path, pages=[...], dpi=180, out_dir='references')`",
                "- 原理图语义与图面确定性自检：`core.virgil_custom.electrical_linter.lint_project_schematic('.')`、`core.schematic_spec_auditor.audit_project_schematic_spec('.')`",
                f"- 参考技能规范：`{SKILLS_ROOT / 'enterprise-schematic-standard/SKILL.md'}`、`{SKILLS_ROOT / 'pcb-design-skill/SKILL.md'}`",
            ]
        )
        if kicad:
            lines.append(
                "- KiCad 实库与原理图辅助：`core.component_library.fetch_lcsc_component(lcsc_id, project_dir='.')`、"
                "`core.component_library.search_local_kicad_libraries(query)`、"
                "`core.jlc_eda_cli.run_kicad_schematic_stage('.', preserve_custom_ir=True)`（本阶段严禁生成或修改 .kicad_pcb）"
            )
        else:
            lines.append(
                "- 嘉立创 CLI 原理图辅助：`core.jlc_eda_cli.run_jlc_schematic_stage('.', preserve_custom_ir=True)`、"
                "`core.jlc_eda_cli.run_lceda_native_erc('.', include_netlist=True)`、"
                "`core.jlc_eda_cli.query_local_lceda_doc(...)` / `invoke_local_lceda_cli(...)`（本阶段严禁执行 PCB 摆件或布线）"
            )
    elif stage == "layout":
        lines.extend(
            [
                "- 板级几何与出框确定性自检：`core.pcb_spec_auditor.audit_project_pcb_spec('.')`",
                f"- 参考技能规范：`{SKILLS_ROOT / 'pcb-design-skill/SKILL.md'}`、`{SKILLS_ROOT / 'power-mosfet-thermal-emi-playbook/SKILL.md'}`",
            ]
        )
        if kicad:
            lines.append(
                "- KiCad 布局辅助：使用 `pcbnew` / S-Expression 完成板框与全量器件分区摆位并在 `.kicad_pro` 配置 Netclasses（本阶段仅允许 ≤2.5mm 局部扇出短桩，严禁执行全局自动布线或铺铜）"
            )
        else:
            lines.append(
                "- 嘉立创 CLI 布局辅助：`core.jlc_eda_cli.query_local_lceda_doc(...)` + `invoke_local_lceda_cli(...)` 执行 `importChanges` 与器件分区摆位、"
                "`core.epcb_2d_renderer.render_epcb2_layered_svg('.')`（本阶段严禁执行全局自动布线或铺铜）"
            )
    elif stage == "pcb":
        fr_note = (
            f"`{freerouting_bin}` (Freerouting v2.6 免 JVM 推挤布线器)"
            if freerouting_bin.exists()
            else "平台内置 Freerouting v2.6 推挤布线器"
        )
        lines.extend(
            [
                f"- 原生自动推挤布线引擎：{fr_note}（严禁手写纯 Python A* 网格走线脚本，严禁移动核心器件或板框）",
                "- PCB 60 篇规范几何自检：`core.pcb_spec_auditor.audit_project_pcb_spec('.')`",
                f"- 参考技能规范：`{SKILLS_ROOT / 'pcb-design-skill/SKILL.md'}`、`{SKILLS_ROOT / 'power-mosfet-thermal-emi-playbook/SKILL.md'}`",
            ]
        )
        if kicad:
            lines.append(
                "- KiCad 推挤布线与重灌铜 DRC：`core.autorouter.run_freerouting_autoroute(pcb_path, max_passes=25, timeout_sec=360)`、"
                "`kicad-cli pcb drc --refill-zones --save-board --schematic-parity --all-track-errors`"
            )
        else:
            lines.append(
                "- 嘉立创 CLI 推挤布线与原生 DRC：`core.jlc_eda_cli.run_lceda_native_freerouting('.', max_passes=20, timeout_sec=300)`、"
                "`core.jlc_eda_cli.run_lceda_native_pcb_drc_and_export('.', export_preview=True)`"
            )
    elif stage == "firmware":
        lines.extend(
            [
                "- 干净构建与 ARM ELF 编译自检：`core.scaffold_generator.compile_firmware_to_elf('.')`",
                f"- 参考技能规范：`{SKILLS_ROOT / 'stm32-hal-ll-driver-expert/SKILL.md'}`",
            ]
        )
    return "\n".join(lines)


def _strip_jlc_timestamps(mapping):
    if not isinstance(mapping, dict):
        return {}
    cleaned = {}
    for key, val in mapping.items():
        if isinstance(val, dict):
            cleaned[key] = {
                k: v for k, v in val.items() if k not in ("updateTime", "version")
            }
        else:
            cleaned[key] = val
    return cleaned


def container_stage_hash(path: Path, stage: str, mode: str) -> str:
    """Hash only the stage-relevant semantic subset of shared project containers (.kicad_pro / .eprj3)."""
    if stage != "schematic":
        return file_hash(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return file_hash(path)
    if not isinstance(data, dict):
        return file_hash(path)
    if is_kicad(mode) and path.suffix == ".kicad_pro":
        projected = {
            k: v for k, v in data.items() if k not in KICAD_PCB_CONTAINER_KEYS
        }
        return digest(projected)
    if not is_kicad(mode) and path.suffix == ".eprj3":
        prof = data.get("profile") if isinstance(data.get("profile"), dict) else {}
        projected = {
            "name": data.get("name"),
            "format": data.get("format"),
            "default_sheet": data.get("default_sheet"),
            "block_symbol_attrs_groups": data.get("block_symbol_attrs_groups"),
            "config": data.get("config"),
            "boards": prof.get("boards"),
            "schematics": _strip_jlc_timestamps(prof.get("schematics")),
            "sheets": _strip_jlc_timestamps(prof.get("sheets")),
            "blockSymbols": prof.get("blockSymbols"),
        }
        return digest(projected)
    return file_hash(path)


def stage_hardware_hashes(root: Path, all_hw_files, stage: str, mode: str) -> dict:
    """Compute file->hash map for hardware stage ("schematic" or "pcb") with dual-engine boundaries."""
    kicad = is_kicad(mode)
    if kicad:
        sch_suffixes = {".kicad_sch", ".kicad_sym", ".kicad_pro"}
        sch_names = {"schematic_ir.json", "sym-lib-table"}
        pcb_extra_suffixes = {".kicad_pcb", ".kicad_dru", ".kicad_mod"}
        pcb_extra_names = {"fp-lib-table"}
        native_source = None
    else:
        from core.jlc_eda_cli import find_project_native_eprj3

        index = find_project_native_eprj3(str(root))
        native_source = Path(index).parent if index else None
        sch_suffixes = {".eprj3", ".esch2", ".ecfg", ".evar", ".esym"}
        sch_names = {"schematic_ir.json"}
        pcb_extra_suffixes = {".epcb2", ".efoo", ".epan2"}
        pcb_extra_names = set()

    allowed_suffixes = set(sch_suffixes)
    allowed_names = set(sch_names)
    if stage == "pcb":
        allowed_suffixes.update(pcb_extra_suffixes)
        allowed_names.update(pcb_extra_names)

    native_scoped_suffixes = {".eprj3", ".esch2", ".ecfg", ".evar", ".esym", ".epcb2", ".efoo", ".epan2"}
    hashes = {}
    for p in all_hw_files:
        if p.suffix not in allowed_suffixes and p.name not in allowed_names:
            continue
        if (
            native_source is not None
            and p.suffix in native_scoped_suffixes
            and not p.is_relative_to(native_source)
        ):
            continue
        rel = str(p.relative_to(root))
        if p.suffix in (".kicad_pro", ".eprj3"):
            hashes[rel] = container_stage_hash(p, stage, mode)
        else:
            hashes[rel] = file_hash(p)
    return hashes


def verify_design_rules_floor(pcb_path: Path, mode: str, spec_rules: dict) -> None:
    """Ensure native EDA DRC configuration was not silently relaxed or disabled below spec.design_rules."""
    clearance_floor = float(spec_rules["clearance_mm"]) - 1e-4
    trace_floor = float(spec_rules["signal_trace_mm"]) - 1e-4

    if is_kicad(mode):
        pro_path = pcb_path.with_suffix(".kicad_pro")
        if pro_path.is_file():
            data = read_json(pro_path, {})
            if isinstance(data, dict):
                ds = (data.get("board") or {}).get("design_settings") or {}
                exclusions = ds.get("drc_exclusions")
                if isinstance(exclusions, list) and exclusions:
                    raise ValueError("KiCad 工程包含 drc_exclusions 规则豁免项，禁止屏蔽 DRC 违规")
                severities = ds.get("rule_severities") or ds.get("severities") or {}
                if isinstance(severities, dict):
                    downgraded = [
                        k
                        for k in CRITICAL_KICAD_SEVERITIES
                        if k in severities and str(severities[k]).lower() != "error"
                    ]
                    if downgraded:
                        raise ValueError(
                            "KiCad 关键电气 DRC 严重性被降级：" + "、".join(downgraded)
                        )
                rules_obj = ds.get("rules") if isinstance(ds.get("rules"), dict) else {}
                min_clr = rules_obj.get("min_clearance")
                if isinstance(min_clr, (int, float)) and min_clr > 0 and float(min_clr) < clearance_floor:
                    raise ValueError(
                        f"KiCad 全局最小间距 min_clearance ({min_clr} mm) 低于已确认的 clearance_mm ({spec_rules['clearance_mm']} mm)"
                    )
                min_tw = rules_obj.get("min_track_width")
                if isinstance(min_tw, (int, float)) and min_tw > 0 and float(min_tw) < trace_floor:
                    raise ValueError(
                        f"KiCad 全局最小线宽 min_track_width ({min_tw} mm) 低于已确认的 signal_trace_mm ({spec_rules['signal_trace_mm']} mm)"
                    )
                classes = ((data.get("net_settings") or {}).get("classes")) or []
                global_clr_floor = float(min_clr) if isinstance(min_clr, (int, float)) else 0.0
                if isinstance(classes, list):
                    for cls in classes:
                        if not isinstance(cls, dict):
                            continue
                        c_val = cls.get("clearance")
                        if isinstance(c_val, (int, float)):
                            eff_clr = max(float(c_val), global_clr_floor)
                            if eff_clr < clearance_floor:
                                cname = cls.get("name") or "未命名"
                                raise ValueError(
                                    f"KiCad 网络类 {cname} 间距 ({c_val} mm) 低于已确认的 clearance_mm ({spec_rules['clearance_mm']} mm)"
                                )

        dru_path = pcb_path.with_suffix(".kicad_dru")
        if dru_path.is_file():
            dru_text = dru_path.read_text(encoding="utf-8", errors="ignore")
            if re.search(r"\(\s*severity\s+ignore\s*\)", dru_text, re.IGNORECASE):
                raise ValueError("KiCad 自定义规则 .kicad_dru 包含 severity ignore，禁止屏蔽 DRC")
            for m in re.finditer(
                r"\(\s*constraint\s+clearance\b[^()]*\(\s*min\s+([0-9.]+)\s*(mm|mil)?\s*\)",
                dru_text,
                re.IGNORECASE,
            ):
                val = float(m.group(1))
                unit = (m.group(2) or "mm").lower()
                val_mm = val * MIL if unit == "mil" else val
                if val_mm < clearance_floor:
                    raise ValueError(
                        f"KiCad .kicad_dru 间距规则 ({val_mm:.4f} mm) 低于已确认的 clearance_mm ({spec_rules['clearance_mm']} mm)"
                    )
        return

    # EasyEDA Pro (.epcb2) RULE records store internal dimensions in mil.
    try:
        lines = pcb_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return
    for line in lines:
        if '"type":"RULE"' not in line and '"type": "RULE"' not in line:
            continue
        if "||" not in line:
            continue
        head_raw, rest = line.split("||", 1)
        body_raw = rest[:-1] if rest.endswith("|") else rest
        if not body_raw:
            continue
        try:
            head = json.loads(head_raw)
            body = json.loads(body_raw)
        except json.JSONDecodeError:
            continue
        rid = str(head.get("id") or "")
        ctx = (body.get("ruleContext") if isinstance(body, dict) else None) or {}
        if not isinstance(ctx, dict):
            continue
        if '"SAFE"' in rid and '"spacing"' in rid:
            spacings = ctx.get("safeSpacing")
            if isinstance(spacings, list):
                for entry in spacings:
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("isOpen") is False:
                        raise ValueError("嘉立创 PCB 安全间距 DRC 规则已被关闭")
                    matrix = entry.get("content")
                    if isinstance(matrix, list):
                        for row in matrix:
                            if not isinstance(row, list):
                                continue
                            for cell in row:
                                if isinstance(cell, (int, float)) and float(cell) * MIL < clearance_floor:
                                    raise ValueError(
                                        f"嘉立创 PCB 安全间距规则 ({float(cell) * MIL:.4f} mm) 低于已确认的 clearance_mm ({spec_rules['clearance_mm']} mm)"
                                    )
        elif '"TRACK"' in rid and '"signal"' in rid:
            track = ctx.get("track")
            if isinstance(track, dict):
                if track.get("isOpen") is False:
                    raise ValueError("嘉立创 PCB 线宽 DRC 规则已被关闭")
                for row in track.get("content") or []:
                    if isinstance(row, dict) and isinstance(row.get("stroMin"), (int, float)):
                        if float(row["stroMin"]) * MIL < trace_floor:
                            raise ValueError(
                                f"嘉立创 PCB 最小线宽规则 ({float(row['stroMin']) * MIL:.4f} mm) 低于已确认的 signal_trace_mm ({spec_rules['signal_trace_mm']} mm)"
                            )


def _circle_to_rotated_pad_gap_mm(
    hx: float,
    hy: float,
    hr: float,
    px: float,
    py: float,
    pw: float,
    ph: float,
    angle_deg: float = 0.0,
    corner_r: float = 0.0,
) -> float:
    rad = math.radians(-angle_deg)
    dx0, dy0 = hx - px, hy - py
    lx = dx0 * math.cos(rad) - dy0 * math.sin(rad)
    ly = dx0 * math.sin(rad) + dy0 * math.cos(rad)
    cr = max(0.0, min(corner_r, min(pw, ph) / 2.0))
    half_w = max(0.0, pw / 2.0 - cr)
    half_h = max(0.0, ph / 2.0 - cr)
    dx = max(abs(lx) - half_w, 0.0)
    dy = max(abs(ly) - half_h, 0.0)
    return math.hypot(dx, dy) - cr - hr


def check_kicad_footprints_internal_clearance(
    netlist_xml, ir_parts: list, lookup, clearance_mm: float
) -> None:
    """Precheck intra-footprint NPTH-to-pad clearance right at schematic stage before layout/routing."""
    from core.component_library import _extract_balanced_sexpr

    if not lookup or clearance_mm <= 0:
        return
    floor = float(clearance_mm) - 1e-4
    assigned_by_ref = {}
    if netlist_xml is not None:
        for comp in netlist_xml.findall("./components/comp"):
            ref = comp.get("ref") or ""
            fp = (comp.findtext("footprint") or "").strip()
            if ref and fp:
                assigned_by_ref[ref] = fp
    for part in ir_parts or []:
        ref = str(part.get("designator") or "").strip()
        pkg = str(part.get("package") or "").strip()
        if ref and ":" in pkg and ref not in assigned_by_ref:
            assigned_by_ref[ref] = pkg

    checked_cache: dict[str, tuple[str, float] | None] = {}
    for ref, fp_name in sorted(assigned_by_ref.items()):
        if ":" not in fp_name:
            continue
        mod_path = lookup(fp_name)
        if not mod_path:
            continue
        if mod_path not in checked_cache:
            try:
                txt = Path(mod_path).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                checked_cache[mod_path] = None
                continue
            holes = []
            copper_pads = []
            for m in re.finditer(r"\(pad\s+", txt):
                blk = _extract_balanced_sexpr(txt, m.start())
                m_head = re.match(
                    r'\(pad\s+"?([^"\s()]*)"?\s+([^\s()]+)\s+([^\s()]+)', blk
                )
                if not m_head:
                    continue
                pnum, ptype, pshape = m_head.groups()
                m_at = re.search(
                    r"\(at\s+([-\d.]+)\s+([-\d.]+)(?:\s+([-\d.]+))?\)", blk
                )
                if not m_at:
                    continue
                x = float(m_at.group(1))
                y = float(m_at.group(2))
                ang = float(m_at.group(3) or 0.0)
                m_sz = re.search(r"\(size\s+([-\d.]+)\s+([-\d.]+)\)", blk)
                w, h = (
                    (float(m_sz.group(1)), float(m_sz.group(2)))
                    if m_sz
                    else (0.0, 0.0)
                )
                m_dr = re.search(
                    r"\(drill\s+(?:oval\s+)?([-\d.]+)(?:\s+([-\d.]+))?\)", blk
                )
                dw = float(m_dr.group(1)) if m_dr else 0.0
                m_rr = re.search(r"\(roundrect_rratio\s+([-\d.]+)\)", blk)
                rratio = (
                    float(m_rr.group(1))
                    if m_rr
                    else (
                        0.25
                        if pshape == "roundrect"
                        else 0.5
                        if pshape in ("circle", "oval")
                        else 0.0
                    )
                )
                if ptype == "np_thru_hole":
                    holes.append((x, y, max(dw, w, h) / 2.0))
                else:
                    copper_pads.append((pnum, x, y, w, h, ang, min(w, h) * rratio))
            worst = None
            for hx, hy, hr in holes:
                for pnum, px, py, pw, ph, ang, cr in copper_pads:
                    gap = _circle_to_rotated_pad_gap_mm(
                        hx, hy, hr, px, py, pw, ph, ang, cr
                    )
                    if gap < floor and (worst is None or gap < worst[1]):
                        worst = (pnum or "焊盘", gap)
            checked_cache[mod_path] = worst
        violation = checked_cache[mod_path]
        if violation is not None:
            pad_label, gap = violation
            raise ValueError(
                f"器件 {ref} 所选封装 {fp_name} 内部定位孔至焊盘 {pad_label} 净距仅 {gap:.4f} mm，"
                f"低于设计规则 clearance_mm ({clearance_mm} mm)，请更换封装或调整制造规则"
            )


def check_jlc_footprints_internal_clearance(root: Path, clearance_mm: float) -> None:
    """Precheck EasyEDA Pro (.esch2 / .epcb2) intra-footprint NPTH-to-pad clearance (e.g. FILL layerId=12 CIRCLE)."""
    from core.epcb_2d_renderer import read_jlc_documents
    from core.jlc_eda_cli import find_project_native_eprj3

    if clearance_mm <= 0:
        return
    index = find_project_native_eprj3(str(root))
    if not index:
        return
    floor = float(clearance_mm) - 1e-4
    base = Path(index).parent
    footprints = {}
    used_fp_uuids: dict[str, str] = {}
    devices = {}

    for doc_file in sorted(list(base.rglob("*.esch2")) + list(base.rglob("*.epcb2"))):
        for doc in read_jlc_documents(str(doc_file)):
            dtype = doc.get("docType")
            recs = doc.get("recs") or {}
            if dtype == "FOOTPRINT":
                footprints[doc["uuid"]] = recs
            elif dtype == "DEVICE":
                devices[doc["uuid"]] = recs
            elif dtype in ("SCH_PAGE", "PCB"):
                by_parent: dict[str, dict] = {}
                for attr in recs.get("ATTR", {}).values():
                    by_parent.setdefault(str(attr.get("parentId") or ""), {})[
                        attr.get("key")
                    ] = attr.get("value")
                for cid, comp in recs.get("COMPONENT", {}).items():
                    attrs = by_parent.get(str(cid), {})
                    ref = str(
                        attrs.get("Designator")
                        or (comp.get("attrs") or {}).get("Designator")
                        or ""
                    ).strip()
                    fp_uuid = str(attrs.get("Footprint") or "").strip()
                    if not fp_uuid:
                        dev_uuid = attrs.get("Device")
                        if not dev_uuid:
                            dname = (comp.get("attrs") or {}).get("DeviceName")
                            if isinstance(dname, str) and dname.startswith("{"):
                                try:
                                    dev_uuid = json.loads(dname).get("uuid")
                                except json.JSONDecodeError:
                                    dev_uuid = None
                        dev_recs = devices.get(dev_uuid) or {}
                        defaults = (
                            next(iter(dev_recs.get("META", {}).values()), {}).get(
                                "attributes"
                            )
                            or {}
                        )
                        fp_uuid = str(defaults.get("Footprint") or "").strip()
                    if ref and fp_uuid:
                        used_fp_uuids.setdefault(fp_uuid, ref)

    for fp_uuid, ref in sorted(used_fp_uuids.items(), key=lambda x: x[1]):
        recs = footprints.get(fp_uuid)
        if not recs:
            continue
        title = (
            next((m.get("title") for m in recs.get("META", {}).values()), "")
            or fp_uuid
        )
        holes = []
        copper_pads = []
        for hole in recs.get("HOLE", {}).values():
            cx = float(hole.get("x") or hole.get("centerX") or 0.0) * MIL
            cy = float(hole.get("y") or hole.get("centerY") or 0.0) * MIL
            r_mil = float(
                hole.get("radius")
                or (float(hole.get("diameter") or 0.0) / 2.0)
                or 0.0
            )
            if r_mil > 0:
                holes.append((cx, cy, r_mil * MIL))
        for fill in recs.get("FILL", {}).values():
            if int(fill.get("layerId") or 0) != 12:
                continue
            raw_paths = fill.get("path") or []
            candidates = (
                raw_paths
                if (raw_paths and isinstance(raw_paths[0], list))
                else [raw_paths]
            )
            for p in candidates:
                if (
                    isinstance(p, list)
                    and len(p) == 4
                    and str(p[0]).upper() == "CIRCLE"
                ):
                    holes.append(
                        (float(p[1]) * MIL, float(p[2]) * MIL, float(p[3]) * MIL)
                    )
        for pad in recs.get("PAD", {}).values():
            cx = float(pad.get("centerX") or 0.0) * MIL
            cy = float(pad.get("centerY") or 0.0) * MIL
            ang = float(pad.get("padAngle") or 0.0)
            dpad = pad.get("defaultPad") or {}
            pw = float(dpad.get("width") or 0.0) * MIL
            ph = float(dpad.get("height") or 0.0) * MIL
            ptype = str(dpad.get("padType") or "RECT").upper()
            cr = (
                min(pw, ph) * 0.5
                if ptype in ("OVAL", "CIRCLE", "ROUND")
                else float(dpad.get("radius") or 0.0) * MIL
            )
            if pad.get("plated") is False:
                hole_info = pad.get("hole") or {}
                hr = (
                    max(
                        float(hole_info.get("width") or 0.0),
                        float(hole_info.get("height") or 0.0),
                        float(hole_info.get("radius") or 0.0) * 2.0,
                    )
                    * 0.5
                    * MIL
                ) or (max(pw, ph) * 0.5)
                if hr > 0:
                    holes.append((cx, cy, hr))
            elif pw > 0 and ph > 0:
                copper_pads.append((str(pad.get("num") or ""), cx, cy, pw, ph, ang, cr))

        for hx, hy, hr in holes:
            for pnum, px, py, pw, ph, ang, cr in copper_pads:
                gap = _circle_to_rotated_pad_gap_mm(
                    hx, hy, hr, px, py, pw, ph, ang, cr
                )
                if gap < floor:
                    raise ValueError(
                        f"器件 {ref} 所选嘉立创封装 {title} 内部定位孔至焊盘 {pnum or '焊盘'} 净距仅 {gap:.4f} mm，"
                        f"低于设计规则 clearance_mm ({clearance_mm} mm)，请更换封装或调整制造规则"
                    )


def is_passive_ref(designator: str) -> bool:
    return bool(re.fullmatch(r"(?:R|C|FB)\d+", str(designator or "").strip(), re.I))


def classify_layout_delta(
    old_geom: dict,
    new_geom: dict,
    *,
    max_passive_nudge_mm: float = 2.5,
    max_passive_count: int = 20,
) -> dict:
    """Allow controlled passive micro-nudges (<=2.5mm on R/C/FB) for joint layout+PCB approval; block key part/outline shifts."""
    if old_geom.get("outline") != new_geom.get("outline"):
        return {"allowed": False, "adjustments": [], "reason": "板框外形已变化"}
    old_by_ref = {c["designator"]: c for c in old_geom.get("components", [])}
    new_by_ref = {c["designator"]: c for c in new_geom.get("components", [])}
    if set(old_by_ref) != set(new_by_ref):
        return {"allowed": False, "adjustments": [], "reason": "器件清单已变化"}

    adjustments = []
    for ref in sorted(old_by_ref):
        a, b = old_by_ref[ref], new_by_ref[ref]
        if (
            a.get("footprint") != b.get("footprint")
            or a.get("layer") != b.get("layer")
            or a.get("pads") != b.get("pads")
        ):
            return {
                "allowed": False,
                "adjustments": [],
                "reason": f"{ref} 封装、层别或焊盘网络已变化",
            }
        dist = math.hypot(
            float(b["x_mm"]) - float(a["x_mm"]),
            float(b["y_mm"]) - float(a["y_mm"]),
        )
        dang = abs(
            (float(b.get("angle_deg") or 0.0) - float(a.get("angle_deg") or 0.0))
            % 360.0
        )
        dang = min(dang, 360.0 - dang)
        if dist <= 1e-3 and dang <= 1e-2:
            continue
        if not is_passive_ref(ref):
            return {
                "allowed": False,
                "adjustments": [],
                "reason": f"非阻容关键器件 {ref} 发生移动 ({dist:.2f} mm)",
            }
        if dist > max_passive_nudge_mm + 1e-6:
            return {
                "allowed": False,
                "adjustments": [],
                "reason": f"{ref} 移动距离 {dist:.2f} mm 超过受控微调上限 {max_passive_nudge_mm} mm",
            }
        adjustments.append(
            f"{ref}: ({a['x_mm']:.2f}, {a['y_mm']:.2f}) → ({b['x_mm']:.2f}, {b['y_mm']:.2f}) mm (Δ{dist:.2f} mm)"
        )
    if len(adjustments) > max_passive_count:
        return {
            "allowed": False,
            "adjustments": [],
            "reason": f"微调阻容数量 ({len(adjustments)}) 超过单轮联合审批上限 ({max_passive_count})",
        }
    return {"allowed": True, "adjustments": adjustments, "reason": ""}
