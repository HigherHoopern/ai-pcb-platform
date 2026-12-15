"""Regressions for the shared board contract and independent professional stage gates."""

import copy
import json
import shutil
from pathlib import Path

import pytest

from core import pro_verification as verify

from core import pro_workflow as flow
from core.pro_contract import contract, digest, install_contract, json_bytes, validate


def test_native_protel2_pin_ids_with_package_and_electrical_type():
    exported = "(\r\n5V \r\nR1-2 0603WAF1002T5E-2 Input   \r\nJ-USB-A1\r\n)\r\n"
    assert verify._jlc_protel_pin_nets(exported) == {("R1", "2"): "5V", ("J-USB", "A1"): "5V"}
    with pytest.raises(ValueError, match="多个网络"):
        verify._jlc_protel_pin_nets(exported + "(\r\nGND\r\nR1-2\r\n)\r\n")


def test_jlc_uses_bound_symbol_and_physical_pads(tmp_path):
    from core.virgil_custom.electrical_linter import run_electrical_semantic_lint

    project = tmp_path / "hardware/jlc_eda/probe"
    project.mkdir(parents=True)
    (project / "probe.eprj3").write_text("{}")
    rows = []

    def record(kind, key, payload):
        body = json.dumps(payload) if payload is not None else ""
        rows.append(json.dumps({"type": kind, "id": key}) + "||" + body + "|")

    record("DOCHEAD", "d", {"docType": "DEVICE", "uuid": "d"})
    record("META", "m", {"attributes": {"Symbol": "s", "Footprint": "f"}})
    record("DOCHEAD", "s", {"docType": "SYMBOL", "uuid": "s"})
    for number, name in (("A", "GND"), ("B", "IN")):
        record("PIN", number, {"pinNumber": number})
        record("ATTR", name, {"parentId": number, "key": "Pin Name", "value": name})
    record("DOCHEAD", "f", {"docType": "FOOTPRINT", "uuid": "f"})
    record("PAD", "1", {"num": "A"})
    record("PAD", "2", {"num": "B"})
    record("PAD", "2", None)
    record("DOCHEAD", "p", {"docType": "SCH_PAGE", "uuid": "p"})
    record("COMPONENT", "c", {})
    record("ATTR", "ref", {"parentId": "c", "key": "Designator", "value": "J1"})
    record("ATTR", "dev", {"parentId": "c", "key": "Device", "value": "d"})
    (project / "P1.esch2").write_text("\n".join(rows))
    pins = verify._jlc_physical_pins(tmp_path)
    assert pins == {"J1": {"A": "GND"}}
    ir = {"components": [{"designator": "J1", "package": "native", "pins": {"A": "GND", "B": "GND"}}]}
    report = run_electrical_semantic_lint(ir, native_physical_pins=pins)
    assert any(i.rule_id == "R01" and i.severity == "P0" and "B" in i.detail for i in report.issues)


def test_kicad_nc_pin_slash_matches_xml_without_aliasing_signal_names():
    nc = "unconnected-(U4-{slash}PFIN-Pad36)"
    assert verify._pcb_pad_net_name(nc, "kicad") == "unconnected-(U4-/PFIN-Pad36)"
    assert verify._pcb_pad_net_name(nc, "lceda") == nc
    assert verify._pcb_pad_net_name("/PWR{slash}EN", "kicad") == "PWR{slash}EN"


def test_native_board_audit_uses_indexed_project_when_router_keeps_trials(tmp_path, monkeypatch):
    project = tmp_path / "hardware/jlc_eda/board"
    (project / "pcb").mkdir(parents=True)
    (project / "board.eprj3").write_text("{}")
    target = project / "pcb/main.epcb2"
    target.touch()
    scratch = tmp_path / "hardware/routing/original.epcb2"
    scratch.parent.mkdir()
    scratch.touch()
    monkeypatch.setattr(verify, "_extract_epcb2_geometry", lambda p: {
        "components": [1], "outline": [1], "board_bbox_mm": [0, 0, 1, 1],
    })
    assert verify.board(tmp_path, "jlc")[0] == target
    sheet = project / "P1.esch2"
    sheet.write_text("approved")
    baseline = flow.signature(tmp_path, "schematic", "jlc")
    (scratch.parent / "P1.esch2").write_text("trial")
    assert flow.signature(tmp_path, "schematic", "jlc") == baseline
    sheet.write_text("updated")
    assert flow.signature(tmp_path, "schematic", "jlc") != baseline


def interface():
    return {
        "spec": {
            "project_name": "flash-board",
            "peripherals": ["SPI Flash"],
            "power": {"input_source": "USB 5V"},
            "mechanical": {"width_mm": 48, "height_mm": 32, "layers": 2},
            "mcu": {"model": "STM32G030F6P6", "package": "TSSOP20"},
            "design_rules": {
                "signal_trace_mm": 0.25,
                "power_trace_mm": 0.5,
                "clearance_mm": 0.2,
                "via_drill_mm": 0.3,
                "via_size_mm": 0.6,
            },
            "acceptance": ["Read the JEDEC ID"],
            "open_questions": [],
        },
        "pinout": [
            {
                "mcu_ref": "U1",
                "pad": "10",
                "pin": "PA4",
                "net_name": "FLASH_CS",
                "function": "GPIO_Output",
                "datasheet": "fixture manual p.27",
                "active_level": "low",
                "bus_address": "N/A",
                "interrupt_polarity": "N/A",
            }
        ],
    }


def submit(root, text, mod="pcb", decision=None):
    events = list(
        flow.stream_pro(
            str(root), text, "owner", "admin", "kicad", module=mod, decision=decision
        )
    )
    return events[-1]


def approve(root, proposal, mod="pcb"):
    return submit(
        root,
        "",
        mod,
        {"thread_id": proposal["thread_id"], "approved": True, "cancelled": False},
    )


@pytest.fixture
def editor(monkeypatch):
    drafts = [interface()]

    def execute(work, root, prompt, message, *args):
        if "本次只承担需求与板级接口" in prompt:
            value = drafts[-1]
            for k in ("spec", "pinout"):
                (work / (k + ".json")).write_bytes(json_bytes(value[k]))
        return "已提交本阶段工作。"

    monkeypatch.setattr(flow, "execute_stage", execute)
    return drafts


def test_cross_workbench_change_replay_and_stale_reports(tmp_path, editor):
    first = submit(tmp_path, "设计一块有 SPI Flash 的板")
    assert first["type"] == "approval_required"
    assert not (tmp_path / "pinout.json").exists()
    after = approve(tmp_path, first, "firmware")
    assert (
        after["verification_passed"] is False
    )  # missing schematic, even when requested from firmware
    old = contract(tmp_path)
    assert old == interface()
    st = flow.load(tmp_path)
    for stage in ("schematic", "layout", "pcb", "firmware", "delivery"):
        st["reports"][stage] = {
            "status": "通过",
            "revision": st["revision"],
            "source": "previous",
            "eda": "kicad",
            "evidence": {},
        }
    flow.save(tmp_path, st)
    new = copy.deepcopy(old)
    new["pinout"][0].update(pin="PB1", pad="12")
    editor.append(new)
    change = submit(tmp_path, "把 Flash 片选从 PA4 改到 PB1", "firmware")
    assert change["type"] == "approval_required"
    assert flow.pending(tmp_path, "owner")["thread_id"] == change["thread_id"]
    assert flow.pending(tmp_path, "stranger") is None
    for token in ("PA4", "PB1", "FLASH_CS", "U1", "10", "12", "固件初始化", "故障测试"):
        assert token in change["proposal"]["summary"]
    assert contract(tmp_path) == old
    approve(tmp_path, change)
    st = flow.load(tmp_path)
    assert contract(tmp_path) == new and st["revision"] == digest(new)
    assert '"PB1"' in (tmp_path / "firmware/Drivers/bsp_pinout.h").read_text()
    assert all(r["status"] in ("未通过", "过期") for r in st["reports"].values())
    assert approve(tmp_path, change, "firmware")["type"] == "error"


def test_changed_candidate_and_cancel(tmp_path, editor):
    p = submit(tmp_path, "设计 PCB")
    (tmp_path / "spec.json").write_text('{"revision":2}')
    assert "过期" in approve(tmp_path, p)["error"]
    p = submit(tmp_path, "设计 PCB")
    assert (
        submit(
            tmp_path,
            "",
            decision={
                "approved": False,
                "cancelled": True,
                "thread_id": p["thread_id"],
            },
        )["type"]
        == "done"
    )
    assert not flow.pending(tmp_path, "owner")
    assert contract(tmp_path)["spec"] == {"revision": 2}


def test_incomplete_or_conflicting_spec():
    v = interface()
    v["pinout"][0].pop("active_level")
    with pytest.raises(ValueError, match="电气属性"):
        validate(v)
    v = interface()
    v["spec"]["open_questions"] = ["电源输入未确定"]
    with pytest.raises(ValueError, match="电源输入"):
        validate(v)


def test_book_cases_and_exact_page(tmp_path):
    from core.design_spec_engine import lookup_design_spec
    from core.pcb_spec_auditor import audit_project_pcb_spec

    def component(ref, name, x, nets):
        return {
            "designator": ref,
            "name": name,
            "footprint": name,
            "x_mm": x,
            "y_mm": 12,
            "nets": nets,
        }

    g = {
        "board_bbox_mm": [0, 0, 50, 25],
        "components": [
            component("Y1", "Crystal", 6, []),
            component("J1", "Type-C", 3, ["DP1", "GND"]),
            component("D1", "ESD", 6, ["DP1", "GND"]),
            component("D2", "ESD", 3, ["GND"]),
            component("L1", "Buck", 22, ["SW"]),
        ],
    }
    rows = verify.rule_review(g, interface(), {})
    assert any("偏离" in v and "6.00" in v for v in rows)
    assert any("第44–46页" in v and "L1" in v for v in rows)
    assert any("J1→D1" in v and "3.00" in v and "J1→D2" not in v for v in rows)
    r = lookup_design_spec(chapter_no=1, page_no=8, include_diagrams=True)["results"][0]
    assert "图15" in r["excerpt"] and r["rendered_diagrams"][0]["page"] == 8
    assert not audit_project_pcb_spec(str(tmp_path))["passed"]


def test_missing_build_and_constant_adc(tmp_path):
    v = interface()
    install_contract(tmp_path, v)
    fw = tmp_path / "firmware"
    (fw / "build").mkdir()
    (fw / "build/old.elf").write_bytes(b"old ELF")
    with pytest.raises(ValueError, match="源文件"):
        verify.firmware(tmp_path, v)
    (fw / "adc.c").write_text("int read_adc(void){return 2048U;}")
    with pytest.raises(ValueError, match="恒定"):
        verify.firmware(tmp_path, v)


def test_actual_clean_build(tmp_path):
    if not shutil.which("arm-none-eabi-gcc"):
        pytest.skip("ARM toolchain unavailable")
    fixture = Path(__file__).resolve().parents[1] / "workspaces/smart-env-alarm-01"
    if not (fixture / "firmware/Core").is_dir():
        pytest.skip("example firmware not installed")
    for f in ("spec.json", "pinout.json"):
        shutil.copyfile(fixture / f, tmp_path / f)
    shutil.copytree(
        fixture / "firmware",
        tmp_path / "firmware",
        ignore=shutil.ignore_patterns("build", "*.elf", "*.o"),
    )
    v = contract(tmp_path)
    plans = {
        r["net_name"]: {
            "normal": "fixture test",
            "timeout": "fixture timeout",
            "fault": "fixture error",
        }
        for r in v["pinout"]
    }
    (tmp_path / "firmware/driver_tests.json").write_bytes(json_bytes(plans))
    res = verify.firmware(tmp_path, v)
    assert (tmp_path / res["elf"]).read_bytes()[:4] == b"\x7fELF" and res[
        "physical_tests"
    ] == "实板未验证"


def test_pro_uses_official_codex_and_no_fallback(tmp_path, monkeypatch):
    from core import pro_cli
    from core.local_cli_virgil import native_codex_command
    from core.model_router import get_tier_model_config, save_tier_model_config

    cfg = get_tier_model_config("pro")
    assert cfg["design_engine"] == "codex_cli"
    assert cfg["codex"] == {
        "model_name": "gpt-6.3-astra",
        "display_name": "GPT-6.3-Astra",
        "effort": "xhigh",
    }
    assert "codex" not in get_tier_model_config("standard")
    for read_only in (True, False):
        args = native_codex_command("codex", "test", read_only=read_only)
        assert args[args.index("--model") + 1] == cfg["codex"]["model_name"]
        assert 'model_reasoning_effort="xhigh"' in args
        assert 'model_provider="openai"' in args and "--ignore-user-config" not in args
        assert args[args.index("--sandbox") + 1] == ("read-only" if read_only else "workspace-write")
    monkeypatch.setattr(pro_cli.shutil, "which", lambda *a, **kw: None)
    with pytest.raises(ValueError, match="未安装所选的 codex"):
        pro_cli.execute_stage(
            tmp_path,
            tmp_path,
            "test",
            "test",
            "pcb",
            "owner",
            "admin",
            {"design_engine": "codex_cli"},
            print,
        )
    assert not save_tier_model_config("pro", {"design_engine": "claude_cli"})["success"]


def test_five_stages_require_separate_hardware_reviews(tmp_path, monkeypatch):
    v = interface()
    calls = []

    def worker(work, root, prompt, *_):
        stage = next(s for s, t in flow.TITLES.items() if "本次只承担" + t in prompt)
        calls.append(stage)
        if stage == "requirements":
            for key in v:
                (work / (key + ".json")).write_bytes(json_bytes(v[key]))
        if stage == "layout":
            (work / "hardware").mkdir(exist_ok=True)
            (work / "hardware/board.kicad_pcb").write_text(
                '(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) (gr_rect (start 0 0) (end 48 32) (layer "Edge.Cuts")) (footprint "SO" (layer "F.Cu") (at 3 5) (property "Reference" "U1")))'
            )
        return "完成本阶段"

    monkeypatch.setattr(flow, "execute_stage", worker)
    monkeypatch.setattr(
        verify,
        "schematic",
        lambda *_: {"erc_errors": 0, "erc_warnings": 0, "ir_pads": 2},
    )
    monkeypatch.setattr(verify, "render_layout", lambda *_: None)
    monkeypatch.setattr(
        verify, "verify_board", lambda *_: {"review": ["接口防护接地路径待审"]}
    )

    def firmware(root, _):
        from core.pro_contract import file_hash

        p = root / "firmware/build/fw.elf"
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(b"fixture")
        return {"elf": str(p.relative_to(root)), "sha256": file_hash(p)}

    monkeypatch.setattr(verify, "firmware", firmware)
    monkeypatch.setattr(
        verify,
        "release",
        lambda root, *_: {
            "manufacturing": {},
            "firmware": firmware(root, v),
            "board_sha256": "board-id",
        },
    )
    req = submit(tmp_path, "设计 PCB 和固件")
    assert calls == ["requirements"]
    sch = approve(tmp_path, req)
    assert sch["proposal"]["title"] == "确认原理图"
    lay = approve(tmp_path, sch)
    assert (
        calls == ["requirements", "schematic", "layout"]
        and lay["type"] == "approval_required"
    )
    pcb = approve(tmp_path, lay)
    assert pcb["proposal"]["title"] == "确认布线与制造检查"
    done = approve(tmp_path, pcb)
    assert done["verified_stage"] == "delivery" and calls[-1] == "firmware"
    assert "未验证" in submit(tmp_path, "状态")["reply"]
    marked = submit(
        tmp_path,
        "记录实板测试 S01｜SWD 烧录｜通过｜读取 Flash JEDEC ID 0xEF4018",
        "firmware",
    )
    assert "S01" in marked["reply"] and "S01 通过" in submit(tmp_path, "状态")["reply"]


@pytest.mark.parametrize("field", ["event", "type"])
def test_professional_antigravity_handles_native_events(monkeypatch, tmp_path, field):
    from core import pro_cli
    events = [
        {field: "init", "conversation_id": "local-benchmark", "init": {"model": "gemini-4-neon-xhigh"}},
        {field: "step_update", "step_update": {"step_type": "agent_response", "text_delta": "已生成原理图"}},
        {field: "result", "result": {"status": "SUCCESS", "usage": {"input_tokens": 76, "output_tokens": 22}}},
    ]
    def stream(*args):
        for e in events:
            yield {"_kind": "agy_event", "payload": e}
        yield {"_kind": "process_exit", "returncode": 0}
    recorded = []
    monkeypatch.setattr(pro_cli.shutil, "which", lambda _: "agy")
    monkeypatch.setattr(pro_cli, "check_llm_quota_and_access", lambda **kwargs: None)
    monkeypatch.setattr(pro_cli, "_execute_agy_stream_once", stream)
    monkeypatch.setattr(pro_cli, "record_token_usage", lambda **kwargs: recorded.append(kwargs))
    reply = pro_cli.execute_stage(tmp_path, tmp_path, "原理图", "设计", "pcb", "owner", "user",
                                  {"design_engine": "antigravity_cli"}, lambda e: None)
    assert reply == "已生成原理图" and recorded[0]["session_id"] == "local-benchmark"
    assert recorded[0]["model_name"] == "gemini-4-neon-xhigh" and recorded[0]["prompt_tokens"] == 76


def test_datasheet_structured_pages_need_a_manual_and_positive_page():
    assert verify._cites_page([{"manual": "SH366005.pdf", "pages": [2, 6]}])
    assert verify._cites_page("SH366005 技术资料 第 6 页")
    assert not verify._cites_page([{"pages": [2]}, {"manual": "SH366005.pdf", "pages": [0]}])


def test_pinless_mounting_hole_needs_native_mechanical_evidence():
    from xml.etree import ElementTree

    xml = ElementTree.fromstring(
        '<export><components><comp ref="H1"><libsource lib="Mechanical" part="MountingHole"/>'
        '<footprint>MountingHole:MountingHole_2.7mm_M2.5</footprint></comp></components>'
        '<libparts><libpart lib="Mechanical" part="MountingHole"/></libparts>'
        '<nets><net name="GND"/></nets></export>'
    )
    verify._check_pinless_parts(xml, [{"designator": "H1"}])
    with pytest.raises(ValueError, match="U1"):
        verify._check_pinless_parts(xml, [{"designator": "U1"}])
    ElementTree.SubElement(xml.find("nets/net"), "node", ref="H1", pin="1")
    with pytest.raises(ValueError, match="H1"):
        verify._check_pinless_parts(xml, [{"designator": "H1"}])


@pytest.mark.parametrize("return_net,expected_error", [("SH_GND", False), ("OTHER_GND", True)])
def test_ic_local_decoupling_requires_its_own_return(return_net, expected_error):
    from core.virgil_custom.electrical_linter import run_electrical_semantic_lint

    pins = {str(p): f"SIG{p}" for p in range(1, 7)}
    pins.update({"7": "SH_VDD", "8": "SH_GND"})
    parts = [
        {"designator": "U4", "value": "BMS", "package": "MSOP-8", "pins": pins},
        {"designator": "C1", "value": "100nF", "package": "0603",
         "pins": {"1": "SH_VDD", "2": return_net}},
    ]
    report = run_electrical_semantic_lint({"components": parts})
    decoupling_error = any(i.rule_id == "R03" and "退耦" in i.title for i in report.issues)
    assert decoupling_error == expected_error


def test_assigned_footprint_uses_project_library_alias(tmp_path):
    (tmp_path / "fp-lib-table").write_text(
        '(fp_lib_table (version 7) (lib (name "Virgil")(type "KiCad")'
        '(uri "${KIPRJMOD}/BoardParts.pretty")(options "")(descr "")))'
    )
    directory = tmp_path / "BoardParts.pretty"
    directory.mkdir()
    pad = directory / "Real_EP.kicad_mod"
    pad.write_text('(footprint "Real_EP" (pad "EP" smd rect))')
    lookup = verify._footprint_lookup(tmp_path)
    assert lookup("Virgil:Real_EP") == str(pad)
    assert lookup("Virgil:Unknown") is None
    assert lookup("Virgil:../Real_EP") is None


def test_p0_engine_adapted_stage_substeps_in_brief(tmp_path):
    install_contract(tmp_path, interface())
    st = {"reports": {}, "revision": digest(interface())}

    jlc_sch = flow.brief(tmp_path, "schematic", "jlc", "画原理图", st)
    ki_sch = flow.brief(tmp_path, "schematic", "kicad", "画原理图", st)
    assert "本次只承担原理图" in jlc_sch and "【嘉立创 CLI 阶段子步骤】" in jlc_sch
    assert "Device" in jlc_sch and "Protel2" in jlc_sch
    assert "本次只承担原理图" in ki_sch and "【KiCad 10 阶段子步骤】" in ki_sch
    assert "sym-lib-table" in ki_sch and "no_connect" in ki_sch

    jlc_lay = flow.brief(tmp_path, "layout", "jlc", "摆件", st)
    ki_lay = flow.brief(tmp_path, "layout", "kicad", "摆件", st)
    assert "importChanges" in jlc_lay and "Y 轴向上" in jlc_lay
    assert "同目录同名" in ki_lay and "Y 轴向下" in ki_lay

    jlc_pcb = flow.brief(tmp_path, "pcb", "jlc", "布线", st)
    ki_pcb = flow.brief(tmp_path, "pcb", "kicad", "布线", st)
    assert "Rebuild Copper Pour" in jlc_pcb and "checkDetailed()" in jlc_pcb
    assert "--refill-zones" in ki_pcb and "drc_exclusions" in ki_pcb


def test_p0_persistent_staging_resume_deletion_sync_and_jlc_session_cleanup(
    tmp_path, monkeypatch
):
    from core import jlc_eda_cli

    v = interface()
    install_contract(tmp_path, v)
    st = {
        "confirmed": v,
        "revision": digest(v),
        "reports": {},
        "pending": None,
    }
    flow.save(tmp_path, st)

    # Pre-populate a stale sheet in root that the agent will delete/rename in work,
    # plus an artifact under hardware/out that must never be deleted by sync.
    old_dir = tmp_path / "hardware/jlc_eda/proj/sch/Schematic1_1"
    old_dir.mkdir(parents=True)
    stale_sheet = old_dir / "Old.esch2"
    stale_sheet.write_text("stale-sheet")
    (tmp_path / "hardware/jlc_eda/proj/proj.eprj3").write_text("{}")
    kept_out = tmp_path / "hardware/out/render_2d_pcb.svg"
    kept_out.parent.mkdir(parents=True)
    kept_out.write_text("<svg/>")

    closed_sessions = []
    staging_path = tmp_path / ".virgil-pro/staging/schematic"
    monkeypatch.setattr(jlc_eda_cli, "_find_local_lceda_cli_bin", lambda: "/mock/lceda-pro")
    monkeypatch.setattr(
        jlc_eda_cli,
        "list_local_lceda_sessions",
        lambda exe="": [
            {
                "sessionId": "gui-main",
                "path": str(tmp_path / "hardware/jlc_eda/proj/proj.eprj3"),
            },
            {
                "sessionId": "headless-staging",
                "path": str(staging_path / "hardware/jlc_eda/proj/proj.eprj3"),
            },
        ],
    )
    monkeypatch.setattr(
        jlc_eda_cli,
        "_close_local_lceda_session",
        lambda exe, sid: closed_sessions.append(sid),
    )
    monkeypatch.setattr(
        verify,
        "schematic",
        lambda *_: {"erc_errors": 0, "erc_warnings": 0, "ir_pads": 2},
    )

    attempts = {"count": 0}

    def flaky_worker(work, root, prompt, *_):
        attempts["count"] += 1
        main_dir = work / "hardware/jlc_eda/proj/sch/Main"
        main_dir.mkdir(parents=True, exist_ok=True)
        if attempts["count"] == 1:
            assert "断点续跑提示" not in prompt
            (main_dir / "P1.esch2").write_text("partial-progress")
            raise ValueError("agy 未完成当前任务（退出码 -1）。timeout")
        # Second attempt must see partial progress preserved in staging!
        assert "断点续跑提示" in prompt
        assert (main_dir / "P1.esch2").read_text() == "partial-progress"
        (main_dir / "P1.esch2").write_text("completed-progress")
        (work / "hardware/jlc_eda/proj/sch/Schematic1_1/Old.esch2").unlink()
        return "完成嘉立创原理图"

    monkeypatch.setattr(flow, "execute_stage", flaky_worker)

    err_evt = list(
        flow.stream_pro(str(tmp_path), "生成原理图", "owner", "admin", "jlc")
    )[-1]
    assert err_evt["type"] == "error" and "timeout" in err_evt["error"]
    assert (staging_path / "hardware/jlc_eda/proj/sch/Main/P1.esch2").is_file()
    assert "headless-staging" in closed_sessions and "gui-main" not in closed_sessions

    ok_evt = list(
        flow.stream_pro(str(tmp_path), "继续完成原理图", "owner", "admin", "jlc")
    )[-1]
    assert ok_evt["type"] == "approval_required"
    assert (
        tmp_path / "hardware/jlc_eda/proj/sch/Main/P1.esch2"
    ).read_text() == "completed-progress"
    assert not stale_sheet.exists() and not old_dir.exists()
    assert kept_out.is_file()
    assert not staging_path.exists()

    # Rejecting a stage boundary violation must archive candidate work instead of wiping it.
    board_text = '(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) (gr_rect (start 0 0) (end 48 32) (layer "Edge.Cuts")) (footprint "SO" (layer "F.Cu") (at 3 5) (property "Reference" "U1")))'
    (tmp_path / "hardware/board.kicad_pcb").write_text(board_text)
    st = flow.load(tmp_path)
    st["pending"] = None
    st["reports"]["schematic"] = {
        "status": "通过",
        "revision": st["revision"],
        "eda": "kicad",
        "source": flow.signature(tmp_path, "schematic", "kicad"),
        "evidence": {},
    }
    st["reports"]["layout"] = {
        "status": "通过",
        "revision": st["revision"],
        "eda": "kicad",
        "book_revision": verify.book_revision(),
        "source": flow.signature(tmp_path, "layout", "kicad"),
        "evidence": {"layout": flow.signature(tmp_path, "layout", "kicad")},
    }
    flow.save(tmp_path, st)

    def nudging_router(work, *_):
        (work / "hardware/board.kicad_pcb").write_text(
            board_text.replace("(at 3 5)", "(at 3.4 5)")
        )
        return "微调器件并布线"

    monkeypatch.setattr(flow, "execute_stage", nudging_router)
    moved_evt = submit(tmp_path, "开始布线")
    assert moved_evt["type"] == "error" and "调整布局" in moved_evt["error"]
    archived_pcb = (
        tmp_path / ".virgil-pro/staging/pcb-rejected/hardware/board.kicad_pcb"
    )
    assert archived_pcb.is_file() and "(at 3.4 5)" in archived_pcb.read_text()


def test_p0_routing_guards_forced_stage_consult_and_post_delivery_rework(
    tmp_path, monkeypatch
):
    v = interface()
    install_contract(tmp_path, v)
    rev = digest(v)

    # 1. Approval feedback on schematic mentioning pin/clock must NOT hijack back to requirements.
    stages_seen = []

    def spy_worker(work, root, prompt, *_):
        stage = next(s for s, t in flow.TITLES.items() if "本次只承担" + t in prompt)
        stages_seen.append(stage)
        return "按反馈修订"

    monkeypatch.setattr(flow, "execute_stage", spy_worker)
    monkeypatch.setattr(
        verify,
        "schematic",
        lambda *_: {"erc_errors": 0, "erc_warnings": 0, "ir_pads": 2},
    )

    st = {"confirmed": v, "revision": rev, "reports": {}, "pending": None}
    flow.save(tmp_path, st)
    first = list(flow.stream_pro(str(tmp_path), "画原理图", "owner", "admin", "jlc"))[-1]
    assert first["type"] == "approval_required" and stages_seen == ["schematic"]

    feedback_evt = list(
        flow.stream_pro(
            str(tmp_path),
            "调整 PA4 引脚旁边的时钟滤波画法，为什么之前漏了上拉请一并修复",
            "owner",
            "admin",
            "jlc",
            decision={
                "thread_id": first["thread_id"],
                "approved": False,
                "cancelled": False,
            },
        )
    )[-1]
    assert feedback_evt["type"] == "approval_required"
    assert stages_seen == ["schematic", "schematic"]

    # 2. Classify free-chat intents: read-only consult vs actionable "why...fix", layout vs req, post-delivery rework.
    all_passed = {
        "confirmed": v,
        "revision": rev,
        "reports": {
            k: {"status": "通过", "revision": rev, "eda": "kicad", "source": "s", "evidence": {}}
            for k in ("schematic", "layout", "pcb", "firmware", "delivery")
        },
    }
    assert (
        flow._classify_free_chat_stage(all_passed, "pcb", "为什么这里采用四层板？")
        == "consult"
    )
    assert (
        flow._classify_free_chat_stage(
            all_passed, "pcb", "暂时不要修改文件，帮我分析一下热回路"
        )
        == "consult"
    )
    assert (
        flow._classify_free_chat_stage(
            all_passed, "pcb", "为什么这里 DRC 没过，请帮我修复走线"
        )
        == "pcb"
    )
    assert (
        flow._classify_free_chat_stage(
            all_passed, "pcb", "调整 PA4 引脚扇出与时钟走线间距"
        )
        == "pcb"
    )
    assert (
        flow._classify_free_chat_stage(
            all_passed, "pcb", "把 Flash 片选从 PA4 改到 PB1"
        )
        == "requirements"
    )
    assert (
        flow._classify_free_chat_stage(
            all_passed, "pcb", "优化一下 GND 铺铜和过孔"
        )
        == "pcb"
    )
    assert (
        flow._classify_free_chat_stage(
            all_passed, "firmware", "把 SPI 超时重试次数改成 3 次並更新状态机"
        )
        == "firmware"
    )


def test_p0_semantic_container_signatures_decouple_pcb_saves_for_jlc_and_kicad(
    tmp_path,
):
    # 1. EasyEDA Pro (.eprj3): updating PCB timestamps/entries must not invalidate schematic signature.
    jlc_root = tmp_path / "jlc_proj"
    eprj_dir = jlc_root / "hardware/jlc_eda/demo"
    (eprj_dir / "sch/Main").mkdir(parents=True)
    (eprj_dir / "pcb").mkdir(parents=True)
    eprj_file = eprj_dir / "demo.eprj3"
    eprj_data = {
        "name": "demo",
        "format": "folder",
        "updated_at": "2026-12-11 07:00:00",
        "ticket": 1,
        "pcb_count": 0,
        "profile": {
            "boards": {"b1": {"uuid": "b1", "title": "Main"}},
            "schematics": {
                "s1": {"uuid": "s1", "name": "Main", "version": "1", "updateTime": 1}
            },
            "sheets": {
                "p1": {"uuid": "p1", "title": "P1", "version": "1", "updateTime": 1}
            },
            "pcbs": {},
        },
        "config": {"defaultSheet": "p1"},
    }
    eprj_file.write_text(json.dumps(eprj_data), encoding="utf-8")
    (eprj_dir / "sch/Main/P1.esch2").write_text("sheet-v1", encoding="utf-8")
    (eprj_dir / "sch/Main/Main.ecfg").write_text("cfg-v1", encoding="utf-8")

    jlc_sch_sig = flow.signature(jlc_root, "schematic", "jlc")
    # Simulate lceda-pro saving PCB1.epcb2 and bumping PCB metadata + sheet timestamps in .eprj3.
    eprj_data["updated_at"] = "2026-12-15 12:00:00"
    eprj_data["ticket"] = 99
    eprj_data["pcb_count"] = 1
    eprj_data["profile"]["sheets"]["p1"]["updateTime"] = 999999
    eprj_data["profile"]["pcbs"]["pcb1"] = {
        "uuid": "pcb1",
        "title": "PCB1",
        "version": "12345",
        "updateTime": 12345,
    }
    eprj_file.write_text(json.dumps(eprj_data), encoding="utf-8")
    (eprj_dir / "pcb/PCB1.epcb2").write_text("pcb-layout", encoding="utf-8")
    assert flow.signature(jlc_root, "schematic", "jlc") == jlc_sch_sig

    # Editing .ecfg or sheet structure in .eprj3 MUST change schematic signature.
    (eprj_dir / "sch/Main/Main.ecfg").write_text("cfg-v2", encoding="utf-8")
    assert flow.signature(jlc_root, "schematic", "jlc") != jlc_sch_sig

    # 2. KiCad (.kicad_pro / .kicad_dru / .kicad_mod): editing PCB rules/netclasses/footprints must not break schematic signature.
    ki_root = tmp_path / "ki_proj"
    hw = ki_root / "hardware"
    (hw / "footprints/Local.pretty").mkdir(parents=True)
    pro_file = hw / "board.kicad_pro"
    pro_data = {
        "meta": {"filename": "board.kicad_pro", "version": 3},
        "schematic": {"drawing": {"default_line_thickness": 6.0}},
        "board": {"design_settings": {"rules": {"min_clearance": 0.2}}},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]},
    }
    pro_file.write_text(json.dumps(pro_data), encoding="utf-8")
    (hw / "board.kicad_sch").write_text("(kicad_sch)", encoding="utf-8")

    ki_sch_sig = flow.signature(ki_root, "schematic", "kicad")
    pro_data["board"]["design_settings"]["rules"]["min_track_width"] = 0.25
    pro_data["net_settings"]["classes"].append({"name": "Power", "track_width": 0.8})
    pro_file.write_text(json.dumps(pro_data), encoding="utf-8")
    (hw / "board.kicad_dru").write_text("(version 1)", encoding="utf-8")
    (hw / "footprints/Local.pretty/QFN.kicad_mod").write_text(
        '(footprint "QFN")', encoding="utf-8"
    )
    assert flow.signature(ki_root, "schematic", "kicad") == ki_sch_sig

    # Editing schematic settings in .kicad_pro MUST change schematic signature.
    pro_data["schematic"]["drawing"]["default_line_thickness"] = 8.0
    pro_file.write_text(json.dumps(pro_data), encoding="utf-8")
    assert flow.signature(ki_root, "schematic", "kicad") != ki_sch_sig


def test_p0_drc_rule_floor_blocks_tampering_in_jlc_epcb2_and_kicad_pro(tmp_path):
    from core.pro_eda_profile import verify_design_rules_floor

    spec_rules = interface()["spec"]["design_rules"]  # clearance=0.2, signal_trace=0.25

    # 1. EasyEDA Pro (.epcb2) rule checks (stored in mil: 0.2mm = 7.87402mil, 0.25mm = 9.84252mil)
    epcb = tmp_path / "PCB1.epcb2"

    def jlc_rule(rid, ctx):
        return (
            json.dumps({"type": "RULE", "id": json.dumps(rid)})
            + "||"
            + json.dumps({"ruleState": "DEFAULT", "ruleContext": ctx})
            + "|"
        )

    epcb.write_text(
        "\n".join(
            [
                jlc_rule(
                    ["RULE", "SAFE", "spacing"],
                    {"safeSpacing": [{"layerId": 1, "isOpen": True, "content": [[8.0]]}]},
                ),
                jlc_rule(
                    ["RULE", "TRACK", "signal"],
                    {"track": {"isOpen": True, "content": [{"layerId": 1, "stroMin": 10.0}]}},
                ),
            ]
        ),
        encoding="utf-8",
    )
    verify_design_rules_floor(epcb, "jlc", spec_rules)

    # Relaxed clearance (3.0 mil = 0.0762 mm < 0.2 mm) -> blocked
    epcb.write_text(
        jlc_rule(
            ["RULE", "SAFE", "spacing"],
            {"safeSpacing": [{"layerId": 1, "isOpen": True, "content": [[3.0]]}]},
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="安全间距规则"):
        verify_design_rules_floor(epcb, "jlc", spec_rules)

    # Disabled spacing rule -> blocked
    epcb.write_text(
        jlc_rule(
            ["RULE", "SAFE", "spacing"],
            {"safeSpacing": [{"layerId": 1, "isOpen": False, "content": [[10.0]]}]},
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="已被关闭"):
        verify_design_rules_floor(epcb, "jlc", spec_rules)

    # 2. KiCad (.kicad_pro / .kicad_dru) rule checks
    kpcb = tmp_path / "board.kicad_pcb"
    kpcb.write_text("(kicad_pcb)", encoding="utf-8")
    kpro = tmp_path / "board.kicad_pro"
    kpro.write_text(
        json.dumps(
            {
                "board": {
                    "design_settings": {
                        "drc_exclusions": [],
                        "rule_severities": {"clearance": "error", "shorting_items": "error"},
                        "rules": {"min_clearance": 0.2, "min_track_width": 0.25},
                    }
                },
                "net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]},
            }
        ),
        encoding="utf-8",
    )
    verify_design_rules_floor(kpcb, "kicad", spec_rules)

    kpro.write_text(
        json.dumps({"board": {"design_settings": {"drc_exclusions": ["excl-1"]}}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="drc_exclusions"):
        verify_design_rules_floor(kpcb, "kicad", spec_rules)

    kpro.write_text(
        json.dumps(
            {"board": {"design_settings": {"rule_severities": {"clearance": "ignore"}}}}
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="严重性被降级"):
        verify_design_rules_floor(kpcb, "kicad", spec_rules)

    kpro.write_text(
        json.dumps(
            {"net_settings": {"classes": [{"name": "Default", "clearance": 0.1}]}}
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="网络类 Default 间距"):
        verify_design_rules_floor(kpcb, "kicad", spec_rules)

    kpro.write_text("{}", encoding="utf-8")
    (tmp_path / "board.kicad_dru").write_text(
        "(version 1)\n(rule low_clr (constraint clearance (min 0.08mm)))",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="kicad_dru"):
        verify_design_rules_floor(kpcb, "kicad", spec_rules)


def test_p0_bidirectional_pad_net_parity_and_nc_normalization_dual_engine():
    # 1. KiCad: missing pin in IR is caught immediately (bidirectional parity).
    with pytest.raises(ValueError, match="U1"):
        verify._verify_pad_net_parity(
            {("U1", "1"): "VCC"},
            {("U1", "1"): "VCC", ("U1", "2"): "GND"},
            "kicad",
            error_prefix="原理图实际导出网表与 IR 不符",
        )

    # KiCad: generic "NC" in IR matches single-node KiCad unconnected-(...) net in both XML and PCB.
    verify._verify_pad_net_parity(
        {("U1", "1"): "VCC", ("U1", "36"): "NC"},
        {
            ("U1", "1"): "VCC",
            ("U1", "36"): verify._pcb_pad_net_name(
                "unconnected-(U1-{slash}PFIN-Pad36)", "kicad"
            ),
        },
        "kicad",
        error_prefix="核对失败",
    )

    # KiCad: shorting two pins onto the same NC net is blocked.
    with pytest.raises(ValueError, match="多个悬空引脚"):
        verify._verify_pad_net_parity(
            {("U1", "1"): "VCC", ("U1", "2"): "NC", ("U1", "3"): "NC"},
            {("U1", "1"): "VCC", ("U1", "2"): "NC", ("U1", "3"): "NC"},
            "kicad",
            error_prefix="核对失败",
        )

    # 2. EasyEDA Pro (JLC): Protel2 / PAD_NET omits unconnected pins, while IR may declare "NC" on valid physical pads.
    verify._verify_pad_net_parity(
        {("U1", "1"): "VCC", ("U1", "3"): "NC"},
        {("U1", "1"): "VCC"},
        "jlc",
        error_prefix="嘉立创核对失败",
        native_physical_pins={"U1": {"1": "VCC", "3": "NC_PIN"}},
    )

    # JLC: "NC" on non-existent physical pad -> blocked.
    with pytest.raises(ValueError, match="不存在该焊盘"):
        verify._verify_pad_net_parity(
            {("U1", "1"): "VCC", ("U1", "99"): "NC"},
            {("U1", "1"): "VCC"},
            "jlc",
            error_prefix="嘉立创核对失败",
            native_physical_pins={"U1": {"1": "VCC"}},
        )

    # JLC: IR says "NC" while EDA actually connected pin to GND -> blocked.
    with pytest.raises(ValueError, match="实际连接至 GND"):
        verify._verify_pad_net_parity(
            {("U1", "1"): "VCC", ("U1", "3"): "NC"},
            {("U1", "1"): "VCC", ("U1", "3"): "GND"},
            "jlc",
            error_prefix="嘉立创核对失败",
            native_physical_pins={"U1": {"1": "VCC", "3": "IO"}},
        )


def test_p1_stackup_layer_rules_and_non_mcu_board_interfaces_contract(tmp_path):
    # 1. Odd / unsupported layer counts & mismatched stackup_code are blocked at Stage 1.
    bad_layers = interface()
    bad_layers["spec"]["mechanical"]["layers"] = 3
    with pytest.raises(ValueError, match="1 / 2 / 4 / 6"):
        validate(bad_layers)

    bad_stack = interface()
    bad_stack["spec"]["mechanical"]["stackup_code"] = "4L-JLC7628"
    with pytest.raises(ValueError, match="不匹配"):
        validate(bad_stack)

    bad_via = interface()
    bad_via["spec"]["design_rules"]["via_drill_mm"] = 0.12
    with pytest.raises(ValueError, match="过孔规则"):
        validate(bad_via)

    bad_pwr = interface()
    bad_pwr["spec"]["design_rules"]["power_trace_mm"] = 0.20  # < signal_trace_mm 0.25
    with pytest.raises(ValueError, match="power_trace_mm"):
        validate(bad_pwr)

    # 2. Pure-hardware 4-layer power board with stackup/copper/impedance & board_interfaces.
    pure_hw = {
        "spec": {
            "project_name": "buck-usb-pd",
            "no_programmable_mcu": True,
            "peripherals": ["USB-C PD Sink", "Synchronous Buck"],
            "power": {"input": "VBUS_20V", "output": "SYS_5V"},
            "mechanical": {
                "width_mm": 60,
                "height_mm": 40,
                "layers": 4,
                "thickness_mm": 1.6,
                "stackup_code": "4L-JLC7628",
                "outer_copper_oz": "2oz",
                "inner_copper_oz": "1oz",
            },
            "design_rules": {
                "signal_trace_mm": 0.15,
                "power_trace_mm": 0.60,
                "clearance_mm": 0.15,
                "via_drill_mm": 0.25,
                "via_size_mm": 0.50,
                "diff_90_pair_mm": [0.16, 0.15],
            },
            "board_interfaces": [
                {
                    "ref": "J1",
                    "part": "TYPE-C-16P",
                    "pad": "A4",
                    "net_name": "VBUS_20V",
                    "function": "PD_20V_5A_Input",
                    "rated_current_a": 5.0,
                    "rated_voltage_v": 20.0,
                    "datasheet": "usb_typec_spec.pdf p.12",
                },
                {
                    "ref": "U1",
                    "part": "SW6306V",
                    "pad": "1",
                    "net_name": "VBUS_20V",
                    "function": "VIN",
                    "datasheet": "SW6306V.pdf 第 25 页",
                },
            ],
            "acceptance": ["20V 输入下输出稳定 5V/3A"],
            "open_questions": [],
        },
        "pinout": [],
    }
    validate(pure_hw)
    install_contract(tmp_path, pure_hw)

    updated = copy.deepcopy(pure_hw)
    updated["spec"]["board_interfaces"][0]["net_name"] = "VBUS_IN"
    diffs = flow.impact(pure_hw, updated, tmp_path)
    assert any("板级接口 J1.A4" in d and "VBUS_20V → VBUS_IN" in d for d in diffs)

    st = {"reports": {}, "revision": digest(pure_hw)}
    prop = flow.propose(tmp_path, st, "requirements", pure_hw, "纯硬件提案", "owner", "jlc")
    assert prop["proposal"]["stackup_code"] == "4L-JLC7628"
    assert prop["proposal"]["pinout_count"] == 2
    assert "纯硬件板" in prop["proposal"]["mcu_model"]


def test_p1_intra_footprint_npth_clearance_precheck_jlc_and_kicad(tmp_path):
    from xml.etree import ElementTree as ET
    from core.pro_eda_profile import (
        check_jlc_footprints_internal_clearance,
        check_kicad_footprints_internal_clearance,
    )

    # 1. KiCad footprint with NPTH locating hole too close to copper pad
    lib_dir = tmp_path / "ki/USB.pretty"
    lib_dir.mkdir(parents=True)
    (tmp_path / "ki/fp-lib-table").write_text(
        '(fp_lib_table (version 7) (lib (name "USB")(type "KiCad")(uri "${KIPRJMOD}/USB.pretty")))',
        encoding="utf-8",
    )
    (lib_dir / "Conn.kicad_mod").write_text(
        '(footprint "Conn" '
        '(pad "" np_thru_hole circle (at 2.89 1.33) (size 0.65 0.65) (drill 0.65)) '
        '(pad "A1" smd roundrect (at 3.20 2.37) (size 0.60 1.15) (layers "F.Cu") (roundrect_rratio 0.25)))',
        encoding="utf-8",
    )
    xml = ET.fromstring(
        '<export><components><comp ref="J1"><footprint>USB:Conn</footprint></comp></components></export>'
    )
    lookup = verify._footprint_lookup(tmp_path / "ki")
    with pytest.raises(ValueError, match="J1.*0\\.1605"):
        check_kicad_footprints_internal_clearance(xml, [], lookup, 0.25)
    check_kicad_footprints_internal_clearance(xml, [], lookup, 0.15)

    # 2. EasyEDA Pro (.esch2) footprint with FILL layerId=12 CIRCLE NPTH hole at 0.145 mm from PAD
    jlc_dir = tmp_path / "jlc/hardware/jlc_eda/demo"
    jlc_dir.mkdir(parents=True)
    (jlc_dir / "demo.eprj3").write_text("{}", encoding="utf-8")

    def rec(kind, rid, body):
        return json.dumps({"type": kind, "id": rid}) + "||" + json.dumps(body) + "|"

    (jlc_dir / "P1.esch2").write_text(
        "\n".join(
            [
                rec("DOCHEAD", "fp1", {"docType": "FOOTPRINT", "uuid": "fp1"}),
                rec("META", "m1", {"title": "USB4105-local"}),
                rec(
                    "FILL",
                    "h1",
                    {"layerId": 12, "path": ["CIRCLE", 113.78, 52.25, 12.795]},
                ),
                rec(
                    "PAD",
                    "p1",
                    {
                        "layerId": 1,
                        "num": "A12_B1",
                        "centerX": 125.985,
                        "centerY": 93.39,
                        "padAngle": 0,
                        "plated": True,
                        "defaultPad": {"padType": "RECT", "width": 23.622, "height": 45.276, "radius": 0},
                    },
                ),
                rec("DOCHEAD", "s1", {"docType": "SCH_PAGE", "uuid": "s1"}),
                rec("COMPONENT", "c1", {}),
                rec("ATTR", "a1", {"parentId": "c1", "key": "Designator", "value": "JC1"}),
                rec("ATTR", "a2", {"parentId": "c1", "key": "Footprint", "value": "fp1"}),
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="JC1.*0\\.145"):
        check_jlc_footprints_internal_clearance(tmp_path / "jlc", 0.15)
    check_jlc_footprints_internal_clearance(tmp_path / "jlc", 0.12)


def test_p1_layout_gate_enforces_dimensions_layers_full_placement_and_short_fanout(
    tmp_path, monkeypatch
):
    v = interface()  # 48x32 mm, 2 layers
    install_contract(tmp_path, v)
    hw = tmp_path / "hardware"
    hw.mkdir(exist_ok=True)
    monkeypatch.setattr(verify, "render_layout", lambda *_: "hardware/out/render_2d_pcb.svg")

    (hw / "schematic_ir.json").write_text(
        json.dumps(
            {
                "components": [
                    {"designator": "U1", "package": "SO", "pins": {"1": "VCC"}},
                    {"designator": "C1", "package": "0603", "pins": {"1": "VCC"}},
                ]
            }
        ),
        encoding="utf-8",
    )

    # Wrong dimensions (60x32 vs 48x32) -> rejected
    (hw / "board.kicad_pcb").write_text(
        '(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) '
        '(gr_rect (start 0 0) (end 60 32) (layer "Edge.Cuts")) '
        '(footprint "SO" (layer "F.Cu") (at 10 10) (property "Reference" "U1") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "VCC"))) '
        '(footprint "0603" (layer "F.Cu") (at 15 10) (property "Reference" "C1") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "VCC"))))',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="板框尺寸"):
        verify.verify_layout(tmp_path, "kicad", v)

    # Missing component C1 -> rejected
    (hw / "board.kicad_pcb").write_text(
        '(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) '
        '(gr_rect (start 0 0) (end 48 32) (layer "Edge.Cuts")) '
        '(footprint "SO" (layer "F.Cu") (at 10 10) (property "Reference" "U1") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "VCC"))))',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="缺少原理图器件.*C1"):
        verify.verify_layout(tmp_path, "kicad", v)

    # Valid placement with 25 passives: verifies pro-layout-positions.json is written and summary is compact
    many_ir = [
        {"designator": "U1", "package": "SO", "pins": {"1": "VCC"}},
        *[
            {"designator": f"C{i}", "package": "0603", "pins": {"1": "VCC"}}
            for i in range(1, 25)
        ],
    ]
    (hw / "schematic_ir.json").write_text(
        json.dumps({"components": many_ir}), encoding="utf-8"
    )
    fps_sexpr = " ".join(
        f'(footprint "0603" (layer "F.Cu") (at {5 + (i % 10) * 3} {6 + (i // 10) * 4}) (property "Reference" "{c["designator"]}") '
        f'(pad "1" smd rect (at 0 0) (size 0.8 0.8) (layers "F.Cu") (net 1 "VCC")))'
        for i, c in enumerate(many_ir)
    )
    # Include a short 1.2mm QFN fanout stub + via (allowed in layout!)
    (hw / "board.kicad_pcb").write_text(
        f'(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) '
        f'(net 1 "VCC") '
        f'(gr_rect (start 0 0) (end 48 32) (layer "Edge.Cuts")) '
        f'{fps_sexpr} '
        f'(segment (start 5 6) (end 6.2 6) (width 0.25) (layer "F.Cu") (net 1)) '
        f'(via (at 6.2 6) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1)))',
        encoding="utf-8",
    )
    ev = verify.verify_layout(tmp_path, "kicad", v)
    assert (tmp_path / "hardware/out/pro-layout-positions.json").is_file()
    summary = flow._format_layout_proposal_summary("摆件完成", ev)
    assert "pro-layout-positions.json" in summary and "已摆器件 25 颗" in summary


def test_p1_controlled_passive_eco_joint_approval_and_cancel_rollback(
    tmp_path, monkeypatch
):
    v = interface()
    install_contract(tmp_path, v)
    hw = tmp_path / "hardware"
    hw.mkdir(exist_ok=True)
    (hw / "board.kicad_sch").write_text("(kicad_sch)", encoding="utf-8")
    (hw / "schematic_ir.json").write_text(
        json.dumps(
            {
                "components": [
                    {"designator": "U1", "package": "SO", "pins": {"1": "VCC"}},
                    {"designator": "R1", "package": "0402", "pins": {"1": "VCC"}},
                ]
            }
        ),
        encoding="utf-8",
    )
    base_board = (
        '(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) (net 1 "VCC") '
        '(gr_rect (start 0 0) (end 48 32) (layer "Edge.Cuts")) '
        '(footprint "SO" (layer "F.Cu") (at 10 10) (property "Reference" "U1") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "VCC"))) '
        '(footprint "0402" (layer "F.Cu") (at 16 10) (property "Reference" "R1") '
        '(pad "1" smd rect (at 0 0) (size 0.6 0.6) (layers "F.Cu") (net 1 "VCC"))))'
    )
    (hw / "board.kicad_pcb").write_text(base_board, encoding="utf-8")

    monkeypatch.setattr(verify, "render_layout", lambda *_: "hardware/out/render_2d_pcb.svg")
    lay_ev = verify.verify_layout(tmp_path, "kicad", v)
    rev = digest(v)
    st = {
        "confirmed": v,
        "revision": rev,
        "pending": None,
        "reports": {
            "schematic": {
                "status": "通过",
                "revision": rev,
                "eda": "kicad",
                "source": flow.signature(tmp_path, "schematic", "kicad"),
                "evidence": {},
            },
            "layout": {
                "status": "通过",
                "revision": rev,
                "eda": "kicad",
                "book_revision": verify.book_revision(),
                "source": lay_ev["layout"],
                "evidence": lay_ev,
            },
        },
    }
    flow.save(tmp_path, st)

    # Mock KiCad CLI DRC to return 0 violations so verify_board runs end-to-end
    def fake_cli(args):
        if "drc" in [str(a) for a in args]:
            out_idx = [str(a) for a in args].index("-o") + 1
            Path(args[out_idx]).write_text(
                json.dumps({"violations": [], "unconnected_items": [], "schematic_parity": []}),
                encoding="utf-8",
            )
        return ""

    monkeypatch.setattr(verify, "cli", fake_cli)

    # 1. Moving passive R1 by 4.0 mm (>2.5mm limit) -> rejected!
    def excessive_passive_move(work, *_):
        (work / "hardware/board.kicad_pcb").write_text(
            base_board.replace("(at 16 10)", "(at 20 10)")[:-1]
            + ' (segment (start 10 10) (end 20 10) (width 0.3) (layer "F.Cu") (net 1)))',
            encoding="utf-8",
        )
        return "移动过大"

    monkeypatch.setattr(flow, "execute_stage", excessive_passive_move)
    too_far = submit(tmp_path, "布线")
    assert too_far["type"] == "error" and "超过受控微调上限" in too_far["error"]

    # 2. Moving passive R1 by 0.4 mm (<=2.5mm) + routing -> joint approval card (even with 0 P1 warnings!)
    def micro_nudge_router(work, *_):
        (work / "hardware/board.kicad_pcb").write_text(
            base_board.replace("(at 16 10)", "(at 16.4 10)")[:-1]
            + ' (segment (start 10 10) (end 16.4 10) (width 0.3) (layer "F.Cu") (net 1)))',
            encoding="utf-8",
        )
        return "微调 R1 并完成布线"

    monkeypatch.setattr(flow, "execute_stage", micro_nudge_router)
    joint_prop = submit(tmp_path, "布线")
    assert joint_prop["type"] == "approval_required"
    assert joint_prop["proposal"]["approval_label"] == "确认布线与阻容微调"
    assert "R1" in joint_prop["proposal"]["summary"]

    # Cancel restores original un-nudged layout (at 16 10)
    cancel_evt = submit(
        tmp_path,
        "",
        decision={
            "thread_id": joint_prop["thread_id"],
            "approved": False,
            "cancelled": True,
        },
    )
    assert cancel_evt["type"] == "done"
    assert "(at 16 10)" in (hw / "board.kicad_pcb").read_text(encoding="utf-8")

    # Re-run and approve -> updates layout baseline atomically and marks pcb passed
    from core.pro_contract import file_hash

    joint_prop2 = submit(tmp_path, "重新微调布线")
    assert joint_prop2["type"] == "approval_required"
    (tmp_path / "fw.elf").write_bytes(b"abc")
    fw_sha = file_hash(tmp_path / "fw.elf")
    monkeypatch.setattr(
        verify,
        "firmware",
        lambda root, _: {"elf": "fw.elf", "sha256": fw_sha, "driver_test_plans": 1},
    )
    monkeypatch.setattr(
        verify,
        "release",
        lambda root, *_: {
            "interface_revision": rev,
            "board_sha256": "b",
            "book_revision": verify.book_revision(),
            "book_findings": [],
            "firmware": {"elf": "fw.elf", "sha256": fw_sha},
            "manufacturing": {"hardware/out/pro-CPL.csv": "h"},
            "physical_tests": "实板未验证",
        },
    )
    monkeypatch.setattr(flow, "execute_stage", lambda *_: "固件完成")
    final_evt = approve(tmp_path, joint_prop2)
    assert final_evt["verified_stage"] == "delivery"
    assert "### 联调与交付复核通过" in final_evt["reply"]
    st_after = flow.load(tmp_path)
    assert st_after["reports"]["layout"]["status"] == "通过"
    assert st_after["reports"]["pcb"]["status"] == "通过"


def test_p1_power_trunk_width_gate_drive_review_and_diff_pair_width_check():
    from core.pcb_book_rules import length_check
    from core.pcb_review_findings import book_findings

    # 1. Power trunk width check: VBUS routed 12mm at 0.20mm (< power_trace_mm 0.50mm) -> blocked
    g_thin_pwr = {
        "pour_nets": [],
        "tracks": [
            {"net": "VBUS", "x1_mm": 0, "y1_mm": 0, "x2_mm": 12, "y2_mm": 0, "width_mm": 0.20}
        ],
    }
    with pytest.raises(ValueError, match="VBUS.*0\\.5"):
        verify._verify_power_trunk_widths(g_thin_pwr, interface(), 0.50)

    # VBUS with 9mm at 0.60mm + 1.5mm fine-pitch pad neck at 0.25mm (85.7% >= 70%) -> passes!
    g_neck_ok = {
        "pour_nets": [],
        "tracks": [
            {"net": "VBUS", "x1_mm": 0, "y1_mm": 0, "x2_mm": 9, "y2_mm": 0, "width_mm": 0.60},
            {"net": "VBUS", "x1_mm": 9, "y1_mm": 0, "x2_mm": 10.5, "y2_mm": 0, "width_mm": 0.25},
        ],
    }
    verify._verify_power_trunk_widths(g_neck_ok, interface(), 0.50)

    # 2. Gate drive loop review: 85mm / 11 vias LD2 flagged as "偏离", 6mm / 0 vias HD1 as "符合"
    g_gate = {
        "components": [
            {"designator": "U1", "name": "SW6306", "footprint": "QFN", "x_mm": 10, "y_mm": 10, "nets": ["HD1", "LD2"]},
            {"designator": "Q1", "name": "MOS", "footprint": "DFN", "x_mm": 16, "y_mm": 10, "nets": ["HD1"]},
            {"designator": "Q2", "name": "MOS", "footprint": "DFN", "x_mm": 28, "y_mm": 10, "nets": ["LD2"]},
        ],
        "tracks": [
            {"net": "HD1", "x1_mm": 10, "y1_mm": 10, "x2_mm": 16, "y2_mm": 10, "layer": "F.Cu", "width_mm": 0.3},
            {"net": "LD2", "x1_mm": 10, "y1_mm": 10, "x2_mm": 95, "y2_mm": 10, "layer": "F.Cu", "width_mm": 0.3},
        ],
        "vias": [{"net": "LD2", "x_mm": 20 + i, "y_mm": 10} for i in range(6)],
    }
    findings = {r["title"]: r for r in book_findings(g_gate, {}, {})}
    assert findings["栅极驱动回路 · HD1"]["status"] == "符合"
    assert findings["栅极驱动回路 · LD2"]["status"] == "偏离"
    assert findings["栅极驱动回路 · LD2"]["via_count"] == 6

    # 3. Differential pair impedance width mismatch check
    g_diff = {
        "components": [
            {
                "designator": "J1",
                "name": "USB-C",
                "nets": ["USB_DP", "USB_DM"],
                "pads": {"A6": "USB_DP", "A7": "USB_DM"},
                "pad_points": [
                    {"pad": "A6", "net": "USB_DP", "layer": "F.Cu", "xy": (0, 0)},
                    {"pad": "A7", "net": "USB_DM", "layer": "F.Cu", "xy": (0, 1)},
                ],
            },
            {
                "designator": "U1",
                "name": "MCU",
                "nets": ["USB_DP", "USB_DM"],
                "pads": {"1": "USB_DP", "2": "USB_DM"},
                "pad_points": [
                    {"pad": "1", "net": "USB_DP", "layer": "F.Cu", "xy": (10, 0)},
                    {"pad": "2", "net": "USB_DM", "layer": "F.Cu", "xy": (10, 1)},
                ],
            },
        ],
        "format": "kicad_pcb",
        "tracks": [
            {"net": "USB_DP", "x1_mm": 0, "y1_mm": 0, "x2_mm": 10, "y2_mm": 0, "layer": "F.Cu", "width_mm": 0.30},
            {"net": "USB_DM", "x1_mm": 0, "y1_mm": 1, "x2_mm": 10, "y2_mm": 1, "layer": "F.Cu", "width_mm": 0.30},
        ],
    }
    res = length_check(g_diff, spec_rules={"diff_90_pair_mm": [0.16, 0.15]})[0]
    assert res["status"] == "待复核" and "90Ω 阻抗线宽" in res["reason"]


def test_p1_dual_engine_delivery_requires_cpl_and_hashes_all_three(
    tmp_path, monkeypatch
):
    import zipfile
    from core import jlc_eda_cli

    v = copy.deepcopy(interface())
    v["spec"]["no_programmable_mcu"] = True
    v["spec"].pop("mcu", None)
    v["pinout"] = []

    monkeypatch.setattr(verify, "schematic", lambda *_: {"erc_errors": 0})
    monkeypatch.setattr(
        verify,
        "verify_board",
        lambda *_: {"board_sha256": "b1", "book_revision": "r1", "book_findings": []},
    )

    out = tmp_path / "hardware/out"
    out.mkdir(parents=True)
    gerber_zip = out / "demo_Gerber.zip"
    with zipfile.ZipFile(gerber_zip, "w") as zf:
        zf.writestr("Gerber_TopLayer.GTL", "G04*\n")
        zf.writestr("Drill_PTH.DRL", "M48\n")
    bom_csv = out / "demo_JLC_BOM.csv"
    bom_csv.write_text("Comment,Designator,Footprint,LCSC Part #\n10k,R1,0603,C25804\n", encoding="utf-8")
    cpl_csv = out / "demo_JLC_CPL.csv"

    # Missing CPL in JLC mode -> rejected!
    monkeypatch.setattr(
        jlc_eda_cli,
        "run_lceda_native_pcb_drc_and_export",
        lambda *a, **kw: {
            "success": True,
            "gerber_zip": str(gerber_zip),
            "jlc_bom_path": str(bom_csv),
            "jlc_cpl_path": "",
        },
    )
    with pytest.raises(ValueError, match="CPL"):
        verify.release(tmp_path, "jlc", v, "placed")

    # Present CPL -> passes and hashes Gerber, BOM, AND CPL!
    cpl_csv.write_text(
        "Designator,Mid X,Mid Y,Layer,Rotation\nR1,10.0,12.0,Top,0\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        jlc_eda_cli,
        "run_lceda_native_pcb_drc_and_export",
        lambda *a, **kw: {
            "success": True,
            "gerber_zip": str(gerber_zip),
            "jlc_bom_path": str(bom_csv),
            "jlc_cpl_path": str(cpl_csv),
        },
    )
    rel = verify.release(tmp_path, "jlc", v, "placed")
    assert set(rel["manufacturing"].keys()) == {
        "hardware/out/demo_Gerber.zip",
        "hardware/out/demo_JLC_BOM.csv",
        "hardware/out/demo_JLC_CPL.csv",
    }
    md = flow._format_stage_completion_markdown("delivery", rel)
    assert "demo_JLC_CPL.csv" in md and "纯硬件板" in md

    # KiCad mode: verifies filtered fab Gerbers + LCSC-mapped pro-BOM.csv + rotation-compensated pro-CPL.csv
    ki_dir = tmp_path / "ki_rel"
    (ki_dir / "hardware").mkdir(parents=True)
    install_contract(ki_dir, v)
    (ki_dir / "hardware/schematic_ir.json").write_text(
        json.dumps(
            {
                "components": [
                    {
                        "designator": "R1",
                        "value": "10k",
                        "package": "R_0603",
                        "lcsc_part": "C25804",
                        "pins": {"1": "VCC", "2": "GND"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (ki_dir / "hardware/board.kicad_pcb").write_text(
        '(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) '
        '(gr_rect (start 0 0) (end 48 32) (layer "Edge.Cuts")) '
        '(footprint "Resistor_SMD:R_0603_1608Metric" (layer "F.Cu") (at 10 12 90) '
        '(property "Reference" "R1") (property "Value" "10k") '
        '(pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu"))))',
        encoding="utf-8",
    )

    def fake_kicad_export_cli(args):
        s_args = [str(a) for a in args]
        if "gerbers" in s_args:
            assert "--subtract-soldermask" in s_args and "--layers" in s_args
            out_folder = Path(s_args[s_args.index("-o") + 1])
            (out_folder / "board-F_Cu.gbr").write_text("G04*\n", encoding="utf-8")
        elif "drill" in s_args:
            out_folder = Path(s_args[s_args.index("-o") + 1])
            (out_folder / "board.drl").write_text("M48\n", encoding="utf-8")
        return ""

    monkeypatch.setattr(verify, "cli", fake_kicad_export_cli)
    ki_rel = verify.release(ki_dir, "kicad", v, "placed")
    assert set(ki_rel["manufacturing"].keys()) == {
        "hardware/out/pro-Gerber.zip",
        "hardware/out/pro-BOM.csv",
        "hardware/out/pro-CPL.csv",
    }
    assert "C25804" in (ki_dir / "hardware/out/pro-BOM.csv").read_text(encoding="utf-8")
    assert "R1" in (ki_dir / "hardware/out/pro-CPL.csv").read_text(encoding="utf-8")


def test_p2_stage_scoped_toolchain_and_skills_injected_per_engine(
    tmp_path, monkeypatch
):
    from core import pro_cli
    from core.pro_eda_profile import SKILLS_ROOT

    v = interface()
    install_contract(tmp_path, v)
    st = {"reports": {}, "revision": digest(v), "confirmed": v}

    # 1. Schematic stage: engine-specific schematic tools & skills injected, no Freerouting leak.
    b_jlc_sch = flow.brief(tmp_path, "schematic", "jlc", "绘制原理图", st)
    assert "run_jlc_schematic_stage" in b_jlc_sch
    assert "enterprise-schematic-standard/SKILL.md" in b_jlc_sch
    assert "run_lceda_native_freerouting" not in b_jlc_sch

    b_ki_sch = flow.brief(tmp_path, "schematic", "kicad", "绘制原理图", st)
    assert "fetch_lcsc_component" in b_ki_sch
    assert "run_kicad_schematic_stage" in b_ki_sch
    assert "run_freerouting_autoroute" not in b_ki_sch

    # 2. PCB routing stage: Freerouting v2.6 + engine-specific DRC injected.
    b_jlc_pcb = flow.brief(tmp_path, "pcb", "jlc", "完成布线与覆铜", st)
    assert "run_lceda_native_freerouting" in b_jlc_pcb
    assert "pcb-design-skill/SKILL.md" in b_jlc_pcb

    b_ki_pcb = flow.brief(tmp_path, "pcb", "kicad", "完成布线与覆铜", st)
    assert "run_freerouting_autoroute" in b_ki_pcb
    assert "kicad-cli pcb drc" in b_ki_pcb

    # 3. Antigravity CLI mounts --add-dir <SKILLS_ROOT> in pro_cli.execute_stage.
    captured_cmds = []
    monkeypatch.setattr(pro_cli.shutil, "which", lambda *a, **kw: "/usr/bin/agy")
    monkeypatch.setattr(pro_cli, "check_llm_quota_and_access", lambda **kw: None)
    monkeypatch.setattr(pro_cli, "record_token_usage", lambda **kw: None)

    def fake_agy_stream(cmd, cwd, env):
        captured_cmds.append(list(cmd))
        yield {
            "_kind": "event",
            "payload": {
                "event": "result",
                "result": {"status": "SUCCESS", "response": "ok"},
            },
        }
        yield {"_kind": "process_exit", "returncode": 0}

    monkeypatch.setattr(pro_cli, "_execute_agy_stream_once", fake_agy_stream)
    out = pro_cli.execute_stage(
        tmp_path,
        tmp_path,
        "test prompt",
        "msg",
        "pcb",
        "owner",
        "pro",
        {"design_engine": "antigravity_cli", "agy_model": "gemini-2.5-pro"},
        lambda _: None,
    )
    assert out == "ok"
    assert "--add-dir" in captured_cmds[0]
    add_idx = captured_cmds[0].index("--add-dir")
    assert Path(captured_cmds[0][add_idx + 1]).resolve() == SKILLS_ROOT.resolve()


def test_p2_cli_streams_live_tool_trace_cli_log_and_delta_for_codex_and_agy(
    tmp_path, monkeypatch
):
    from core import pro_cli
    from core.copilot_engine import get_copilot_history

    monkeypatch.setattr(pro_cli.shutil, "which", lambda *a, **kw: "/usr/bin/fake-cli")
    monkeypatch.setattr(pro_cli, "official_codex_env", lambda *_: {})
    monkeypatch.setattr(pro_cli, "check_llm_quota_and_access", lambda **kw: None)
    monkeypatch.setattr(pro_cli, "record_token_usage", lambda **kw: None)

    # 1. Codex CLI stream -> tool_start, tool_end, cli_log, delta
    def fake_codex_stream(cmd, cwd, env):
        assert cmd[cmd.index("--model") + 1] == "gpt-6.3-astra"
        assert 'model_reasoning_effort="xhigh"' in cmd
        yield {
            "_kind": "event",
            "payload": {"type": "thread.started", "thread_id": "th_12345678"},
        }
        yield {
            "_kind": "event",
            "payload": {
                "type": "item.started",
                "item": {
                    "id": "call_1",
                    "type": "command_execution",
                    "command": "python3 -c 'print(42)'",
                },
            },
        }
        yield {
            "_kind": "event",
            "payload": {
                "type": "item.completed",
                "item": {
                    "id": "call_1",
                    "type": "command_execution",
                    "command": "python3 -c 'print(42)'",
                    "exit_code": 0,
                    "aggregated_output": "42\n",
                },
            },
        }
        yield {
            "_kind": "event",
            "payload": {
                "type": "item.completed",
                "item": {"id": "msg_1", "type": "agent_message", "text": "Codex 阶段执行完毕"},
            },
        }
        yield {
            "_kind": "event",
            "payload": {
                "type": "turn.completed",
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
        }
        yield {"_kind": "process_exit", "returncode": 0}

    monkeypatch.setattr(pro_cli, "_execute_cli_stream_once", fake_codex_stream)
    codex_events = []
    reply_codex = pro_cli.execute_stage(
        tmp_path,
        tmp_path,
        "prompt",
        "msg",
        "pcb",
        "owner",
        "pro",
        {"design_engine": "codex_cli"},
        codex_events.append,
    )
    assert reply_codex == "Codex 阶段执行完毕"
    assert any(e["type"] == "tool_start" and e["call_id"] == "call_1" for e in codex_events)
    assert any(
        e["type"] == "tool_end" and e["call_id"] == "call_1" and e["ok"] is True
        for e in codex_events
    )
    assert any(e["type"] == "cli_log" for e in codex_events)
    assert any(
        e["type"] == "delta" and "Codex 阶段执行完毕" in e["content"]
        for e in codex_events
    )

    # 2. Antigravity CLI stream inside stream_pro -> tool_trace & cli_log persisted to SSE + copilot_history.json
    def fake_agy_stream(cmd, cwd, env):
        work_dir = Path(cwd)
        v = interface()
        for k in ("spec", "pinout"):
            (work_dir / f"{k}.json").write_text(
                json.dumps(v[k], ensure_ascii=False), encoding="utf-8"
            )
        yield {
            "_kind": "event",
            "payload": {
                "event": "init",
                "conversation_id": "conv_abcdef12",
                "init": {"model": "gemini-2.5-pro"},
            },
        }
        yield {
            "_kind": "event",
            "payload": {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "step_index": 1,
                    "state": "ACTIVE",
                    "tool_info": {
                        "name": "write_file",
                        "parameters": {"Path": str(work_dir / "spec.json")},
                    },
                },
            },
        }
        yield {
            "_kind": "event",
            "payload": {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "step_index": 1,
                    "state": "DONE",
                    "duration_seconds": 0.4,
                    "tool_info": {
                        "name": "write_file",
                        "parameters": {"Path": str(work_dir / "spec.json")},
                        "output": "Wrote spec.json",
                    },
                },
            },
        }
        yield {
            "_kind": "event",
            "payload": {
                "event": "step_update",
                "step_update": {
                    "step_type": "agent_response",
                    "text_delta": "已完成需求整理并生成接口表。",
                },
            },
        }
        yield {
            "_kind": "event",
            "payload": {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "conversation_id": "conv_abcdef12",
                    "response": "已完成需求整理并生成接口表。",
                },
            },
        }
        yield {"_kind": "process_exit", "returncode": 0}

    monkeypatch.setattr(pro_cli, "_execute_agy_stream_once", fake_agy_stream)
    monkeypatch.setattr(
        "core.model_router.get_tier_model_config",
        lambda *_: {"design_engine": "antigravity_cli", "agy_model": "gemini-2.5-pro"},
    )

    sse_events = list(
        flow.stream_pro(
            tmp_path,
            "设计 STM32 温湿度板",
            "owner",
            "pro",
            "jlc",
        )
    )
    assert any(e["type"] == "tool_start" for e in sse_events)
    assert any(e["type"] == "tool_end" for e in sse_events)
    assert any(e["type"] == "cli_log" for e in sse_events)
    assert any(e["type"] == "delta" for e in sse_events)

    final_ev = sse_events[-1]
    assert final_ev["type"] == "approval_required"
    assert len(final_ev.get("tool_trace", [])) == 1
    assert final_ev["tool_trace"][0]["status"] == "done"
    assert "会话启动" in final_ev.get("cli_log", "")
    # Pending-only requirements turn did not write root engineering files -> no false snapshot_id
    assert "snapshot_id" not in final_ev

    hist_pcb = get_copilot_history(str(tmp_path))["pcb"]
    assert hist_pcb[-1]["tool_trace"][0]["tool"] == "write_file"
    assert "会话启动" in hist_pcb[-1]["cli_log"]


def test_p2_snapshot_rollback_and_clear_history_sync_pro_state_dual_engine(
    tmp_path, monkeypatch
):
    from core.copilot_engine import (
        _capture_workspace_snapshot,
        clear_copilot_history,
        rollback_copilot_snapshot,
    )

    monkeypatch.setattr(
        "core.model_router.get_tier_model_config",
        lambda *_: {"design_engine": "codex_cli"},
    )
    monkeypatch.setattr(
        verify,
        "schematic",
        lambda *_: {
            "erc_errors": 0,
            "erc_warnings": 0,
            "ir_pads": 4,
            "preview": "hardware/out/render_2d_sch.svg",
        },
    )
    fake_geom = {
        "outline": [0, 0, 48, 32],
        "components": [
            {
                "designator": "U1",
                "footprint": "SO",
                "x_mm": 10.0,
                "y_mm": 10.0,
                "angle_deg": 0.0,
                "layer": "F.Cu",
            }
        ],
    }
    monkeypatch.setattr(
        verify,
        "board",
        lambda root, mode: (Path(root) / "hardware/jlc_eda/demo/P1.epcb2", fake_geom)
        if (Path(root) / "hardware/jlc_eda/demo/P1.epcb2").is_file()
        else (_ for _ in ()).throw(ValueError("no pcb")),
    )
    monkeypatch.setattr(
        verify,
        "verify_layout",
        lambda *_: {
            "board": "hardware/jlc_eda/demo/P1.epcb2",
            "board_sha256": "b_lay",
            "book_revision": verify.book_revision(),
            "layout": verify.layout_signature(fake_geom),
            "layout_snapshot": {"components": {}, "outline": {}},
            "positions": [("U1", 10.0, 10.0, "F.Cu")],
            "board_size_mm": [48.0, 32.0],
            "layer_count": 2,
            "preview": "hardware/out/render_2d_pcb.svg",
            "position_report": "hardware/out/pro-layout-positions.json",
            "book_findings": [],
        },
    )

    def fake_stage_exec(cwd, project, prompt, message, module, username, role, cfg, emit):
        w = Path(cwd)
        if "只承担需求与板级接口" in prompt:
            v = interface()
            for k in ("spec", "pinout"):
                (w / f"{k}.json").write_text(
                    json.dumps(v[k], ensure_ascii=False), encoding="utf-8"
                )
            return "需求契约草案就绪"
        if "只承担原理图" in prompt:
            jdir = w / "hardware/jlc_eda/demo"
            jdir.mkdir(parents=True, exist_ok=True)
            (w / "hardware/schematic_ir.json").write_text(
                json.dumps({"components": [{"designator": "U1", "pins": {"1": "VCC"}}]}),
                encoding="utf-8",
            )
            (jdir / "demo.eprj3").write_text(
                json.dumps({"name": "demo", "profile": {"schematics": {"s1": {}}}}),
                encoding="utf-8",
            )
            (jdir / "S1.esch2").write_text("DOCHEAD||SCH_PAGE|\n", encoding="utf-8")
            return "嘉立创原理图绘制完成"
        if "只承担板框与关键布局" in prompt:
            jdir = w / "hardware/jlc_eda/demo"
            jdir.mkdir(parents=True, exist_ok=True)
            (jdir / "P1.epcb2").write_text("DOCHEAD||PCB|\n", encoding="utf-8")
            return "嘉立创布局完成"
        return "ok"

    monkeypatch.setattr(flow, "execute_stage", fake_stage_exec)

    # Turn 1: requirements proposal (no root engineering files changed yet)
    ev1 = list(flow.stream_pro(tmp_path, "新建温湿度板", "owner", "pro", "jlc"))[-1]
    assert ev1["type"] == "approval_required"
    req_tid = ev1["thread_id"]
    assert "snapshot_id" not in ev1

    # Turn 2: approve requirements -> writes spec.json/pinout.json/bsp_pinout.h & runs JLC schematic
    ev2 = list(
        flow.stream_pro(
            tmp_path,
            "",
            "owner",
            "pro",
            "jlc",
            decision={"thread_id": req_tid, "approved": True, "cancelled": False},
        )
    )[-1]
    assert ev2["type"] == "approval_required"
    sch_tid = ev2["thread_id"]
    snap_id = ev2.get("snapshot_id", "")
    assert snap_id.startswith("snap_")
    assert "spec.json" in ev2["changed_files"]
    assert "hardware/jlc_eda/demo/S1.esch2" in ev2["changed_files"]
    assert "hardware/jlc_eda/demo/demo.eprj3" in ev2["changed_files"]
    # Internal workflow file must never pollute user-facing changed_files badge or diff text
    assert all(not f.startswith(".virgil-pro/") for f in ev2["changed_files"])
    assert ".virgil-pro/workflow.json" not in ev2["diff"]

    # Rollback Turn 2 snapshot -> removes newly created JLC & contract files AND restores Turn 1 pending proposal!
    rb = rollback_copilot_snapshot(str(tmp_path), snap_id)
    assert rb["success"] is True
    assert not (tmp_path / "spec.json").exists()
    assert not (tmp_path / "hardware/jlc_eda/demo/S1.esch2").exists()
    st_after_rb = flow.load(tmp_path)
    assert st_after_rb["revision"] == ""
    assert st_after_rb["pending"]["id"] == req_tid
    assert st_after_rb["pending"]["stage"] == "requirements"

    # Re-approve Turn 2 (requirements -> schematic) and Turn 3 (approve schematic -> layout)
    ev2_again = list(
        flow.stream_pro(
            tmp_path,
            "",
            "owner",
            "pro",
            "jlc",
            decision={"thread_id": req_tid, "approved": True, "cancelled": False},
        )
    )[-1]
    ev3 = list(
        flow.stream_pro(
            tmp_path,
            "",
            "owner",
            "pro",
            "jlc",
            decision={
                "thread_id": ev2_again["thread_id"],
                "approved": True,
                "cancelled": False,
            },
        )
    )[-1]
    assert ev3["type"] == "approval_required"
    assert flow.load(tmp_path)["reports"]["schematic"]["status"] == "通过"
    assert flow.load(tmp_path)["pending"]["stage"] == "layout"

    # Create a dummy staging dir + multi-sheet KiCad sub-sheet to verify snapshot & archive-clear behavior
    staging_dummy = tmp_path / ".virgil-pro/staging/layout"
    staging_dummy.mkdir(parents=True, exist_ok=True)
    sub_sch = tmp_path / "hardware/subsheets/power.kicad_sch"
    sub_sch.parent.mkdir(parents=True, exist_ok=True)
    sub_sch.write_text("(kicad_sch)", encoding="utf-8")
    assert "hardware/subsheets/power.kicad_sch" in _capture_workspace_snapshot(str(tmp_path))

    # Archive clear (default New Chat / Clear button): clears pending & staging, preserves confirmed schematic report
    clear_copilot_history(str(tmp_path), module="pcb", username="owner", archive=True)
    assert not (tmp_path / ".virgil-pro/staging").exists()
    st_archived = flow.load(tmp_path)
    assert st_archived["pending"] is None
    assert st_archived["reports"]["schematic"]["status"] == "通过"

    # Non-archive full reset: removes .virgil-pro/workflow.json completely
    clear_copilot_history(str(tmp_path), module="pcb", username="owner", archive=False)
    assert not flow.state_file(tmp_path).exists()
