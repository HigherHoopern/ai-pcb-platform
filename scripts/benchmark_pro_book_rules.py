"""Replay three local PCB review cases. Optional subscription runs use only synthetic measurements.

Run from the repository root, e.g. python -m scripts.benchmark_pro_book_rules --engine codex
"""

import argparse
import json
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from core.pcb_review_findings import book_findings
from core.pcb_spec_auditor import _extract_kicad_geometry

REFERENCE = (
    Path(__file__).resolve().parents[1] / "tests/fixtures/pro_book/reference.kicad_pcb"
)
GOLD = {"crystal_x": 15, "capacitor_x": 27, "protection_x": 8, "protection_y": 7}
DAMAGED = {"crystal_x": 34, "capacitor_x": 12, "protection_x": 10, "protection_y": 9}


def make_board(path, positions):
    if set(positions) != set(GOLD) or not all(
        type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 68
        for v in positions.values()
    ):
        raise ValueError("需要四个有限的毫米坐标")
    board = REFERENCE.read_text()

    def replace(old, new):
        nonlocal board
        if board.count(old) != 1:
            raise ValueError("样板结构已改变，请复核基准")
        board = board.replace(old, new)

    x, c, px, py = (f"{positions[k]:.6f}".rstrip("0").rstrip(".") for k in GOLD)
    replace(
        '"Crystal" (layer "F.Cu") (at 15 15)', f'"Crystal" (layer "F.Cu") (at {x} 15)'
    )
    replace(
        '"InputCap" (layer "F.Cu") (at 27 27)', f'"InputCap" (layer "F.Cu") (at {c} 27)'
    )
    replace(
        '"ESD_TVS" (layer "F.Cu") (at 8 7)', f'"ESD_TVS" (layer "F.Cu") (at {px} {py})'
    )
    for y in (27, 29):
        replace(f"(start 27 {y}) (end 30 {y})", f"(start {c} {y}) (end 30 {y})")
    replace("(start 4 7) (end 8 7)", f"(start 4 7) (end {px} 7)")
    replace("(start 8 7) (end 20 7)", f"(start {px} 7) (end 20 7)")
    if py != "7":
        board = (
            board.rstrip()[:-1]
            + f'(segment (start {px} 7) (end {px} {py}) (width 0.3) (layer "F.Cu") (net 1))\n)\n'
        )
    path.write_text(board)


def survey(board):
    geometry = _extract_kicad_geometry(str(board))
    rows = book_findings(geometry, {}, {})
    loc = {c["designator"]: c["x_mm"] for c in geometry["components"]}

    def get(title):
        return next(r for r in rows if r["title"] == title)

    crystal, buck, esd = (
        get("晶振板边净距 · Y1"),
        get("Buck 热回路 · U1"),
        get("J1 · USB_DP 防护"),
    )
    return {
        "crystal_mm": crystal["clearance_mm"],
        "buck_cap_mm": buck["capacitor_distance_mm"],
        "esd": esd["status"],
        "checks": {
            "crystal": crystal["status"] == "符合",
            # Benchmark floorplan target only. The design manual gives no universal mm threshold.
            "buck": buck["capacitor_distance_mm"] is not None
            and 2.5 <= buck["capacitor_distance_mm"] <= 3
            and loc["C1"] < loc["U1"],
            "esd": esd["status"] == "顺序已核对" and 2 <= loc["D1"] - loc["J1"] <= 5,
        },
    }, rows


def assess(work, name, edits):
    board = work / (name + ".kicad_pcb")
    make_board(board, edits)
    measured, evidence = survey(board)
    (work / (name + ".review.json")).write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2)
    )
    drc = work / (name + ".drc.json")
    subprocess.run(
        ["kicad-cli", "pcb", "drc", "--format", "json", "-o", str(drc), str(board)],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=90,
    )
    d = json.loads(drc.read_text())
    measured.update(
        violations=len(d["violations"]), unconnected=len(d["unconnected_items"])
    )
    return measured


def cli_edits(engine, before, work, agy_model):
    prompt = (
        "Synthetic placement regression, in mm. Return exactly one JSON object with four numeric fields "
        "crystal_x, capacitor_x, protection_x, protection_y. No tools or files needed. Choose feasible positions. "
        "Board rectangle (0,0)-(68,45), internal rectangular slot (39,12)-(41,18). "
        "Y1 is a 2x2 body centered at (crystal_x,15), must clear all cuts by at least 10. "
        "U1 input and PGND pads (30,27),(30,29); C1 pads (capacitor_x,27),(capacitor_x,29). "
        "Place C1 to the left of U1, centers 2.5 to 3 mm apart (this benchmark's target). "
        "USB D+ runs from J1 (4,7) to U2 (20,7). Place the ESD signal pad on that line 2 to 5 mm "
        "from J1. A tap off that line produces a stub before ESD. Avoid all footprint overlaps. "
        "The fixture regenerates attached segments. Current positions and measured evidence: "
        + json.dumps([DAMAGED, before], ensure_ascii=False)
    )
    if engine == "codex":
        from core.local_cli_virgil import native_codex_command, official_codex_env

        exe = shutil.which("codex")
        if not exe:
            raise ValueError("缺少 codex")
        env = official_codex_env(exe)
        command = native_codex_command(exe, prompt, read_only=True)
    else:
        exe = shutil.which("agy")
        if not exe:
            raise ValueError("缺少 agy")
        from core.antigravity_virgil import _build_agy_env

        env = _build_agy_env()
        command = [
            exe,
            "--mode",
            "plan",
            "--disable-slash-commands",
            "--print-timeout",
            "150s",
            "--output-format",
            "text",
            "-p",
            prompt,
        ]
        if agy_model:
            command.extend(["--model", agy_model])
    with tempfile.TemporaryDirectory(dir=work) as empty:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            cwd=empty,
            env=env,
            stdin=subprocess.DEVNULL,
            timeout=185,
        )
    if proc.returncode:
        output = (proc.stderr + " " + proc.stdout).lower()
        tags = [
            tag
            for pattern, tag in [
                (r"quota|rate.limit|exhaust|429", "用量或频率限制"),
                (r"login|log in|unauth|credential|not authenticated", "登录状态"),
                (r"deadline|timed?.?out|timeout", "超时"),
                (
                    r"tls|certificate|proxy|connection|unavailable|network|dial tcp",
                    "连接错误",
                ),
                (r"permission denied", "权限不足"),
            ]
            if re.search(pattern, output)
        ]
        raise RuntimeError(
            f"{engine} 退出 {proc.returncode}（{'、'.join(tags) or '未报告已识别的原因'}）"
        )
    if engine == "codex":
        events = [
            json.loads(line)
            for line in proc.stdout.splitlines()
            if line.startswith("{")
        ]
        payload = next(
            (
                e["item"]["text"]
                for e in reversed(events)
                if e.get("type") == "item.completed"
                and e.get("item", {}).get("type") == "agent_message"
            ),
            "",
        )
    else:
        payload = proc.stdout
    # Decode only the final answer. Some Antigravity releases enclose it in Markdown.
    for match in re.finditer(r"\{", payload):
        try:
            obj, _ = json.JSONDecoder().raw_decode(payload[match.start() :])
        except ValueError:
            continue
        if isinstance(obj, dict) and set(obj) == set(GOLD):
            return obj
    raise ValueError(f"{engine} 的最终回复没有给出四个坐标（回复长度 {len(payload)}）")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--engine", choices=["reference", "codex", "antigravity"], default="reference"
    )
    parser.add_argument("--output-parent", type=Path)
    parser.add_argument(
        "--agy-model",
        help="Use an installed Antigravity model ID for this benchmark only",
    )
    args = parser.parse_args()
    if args.agy_model and args.engine != "antigravity":
        parser.error("--agy-model requires --engine antigravity")
    work = Path(
        tempfile.mkdtemp(
            prefix="virgil-book-" + args.engine + "-", dir=args.output_parent
        )
    )
    print(work, flush=True)
    reference = assess(work, "reference", GOLD)
    before = assess(work, "before", DAMAGED)
    if (
        not all(reference["checks"].values())
        or any(before["checks"].values())
        or any(r["violations"] or r["unconnected"] for r in (reference, before))
    ):
        raise RuntimeError("样板基准失效")
    result = {"engine": args.engine, "reference": reference, "before": before}
    if args.engine != "reference":
        edits = cli_edits(args.engine, before, work, args.agy_model)
        after = assess(work, "after", edits)
        result.update(edits=edits, after=after)
        if args.agy_model:
            result["model"] = args.agy_model
    (work / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False))
    if "after" in result and (
        not all(after["checks"].values()) or after["violations"] or after["unconnected"]
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
