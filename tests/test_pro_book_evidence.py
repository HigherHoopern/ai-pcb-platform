"""Use native board data to exercise the same checks used on approval cards."""

import json
import math

import pytest

from core import pcb_review_geometry as geo
from core import pro_workflow as flow
from core.pcb_book_rules import length_check, type_c_prompt
from core.pcb_review_findings import book_findings, crystal_review
from core.pcb_spec_auditor import (
    _extract_epcb2_geometry,
    _extract_kicad_geometry,
    run_pcb_spec_audit_on_geometry,
)
from scripts.benchmark_pro_book_rules import DAMAGED, GOLD, make_board, survey


def track(net, a, b, layer="F.Cu"):
    return {
        "net": net,
        "x1_mm": a[0],
        "y1_mm": a[1],
        "x2_mm": b[0],
        "y2_mm": b[1],
        "layer": layer,
        "width_mm": 0.25,
    }


@pytest.mark.parametrize(
    "delta,status", [(0.14, "符合"), (0.152399, "符合"), (0.1524, "偏离"), (1, "偏离")]
)
def test_connector_specific_skew(delta, status):
    def traces(prefix):
        return [
            track(prefix + "DP", (0, 0), (10 + delta, 0)),
            track(prefix + "DM", (0, 1), (10, 1)),
        ]

    port = {
        "name": "USB-C",
        "designator": "J1",
        "nets": ["HS_DP", "HS_DM"],
        "pads": {"A6": "HS_DP", "A7": "HS_DM"},
    }
    g = {"components": [port], "tracks": traces("HS_") + traces("USB2_")}
    r = {r["kind"]: r for r in length_check(g)}
    assert "< 6 mil" in type_c_prompt() and r["type_c"]["limit_mil"] == 6
    assert r["type_c"]["status"] == status
    assert r["usb"]["status"] == "偏离" and r["usb"]["limit_mil"] == 5


@pytest.mark.parametrize(
    "fault",
    ["via", "missing", "disjoint", "branch", "pour", "unknown_arc", "orphan_pad"],
)
def test_incomplete_skew_is_manual(fault):
    g = {
        "components": [],
        "tracks": [track("USBC_DP", (0, 0), (5, 0)), track("USBC_DM", (0, 1), (5, 1))],
    }
    if fault == "via":
        g["vias"] = [{"net": "USBC_DP"}]
    elif fault == "missing":
        g["tracks"].pop()
        g["components"] = [
            {
                "name": "Type-C",
                "designator": "J3",
                "nets": ["USBC_DP", "USBC_DM"],
                "pads": {"A6": "USBC_DP", "A7": "USBC_DM"},
            }
        ]
    elif fault == "disjoint":
        g["tracks"].append(track("USBC_DP", (6, 0), (7, 0)))
    elif fault == "branch":
        g["tracks"].append(track("USBC_DP", (3, 0), (3, 1)))
    elif fault == "pour":
        g["pour_nets"] = ["USBC_DM"]
    elif fault == "orphan_pad":
        g["components"] = [
            {
                "name": "IC",
                "designator": "U1",
                "nets": ["USBC_DP"],
                "pad_points": [{"net": "USBC_DP", "xy": (20, 0)}],
            }
        ]
    else:
        g["unmeasured_nets"] = ["USBC_DM"]
    assert length_check(g)[0]["status"] == "待复核"


def test_curved_tracks_use_arc_length(tmp_path):
    path = tmp_path / "arc.kicad_pcb"
    make_board(path, GOLD)
    path.write_text(
        path.read_text().replace(
            "(segment (start 4 11) (end 20 11)",
            "(arc (start 4 11) (mid 12 3) (end 20 11)",
        )
    )
    r = length_check(_extract_kicad_geometry(str(path)))[0]
    assert r["delta_mm"] == pytest.approx(math.pi * 8 - 16) and r["status"] == "偏离"


@pytest.mark.parametrize(
    "edits,expected",
    [
        (GOLD, [True, True, True]),
        (DAMAGED, [False, False, False]),
        ({**GOLD, "crystal_x": 34}, [False, True, True]),
        ({**GOLD, "capacitor_x": 12}, [True, False, True]),
        ({**GOLD, "protection_x": 10, "protection_y": 9}, [True, True, False]),
    ],
)
def test_independent_fixture_faults(tmp_path, edits, expected):
    path = tmp_path / "board.kicad_pcb"
    make_board(path, edits)
    metrics, rows = survey(path)
    assert list(metrics["checks"].values()) == expected
    assert all(r["diagram"] and r["diagram"]["marks"] for r in rows)
    assert any(p["kind"] == "净距" for p in rows[0]["diagram"]["paths"])
    g = _extract_kicad_geometry(str(path))
    warnings = run_pcb_spec_audit_on_geometry(g)["p1_warnings"]
    assert any("4.000 mm" in w for w in warnings) == (not expected[0])


def test_unsplit_esd_stub_and_unresolved_pads(tmp_path):
    path = tmp_path / "pcb.kicad_pcb"
    make_board(path, DAMAGED)
    g = _extract_kicad_geometry(str(path))
    g["tracks"] = [t for t in g["tracks"] if t["net"] != "USB_DP"] + [
        track("USB_DP", (4, 7), (20, 7)),
        track("USB_DP", (10, 7), (10, 9)),
    ]

    def esd():
        return next(
            r for r in book_findings(g, {}, {}) if r["title"] == "J1 · USB_DP 防护"
        )

    assert esd()["status"] == "偏离"
    next(c for c in g["components"] if c["designator"] == "U2")["pad_points"] = []
    assert esd()["status"] == "待复核"


def test_crystal_cutouts_rotation_and_incomplete_outlines(tmp_path):
    path = tmp_path / "cut.kicad_pcb"
    make_board(path, DAMAGED)
    s = path.read_text().replace(
        '(layer "F.Cu") (at 34 15)', '(layer "B.Cu") (at 34 15 90)', 1
    )
    s = s.replace(
        "(fp_rect (start -1 -1) (end 1 1)", "(fp_rect (start -1 -2) (end 1 2)", 1
    )
    path.write_text(s)
    g = _extract_kicad_geometry(str(path))
    xt = g["components"][0]
    assert crystal_review(g, xt)["clearance_mm"] == pytest.approx(3)
    g["edge_paths"] = [
        [
            (0, 0),
            (68, 0),
            (68, 45),
            (41, 45),
            (41, 12),
            (39, 12),
            (39, 45),
            (0, 45),
            (0, 0),
        ]
    ]
    assert crystal_review(g, xt)["clearance_mm"] == pytest.approx(3)
    g["edge_paths"][0].pop()
    assert crystal_review(g, xt)["status"] == "待复核"
    g["edge_paths"] = [
        geo.rectangle((0, 0), (68, 45)),
        geo.rectangle((33.8, 14.8), (34.2, 15.2)),
    ]
    assert crystal_review(g, xt)["status"] == "偏离"


def test_easyeda_native_bottom_placement_and_bounds(tmp_path):
    path = tmp_path / "case.epcb2"

    def row(kind, id, body):
        return json.dumps({"type": kind, "id": id}) + "||" + json.dumps(body) + "|"

    rows = [
        row("DOCHEAD", "p", {"docType": "FOOTPRINT", "uuid": "p"}),
        row("POLY", "shape", {"layerId": 48, "path": ["R", -20, 40, 40, 80, 0, 0]}),
        row("PAD", "1", {"layerId": 1, "num": "1", "centerX": 10, "centerY": 0}),
        row("DOCHEAD", "b", {"docType": "PCB", "uuid": "b"}),
        *[
            row("LAYER", json.dumps(["LAYER", n]), {"layerId": n, "layerType": kind, "use": enabled})
            for n, kind, enabled in ((1, "TOP", True), (2, "BOTTOM", True),
                                     (15, "SIGNAL", True), (16, "SIGNAL", True), (17, "SIGNAL", False))
        ],
        row("POLY", "e", {"layerId": 11, "path": ["R", 0, 2000, 2000, 2000, 0, 10]}),
        row("COMPONENT", "x", {"x": 400, "y": 500, "layerId": 2, "angle": 90}),
        row("ATTR", "r", {"parentId": "x", "key": "Designator", "value": "Y1"}),
        row("ATTR", "f", {"parentId": "x", "key": "Footprint", "value": "p"}),
        row("PAD_NET", json.dumps(["PAD_NET", "x", "1"]), {"padNet": "XTAL"}),
    ]
    path.write_text("\n".join(rows))
    g = _extract_epcb2_geometry(str(path))
    assert g["layer_count"] == 4
    c = g["components"][0]
    assert g["edge_curved"] and geo.closed(g["edge_paths"])
    assert c["pad_points"][0]["xy"] == pytest.approx([400 * geo.MIL, 490 * geo.MIL])
    assert c["pad_points"][0]["layer"] == "2"
    r = crystal_review(g, c)
    assert r["clearance_mm"] == pytest.approx(360 * geo.MIL)
    assert r["status"] == "偏离" and r["diagram"]["y_up"]


def test_versioned_reviews_are_repeatable_and_scoped(tmp_path):
    st = {"revision": "hw1"}

    def store(positions, board):
        path = tmp_path / "board.kicad_pcb"
        make_board(path, positions)
        _, rows = survey(path)
        evidence = {"book_findings": rows, "board_sha256": board}
        flow.archive_review(tmp_path, st, "layout", "kicad", evidence)
        return rows[0]

    assert "previous" not in store(DAMAGED, "bad")
    assert "4.000 mm" in store(GOLD, "repaired")["previous"]["text"]
    assert "4.000 mm" in store(GOLD, "repaired")["previous"]["text"]
    assert len(list((tmp_path / ".virgil-pro/book-reviews").glob("*.json"))) == 2
    st["revision"] = "hw2"
    assert "previous" not in store(GOLD, "repaired")


def test_proposal_carries_evidence_and_prompt_uses_book_page(tmp_path):
    from core.pro_contract import contract, digest

    work = tmp_path / "hardware"
    work.mkdir()
    path = work / "main.kicad_pcb"
    make_board(path, DAMAGED)
    value = contract(tmp_path)
    st = {"reports": {}, "revision": digest(value)}
    _, rows = survey(path)
    proposal = flow.propose(
        tmp_path,
        st,
        "layout",
        value,
        "布局",
        "fixture",
        "kicad",
        {"book_findings": rows},
    )
    assert (
        flow.pending(tmp_path, "fixture")["proposal"]["book_findings"]
        == json.loads(json.dumps(proposal["proposal"]["book_findings"]))
    )
    assert "4.000 mm" in proposal["proposal"]["book_findings"][0]["text"]
    prompt = flow.brief(tmp_path, "pcb", "kicad", "Type-C 布线", st)
    assert (
        type_c_prompt() in prompt
        and (tmp_path / "references/design-spec-p64.png").stat().st_size > 1000
    )
