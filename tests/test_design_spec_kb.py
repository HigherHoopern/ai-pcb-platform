#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""企业 60 篇 PCB 设计规范知识库、全版本路由引擎与 P0/P1 确定性审计器全量测试。"""

import os
import tempfile

from core.design_spec_engine import (
    detect_board_features,
    format_design_spec_for_prompt,
    get_kb_overview,
    get_parametric_constraints,
    load_spec_cards,
    load_spec_chapters,
    lookup_design_spec,
)
from core.pcb_spec_auditor import (
    _extract_kicad_geometry,
    audit_project_pcb_spec,
    run_pcb_spec_audit_on_geometry,
)
from core.virgil_custom.electrical_linter import run_electrical_semantic_lint
from core.virgil_custom.engineering_lessons import format_lessons_for_prompt


def test_kb_all_60_chapters_compiled_and_supplemented():
    ov = get_kb_overview()
    assert ov["available"] is True
    assert ov["total_chapters"] == 60
    assert ov["total_cards"] == 60
    assert ov["total_diagrams"] >= 300
    assert set(ov["supplemented_chapters"]) == {"CH48", "CH49", "CH50", "CH51", "CH52"}

    chs = load_spec_chapters()
    cards = load_spec_cards(only_enabled=False)
    assert len(chs) == 60
    assert len(cards) == 60
    for ch in chs:
        assert ch["char_count"] >= 100, f"Chapter {ch['code']} should not be empty"
    for card in cards:
        assert card["dos"], f"Card {card['id']} must have actionable dos"


def test_feature_routing_precision_and_negation_guard():
    # 1. 工业网关场景命中多接口
    det_ind = detect_board_features(
        "工业网关主控板，RK3588 BGA，DDR4，千兆网口 RJ45，RS485，CAN总线，HDMI，Wi-Fi蓝牙天线"
    )
    feats = set(det_ind["features"])
    for expected in ("always_on", "bga", "ddr4", "ethernet", "hdmi", "rs232_can_485", "rf_wifi_bt", "impedance"):
        assert expected in feats
    assert "optical" not in feats
    assert "vga" not in feats

    # 2. 否定语境防误触发
    det_neg = detect_board_features("普通双层STM32控制板，规避BGA封装，无需HDMI，不含DDR4，不要PCIe")
    neg_feats = set(det_neg["features"])
    assert "bga" not in neg_feats
    assert "hdmi" not in neg_feats
    assert "ddr4" not in neg_feats
    assert "pcie" not in neg_feats


def test_prompt_token_budget_compression():
    ctx = "140W Type-C PD3.1 双向升降压 Buck-Boost 快充板，带 USB-A、SPI Flash、LDO 与 STM32 复位"
    for stage in ("spec", "schematic", "placement", "routing", "dfm", "critic"):
        full_md = format_design_spec_for_prompt(ctx, stage=stage, compact=False, max_chars=4800)
        compact_md = format_design_spec_for_prompt(ctx, stage=stage, compact=True, max_chars=2400)
        assert "企业级 PCB 设计规范底座" in full_md
        assert "lookup_design_spec" in full_md
        assert len(full_md) <= 4900, f"Stage {stage} exceeded full budget: {len(full_md)}"
        assert len(compact_md) <= 2500, f"Stage {stage} exceeded compact budget: {len(compact_md)}"
        # 确保无关专题（如光口/VGA/DDR4）未混入
        assert "SPEC-CH29" not in full_md
        assert "SPEC-CH27" not in full_md
        assert "SPEC-CH40" not in full_md


def test_lookup_design_spec_and_diagrams():
    # 全量目录查询
    cat = lookup_design_spec("")
    assert cat["ok"] is True
    assert cat["total_chapters"] == 60
    assert len(cat["catalog"]) == 60

    # 中文复合关键词 + 原页示意图按需渲染
    res = lookup_design_spec("网口 变压器 挖空", include_diagrams=True, max_results=2)
    assert res["ok"] is True
    assert res["results"]
    top = res["results"][0]
    assert top["code"] == "CH24"
    assert len(top["rendered_diagrams"]) >= 1
    assert os.path.isfile(top["rendered_diagrams"][0]["image_path"])

    # 补齐章节直查
    ch49 = lookup_design_spec(chapter_no=49)
    assert ch49["ok"] is True
    assert ch49["results"][0]["code"] == "CH49"
    assert ch49["results"][0]["is_supplemented"] is True

    # 参数化约束表
    pc = get_parametric_constraints(["type_c", "ethernet", "rf_wifi_bt"], layers=4, copper_oz="1oz")
    assert pc["mil_per_amp_10c_rise"] == 20.0
    assert pc["active_impedance_targets_ohm"]["type_c"] == 90
    assert pc["active_impedance_targets_ohm"]["ethernet"] == 100
    assert pc["active_impedance_targets_ohm"]["rf_wifi_bt"] == 50


def test_schematic_linter_r13_to_r16():
    ir = {
        "components": [
            {
                "designator": "U1",
                "name": "MCU",
                "value": "STM32G030C8T6",
                "package": "LQFP-48",
                "pins": {
                    "1": "VDD_3V3",
                    "2": "GND",
                    "3": "MCU_NRST",
                    "4": "USB_DP",
                    "5": "CANH",
                    "6": "CANL",
                },
            },
            # R13 P0: 孤立无源晶振未连任何 IC
            {
                "designator": "Y1",
                "name": "8MHz Crystal",
                "value": "8MHz",
                "package": "SMD-3225",
                "pins": {"1": "XTAL_ORPHAN_1", "2": "XTAL_ORPHAN_2"},
            },
            # R14 P0: 光耦原副边同接 GND 短接隔离屏障
            {
                "designator": "U2",
                "name": "Optocoupler",
                "value": "PC817C",
                "package": "SOP-4",
                "pins": {"1": "OPTO_IN", "2": "GND", "3": "GND", "4": "OPTO_OUT"},
            },
        ]
    }
    report = run_electrical_semantic_lint(ir)
    rule_ids = {(i.rule_id, i.severity) for i in report.issues}
    assert ("R13", "P0") in rule_ids
    assert ("R14", "P0") in rule_ids
    assert ("R15", "P0") in rule_ids  # USB_DP 缺 USB_DM
    assert ("R16", "P1") in rule_ids  # CANH/CANL 缺 120Ω & NRST 缺滤波电容
    assert report.passed is False


def test_pcb_spec_auditor_all_6_p0_redlines_and_clean_pass():
    # 1. 构造同时触发 6 项 P0 红线的几何模型
    bad_geom = {
        "format": "synthetic",
        "source_file": "bad.kicad_pcb",
        "layer_count": 4,
        "board_bbox_mm": (0.0, 0.0, 50.0, 40.0),
        "components": [
            # PCB-P0-04: 非接插件越出板框 > 0.5mm
            {"id": "R1", "designator": "R1", "name": "10k", "footprint": "0603", "x_mm": 55.0, "y_mm": 20.0, "angle_deg": 45.0, "layer": "F.Cu", "nets": ["SIG1"]},
        ],
        "tracks": [
            # PCB-P0-01: 极细线宽 < 3mil (0.05mm)
            {"net": "SIG1", "layer": "F.Cu", "x1_mm": 10.0, "y1_mm": 10.0, "x2_mm": 15.0, "y2_mm": 10.0, "width_mm": 0.05},
            # PCB-P0-03: 与上一段在 (15,10) 形成 45° 锐角折返
            {"net": "SIG1", "layer": "F.Cu", "x1_mm": 15.0, "y1_mm": 10.0, "x2_mm": 12.0, "y2_mm": 13.0, "width_mm": 0.15},
            # PCB-P0-06: 走线越出板框边缘 (x2=52.0 > 50.12)
            {"net": "SIG2", "layer": "F.Cu", "x1_mm": 45.0, "y1_mm": 20.0, "x2_mm": 52.0, "y2_mm": 20.0, "width_mm": 0.20},
        ],
        "vias": [
            # PCB-P0-02: 钻孔 0.10mm < 0.15mm 且孔环 0.05mm < 0.075mm
            {"net": "GND", "x_mm": 20.0, "y_mm": 20.0, "drill_mm": 0.10, "size_mm": 0.20},
        ],
        "pour_nets": [],  # PCB-P0-05: 4 层板缺失 GND 铺铜
    }
    res_bad = run_pcb_spec_audit_on_geometry(bad_geom, expected_layers=4)
    p0_ids = {i["rule_id"] for i in res_bad["issues"] if i["severity"] == "P0"}
    assert res_bad["passed"] is False
    assert p0_ids == {"PCB-P0-01", "PCB-P0-02", "PCB-P0-03", "PCB-P0-04", "PCB-P0-05", "PCB-P0-06"}

    # 2. 构造合规 4 层几何模型（0 P0 / 0 P1）
    good_geom = {
        "format": "synthetic",
        "source_file": "good.kicad_pcb",
        "layer_count": 4,
        "board_bbox_mm": (0.0, 0.0, 50.0, 40.0),
        "components": [
            {"id": "U1", "designator": "U1", "name": "MCU", "footprint": "QFN-32", "x_mm": 25.0, "y_mm": 20.0, "angle_deg": 0.0, "layer": "F.Cu", "nets": ["SIG1", "GND"]},
            {"id": "R1", "designator": "R1", "name": "10k", "footprint": "0603", "x_mm": 15.0, "y_mm": 15.0, "angle_deg": 90.0, "layer": "F.Cu", "nets": ["SIG1"]},
        ],
        "tracks": [
            {"net": "SIG1", "layer": "F.Cu", "x1_mm": 15.0, "y1_mm": 15.0, "x2_mm": 20.0, "y2_mm": 15.0, "width_mm": 0.15},
            {"net": "SIG1", "layer": "F.Cu", "x1_mm": 20.0, "y1_mm": 15.0, "x2_mm": 25.0, "y2_mm": 20.0, "width_mm": 0.15},  # 135° 钝角
        ],
        "vias": [
            {"net": "GND", "x_mm": 22.0, "y_mm": 20.0, "drill_mm": 0.30, "size_mm": 0.60},
        ],
        "pour_nets": ["GND"],
    }
    res_good = run_pcb_spec_audit_on_geometry(good_geom, expected_layers=4)
    assert res_good["passed"] is True
    assert res_good["p0_count"] == 0
    assert res_good["p1_count"] == 0


def test_kicad_pcb_parser_and_audit():
    kicad_sample = '''(kicad_pcb (version 20240108)
  (layers
    (0 "F.Cu" signal)
    (1 "In1.Cu" power)
    (2 "In2.Cu" power)
    (31 "B.Cu" signal)
  )
  (net 0 "")
  (net 1 "GND")
  (net 2 "SIG_A")
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts"))
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 10 10 0)
    (fp_text reference "R1") (fp_text value "10k")
    (pad "1" smd rect (net 2 "SIG_A"))
  )
  (segment (start 10 10) (end 20 10) (width 0.15) (layer "F.Cu") (net 2))
  (via (at 15 15) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))
  (zone (net 1) (net_name "GND") (layer "In1.Cu"))
)'''
    with tempfile.NamedTemporaryFile("w", suffix=".kicad_pcb", delete=False, encoding="utf-8") as tf:
        tf.write(kicad_sample)
        tmp_path = tf.name
    try:
        geom = _extract_kicad_geometry(tmp_path)
        assert geom["layer_count"] == 4
        assert geom["board_bbox_mm"] == (0.0, 0.0, 40.0, 30.0)
        assert len(geom["components"]) == 1
        assert "GND" in geom["pour_nets"]
        res = run_pcb_spec_audit_on_geometry(geom)
        assert res["passed"] is True
        assert res["p0_count"] == 0
    finally:
        os.unlink(tmp_path)


def test_cross_edition_wiring_all_3_editions():
    # 1. 统一两层注入器（实战经验 + 60 篇企业规范底座）
    unified = format_lessons_for_prompt("Type-C Buck-Boost 快充板", stage="all", compact=False)
    assert "项目实战经验军规" in unified
    assert "企业级 PCB 设计规范底座" in unified

    # 2. 共享工具列表（专业版 LangGraph + 定制版 LangGraph 共用）
    from core.pcb_agent_tools import build_pcb_agent_tools

    with tempfile.TemporaryDirectory() as td:
        tools = build_pcb_agent_tools(td)
        names = {t.name for t in tools}
        assert "lookup_design_spec" in names
        assert "audit_pcb_design_spec" in names

        # 3. 标准版 CLI
        from core.local_cli_virgil import _build_local_cli_system_brief

        std_sys = _build_local_cli_system_brief(td, eda_mode="jlc")
        assert "企业级 PCB 设计规范底座" in std_sys
        assert "lookup_design_spec" in std_sys

        # 4. 专业版 Antigravity CLI
        from core.antigravity_virgil import _build_agy_virgil_prompt

        pro_sys = _build_agy_virgil_prompt(td, "设计一块 Type-C 电源板", eda_mode="jlc", is_resume=False)
        assert "企业级 PCB 设计规范底座" in pro_sys
        assert "lookup_design_spec" in pro_sys

        # 5. 定制版 6 防线 CLI + LangGraph Preamble + Pi Worker
        from core.virgil_custom.agy_orchestrator import _build_custom_6defense_agy_prompt
        from core.virgil_custom.graph import _build_custom_virgil_preamble
        from core.virgil_custom.pi_worker import _build_pi_system_prompt

        cust_cli = _build_custom_6defense_agy_prompt(td, "设计 Type-C 快充板", eda_mode="jlc", is_resume=False)
        assert "企业级 PCB 设计规范底座" in cust_cli
        assert "audit_project_pcb_spec" in cust_cli

        cust_pre = _build_custom_virgil_preamble("jlc", project_dir=td, context_text="Type-C 电源板")
        assert "企业级 PCB 设计规范底座" in cust_pre

        pi_sch = _build_pi_system_prompt("schematic_ir", td, eda_mode="jlc", context_text="Type-C 电源板")
        assert "企业级 PCB 设计规范底座" in pi_sch


def test_real_bench_6306_custom_audit_zero_p0():
    ws = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "workspaces", "bench_6306_custom")
    if not os.path.isdir(ws):
        return
    res = audit_project_pcb_spec(ws)
    assert res["ran"] is True
    assert res["passed"] is True
    assert res["p0_count"] == 0
