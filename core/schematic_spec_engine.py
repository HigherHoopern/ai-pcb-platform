#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio 全版本共享 · 企业级原理图设计规范与降额标准引擎 (Schematic Spec Engine)

将国内外权威原理图标准（IEC 60617 / GB/T 4728、IEC 61082 / GB/T 6988、IEEE Std 315、IPC-2612、KLC）
与一线硬件大厂审图及降额军规沉淀为三版本（标准版 / 专业版 / 定制版）、独立 Critic 及质检签核共用的上游规范底座：
  1. 12 张高密度结构化规则卡 (`SCH-STD-01` ~ `SCH-STD-12`) + 机读降额/位号/封装参数表；
  2. 按工序与板卡特征动态裁剪注入 (`format_schematic_spec_for_prompt`)，仅在 `spec` / `schematic` /
     `schematic_ir` / `critic` / `all` 工序生效，进入纯 PCB 布线工序自动退场零占 Token；
  3. 按需检索 (`lookup_schematic_spec`) 并与 `design_spec_engine.lookup_design_spec` 无缝打通。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from core.design_spec_engine import detect_board_features

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCH_KB_DIR = os.path.join(PLATFORM_ROOT, "config", "schematic_spec_kb")
SCH_RULES_PATH = os.path.join(SCH_KB_DIR, "schematic_rules.json")

_SCH_CACHE: Dict[str, Tuple[float, Any]] = {}

_SCHEMATIC_ACTIVE_STAGES: Set[str] = {
    "all",
    "spec",
    "schematic",
    "schematic_ir",
    "critic",
}


def _load_json_cached(path: str, default: Any) -> Any:
    if not os.path.isfile(path):
        return default
    mtime = os.path.getmtime(path)
    hit = _SCH_CACHE.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        _SCH_CACHE[path] = (mtime, data)
        return data
    except Exception:
        return default


def load_schematic_spec_cards(only_enabled: bool = True) -> List[Dict[str, Any]]:
    data = _load_json_cached(SCH_RULES_PATH, {})
    cards = data.get("cards") if isinstance(data, dict) else []
    if not isinstance(cards, list):
        return []
    if only_enabled:
        return [c for c in cards if isinstance(c, dict) and c.get("enabled", True)]
    return [c for c in cards if isinstance(c, dict)]


def load_schematic_derating_rules() -> Dict[str, Any]:
    data = _load_json_cached(SCH_RULES_PATH, {})
    params = data.get("parametric_derating") if isinstance(data, dict) else {}
    return dict(params) if isinstance(params, dict) else {}


def get_schematic_kb_overview() -> Dict[str, Any]:
    data = _load_json_cached(SCH_RULES_PATH, {})
    meta = dict(data.get("meta") or {}) if isinstance(data, dict) else {}
    cards = load_schematic_spec_cards(only_enabled=False)
    enabled = [c for c in cards if c.get("enabled", True)]
    p0_cards = [c for c in enabled if str(c.get("severity") or "").upper() == "P0"]
    return {
        "available": len(cards) > 0,
        "kb_id": meta.get("kb_id", "vulcan_enterprise_schematic_spec_v1"),
        "title": meta.get("title", "企业级原理图设计规范与降额标准"),
        "version": meta.get("version", "1.0.0"),
        "standards_referenced": meta.get("standards_referenced") or [],
        "total_cards": len(cards),
        "enabled_cards": len(enabled),
        "p0_cards": len(p0_cards),
        "compiled_at": meta.get("compiled_at", ""),
    }


def select_schematic_spec_cards(
    context_text: str = "",
    *,
    stage: str = "schematic",
    spec: Optional[Dict[str, Any]] = None,
    schematic_ir: Optional[Dict[str, Any]] = None,
    pinout: Optional[List[Dict[str, Any]]] = None,
    project_dir: str = "",
    max_cards: int = 12,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """按工序与探测到的电路特征筛选命中的原理图规范卡片（纯 PCB 布局布线阶段返回空列表）。"""
    stage_key = str(stage or "all").strip().lower()
    detection = detect_board_features(
        context_text=context_text,
        spec=spec,
        schematic_ir=schematic_ir,
        pinout=pinout,
        project_dir=project_dir,
    )
    if stage_key not in _SCHEMATIC_ACTIVE_STAGES:
        return [], detection

    active_features = set(detection["features"])
    cards = load_schematic_spec_cards(only_enabled=True)
    scored: List[Tuple[int, int, Dict[str, Any]]] = []

    for c in cards:
        c_stages = {str(s).lower() for s in (c.get("stages") or [])}
        if stage_key != "all" and stage_key not in c_stages:
            continue
        c_tags = {str(t).lower() for t in (c.get("feature_tags") or [])}
        matched_specific = (c_tags - {"always_on"}) & active_features
        is_always = "always_on" in c_tags
        if not matched_specific and not is_always:
            continue

        sev = str(c.get("severity") or "P1").upper()
        sev_bonus = 25 if sev == "P0" else 0
        spec_bonus = 15 + 5 * len(matched_specific) if matched_specific else 0
        score = 80 + sev_bonus + spec_bonus
        scored.append((score, -int(c.get("chapter_no") or 0), c))

    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [x[2] for x in scored[:max_cards]], detection


def format_schematic_spec_for_prompt(
    context_text: str = "",
    *,
    stage: str = "schematic",
    spec: Optional[Dict[str, Any]] = None,
    schematic_ir: Optional[Dict[str, Any]] = None,
    pinout: Optional[List[Dict[str, Any]]] = None,
    project_dir: str = "",
    compact: bool = False,
    max_cards: Optional[int] = None,
    max_chars: Optional[int] = None,
) -> str:
    """将命中的原理图标准与降额规范渲染为低 Token 强制约束块。"""
    stage_key = str(stage or "all").strip().lower()
    if stage_key not in _SCHEMATIC_ACTIVE_STAGES:
        return ""

    eff_max_cards = max_cards if max_cards is not None else (8 if compact else 12)
    eff_max_chars = max_chars if max_chars is not None else (1200 if compact else 2300)

    selected, _ = select_schematic_spec_cards(
        context_text=context_text,
        stage=stage_key,
        spec=spec,
        schematic_ir=schematic_ir,
        pinout=pinout,
        project_dir=project_dir,
        max_cards=eff_max_cards,
    )
    if not selected:
        return ""

    out_lines: List[str] = [
        "## 企业级原理图设计规范与工业降额底座（GB/T 4728 · GB/T 6988 · IPC-2612 · 强制生效）",
        "- **执行准则**：严格落实信号流「左进右出 / 上正下地」、禁四线十字交叉节点、引脚 100% 对齐 Datasheet、器件耐压/功率降额与图面 Layout 约束传递（将接受 `R01~R20` 与 `SCH-P0/P1` 确定性机检）。",
    ]
    cur_len = sum(len(x) + 1 for x in out_lines)

    for c in selected:
        cid = c.get("id", "SCH-STD")
        sev = c.get("severity", "P1")
        title = c.get("title", "")
        summary = str(c.get("summary") or "").strip()
        auto_ids = c.get("auto_check_ids") or []
        auto_tag = f" [机检:{','.join(auto_ids)}]" if auto_ids else ""

        if compact:
            line = f"- **[{cid} · {sev}] {title}**{auto_tag}：{summary}"
            if cur_len + len(line) + 1 > eff_max_chars:
                break
            out_lines.append(line)
            cur_len += len(line) + 1
            continue

        block = [f"### [{cid} · {sev}] {title}{auto_tag}", f"- 要点：{summary}"]
        for d in (c.get("dos") or [])[:2]:
            block.append(f"  - ✅ {d}")
        for dn in (c.get("donts") or [])[:1]:
            block.append(f"  - ❌ {dn}")
        block_txt = "\n".join(block)
        if cur_len + len(block_txt) + 1 > eff_max_chars:
            one_liner = f"- **[{cid} · {sev}] {title}**{auto_tag}：{summary}"
            if cur_len + len(one_liner) + 1 <= eff_max_chars:
                out_lines.append(one_liner)
                cur_len += len(one_liner) + 1
            else:
                break
        else:
            out_lines.append(block_txt)
            cur_len += len(block_txt) + 1

    return "\n".join(out_lines)


def lookup_schematic_spec(query: str = "", max_results: int = 5) -> Dict[str, Any]:
    """按编号（如 SCH-STD-02 / SCH-05）或中英文关键词检索企业级原理图设计规范。"""
    cards = load_schematic_spec_cards(only_enabled=False)
    derating = load_schematic_derating_rules()
    q = str(query or "").strip()
    if not cards:
        return {"ok": False, "error": "尚未加载 config/schematic_spec_kb/schematic_rules.json", "results": []}

    if not q:
        return {
            "ok": True,
            "query": "",
            "total_cards": len(cards),
            "parametric_derating": derating,
            "results": cards,
        }

    q_up = q.upper()
    m = re.match(r"^(?:SCH[-_]?(?:STD[-_]?)?)0?(\d{1,2})$", q_up)
    if m:
        target_id = f"SCH-STD-{int(m.group(1)):02d}"
        exact = [c for c in cards if str(c.get("id") or "").upper() == target_id]
        if exact:
            return {"ok": True, "query": q, "matched_count": len(exact), "results": exact, "parametric_derating": derating}

    q_low = q.lower()
    tokens = [t for t in re.split(r"[\s,，、/|+]+", q_low) if t]
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for c in cards:
        blob_title = f"{c.get('id', '')} {c.get('section', '')} {c.get('title', '')}".lower()
        blob_body = json.dumps(c, ensure_ascii=False).lower()
        sc = 0.0
        if q_low in blob_title:
            sc += 50.0
        elif q_low in blob_body:
            sc += 25.0
        for tok in tokens:
            if tok in blob_title:
                sc += 18.0
            elif tok in blob_body:
                sc += 8.0
        if sc > 0:
            scored.append((sc, c))

    scored.sort(key=lambda x: (-x[0], int(x[1].get("chapter_no") or 0)))
    top = [x[1] for x in scored[: max(1, min(int(max_results or 5), 12))]]
    return {
        "ok": True,
        "query": q,
        "matched_count": len(top),
        "results": top,
        "parametric_derating": derating,
    }
