#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""防线 1：芯片手册 PDF 多模态结构化抽取 (ChipPinContract) 与全局只读公共缓存

核心能力：
  1. 定义强类型 Pydantic v2 契约 `ChipPinContract`，强制每颗主芯片引脚溯源到数据手册页码、耐压与外围要求
  2. 在平台主库中维护独立的 `verified_chip_contracts` 公共缓存表（一次抽取、全平台复用，降本 70%+）
  3. 自动扫描工程 `docs/requirements/` 下的 PDF，定位引脚表与典型应用电路页并转高清 PNG，
     调用管理员配置的多模态模型 完成结构化多模态抽取与校验
"""

from __future__ import annotations

import base64
import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from core.turbopcb_db import db_session
from core.virgil_custom.config import resolve_custom_role_llm_config


class PinSpec(BaseModel):
    pin: str = Field(..., description="物理引脚编号，如 '1', 'A5', '61', 'EP'")
    name: str = Field(..., description="手册中的引脚信号名称，如 'VBUSC1', 'SDA', 'SW1'")
    domain: str = Field(default="IO_3V3", description="电源/信号域，如 PWR_24V, PWR_5V, PWR_3V3, IO_3V3, ANALOG, GND")
    direction: str = Field(default="bidirectional", description="power_in|power_out|input|output|bidirectional|gnd|nc")
    abs_max_v: Optional[float] = Field(default=None, description="绝对最大耐压 (V)，GND 为 0.0")
    req: str = Field(default="", description="典型外围要求，如 '10uF/35V + TVS', 'pullup_4k7_to_3V3'")


class ChipPinContract(BaseModel):
    part_number: str = Field(..., description="主芯片完整型号，如 SW6306V / PY32F032 / SH366005")
    package: str = Field(default="", description="物理封装，如 QFN-60-7x7 / QFN-32-4x4")
    lcsc_part: str = Field(default="", description="立创商城料号，如 C5381082")
    source_doc: str = Field(default="", description="溯源数据手册文件名")
    source_pages: List[int] = Field(default_factory=list, description="引脚表与典型应用电路所在页码 (1-based)")
    verified_level: str = Field(default="datasheet_visual_checked", description="datasheet_visual_checked|human_verified|seed_verified")
    operating_voltage_v: Optional[float] = Field(default=None, description="芯片核心工作电压 (V)")
    pins: List[PinSpec] = Field(default_factory=list, description="完整引脚定义清单")
    mandatory_externals: List[str] = Field(default_factory=list, description="必须挂载的外围电路/积木列表")
    notes: str = Field(default="", description="设计注意事项与防呆提醒")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ensure_chip_contracts_table() -> None:
    with db_session() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS verified_chip_contracts (
                part_key TEXT PRIMARY KEY,
                part_number TEXT NOT NULL,
                package TEXT NOT NULL DEFAULT '',
                lcsc_part TEXT NOT NULL DEFAULT '',
                verified_level TEXT NOT NULL DEFAULT 'datasheet_visual_checked',
                contract_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )


def _norm_part_key(part_number: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", str(part_number or "").upper())


def count_cached_chip_contracts() -> int:
    try:
        _ensure_chip_contracts_table()
        with db_session() as conn:
            row = conn.execute("SELECT COUNT(1) AS cnt FROM verified_chip_contracts").fetchone()
            return int(row["cnt"] if row else 0)
    except Exception:
        return 0


def get_cached_chip_contract(part_number: str) -> Optional[ChipPinContract]:
    key = _norm_part_key(part_number)
    if not key:
        return None
    _ensure_chip_contracts_table()
    with db_session() as conn:
        row = conn.execute(
            "SELECT contract_json FROM verified_chip_contracts WHERE part_key = ?",
            (key,),
        ).fetchone()
    if not row:
        return None
    try:
        return ChipPinContract.model_validate_json(row["contract_json"])
    except Exception:
        return None


def save_chip_contract(contract: ChipPinContract) -> ChipPinContract:
    key = _norm_part_key(contract.part_number)
    if not key:
        raise ValueError("part_number 不能为空")
    _ensure_chip_contracts_table()
    payload = contract.model_dump_json()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO verified_chip_contracts (
                part_key, part_number, package, lcsc_part, verified_level, contract_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(part_key) DO UPDATE SET
                part_number = excluded.part_number,
                package = excluded.package,
                lcsc_part = excluded.lcsc_part,
                verified_level = excluded.verified_level,
                contract_json = excluded.contract_json,
                updated_at = excluded.updated_at
            """,
            (
                key,
                contract.part_number,
                contract.package,
                contract.lcsc_part,
                contract.verified_level,
                payload,
                _now_iso(),
            ),
        )
    return contract


def list_cached_chip_contracts() -> List[Dict[str, Any]]:
    _ensure_chip_contracts_table()
    with db_session() as conn:
        rows = conn.execute(
            "SELECT part_number, package, lcsc_part, verified_level, updated_at FROM verified_chip_contracts ORDER BY updated_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def _locate_candidate_pdf_and_pages(project_dir: str, part_number: str, explicit_pdf: str = "") -> tuple[str, List[int]]:
    """在工程 `docs/requirements/` 下自动寻找与芯片型号最匹配的 PDF 及其引脚/应用电路关键页。"""
    pdf_path = explicit_pdf if (explicit_pdf and os.path.isfile(explicit_pdf)) else ""
    req_dir = os.path.join(project_dir, "docs", "requirements")
    if not pdf_path and os.path.isdir(req_dir):
        pkey = _norm_part_key(part_number)
        all_pdfs: List[str] = []
        for root, _, files in os.walk(req_dir):
            for fn in sorted(files):
                if fn.lower().endswith(".pdf"):
                    all_pdfs.append(os.path.join(root, fn))
        for cand in all_pdfs:
            if pkey and pkey[:6] in _norm_part_key(os.path.basename(cand)):
                pdf_path = cand
                break
        if not pdf_path and all_pdfs:
            pdf_path = all_pdfs[0]

    pages: List[int] = []
    if pdf_path:
        try:
            import fitz  # PyMuPDF

            doc = fitz.open(pdf_path)
            scored: List[tuple[int, int]] = []
            keywords = ("pin", "引脚", "管脚", "typical application", "典型应用", "封装", "package", "absolute maximum", "极限参数")
            for idx in range(min(len(doc), 60)):
                txt = (doc[idx].get_text("text") or "").lower()
                sc = sum(2 if kw in txt else 0 for kw in keywords)
                if sc > 0:
                    scored.append((sc, idx + 1))
            doc.close()
            scored.sort(key=lambda x: (-x[0], x[1]))
            pages = sorted([p for _, p in scored[:4]]) or [1, 2]
        except Exception:
            pages = [1, 2]
    return pdf_path, pages


def _call_vision_contract(
    part_number: str,
    pdf_name: str,
    pages: List[int],
    png_paths: List[str],
    text_excerpt: str = "",
    project_dir: str = "",
) -> ChipPinContract:
    """调用管理员配置的模型 API 抽取强类型 `ChipPinContract`。"""
    schema_hint = json.dumps(ChipPinContract.model_json_schema(), ensure_ascii=False)
    prompt = (
        f"你是资深硬件原理图总工。请严格根据提供的芯片数据手册图片与文本，抽取主芯片 `{part_number}` 的真实引脚与电气契约 JSON。\n"
        f"要求：\n"
        f"1. 绝不凭记忆猜测引脚号，必须忠实还原图中标注的物理引脚编号、名称、电源域与耐压。\n"
        f"2. source_doc 填 `{pdf_name}`，source_pages 填 {pages}。\n"
        f"3. 仅输出严格符合下方 JSON Schema 的纯 JSON 对象，不要附加任何 Markdown 解释：\n{schema_hint}\n"
    )
    if text_excerpt:
        prompt += f"\n辅助文本摘录（仅作交叉核对，以图像引脚标注为准）：\n{text_excerpt[:4500]}"

    from core.virgil_custom.model_api import invoke_custom_json
    images = [p for p in png_paths[:4] if os.path.isfile(p)]
    if not images:
        raise ValueError("未找到可供视觉核对的手册页面")
    data = invoke_custom_json(prompt, project_dir=project_dir, role="vision", images=images)
    data.setdefault("part_number", part_number)
    data.setdefault("source_doc", pdf_name)
    data.setdefault("source_pages", pages)
    data["verified_level"] = "datasheet_visual_checked"
    return ChipPinContract.model_validate(data)


def extract_chip_pin_contract(
    project_dir: str,
    part_number: str,
    pdf_path: str = "",
    pages: Optional[List[int]] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    提取并缓存芯片 PinMap 强契约：
      - 优先命中全局 `verified_chip_contracts` 缓存（0 Token 消耗）
      - 未命中时自动渲染工程 `docs/requirements/` 中对应 PDF 关键页并调用所配模型进行多模态抽取
    """
    clean_part = str(part_number or "").strip()
    if not clean_part:
        return {"success": False, "error": "请指定需要抽取的芯片型号 part_number"}

    if not force_refresh:
        cached = get_cached_chip_contract(clean_part)
        if cached is not None:
            return {
                "success": True,
                "cache_hit": True,
                "model_used": "cache",
                "contract": cached.model_dump(),
            }

    found_pdf, auto_pages = _locate_candidate_pdf_and_pages(project_dir, clean_part, explicit_pdf=pdf_path)
    target_pages = pages if (pages and len(pages) > 0) else auto_pages
    if not found_pdf or not os.path.isfile(found_pdf):
        return {
            "success": False,
            "cache_hit": False,
            "error": f"工程 docs/requirements/ 下未找到 `{clean_part}` 对应的 PDF 数据手册",
        }

    out_img_dir = os.path.join(project_dir, "hardware", "out", "datasheet_pages")
    os.makedirs(out_img_dir, exist_ok=True)
    png_paths: List[str] = []
    text_chunks: List[str] = []
    try:
        import fitz

        doc = fitz.open(found_pdf)
        slug = _norm_part_key(clean_part)[:20] or "chip"
        for pno in target_pages[:4]:
            idx = max(0, min(len(doc) - 1, int(pno) - 1))
            page = doc[idx]
            pix = page.get_pixmap(dpi=160)
            out_p = os.path.join(out_img_dir, f"{slug}_p{idx + 1}.png")
            pix.save(out_p)
            png_paths.append(out_p)
            text_chunks.append(f"--- Page {idx + 1} ---\n" + (page.get_text("text") or "")[:1200])
        doc.close()
    except Exception as exc:
        return {"success": False, "cache_hit": False, "error": f"PDF 渲染失败: {exc}"}

    try:
        contract = _call_vision_contract(
            part_number=clean_part,
            pdf_name=os.path.basename(found_pdf),
            pages=target_pages[:4],
            png_paths=png_paths,
            text_excerpt="\n".join(text_chunks),
            project_dir=project_dir,
        )
        save_chip_contract(contract)
        return {
            "success": True,
            "cache_hit": False,
            "model_used": resolve_custom_role_llm_config("vision")["model_name"],
            "rendered_pages": target_pages[:4],
            "contract": contract.model_dump(),
        }
    except Exception as exc:
        return {
            "success": False,
            "cache_hit": False,
            "error": f"多模态 PinMap 抽取失败: {exc}",
        }
