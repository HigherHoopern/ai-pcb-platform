#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""企业级原理图设计规范知识库 (SCH-STD-01~12)、确定性审计器 (R17~R20 & SCH-P0/P1)
以及「先确认原理图、再画 PCB 版图」两步门禁端到端测试。
"""

from __future__ import annotations

import json
import os


def test_schematic_spec_kb_and_stage_aware_injection():
    from core.design_spec_engine import get_kb_overview, lookup_design_spec
    from core.schematic_spec_engine import (
        format_schematic_spec_for_prompt,
        get_schematic_kb_overview,
        load_schematic_spec_cards,
        lookup_schematic_spec,
    )
    from core.virgil_custom.engineering_lessons import format_lessons_for_prompt

    ov = get_schematic_kb_overview()
    assert ov["available"] is True
    assert ov["total_cards"] == 12
    assert ov["p0_cards"] == 8

    cards = load_schematic_spec_cards()
    assert len(cards) == 12
    ids = {c["id"] for c in cards}
    assert "SCH-STD-02" in ids  # 左进右出 + 禁四线十字交叉节点
    assert "SCH-STD-05" in ids  # 工业降额

    # 主 KB overview 与 lookup_design_spec 均已贯通原理图规范
    main_ov = get_kb_overview()
    assert main_ov["schematic_spec_kb"]["total_cards"] == 12

    direct = lookup_design_spec("SCH-STD-02")
    assert direct["ok"] is True
    assert direct["schematic_spec_results"][0]["id"] == "SCH-STD-02"

    kw = lookup_schematic_spec("十字交叉 降额")
    assert kw["ok"] is True
    assert kw["matched_count"] >= 2

    # 工序感知：原理图工序注入 SCH-STD，纯 PCB 布线工序自动退场 0 Token
    sch_md = format_schematic_spec_for_prompt("设计 Type-C 100W Buck-Boost 快充板", stage="schematic")
    assert "SCH-STD-02" in sch_md
    assert "SCH-STD-05" in sch_md

    pcb_only_md = format_schematic_spec_for_prompt("设计 Type-C 100W Buck-Boost 快充板", stage="routing")
    assert pcb_only_md == ""

    merged_sch = format_lessons_for_prompt("设计 Type-C 100W Buck-Boost 快充板", stage="schematic")
    assert "企业级原理图设计规范与工业降额底座" in merged_sch


def test_linter_r17_to_r20_ground_ties_derating_and_vague_packages():
    from core.virgil_custom.electrical_linter import run_electrical_semantic_lint

    bad_ir = {
        "board_spec": {"layers": 4, "width_mm": 75.0, "height_mm": 45.0},
        "components": [
            {
                "designator": "U1",
                "value": "PY32F032K18",
                "package": "QFN-32-4x4",
                "lcsc_part": "C5443180",
                "zone": "center_mcu",
                "pins": {"1": "VCC_3V3", "2": "GND", "3": "I2C_SDA", "4": "I2C_SCL"},
            },
            {
                "designator": "U2",
                "value": "SW6306V",
                "package": "SMD",  # R17 P0: 模糊占位封装
                "lcsc_part": "C9900105803",
                "zone": "power_stage",
                "pins": {
                    "1": "VBUS_20V",
                    "2": "PGND",  # R17 P0: PGND 与 GND 无任何汇接路径
                    "3": "I2C_SDA",
                    "4": "I2C_SCL",
                    "5": "VCC_3V3",
                    "6": "VBUS_20V",
                    "7": "PGND",
                    "8": "PGND",
                },
            },
            {
                "designator": "C1",
                "value": "100nF/50V X7R",
                "package": "0603",
                "lcsc_part": "C14663",
                "pins": {"1": "VCC_3V3", "2": "GND"},
            },
            {
                "designator": "C2",
                "value": "10uF/25V Y5V",  # R18 P1: 20V 轨仅 25V (<1.5x=30V) 且用了 Y5V
                "package": "0805",
                "lcsc_part": "C19702",
                "pins": {"1": "VBUS_20V", "2": "PGND"},
            },
            {
                "designator": "R1",
                "value": "4.7K",
                "package": "0603",
                "lcsc_part": "C23162",
                "pins": {"1": "I2C_SDA", "2": "VCC_3V3"},
            },
            {
                "designator": "R2",
                "value": "4.7K",
                "package": "0603",
                "lcsc_part": "C23162",
                "pins": {"1": "I2C_SCL", "2": "VCC_3V3"},
            },
            {
                "designator": "R_BURN",
                "value": "500R",  # R18 P0: 20V^2 / 500 = 0.8W > 0603 0.1W 额定值，上电必烧！
                "package": "0603",
                "lcsc_part": "C25804",
                "pins": {"1": "VBUS_20V", "2": "GND"},
            },
        ],
    }

    rep = run_electrical_semantic_lint(bad_ir)
    by_rule = {}
    for iss in rep.issues:
        by_rule.setdefault(iss.rule_id, []).append(iss)

    assert "R17" in by_rule
    assert any(i.severity == "P0" and "模糊占位封装" in i.title for i in by_rule["R17"])
    assert any(i.severity == "P0" and "异名地平面域" in i.title for i in by_rule["R17"])
    assert "R18" in by_rule
    assert any(i.severity == "P0" and "超功率" in i.title for i in by_rule["R18"])
    assert any(i.severity == "P1" and "Y5V" in i.title for i in by_rule["R18"])
    assert "R19" in by_rule  # MCU 未引出 SWD/UART 调试口
    assert "R20" in by_rule  # VBUS_20V 缺少 layout_directives


def test_schematic_spec_auditor_4way_cross_junction_and_layout_directives(tmp_path):
    from core.schematic_ir import build_custom_schematic_ir
    from core.schematic_spec_auditor import audit_project_schematic_spec

    proj_dir = str(tmp_path / "sch_audit_demo")
    hw_dir = os.path.join(proj_dir, "hardware")
    out_dir = os.path.join(hw_dir, "out")
    os.makedirs(out_dir, exist_ok=True)

    spec = {"project_name": "SchAuditDemo", "mechanical": {"layers": 4, "width_mm": 80, "height_mm": 50}}
    ir = build_custom_schematic_ir(
        project_dir=proj_dir,
        spec=spec,
        pinout=[],
        components=[
            {"designator": "J1", "value": "TYPE-C", "package": "USB-C-SMD-16P", "zone": "edge_left", "pins": {"A4": "VBUS_20V", "A6": "USB_DP", "A7": "USB_DM", "A1": "GND"}},
            {"designator": "U1", "value": "STM32G070", "package": "LQFP-48", "zone": "center_mcu", "pins": {"1": "VBUS_20V", "2": "USB_DP", "3": "USB_DM", "4": "GND"}},
        ],
    )
    # build_custom_schematic_ir 自动合成了 layout_directives
    assert len(ir.get("layout_directives") or []) >= 2

    # 写入含非法「四线十字交叉连接点」的 .kicad_sch
    bad_sch = os.path.join(hw_dir, "SchAuditDemo.kicad_sch")
    with open(bad_sch, "w", encoding="utf-8") as f:
        f.write(
            "(kicad_sch\n"
            "  (wire (pts (xy 50 100) (xy 150 100)))\n"
            "  (wire (pts (xy 100 60) (xy 100 140)))\n"
            "  (junction (at 100 100))\n"
            ")\n"
        )
    with open(os.path.join(out_dir, "erc.json"), "w", encoding="utf-8") as f:
        json.dump({"error_count": 0, "warning_count": 0, "violations": []}, f)

    rep_bad = audit_project_schematic_spec(proj_dir)
    assert rep_bad["passed"] is False
    assert rep_bad["p0_count"] == 1
    assert rep_bad["issues"][0]["rule_id"] == "SCH-P0-03"

    # 改为标准错开「双 T 型节点」后应 0 P0 通过！
    with open(bad_sch, "w", encoding="utf-8") as f:
        f.write(
            "(kicad_sch\n"
            "  (wire (pts (xy 50 100) (xy 150 100)))\n"
            "  (wire (pts (xy 95 60) (xy 95 100)))\n"
            "  (wire (pts (xy 105 100) (xy 105 140)))\n"
            "  (junction (at 95 100))\n"
            "  (junction (at 105 100))\n"
            ")\n"
        )
    rep_ok = audit_project_schematic_spec(proj_dir)
    assert rep_ok["passed"] is True
    assert rep_ok["p0_count"] == 0


def test_two_stage_schematic_first_gate_and_left_to_right_flow(tmp_path, monkeypatch):
    from core.jlc_eda_cli import (
        _plan_native_schematic_layout,
        classify_hardware_stage_intent,
        confirm_schematic_lock,
        run_jlc_place_route_stage,
        save_project_workflow_state,
    )

    # 1. 验证图面「左进右出」列分布：edge_left 在左，center_mcu 居中，edge_right 在右
    _, planned = _plan_native_schematic_layout([
        {"designator": "J_IN", "lcsc_part": "C2765186", "zone": "edge_left", "pins": {"1": "VIN", "2": "GND"}},
        {"designator": "U_MCU", "lcsc_part": "C8734", "zone": "center_mcu", "pins": {str(i): f"N{i}" for i in range(1, 20)}},
        {"designator": "J_OUT", "lcsc_part": "C124375", "zone": "edge_right", "pins": {"1": "VOUT", "2": "GND"}},
    ])
    pos = {x["designator"]: x for x in planned}
    assert pos["J_IN"]["x"] < pos["U_MCU"]["x"] < pos["J_OUT"]["x"]

    # 2. 验证两步流程意图分类与硬门禁拦截
    proj_dir = str(tmp_path / "two_stage_proj")
    os.makedirs(os.path.join(proj_dir, "hardware", "out"), exist_ok=True)
    with open(os.path.join(proj_dir, "spec.json"), "w", encoding="utf-8") as f:
        json.dump({"project_name": "TwoStageDemo", "mechanical": {"layers": 2, "width_mm": 60, "height_mm": 40}}, f)
    with open(os.path.join(proj_dir, "pinout.json"), "w", encoding="utf-8") as f:
        json.dump([], f)

    # 新工程首次开画 -> 必须先进入 schematic_only
    assert classify_hardware_stage_intent(proj_dir, "确认，按推荐开画") == "schematic_only"

    # Stage A 环境变量激活期间，任何调用 run_jlc_place_route_stage 均被硬门禁拦截
    monkeypatch.setenv("VULCAN_STAGE_GATE", "schematic_only")
    blocked = run_jlc_place_route_stage(proj_dir, auto_lock_schematic_if_ready=True)
    assert blocked["success"] is False
    assert blocked["schematic_confirmation_required"] is True
    monkeypatch.delenv("VULCAN_STAGE_GATE", raising=False)

    # Stage A 原理图落盘后 (schematic_generated=True, schematic_locked=False)：
    save_project_workflow_state(proj_dir, {"stage": "schematic_generated", "schematic_generated": True, "schematic_locked": False})
    # 用户要求修改原理图 -> 仍保持 schematic_only
    assert classify_hardware_stage_intent(proj_dir, "请把原理图里的 R1 改成 10k 电阻") == "schematic_only"
    # 用户仅打招呼 -> 仍保持 schematic_only，绝不误触发画 PCB
    assert classify_hardware_stage_intent(proj_dir, "你好") == "schematic_only"
    # 用户确认原理图并要求画 PCB -> 解锁进入 unlock_and_run_pcb
    assert classify_hardware_stage_intent(proj_dir, "原理图已审阅确认无误，开始画 PCB") == "unlock_and_run_pcb"

    confirm_schematic_lock(proj_dir, locked=True)
    assert classify_hardware_stage_intent(proj_dir, "微调一下走线") == "pcb_unlocked"
