"""Independent EDA and firmware evidence for professional workbenches."""

import collections
import json
import math
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from core.pcb_spec_auditor import (
    _extract_epcb2_geometry,
    _extract_kicad_geometry,
    _is_power_trunk_net,
    run_pcb_spec_audit_on_geometry,
)
from core.pcb_review_findings import book_findings
from core.design_spec_engine import load_parametric_rules
from core.pro_contract import atomic_write, digest, file_hash, json_bytes, read_json
from core.pro_eda_profile import (
    check_jlc_footprints_internal_clearance,
    check_kicad_footprints_internal_clearance,
    classify_layout_delta,
    is_kicad,
    verify_design_rules_floor,
)


def one(files, label):
    paths = list(files)
    if len(paths) != 1:
        raise ValueError(f"{label} 需要一个明确的主文件，找到 {len(paths)} 个")
    return paths[0]


def board(root, mode):
    kicad = is_kicad(mode)
    ext = "*.kicad_pcb" if kicad else "*.epcb2"
    parser = _extract_kicad_geometry if kicad else _extract_epcb2_geometry
    source = root / "hardware"
    if not kicad:
        from core.jlc_eda_cli import find_project_native_eprj3

        index = find_project_native_eprj3(str(root))
        if index:
            source = Path(index).parent / "pcb"
    populated = []
    for p in source.rglob(ext):
        g = parser(str(p))
        if g.get("components") and g.get("outline") and g.get("board_bbox_mm"):
            populated.append((p, g))
    p, g = one(populated, "带板框与器件的 PCB")
    return p, g


def render_layout(root, mode, pcb):
    out = root / "hardware/out/render_2d_pcb.svg"
    out.parent.mkdir(parents=True, exist_ok=True)
    if is_kicad(mode):
        cli(
            [
                "kicad-cli",
                "pcb",
                "export",
                "svg",
                "--mode-single",
                "--page-size-mode",
                "2",
                "--layers",
                "F.Cu,B.Cu,F.Silkscreen,Edge.Cuts",
                "-o",
                out,
                pcb,
            ]
        )
    else:
        from core.epcb_2d_renderer import render_epcb2_layered_svg

        from core.jlc_eda_cli import find_project_native_eprj3

        result = render_epcb2_layered_svg(str(root), eprj3_file=find_project_native_eprj3(str(root)), out_svg_path=str(out))
        if not result.get("success"):
            raise ValueError(result.get("error") or "无法生成布局预览")
    return str(out.relative_to(root))


def layout_signature(g):
    return digest(
        [
            g["outline"],
            sorted(
                (
                    c["designator"],
                    c["footprint"],
                    c["layer"],
                    c["x_mm"],
                    c["y_mm"],
                    c["angle_deg"],
                    c.get("body", []),
                    sorted(
                        (p["pad"], p["net"], p["layer"], p["xy"])
                        for p in c.get("pad_points", [])
                    ),
                )
                for c in g["components"]
            ),
        ]
    )


def rule_review(g, value, ir):
    return [row["source"] + " · " + row["text"] for row in book_findings(g, value, ir)]


def book_revision():
    return digest(["book-geometry-v2", load_parametric_rules()])


def cli(args):
    from core.copilot_run_control import run_cli_with_timeout

    p = run_cli_with_timeout([str(a) for a in args], cwd=None, env=None, timeout=150)
    if p.returncode:
        raise ValueError((p.stderr or p.stdout or f"退出码 {p.returncode}")[-1400:])
    return p.stdout


def schematic_file(root):
    hw = root / "hardware"
    files = list(hw.rglob("*.kicad_sch"))
    projects = [
        p.with_suffix(".kicad_sch")
        for p in hw.rglob("*.kicad_pro")
        if p.with_suffix(".kicad_sch").is_file()
    ]
    return one(projects or files, "KiCad 主原理图")


def _cites_page(reference):
    if isinstance(reference, list):
        return any(_cites_page(item) for item in reference)
    if isinstance(reference, dict):
        pages = reference.get("pages")
        if reference.get("manual") and isinstance(pages, list) and any(
            type(page) is int and page > 0 for page in pages
        ):
            return True
    return bool(re.search(r"(?:p(?:age)?[. ]*\d+|第?\s*\d+\s*页)", str(reference), re.I))


def _check_pinless_parts(netlist, pinless):
    if not pinless:
        return
    # A KiCad unplated mounting hole has neither electrical symbol pins nor net nodes.
    components = {c.get("ref"): c for c in netlist.findall("./components/comp")}
    wired = {n.get("ref") for n in netlist.findall("./nets/net/node")}
    hole = netlist.find("./libparts/libpart[@lib='Mechanical'][@part='MountingHole']")
    for part in pinless:
        ref = part["designator"]
        comp = components.get(ref)
        source = comp.find("libsource") if comp is not None else None
        if (
            hole is None or hole.find("pins/pin") is not None
            or source is None or source.get("lib") != "Mechanical"
            or source.get("part") != "MountingHole" or ref in wired
            or not comp.findtext("footprint")
        ):
            raise ValueError(f"{ref} 缺少引脚映射，原生网表未证实是无电气连接的安装孔")


def _footprint_lookup(project):
    from core.component_library import _extract_balanced_sexpr, get_custom_kicad_lib_dirs, get_kicad_shared_root

    shared = get_kicad_shared_root()
    aliases = {}
    for custom in get_custom_kicad_lib_dirs():
        folder = Path(custom)
        directories = [folder] if folder.suffix == ".pretty" else folder.rglob("*.pretty")
        for directory in directories:
            aliases.setdefault(directory.stem, directory)
    table = project / "fp-lib-table"
    if table.is_file():
        source = table.read_text(encoding="utf-8")
        for start in re.finditer(r"\(lib\s", source):
            entry = _extract_balanced_sexpr(source, start.start())
            properties = {
                key: quoted or bare
                for key, quoted, bare in re.findall(r'\((name|uri)\s+(?:"([^"]+)"|([^()\s]+))\)', entry)
            }
            if "name" in properties and "uri" in properties:
                uri = properties["uri"].replace("${KIPRJMOD}", str(project.resolve()))
                if shared:
                    uri = re.sub(r"\$\{KICAD\d+_FOOTPRINT_DIR\}", str(Path(shared) / "footprints"), uri)
                aliases[properties["name"]] = project / os.path.expandvars(uri)

    def lookup(assigned):
        library, name = assigned.split(":", 1)
        if any(not s or s in (".", "..") or "/" in s or "\\" in s for s in (library, name)):
            return None
        directory = aliases.get(library)
        if directory is None and shared:
            directory = Path(shared) / "footprints" / (library + ".pretty")
        path = directory / (name + ".kicad_mod") if directory is not None else None
        return str(path) if path is not None and path.is_file() else None

    return lookup


def _jlc_protel_pin_nets(netlist):
    actual = {}
    for block in re.findall(r"(?ms)^\(\s*$(.*?)^\)\s*$", netlist):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        for line in lines[1:]:
            # Protel2 may append a part pin description and electrical type after the node.
            ref, separator, pad = line.split(maxsplit=1)[0].rpartition("-")
            if separator and ref and pad:
                if (ref, pad) in actual and actual[ref, pad] != lines[0]:
                    raise ValueError(f"嘉立创网表焊盘 {ref}.{pad} 同时属于多个网络")
                actual[ref, pad] = lines[0]
    return actual


def _jlc_physical_pins(root):
    from core.epcb_2d_renderer import read_jlc_documents
    from core.jlc_eda_cli import find_project_native_eprj3

    index = find_project_native_eprj3(str(root))
    if not index:
        raise ValueError("缺少嘉立创原生工程索引")
    documents = {}
    pages = []
    for sheet in sorted(Path(index).parent.rglob("*.esch2")):
        for doc in read_jlc_documents(str(sheet)):
            if doc["docType"] == "SCH_PAGE":
                pages.append(doc["recs"])
            else:
                documents[doc["docType"], doc["uuid"]] = doc["recs"]

    def attributes(records):
        result = {}
        for item in records.get("ATTR", {}).values():
            result.setdefault(str(item.get("parentId")), {})[item.get("key")] = item.get("value")
        return result

    result = {}
    for page in pages:
        attrs = attributes(page)
        for cid, component in page.get("COMPONENT", {}).items():
            part = attrs.get(cid, {})
            ref = part.get("Designator")
            if not ref:
                continue
            device = part.get("Device")
            if not device:
                name = (component.get("attrs") or {}).get("DeviceName")
                if isinstance(name, str) and name.startswith("{"):
                    device = json.loads(name).get("uuid")
            device_records = documents.get(("DEVICE", device), {})
            defaults = next(iter(device_records.get("META", {}).values()), {}).get("attributes", {})
            symbol = documents.get(("SYMBOL", part.get("Symbol") or defaults.get("Symbol")), {})
            footprint = documents.get(("FOOTPRINT", part.get("Footprint") or defaults.get("Footprint")), {})
            numbers = attributes(symbol)
            pads = {str(item["num"]) for item in footprint.get("PAD", {}).values() if item.get("num") is not None}
            pin_names = result.setdefault(ref, {})
            for pid, item in symbol.get("PIN", {}).items():
                info = numbers.get(pid, {})
                number = str(info.get("Pin Number") or item.get("pinNumber") or "")
                if number in pads:
                    pin_names[number] = str(info.get("Pin Name") or "")
    return result


def schematic(root, mode, value):
    from core.virgil_custom.electrical_linter import run_electrical_semantic_lint

    ir = read_json(root / "hardware/schematic_ir.json", {})
    parts = ir.get("components", [])
    if not parts or any(
        not c.get("designator") or not c.get("package") or not isinstance(c.get("pins"), dict)
        or (not c["pins"] and not is_kicad(mode))
        for c in parts
    ):
        raise ValueError("缺少器件、封装或引脚网络映射 hardware/schematic_ir.json")
    refs = ir.get("datasheet_refs", {})
    for c in parts:
        ref = c["designator"]
        if re.match(r"^(U|IC)\d", ref, re.IGNORECASE) and not _cites_page(refs.get(ref, "")):
            raise ValueError(f"缺少 {ref} 关键引脚及外围电路的手册引用和页码")
    pins = {
        (c["designator"], str(p)): n for c in parts for p, n in c["pins"].items() if n
    }
    for r in value["pinout"]:
        if pins.get((r["mcu_ref"], str(r["pad"]))) != r["net_name"]:
            raise ValueError(
                f"接口表 {r['pin']} 与原理图 {r['mcu_ref']}.{r['pad']} 网络 {r['net_name']} 不符"
            )
    for r in value["spec"].get("board_interfaces") or []:
        if pins.get((r["ref"], str(r["pad"]))) != r["net_name"]:
            raise ValueError(
                f"板级接口 {r['ref']}.{r['pad']} 与原理图网络 {r['net_name']} 不符"
            )
    sch = schematic_file(root) if is_kicad(mode) else None
    lookup = _footprint_lookup(sch.parent) if sch else None
    native_pins = _jlc_physical_pins(root) if not sch else None
    lint = run_electrical_semantic_lint(
        ir, value["spec"], value["pinout"],
        footprint_lookup=lookup,
        native_physical_pins=native_pins,
    )
    if not lint.passed:
        raise ValueError("；".join(i.title for i in lint.issues if i.severity == "P0"))
    lint_p1 = [f"[{i.rule_id}] {i.title}" for i in lint.issues if i.severity == "P1"]

    from core.schematic_spec_auditor import audit_project_schematic_spec

    sch_spec = audit_project_schematic_spec(str(root), save_report=True)
    sch_p0 = [
        i["title"]
        for i in (sch_spec.get("issues") or [])
        if i.get("severity") == "P0" and i.get("rule_id") != "SCH-P0-01"
    ]
    if sch_p0:
        raise ValueError("；".join(sch_p0))
    sch_p1 = [
        f"[{i['rule_id']}] {i['title']}"
        for i in (sch_spec.get("issues") or [])
        if i.get("severity") == "P1"
    ]
    clearance_mm = float(
        (value["spec"].get("design_rules") or {}).get("clearance_mm") or 0.0
    )

    if is_kicad(mode):
        out_dir = root / "hardware/out"
        out_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "erc.json"
            cli(["kicad-cli", "sch", "erc", "--format", "json", "-o", path, sch])
            report = read_json(path, {})
            sheets = report.get("sheets")
            if not sheets or any(
                not isinstance(s.get("violations"), list) for s in sheets
            ):
                raise ValueError("ERC 缺少原理图检查结果")
            atomic_write(out_dir / "erc.json", path.read_bytes())
            violations = [
                v
                for s in sheets
                for v in s["violations"]
                if str(v.get("severity") or "").lower() != "excluded"
            ]
            if any(v.get("severity") == "error" for v in violations):
                raise ValueError("ERC 报错：" + str(violations[:3]))
            erc_warn_details = [
                f"[ERC] {v.get('description') or v.get('type')}"
                for v in violations
                if v.get("severity") != "error"
                and (v.get("description") or v.get("type"))
            ][:8]
            netfile = Path(tmp) / "nets.xml"
            cli(
                [
                    "kicad-cli",
                    "sch",
                    "export",
                    "netlist",
                    "--format",
                    "kicadxml",
                    "-o",
                    netfile,
                    sch,
                ]
            )
            netlist = ElementTree.parse(netfile)
            _check_pinless_parts(netlist, [part for part in parts if not part["pins"]])
            actual = {}
            for net in netlist.findall(".//nets/net"):
                net_name = net.get("name", "").lstrip("/")
                for n in net.findall("node"):
                    key = (n.get("ref"), str(n.get("pin")))
                    if key in actual and actual[key] != net_name:
                        raise ValueError(f"KiCad 网表焊盘 {key[0]}.{key[1]} 同时属于多个网络")
                    actual[key] = net_name
            _verify_pad_net_parity(
                pins, actual, mode, error_prefix="原理图实际导出网表与 IR 不符"
            )
            check_kicad_footprints_internal_clearance(
                netlist, parts, lookup, clearance_mm
            )
        _render_kicad_schematic_preview(root, sch)
        return {
            "erc_errors": 0,
            "erc_warnings": len(violations),
            "ir_pads": len(pins),
            "review_warnings": (erc_warn_details + lint_p1 + sch_p1)[:12],
        }
    from core.jlc_eda_cli import run_lceda_native_erc

    report = run_lceda_native_erc(str(root), include_netlist=True)
    if not report.get("ran") or report.get("error_count") != 0:
        raise ValueError(
            report.get("error") or report.get("summary") or "嘉立创原生 ERC 缺少结果"
        )
    actual = _jlc_protel_pin_nets(report.get("netlist", ""))
    _verify_pad_net_parity(
        pins,
        actual,
        mode,
        error_prefix="嘉立创原理图实际网表与 IR 不一致",
        native_physical_pins=native_pins,
    )
    check_jlc_footprints_internal_clearance(root, clearance_mm)
    jlc_warn_details = [
        f"[ERC] {v.get('description') or v.get('type')}"
        for v in (report.get("violations") or [])
        if isinstance(v, dict)
        and str(v.get("severity") or "").lower() != "error"
        and (v.get("description") or v.get("type"))
    ][:8]
    return {
        "erc_errors": 0,
        "erc_warnings": report.get("warning_count"),
        "ir_pads": len(pins),
        "review_warnings": (jlc_warn_details + lint_p1 + sch_p1)[:12],
    }


def _render_kicad_schematic_preview(root: Path, sch: Path) -> None:
    """Export render_2d_sch.svg and multi-page sch_pages/P*.svg for Workbench review before approval."""
    out_dir = root / "hardware/out"
    pages_dir = out_dir / "sch_pages"
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        try:
            cli(["kicad-cli", "sch", "export", "svg", "-o", tmp, sch])
            svgs = sorted(Path(tmp).glob("*.svg"))
            if svgs:
                shutil.copyfile(svgs[0], out_dir / "render_2d_sch.svg")
                shutil.rmtree(pages_dir, ignore_errors=True)
                pages_dir.mkdir(parents=True, exist_ok=True)
                for idx, svg in enumerate(svgs, 1):
                    shutil.copyfile(svg, pages_dir / f"P{idx}.svg")
                return
        except Exception:
            pass
    try:
        from core.scaffold_generator import _render_sch_to_svg_pure_python

        _render_sch_to_svg_pure_python(str(sch), str(out_dir / "render_2d_sch.svg"))
    except Exception:
        pass


def _is_generic_nc_token(name: str) -> bool:
    return str(name or "").strip().upper() in (
        "NC",
        "NO_CONNECT",
        "NOCONNECT",
        "UNCONNECTED",
    )


def _is_kicad_unconnected_net(name: str) -> bool:
    s = str(name or "").strip()
    return s.startswith("unconnected-(") and s.endswith(")")


def _pcb_pad_net_name(name, mode):
    name = name.lstrip("/")
    # KiCad XML displays the slash in NC pin names; the board stores its escape.
    if is_kicad(mode) and name.startswith("unconnected-(") and name.endswith(")"):
        return name.replace("{slash}", "/")
    return name


def _verify_pad_net_parity(
    ir_pins: dict,
    actual_raw: dict,
    mode: str,
    *,
    error_prefix: str,
    native_physical_pins: dict | None = None,
) -> None:
    """Bidirectional (ref, pad) -> net check shared by schematic and PCB gates across KiCad & JLC."""
    kicad = is_kicad(mode)
    net_counts = collections.Counter(actual_raw.values())
    for net_name, cnt in net_counts.items():
        if cnt > 1 and (
            _is_generic_nc_token(net_name)
            or (kicad and _is_kicad_unconnected_net(net_name))
        ):
            raise ValueError(
                f"{error_prefix}：多个悬空引脚被短接到同一未连接网络 {net_name}"
            )

    expected_raw = {
        (ref, str(pad)): str(net).strip().lstrip("/")
        for (ref, pad), net in ir_pins.items()
        if str(net or "").strip()
    }
    if not expected_raw:
        raise ValueError(f"{error_prefix}：缺少有效引脚网络映射")

    if kicad:
        if not actual_raw:
            raise ValueError(f"{error_prefix}：导出网表为空")
        expected_norm = {}
        actual_norm = {}
        for key, net_name in actual_raw.items():
            ir_val = expected_raw.get(key)
            if (
                net_counts[net_name] == 1
                and (_is_kicad_unconnected_net(net_name) or _is_generic_nc_token(net_name))
                and ir_val is not None
                and _is_generic_nc_token(ir_val)
            ):
                actual_norm[key] = "__NC__"
            else:
                actual_norm[key] = net_name
        for key, ir_val in expected_raw.items():
            act_val = actual_raw.get(key)
            if (
                _is_generic_nc_token(ir_val)
                and act_val is not None
                and net_counts[act_val] == 1
                and (_is_kicad_unconnected_net(act_val) or _is_generic_nc_token(act_val))
            ):
                expected_norm[key] = "__NC__"
            else:
                expected_norm[key] = ir_val
        diffs = sorted(actual_norm.items() ^ expected_norm.items())
        if diffs:
            raise ValueError(f"{error_prefix}：" + str(diffs[:8]))
        return

    # EasyEDA Pro / Protel2 omits unconnected pins from exported net blocks and PAD_NET.
    actual_connected = {
        key: net_name
        for key, net_name in actual_raw.items()
        if not (net_counts[net_name] == 1 and _is_generic_nc_token(net_name))
    }
    if not actual_connected:
        raise ValueError(f"{error_prefix}：导出网表为空")
    expected_connected = {}
    for (ref, pad), ir_val in expected_raw.items():
        if _is_generic_nc_token(ir_val):
            if native_physical_pins is not None and pad not in native_physical_pins.get(ref, {}):
                raise ValueError(f"{error_prefix}：{ref}.{pad} 标注为 NC 但物理封装不存在该焊盘")
            if (ref, pad) in actual_connected:
                raise ValueError(
                    f"{error_prefix}：{ref}.{pad} 在 IR 标注为 NC，但实际连接至 {actual_connected[(ref, pad)]}"
                )
            continue
        expected_connected[(ref, pad)] = ir_val
    diffs = sorted(actual_connected.items() ^ expected_connected.items())
    if diffs:
        raise ValueError(f"{error_prefix}：" + str(diffs[:8]))


def _check_board_dimensions_and_layers(g: dict, value: dict, *, stage_label: str) -> tuple[float, float]:
    mech = value["spec"]["mechanical"]
    if g["layer_count"] != mech["layers"]:
        raise ValueError(
            f"{stage_label}铜层数 {g['layer_count']} 与已确认的 {mech['layers']} 层不符"
        )
    xmin, ymin, xmax, ymax = g["board_bbox_mm"]
    bw = abs(float(xmax) - float(xmin))
    bh = abs(float(ymax) - float(ymin))
    ew = float(mech["width_mm"])
    eh = float(mech["height_mm"])
    if abs(bw - ew) > 0.5 or abs(bh - eh) > 0.5:
        raise ValueError(
            f"{stage_label}实测板框尺寸 {bw:.2f}×{bh:.2f} mm 与已确认规格 {ew:g}×{eh:g} mm 偏差超过 0.5 mm"
        )
    return bw, bh


def _layout_snapshot(g: dict) -> dict:
    return {
        "outline": g.get("outline"),
        "components": [
            {
                "designator": c["designator"],
                "footprint": c.get("footprint"),
                "layer": c.get("layer"),
                "x_mm": c["x_mm"],
                "y_mm": c["y_mm"],
                "angle_deg": c.get("angle_deg", 0.0),
                "pads": c.get("pads", {}),
            }
            for c in g.get("components", [])
        ],
    }


def verify_layout(root, mode, value):
    pcb, g = board(root, mode)
    bw, bh = _check_board_dimensions_and_layers(g, value, stage_label="布局阶段 PCB ")
    ir = read_json(root / "hardware/schematic_ir.json", {})
    ir_parts = ir.get("components") or []
    placed_by_ref = {c["designator"]: c for c in g["components"]}
    if ir_parts:
        expected_refs = {
            c["designator"] for c in ir_parts if c.get("designator")
        }
        missing_refs = sorted(expected_refs - set(placed_by_ref))
        if missing_refs:
            raise ValueError("布局缺少原理图器件：" + "、".join(missing_refs[:12]))
        expected_pins = {
            (c["designator"], str(pin)): str(n).lstrip("/")
            for c in ir_parts
            for pin, n in (c.get("pins") or {}).items()
            if n
        }
        actual_pads = {
            (ref, pad): _pcb_pad_net_name(n, mode)
            for ref, c in placed_by_ref.items()
            for pad, n in c.get("pads", {}).items()
        }
        if expected_pins:
            _verify_pad_net_parity(
                expected_pins,
                actual_pads,
                mode,
                error_prefix="布局阶段原理图 IR 与 PCB 焊盘网络不一致",
            )

    clearance_mm = float(
        (value["spec"].get("design_rules") or {}).get("clearance_mm") or 0.0
    )
    if is_kicad(mode):
        check_kicad_footprints_internal_clearance(
            None,
            [
                {"designator": c["designator"], "package": c.get("footprint", "")}
                for c in g["components"]
            ],
            _footprint_lookup(pcb.parent),
            clearance_mm,
        )
    else:
        check_jlc_footprints_internal_clearance(root, clearance_mm)

    geom_audit = run_pcb_spec_audit_on_geometry(g, expected_layers=g["layer_count"])
    placement_p0 = [
        b
        for b in geom_audit["p0_blockers"]
        if "PCB-P0-05" not in b and "GND 参考地平面" not in b
    ]
    if placement_p0:
        raise ValueError("；".join(placement_p0))

    render_layout(root, mode, pcb)
    positions = [
        [c["designator"], c["x_mm"], c["y_mm"], c["layer"]]
        for c in g["components"]
    ]
    out_dir = root / "hardware/out"
    out_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(
        out_dir / "pro-layout-positions.json",
        json_bytes(
            {
                "board_size_mm": [round(bw, 3), round(bh, 3)],
                "layers": g["layer_count"],
                "component_count": len(positions),
                "positions": positions,
            }
        ),
    )
    findings = book_findings(g, value, ir, routed=False)
    return {
        "board_sha256": file_hash(pcb),
        "board_size_mm": [round(bw, 2), round(bh, 2)],
        "layer_count": g["layer_count"],
        "book_findings": findings,
        "layout": layout_signature(g),
        "layout_snapshot": _layout_snapshot(g),
        "review": [r["text"] for r in findings],
        "positions": positions,
    }


def _verify_power_trunk_widths(g: dict, value: dict, power_trace_mm: float) -> None:
    poured = set(g.get("pour_nets") or [])
    power_cfg = value["spec"].get("power") or {}
    declared_power_nets = set()
    if isinstance(power_cfg, dict):
        for v in power_cfg.values():
            if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_+-]{2,32}", v.strip()):
                declared_power_nets.add(v.strip())
    by_net: dict[str, list] = collections.defaultdict(list)
    for t in g.get("tracks") or []:
        net = t.get("net")
        if net:
            by_net[net].append(t)
    for net, segs in sorted(by_net.items()):
        if net in poured:
            continue
        if not (_is_power_trunk_net(net) or net in declared_power_nets):
            continue
        seg_lengths = [
            (
                float(t["length_mm"])
                if "length_mm" in t
                else math.hypot(
                    float(t["x2_mm"]) - float(t["x1_mm"]),
                    float(t["y2_mm"]) - float(t["y1_mm"]),
                ),
                float(t.get("width_mm") or 0.0),
            )
            for t in segs
        ]
        total_len = sum(length for length, _ in seg_lengths)
        if total_len <= 5.0:
            continue
        wide_len = sum(
            length
            for length, width in seg_lengths
            if width >= float(power_trace_mm) - 1e-4
        )
        if wide_len / total_len < 0.70:
            max_w = max((width for _, width in seg_lengths), default=0.0)
            raise ValueError(
                f"电源主干网络 {net} 满足确认电源线宽 ({power_trace_mm} mm) 的长度占比仅 {wide_len / total_len:.0%}（最大线宽 {max_w:.3f} mm），请加宽电源主干走线或采用铜皮连接"
            )


def verify_board(root, mode, value, placed, placed_snapshot=None):
    p, g = board(root, mode)
    cur_sig = layout_signature(g)
    layout_adjustments = []
    if cur_sig != placed:
        if isinstance(placed_snapshot, dict) and placed_snapshot.get("components"):
            delta = classify_layout_delta(placed_snapshot, g)
            if not delta["allowed"]:
                raise ValueError(
                    f"布局已变化（{delta['reason']}），请重新确认板框和器件位置"
                )
            layout_adjustments = delta["adjustments"]
        else:
            raise ValueError("布局已变化，请重新确认板框和器件位置")
    if not g["tracks"]:
        raise ValueError("缺少实际走线")
    _check_board_dimensions_and_layers(g, value, stage_label="PCB ")
    ir = read_json(root / "hardware/schematic_ir.json", {})
    refs = {c["designator"]: c for c in g["components"]}
    expected = {
        (c["designator"], str(pin)): str(n).lstrip("/")
        for c in ir.get("components", [])
        for pin, n in c.get("pins", {}).items()
        if n
    }
    actual = {
        (ref, pad): _pcb_pad_net_name(n, mode)
        for ref, c in refs.items()
        for pad, n in c["pads"].items()
    }
    _verify_pad_net_parity(
        expected, actual, mode, error_prefix="原理图 IR 与 PCB 焊盘网络不一致"
    )
    rules = value["spec"].get("design_rules") or {}
    for key in (
        "signal_trace_mm",
        "clearance_mm",
        "via_drill_mm",
        "via_size_mm",
        "power_trace_mm",
    ):
        if not isinstance(rules.get(key), (int, float)) or rules[key] <= 0:
            raise ValueError("缺少明确制造规则 spec.design_rules." + key)
    verify_design_rules_floor(p, mode, rules)
    drc_warning_texts = []
    out_dir = root / "hardware/out"
    out_dir.mkdir(parents=True, exist_ok=True)
    if is_kicad(mode):
        if not p.with_suffix(".kicad_sch").is_file():
            raise ValueError("原理图与 PCB 需要同名以运行 KiCad 网表一致性检查")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "drc.json"
            cli(
                [
                    "kicad-cli",
                    "pcb",
                    "drc",
                    "--refill-zones",
                    "--all-track-errors",
                    "--schematic-parity",
                    "--format",
                    "json",
                    "-o",
                    target,
                    p,
                ]
            )
            r = read_json(target, {})
            for k in ("violations", "unconnected_items", "schematic_parity"):
                if not isinstance(r.get(k), list):
                    raise ValueError(f"DRC {k}：未检查")
            errors = [
                v
                for v in r["violations"]
                if str(v.get("severity") or "error").lower() == "error"
            ]
            warnings = [
                v
                for v in r["violations"]
                if str(v.get("severity") or "").lower() == "warning"
            ]
            persisted_drc = {
                **r,
                "source": "kicad_cli",
                "violations_count": len(errors),
                "warnings_count": len(warnings),
                "unconnected_count": len(r["unconnected_items"]),
                "schematic_parity_count": len(r["schematic_parity"]),
            }
            atomic_write(out_dir / "drc.json", json_bytes(persisted_drc))
            if errors:
                raise ValueError("DRC violations：" + str(errors[:5])[:900])
            for k in ("unconnected_items", "schematic_parity"):
                if r[k]:
                    raise ValueError(f"DRC {k}：" + str(r[k])[:900])
            drc_warning_texts = [
                f"[DRC 警告] {w.get('description') or w.get('type')}"
                for w in warnings[:10]
                if w.get("description") or w.get("type")
            ]
        try:
            render_layout(root, mode, p)
        except Exception:
            pass
        try:
            from core.project_manager import render_project_3d

            render_project_3d(str(root), pcb_path=str(p), eda_mode="kicad")
        except Exception:
            pass
    else:
        from core.jlc_eda_cli import run_lceda_native_pcb_drc_and_export

        result = run_lceda_native_pcb_drc_and_export(
            str(root), export_preview=True
        )
        r = result.get("drc") or {}
        violations = r.get("violations_count")
        unconnected = r.get("unconnected_count")
        if not result.get("success") or violations is None or unconnected is None:
            raise ValueError("原生 PCB DRC 未取得完整结果：" + str(result.get("error") or "缺少检查计数"))
        if violations or unconnected:
            raise ValueError(f"原生 PCB DRC 发现 {violations} 项规则违规、{unconnected} 项未连接")
    if any(t["width_mm"] < rules["signal_trace_mm"] - 1e-5 for t in g["tracks"]):
        raise ValueError("实际走线小于已确认的最小信号线宽")
    _verify_power_trunk_widths(g, value, float(rules["power_trace_mm"]))
    if any(
        v["drill_mm"] < rules["via_drill_mm"] - 1e-5
        or v["size_mm"] < rules["via_size_mm"] - 1e-5
        for v in g["vias"]
    ):
        raise ValueError("实际过孔孔径或直径小于已确认的制造规则")
    audit = run_pcb_spec_audit_on_geometry(g, expected_layers=g["layer_count"])
    if not audit["passed"]:
        raise ValueError("；".join(audit["p0_blockers"]))
    from core.scaffold_generator import analyze_jlcpcb_dfm_and_cost

    dfm = analyze_jlcpcb_dfm_and_cost(str(root), str(p))
    fab_checks = [x for x in dfm["checks"] if x["id"] in ("trace_width", "via_spec")]
    if len(fab_checks) != 2 or any(not x["passed"] for x in fab_checks):
        raise ValueError("制造线宽或过孔配置未通过检查")
    findings = book_findings(g, value, ir)
    review_items = (
        ([f"[阻容微调] {item}" for item in layout_adjustments])
        + drc_warning_texts
        + audit["p1_warnings"]
        + [r["text"] for r in findings if r["status"] != "符合"]
    )
    res = {
        "board_sha256": file_hash(p),
        "pad_nets": len(actual),
        "drc_violations": 0,
        "drc_warnings": len(drc_warning_texts),
        "unconnected": 0,
        "dfm": fab_checks,
        "review": review_items,
        "book_findings": findings,
        "book_revision": book_revision(),
    }
    if layout_adjustments:
        res["layout_adjustments"] = layout_adjustments
        res["updated_layout"] = cur_sig
        res["updated_layout_snapshot"] = _layout_snapshot(g)
    return res


def firmware(root, value):
    from core.scaffold_generator import compile_firmware_to_elf

    fw = root / "firmware"
    if not any(fw.rglob("*.c")):
        raise ValueError("缺少可编译的嵌入式 C 源文件")
    for src in fw.rglob("*.c"):
        if "build" in src.relative_to(fw).parts:
            continue
        code = re.sub(
            r"/\*.*?\*/|//[^\n]*", "", src.read_text(errors="replace"), flags=re.DOTALL
        )
        stub = re.search(
            r"\b(\w*(?:adc\w*read|read\w*adc|adc\w*sample)\w*)\s*\([^;{}]*\)\s*"
            r"\{\s*(?:\(void\)\s*\w+;\s*)*return\s+(?:0x[0-9a-f]+|\d+)[uUlL]*\s*;\s*\}",
            code,
            re.IGNORECASE,
        )
        if stub:
            raise ValueError(f"{src.name} 的 {stub[1]} 恒定返回常数，请接入实际 ADC")
    from core.mcu_database import match_mcu_profile

    model = value["spec"].get("mcu", {}).get("model", "").upper()
    profile = match_mcu_profile(model)
    if (
        not model
        or not profile.get("arch", "").startswith("arm-")
        or (
            profile["family"].upper() not in model
            and profile["id"].upper() not in model
        )
    ):
        raise ValueError(f"尚未验证 {model} 的构建工具链")
    drivers = read_json(fw / "driver_tests.json", {})
    for r in value["pinout"]:
        net = r["net_name"]
        if not all(
            str(drivers.get(net, {}).get(k) or "").strip()
            for k in ("normal", "timeout", "fault")
        ):
            raise ValueError(
                f"{net} 缺少正常、超时或故障测试方法 firmware/driver_tests.json"
            )
    with tempfile.TemporaryDirectory(prefix="virgil-build-") as tmp:
        clean = Path(tmp)
        for f in ("spec.json", "pinout.json"):
            shutil.copyfile(root / f, clean / f)
        shutil.copytree(
            fw,
            clean / "firmware",
            ignore=shutil.ignore_patterns(
                "build", ".pio", "*.elf", "*.o", "*.a", "*.bin", "*.hex"
            ),
        )
        result = compile_firmware_to_elf(str(clean))
        if not result.get("success"):
            raise ValueError(
                str(
                    result.get("error")
                    or result.get("logs")
                    or result.get("log")
                    or "固件编译或链接失败"
                )[-1400:]
            )
        elf = one((clean / "firmware/build").glob("*.elf"), "本次干净构建 ELF")
        head = elf.read_bytes()[:20]
        if (
            len(head) < 20
            or head[:4] != b"\x7fELF"
            or int.from_bytes(head[18:20], "little") != 40
        ):
            raise ValueError("构建产物不是目标 ARM ELF")
        dst = fw / "build" / elf.name
        dst.parent.mkdir(exist_ok=True)
        shutil.copyfile(elf, dst)
    return {
        "elf": str(dst.relative_to(root)),
        "sha256": file_hash(dst),
        "driver_test_plans": len(drivers),
        "build": "从干净目录编译链接通过",
        "physical_tests": "实板未验证",
    }


def release(root, mode, value, placed, placed_snapshot=None):
    schematic(root, mode, value)
    checks = verify_board(root, mode, value, placed, placed_snapshot)
    fw = {} if value["spec"].get("no_programmable_mcu") else firmware(root, value)
    out = root / "hardware/out"
    out.mkdir(parents=True, exist_ok=True)
    if is_kicad(mode):
        from core.scaffold_generator import export_jlcpcb_smt_files
        from core.stackup_engine import get_kicad_copper_layers_for_count

        p, g = board(root, mode)
        fab_layers = ",".join(
            get_kicad_copper_layers_for_count(g["layer_count"])
            + [
                "F.Paste",
                "B.Paste",
                "F.Silkscreen",
                "B.Silkscreen",
                "F.Mask",
                "B.Mask",
                "Edge.Cuts",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            cli(
                [
                    "kicad-cli",
                    "pcb",
                    "export",
                    "gerbers",
                    "--subtract-soldermask",
                    "--layers",
                    fab_layers,
                    "-o",
                    tmp + "/",
                    p,
                ]
            )
            cli(["kicad-cli", "pcb", "export", "drill", "-o", tmp + "/", p])
            gerber = Path(shutil.make_archive(str(out / "pro-Gerber"), "zip", tmp))
        smt = export_jlcpcb_smt_files(str(root), pcb_path=str(p), eda_mode="kicad")
        jlc_bom = Path(smt.get("jlc_bom_path") or "") if smt.get("jlc_bom_path") else None
        jlc_cpl = Path(smt.get("jlc_cpl_path") or "") if smt.get("jlc_cpl_path") else None
        bom = out / "pro-BOM.csv"
        cpl = out / "pro-CPL.csv"
        if jlc_bom and jlc_bom.is_file() and len(jlc_bom.read_bytes().splitlines()) >= 2:
            shutil.copyfile(jlc_bom, bom)
        else:
            cli(["kicad-cli", "sch", "export", "bom", "-o", bom, schematic_file(root)])
        if jlc_cpl and jlc_cpl.is_file() and len(jlc_cpl.read_bytes().splitlines()) >= 2:
            shutil.copyfile(jlc_cpl, cpl)
        else:
            cli(
                [
                    "kicad-cli",
                    "pcb",
                    "export",
                    "pos",
                    "--format",
                    "csv",
                    "--units",
                    "mm",
                    "--exclude-dnp",
                    "-o",
                    cpl,
                    p,
                ]
            )
    else:
        from core.jlc_eda_cli import run_lceda_native_pcb_drc_and_export

        r = run_lceda_native_pcb_drc_and_export(
            str(root), run_drc=False, export_fab=True, export_preview=True
        )
        gerber, bom, cpl = (
            Path(r.get("gerber_zip") or "."),
            Path(r.get("jlc_bom_path") or "."),
            Path(r.get("jlc_cpl_path") or "."),
        )
    if (
        not gerber.is_file()
        or not zipfile.is_zipfile(gerber)
        or not bom.is_file()
        or len(bom.read_bytes().splitlines()) < 2
        or not cpl.is_file()
        or len(cpl.read_bytes().splitlines()) < 2
    ):
        raise ValueError("本次导出的 Gerber、BOM 或 CPL 贴片坐标文件不完整")
    with zipfile.ZipFile(gerber) as z:
        files = [x.filename.lower() for x in z.infolist() if x.file_size]
        if not any(
            n.endswith((".gbr", ".gtl", ".gbl", ".ger")) for n in files
        ) or not any(n.endswith((".drl", ".xln", ".txt")) for n in files):
            raise ValueError("制造包缺少铜层或钻孔文件")
    return {
        "interface_revision": digest(value),
        "board_sha256": checks["board_sha256"],
        "book_revision": checks["book_revision"],
        "book_findings": [
            {k: v for k, v in r.items() if k != "diagram"}
            for r in checks["book_findings"]
        ],
        "firmware": fw,
        "manufacturing": {
            str(f.relative_to(root)): file_hash(f) for f in (gerber, bom, cpl)
        },
        "physical_tests": "实板未验证",
    }
