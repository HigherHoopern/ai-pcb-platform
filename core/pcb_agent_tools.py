#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vulcan Studio 维吉尔 (Virgil) 智能体工具箱（沙箱化参考资料精读 + 渐进式 Skill 加载 + 确定性 EDA/DRC 工具）

核心安全与工程约束：
  1. 路径沙箱：所有参考文档读取严格限制在 `project_dir` 内部；所有 Skill 读取严格限制在 `SKILLS_ROOT` 内已启用技能。
  2. 上下文控长：大型芯片手册支持目录预览、关键词页码检索与按页精读，单次返回严格截断，不撑爆上下文窗口。
  3. 确定性闭环：引脚校验、叠层阻抗、LCSC 物料匹配、ERC/DRC 均调用平台真实确定性引擎，绝不依赖 LLM 盲猜。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import fitz  # PyMuPDF
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from core.doc_parser import parse_document
from core.jlc_eda_cli import (
    create_and_open_jlc_project,
    export_live_jlc_project_to_dir,
    get_jlc_eda_status,
    get_project_workflow_state,
    invoke_local_lceda_cli,
    list_local_lceda_sessions,
    probe_local_lceda_cli,
    query_local_lceda_doc,
    query_local_lceda_mode,
    search_lcsc_devices_live,
)
from core.pipeline_orchestrator import auto_heal_pcb_drc
from core.project_manager import (
    get_project_details,
    render_project_3d,
    save_project_ssot,
    validate_pinout_matrix,
)
from core.scaffold_generator import (
    export_easyeda_pro_package,
    export_production_package,
    optimize_bom_to_jlc_basic,
    render_project_2d_svg,
    update_bom_lcsc_item,
)
from core.schematic_ir import (
    LCSC_BASIC_CATALOG,
    build_custom_schematic_ir,
    load_schematic_ir,
    resolve_lcsc_part_meta,
    validate_schematic_ir,
)
from core.skill_marketplace import SKILLS_ROOT, list_all_skills_and_marketplace
from core.stackup_engine import get_stackup_template, recommend_stackup, validate_layer_count


ALLOWED_DOC_EXTS = {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".md", ".txt", ".csv", ".json", ".png", ".jpg", ".jpeg"}
SKIP_SCAN_DIRS = {".git", "__pycache__", "node_modules", ".copilot_snapshots", "build", "gerber", ".sim_build"}


def _safe_resolve_under(base_dir: str, rel_path: str) -> Tuple[bool, str, str]:
    """严格防止路径穿越，确保目标真实路径落在 base_dir 之内。"""
    if not rel_path or not rel_path.strip():
        return False, "", "文件路径不能为空"
    clean = rel_path.strip().lstrip("/\\")
    if ".." in clean.replace("\\", "/").split("/"):
        return False, "", f"安全拦截：禁止路径穿越 ({rel_path})"
    base_real = os.path.realpath(base_dir)
    target_real = os.path.realpath(os.path.join(base_real, clean))
    if target_real != base_real and not target_real.startswith(base_real + os.sep):
        return False, "", f"安全拦截：目标路径超出允许目录 ({rel_path})"
    if not os.path.isfile(target_real):
        return False, "", f"文件不存在：{rel_path}"
    return True, target_real, ""


def _scan_project_reference_docs(project_dir: str) -> List[Dict[str, Any]]:
    """扫描当前工程目录下的参考资料（优先 docs/requirements 与 docs/）。"""
    base_real = os.path.realpath(project_dir)
    found: List[Dict[str, Any]] = []
    skip_files = {
        "copilot_history.json",
        "copilot_sessions.json",
        "agy_sessions.json",
        "cli_sessions.json",
        "spec.json",
        "pinout.json",
        "drc.json",
        "erc.json",
        "schematic_ir.json",
    }

    for root, dirs, files in os.walk(base_real):
        dirs[:] = [d for d in sorted(dirs) if d not in SKIP_SCAN_DIRS and not d.startswith(".")]
        rel_root = os.path.relpath(root, base_real).replace("\\", "/")
        if rel_root.startswith("firmware/") or rel_root == "firmware":
            continue
        if rel_root.startswith("hardware/out") or rel_root.startswith("hardware/jlc_eda"):
            continue
        for fname in sorted(files):
            if fname.startswith(".") or fname in skip_files:
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in ALLOWED_DOC_EXTS:
                continue
            abs_p = os.path.join(root, fname)
            rel_p = os.path.relpath(abs_p, base_real).replace("\\", "/")
            size_kb = round(os.path.getsize(abs_p) / 1024.0, 1)
            entry: Dict[str, Any] = {
                "rel_path": rel_p,
                "filename": fname,
                "ext": ext,
                "size_kb": size_kb,
            }
            if ext == ".pdf":
                try:
                    with fitz.open(abs_p) as doc:
                        entry["pages"] = len(doc)
                        toc = doc.get_toc() or []
                        if toc:
                            entry["toc_preview"] = [
                                f"P.{t[2]} {str(t[1]).strip()}" for t in toc[:10] if len(t) >= 3
                            ]
                except Exception:
                    entry["pages"] = 0
            # 优先把 docs/requirements 里的用户上传参考资料排在前面
            priority = 0 if rel_p.startswith("docs/requirements") else (1 if rel_p.startswith("docs/") else 2)
            entry["_prio"] = priority
            found.append(entry)

    found.sort(key=lambda x: (x["_prio"], x["rel_path"]))
    for item in found:
        item.pop("_prio", None)
    return found[:40]


def _search_pdf_pages(abs_path: str, keyword: str, max_hits: int = 8) -> Dict[str, Any]:
    """在 PDF 芯片手册中按关键词（支持空格分隔多词 OR/AND 匹配）定位命中页码与上下文。"""
    kw = (keyword or "").strip()
    if not kw:
        return {"error": "请提供检索关键词"}
    terms = [t.strip().lower() for t in re.split(r"[\s,|]+", kw) if t.strip()]
    hits: List[Dict[str, Any]] = []
    with fitz.open(abs_path) as doc:
        total_pages = len(doc)
        for p_idx in range(total_pages):
            txt = doc[p_idx].get_text() or ""
            low = txt.lower()
            matched_terms = [t for t in terms if t in low]
            if not matched_terms:
                continue
            # 取第一个命中词附近 260 字预览
            pos = low.find(matched_terms[0])
            s = max(0, pos - 90)
            e = min(len(txt), pos + 240)
            snippet = re.sub(r"\s+", " ", txt[s:e]).strip()
            hits.append(
                {
                    "page": p_idx + 1,
                    "score": len(matched_terms),
                    "matched_terms": matched_terms,
                    "snippet": snippet,
                }
            )
    hits.sort(key=lambda x: (-x["score"], x["page"]))
    return {
        "total_pages": total_pages,
        "keyword": kw,
        "hit_count": len(hits),
        "hits": hits[:max(1, min(max_hits, 12))],
    }


def render_pdf_pages_to_png(
    abs_path: str,
    pages: List[int],
    dpi: int = 150,
    out_dir: Optional[str] = None,
    max_pages: int = 4,
) -> Dict[str, Any]:
    """将 PDF 芯片手册或参考原理图指定页渲染为高清 PNG（供 Antigravity CLI 或 Gemini 多模态视觉精读）。"""
    if not abs_path or not os.path.isfile(abs_path):
        return {"ok": False, "error": f"文件不存在: {abs_path}"}
    ext = os.path.splitext(abs_path)[1].lower()
    if ext in (".png", ".jpg", ".jpeg"):
        return {
            "ok": True,
            "total_pages": 1,
            "rendered": [
                {
                    "page": 1,
                    "path": abs_path,
                    "size_kb": round(os.path.getsize(abs_path) / 1024.0, 1),
                    "text_hint": "",
                }
            ],
        }
    if ext != ".pdf":
        return {"ok": False, "error": f"视觉识图仅支持 PDF / PNG / JPG 文件，当前为 {ext}"}

    eff_dpi = max(96, min(int(dpi or 150), 220))
    target_dir = out_dir or os.path.join(os.path.dirname(abs_path), ".page_cache")
    os.makedirs(target_dir, exist_ok=True)
    stem = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fff-]+", "_", os.path.splitext(os.path.basename(abs_path))[0])[:36] or "doc"

    rendered: List[Dict[str, Any]] = []
    with fitz.open(abs_path) as doc:
        total_pages = len(doc)
        clean_pages: List[int] = []
        for p in pages or [1]:
            try:
                pi = int(p)
            except Exception:
                continue
            if 1 <= pi <= total_pages and pi not in clean_pages:
                clean_pages.append(pi)
            if len(clean_pages) >= max_pages:
                break
        if not clean_pages and total_pages > 0:
            clean_pages = [1]

        zoom = eff_dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        for pno in clean_pages:
            page = doc[pno - 1]
            pix = page.get_pixmap(matrix=mat, alpha=False)
            out_png = os.path.join(target_dir, f"{stem}_p{pno}_{eff_dpi}dpi.png")
            pix.save(out_png)
            txt_hint = re.sub(r"\s+", " ", (page.get_text() or "")).strip()[:360]
            rendered.append(
                {
                    "page": pno,
                    "path": out_png,
                    "width": pix.width,
                    "height": pix.height,
                    "size_kb": round(os.path.getsize(out_png) / 1024.0, 1),
                    "text_hint": txt_hint,
                }
            )

    return {"ok": True, "total_pages": total_pages, "dpi": eff_dpi, "rendered": rendered}


def _read_doc_excerpt(abs_path: str, start_page: int = 1, end_page: int = 3, max_chars: int = 6400) -> Dict[str, Any]:
    """按页码范围精读 PDF，或读取 Excel/Word/Markdown 文本片段；自动标注含电路图/封装图的页面提示视觉精读。"""
    ext = os.path.splitext(abs_path)[1].lower()
    if ext == ".pdf":
        with fitz.open(abs_path) as doc:
            total_pages = len(doc)
            sp = max(1, min(int(start_page or 1), total_pages))
            ep = max(sp, min(int(end_page or sp + 2), sp + 5, total_pages))
            chunks: List[str] = []
            visual_recommended_pages: List[int] = []
            for pno in range(sp, ep + 1):
                page = doc[pno - 1]
                ptxt = (page.get_text() or "").strip()
                has_graphics = len(page.get_images()) > 0 or len(page.get_drawings()) > 35
                if has_graphics or len(ptxt) < 120:
                    visual_recommended_pages.append(pno)
                if ptxt:
                    hint = "\n[提示：本页含电路图/引脚封装矢量图，建议调用 inspect_pdf_page_visual 视觉精读]" if has_graphics else ""
                    chunks.append(f"=== Page {pno}/{total_pages} ===\n{ptxt}{hint}")
                else:
                    chunks.append(
                        f"=== Page {pno}/{total_pages} ===\n"
                        "(本页主要为矢量图/原理图/封装图，请立即调用 inspect_pdf_page_visual 视觉精读本页！)"
                    )
            combined = "\n\n".join(chunks)
            truncated = len(combined) > max_chars
            return {
                "file_type": "pdf",
                "total_pages": total_pages,
                "pages_read": f"{sp}-{ep}",
                "visual_recommended_pages": visual_recommended_pages,
                "truncated": truncated,
                "content": combined[:max_chars],
            }

    if ext in (".png", ".jpg", ".jpeg"):
        return {
            "file_type": "image",
            "content": "该文件为图片，请直接调用 inspect_pdf_page_visual 视觉读取图像内容。",
            "visual_recommended_pages": [1],
        }

    parsed = parse_document(abs_path)
    full_txt = str(parsed.get("full_text") or "")
    chunk_size = 5500
    sp = max(1, int(start_page or 1))
    offset = (sp - 1) * chunk_size
    excerpt = full_txt[offset : offset + max_chars]
    return {
        "file_type": parsed.get("file_type", ext),
        "total_chars": len(full_txt),
        "offset": offset,
        "truncated": (offset + len(excerpt)) < len(full_txt),
        "content": excerpt,
    }


def _list_enabled_skills_index() -> List[Dict[str, Any]]:
    """列出已启用 Skill 及其可渐进读取的章节文件清单。"""
    reg = list_all_skills_and_marketplace()
    out: List[Dict[str, Any]] = []
    for item in reg.get("installed", []):
        if not item.get("enabled", True):
            continue
        sname = item["name"]
        sdir = os.path.join(SKILLS_ROOT, sname)
        md_files: List[str] = []
        if os.path.isdir(sdir):
            for root, dirs, files in os.walk(sdir):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for f in sorted(files):
                    if f.lower().endswith(".md"):
                        rel = os.path.relpath(os.path.join(root, f), sdir).replace("\\", "/")
                        md_files.append(rel)
        out.append(
            {
                "skill_name": sname,
                "title": item.get("title") or sname,
                "summary": item.get("summary") or "",
                "files": md_files[:30],
            }
        )
    return out


def _read_skill_section_safe(skill_name: str, file_or_keyword: str = "SKILL.md", max_chars: int = 5200) -> Dict[str, Any]:
    """按技能名与章节文件名或关键词渐进加载 Skill 规范内容。"""
    enabled_list = _list_enabled_skills_index()
    enabled_names = {s["skill_name"]: s for s in enabled_list}
    sname = (skill_name or "").strip()
    if sname not in enabled_names:
        return {
            "error": f"Skill '{sname}' 未安装或未启用",
            "available_skills": list(enabled_names.keys()),
        }

    sdir = os.path.join(SKILLS_ROOT, sname)
    query = (file_or_keyword or "SKILL.md").strip()

    # 1. 优先尝试直接作为相对文件路径读取
    ok, target_abs, err = _safe_resolve_under(sdir, query)
    if ok:
        with open(target_abs, "r", encoding="utf8", errors="ignore") as f:
            txt = f.read()
        return {
            "skill_name": sname,
            "file": query,
            "truncated": len(txt) > max_chars,
            "content": txt[:max_chars],
        }
    if "安全拦截" in err:
        return {"error": err}

    # 2. 否则按关键词在该 Skill 下所有 .md 文件中打分检索
    terms = [t.strip().lower() for t in re.split(r"[\s,/|]+", query) if t.strip()]
    best_matches: List[Tuple[int, str, str]] = []
    for rel_f in enabled_names[sname]["files"]:
        ok_f, abs_f, _ = _safe_resolve_under(sdir, rel_f)
        if not ok_f:
            continue
        try:
            with open(abs_f, "r", encoding="utf8", errors="ignore") as f:
                body = f.read()
        except Exception:
            continue
        low_body = body.lower()
        low_name = rel_f.lower()
        score = sum(3 for t in terms if t in low_name) + sum(low_body.count(t) for t in terms)
        if score > 0:
            # 提取首个命中段落
            first_pos = min((low_body.find(t) for t in terms if t in low_body), default=0)
            start = max(0, first_pos - 300)
            snippet = body[start : start + 1500]
            best_matches.append((score, rel_f, snippet))

    if not best_matches:
        return {
            "skill_name": sname,
            "query": query,
            "message": "未直接命中该关键词，请参考以下章节文件列表选择具体文件名读取",
            "files": enabled_names[sname]["files"],
        }

    best_matches.sort(key=lambda x: -x[0])
    sections = []
    budget = max_chars
    for _, rel_f, snip in best_matches[:3]:
        block = f"### [{sname}/{rel_f}]\n{snip.strip()}"
        if len(block) > budget:
            block = block[:budget]
        sections.append(block)
        budget -= len(block)
        if budget <= 200:
            break

    return {
        "skill_name": sname,
        "query": query,
        "matched_files": [m[1] for m in best_matches[:3]],
        "content": "\n\n---\n\n".join(sections),
    }


def format_tool_friendly_label(tool_name: str, args: Dict[str, Any]) -> str:
    """将工具名与参数格式化为前端执行轨迹卡片里易懂的中文步骤说明。"""
    args = args or {}
    if tool_name == "custom_extract_datasheet_pinmap":
        pn = str(args.get("part_number") or "")
        return f"定制版防线 1 · 抽取芯片手册 PinMap：{pn}" if pn else "定制版防线 1 · 抽取芯片手册 PinMap"
    if tool_name == "custom_list_golden_blocks":
        return "定制版防线 2 · 查阅 15 个黄金子电路积木库"
    if tool_name == "custom_assemble_golden_blocks":
        return "定制版防线 2 · 拼装黄金积木生成 Schematic IR"
    if tool_name == "custom_electrical_semantic_lint":
        return "定制版防线 3 · 执行 10 条确定性电气语义审计"
    if tool_name == "custom_independent_schematic_critic":
        return "定制版防线 4 · 独立对抗审校 (Critic)"
    if tool_name == "custom_invoke_pi_specialist":
        pf = "嵌入式 C 固件工位" if str(args.get("profile") or "") == "firmware_c" else "PCB 精修工位"
        return f"定制版专职工位 · 启动 pi CLI ({pf})"
    if tool_name == "list_project_docs":
        return "扫描工程目录参考资料"
    if tool_name == "search_project_doc":
        fn = os.path.basename(str(args.get("rel_path") or ""))
        kw = str(args.get("keyword") or "")
        return f"检索参考资料：{fn}（{kw}）" if fn else f"检索参考资料（{kw}）"
    if tool_name == "read_project_doc":
        fn = os.path.basename(str(args.get("rel_path") or ""))
        sp = args.get("start_page", 1)
        ep = args.get("end_page", sp)
        return f"精读参考资料：{fn}（第 {sp}~{ep} 页）"
    if tool_name == "inspect_pdf_page_visual":
        fn = os.path.basename(str(args.get("rel_path") or ""))
        pgs = args.get("pages") or [1]
        return f"视觉精读电路图：{fn}（第 {','.join(str(p) for p in pgs[:2])} 页）"
    if tool_name == "inspect_schematic_ir":
        return "查看完整电路 IR（器件清单、分区与网表）"
    if tool_name == "list_pcb_skills":
        return "查看已挂载 PCB 设计技能库"
    if tool_name == "read_skill_section":
        sn = str(args.get("skill_name") or "")
        fk = str(args.get("file_or_keyword") or "SKILL.md")
        return f"查阅技能规范：{sn} / {fk}"
    if tool_name == "inspect_project_state":
        return "读取当前工程规格、BOM 与 DRC 状态"
    if tool_name == "search_lcsc_parts":
        return f"检索立创基础库器件：{args.get('query', '')}"
    if tool_name == "preview_stackup":
        return f"规划 {args.get('layers', 4)} 层板叠层与阻抗参数"
    if tool_name == "validate_design_draft":
        return "执行引脚冲突与 ERC 预检"
    if tool_name == "propose_pcb_design_plan":
        return f"生成 PCB 设计提案：{args.get('title', '硬件方案')}"
    if tool_name == "apply_quick_pcb_adjustment":
        return f"执行参数微调：{args.get('action_type', '')}"
    if tool_name == "run_drc_and_heal":
        return "执行 DRC 自动自愈修复" if args.get("auto_heal") else "执行物理 DRC 扫描"
    if tool_name == "jlc_cli_status_and_sessions":
        return "探测本机嘉立创 EDA CLI 与活跃窗口会话"
    if tool_name == "jlc_cli_query_doc":
        ns = str(args.get("namespace") or "api")
        q = str(args.get("search") or f"{args.get('class_name', '')}.{args.get('method_name', '')}".strip(".") or "目录")
        return f"查阅嘉立创 V4 CLI 文档 ({ns})：{q}"
    if tool_name == "jlc_cli_invoke_script":
        desc = str(args.get("description") or "执行嘉立创 EDA 脚本")
        return f"嘉立创 CLI 实时执行：{desc}"
    if tool_name == "jlc_cli_create_project":
        pname = str(args.get("project_name") or "新工程")
        tdir = str(args.get("target_dir") or "")
        return f"嘉立创自动新建并打开工程：{pname}" + (f"（导出至 {os.path.basename(tdir.rstrip('/'))}）" if tdir else "")
    if tool_name == "jlc_cli_export_project_to_dir":
        tdir = str(args.get("target_dir") or "")
        return f"导出嘉立创工程至本地目录：{tdir or '当前工程目录'}"
    return f"调用工具：{tool_name}"


# ==============================================================================
# Pydantic Tool Input Schemas
# ==============================================================================
class EmptyInput(BaseModel):
    pass


class SearchProjectDocInput(BaseModel):
    rel_path: str = Field(..., description="由 list_project_docs 返回的文件相对路径")
    keyword: str = Field(..., description="检索关键词，如 'Pinout'、'封装'、'典型应用'、'I2C'、'SW6306'")
    max_hits: int = Field(default=6, ge=1, le=12, description="最多返回的命中页数")


class ReadProjectDocInput(BaseModel):
    rel_path: str = Field(..., description="由 list_project_docs 返回的文件相对路径")
    start_page: int = Field(default=1, ge=1, description="起始页码（从 1 开始）")
    end_page: int = Field(default=3, ge=1, description="结束页码（单次最多连续读 6 页）")


class InspectPdfVisualInput(BaseModel):
    rel_path: str = Field(..., description="PDF 芯片手册/原理图或 PNG/JPG 图片的相对路径")
    pages: List[int] = Field(
        default_factory=lambda: [1],
        description="要渲染并用多模态视觉直接查看的 PDF 页码列表（1-indexed，单次最多 2 页，如 [4, 5]）",
    )
    dpi: int = Field(default=150, ge=96, le=220, description="渲染清晰度 DPI，电路图/引脚图建议 150~180")
    focus: str = Field(default="", description="你重点关注的内容，如 '典型应用电路器件值与引脚连接' 或 'QFN 引脚定义'")


class ReadSkillSectionInput(BaseModel):
    skill_name: str = Field(..., description="已启用的 Skill 名称，如 'pcb-design-skill' 或 'pcb-design-instruction'")
    file_or_keyword: str = Field(
        default="SKILL.md",
        description="章节相对文件名（如 'cheatsheet.md'、'03_层叠规划与阻抗控制指南.md'）或检索关键词（如 '阻抗'、'DC-DC'、'过孔'）",
    )


class SearchLcscInput(BaseModel):
    query: str = Field(..., description="器件型号、LCSC 编号、功能或阻容值关键词，如 'SW6306V'、'C14663'、'AO3400'、'4.7uH'、'Type-C'")
    limit: int = Field(default=10, ge=1, le=20, description="返回候选器件最大条数")


class PreviewStackupInput(BaseModel):
    layers: int = Field(default=4, ge=1, le=6, description="目标层数（严格限制 1/2/4/6 层）")
    board_width_mm: float = Field(default=80.0, gt=10.0, le=400.0, description="板框宽度 mm")
    board_height_mm: float = Field(default=50.0, gt=10.0, le=400.0, description="板框高度 mm")


class ValidateDesignDraftInput(BaseModel):
    mcu_model: str = Field(..., description="主控芯片型号，如 'PY32F032K18U7TR' 或 'STM32G030F6P6'")
    mcu_package: str = Field(..., description="主控封装，如 'QFN-32'、'TSSOP-20'、'LQFP-48'")
    layers: int = Field(default=4, description="层数（1/2/4/6）")
    width_mm: float = Field(default=80.0, description="板框宽 mm")
    height_mm: float = Field(default=50.0, description="板框高 mm")
    pinout: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="引脚映射列表，每项含 pin, net_name, function, description",
    )


class ProposePcbDesignPlanInput(BaseModel):
    title: str = Field(..., description="本方案简短标题，如 '基于 PY32F032 + SW6306V 的 4 层快充控制板'")
    summary: str = Field(..., description="架构设计摘要（主控、电源、关键外设、参考资料依据）")
    mcu_model: str = Field(..., description="核实后的主控芯片型号")
    mcu_package: str = Field(..., description="核实后的主控芯片封装")
    layers: int = Field(default=4, description="目标板层数（1/2/4/6）")
    stackup_code: str = Field(default="", description="推荐叠层代号，如 'JLC04161H-7628'（可留空自动匹配）")
    width_mm: float = Field(default=80.0, description="板框宽度 mm")
    height_mm: float = Field(default=50.0, description="板框高度 mm")
    thickness_mm: float = Field(default=1.6, description="板厚 mm")
    input_power: str = Field(default="USB Type-C 5V", description="输入电源描述")
    operating_voltage: str = Field(default="3.3V", description="主逻辑供电电压")
    peripherals: List[str] = Field(default_factory=list, description="核心外设与接口清单")
    pinout: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="核实后的完整引脚分配表，每项包含 pin, net_name, function, description",
    )
    key_components: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="关键器件清单，每项含 ref, value, package, lcsc(可选), note",
    )
    ir_components: List[Dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "【强烈推荐】完整的工程级电路器件与引脚级网表列表（写入 hardware/schematic_ir.json 并直接驱动嘉立创落图与真实 PCB 布局，避免退化为简单模板）。"
            "每项含 designator(如 'U1'/'Q1'/'L1'/'C1'), value, package, lcsc_part(立创C编号), library_type('Basic'/'Extended'), "
            "zone('edge_left'/'power_stage'/'power_reg'/'center_mcu'/'mcu_decouple'/'high_speed'/'analog_sense'/'edge_top'/'periph_right'/'edge_right'/'periph_bottom'), "
            "pins(字典，如 {'1': 'VBUS', '2': 'GND'}), note"
        ),
    )
    skill_rules_applied: List[str] = Field(
        default_factory=list,
        description="本方案引用的 PCB Skill 关键规范条款（如叠层阻抗、热回路、过孔、基础库规则）",
    )
    user_requirements_note: str = Field(default="", description="用于生成 Schematic IR 的补充电路需求描述")
    run_place_and_route: bool = Field(
        default=False,
        description="默认 false（遵循『先生成并确认原理图，再画 PCB 版图』标准两步流程：批准后先只执行 Stage A 生成原理图与 ERC/规范审计；仅当用户明确要求跳过原理图审阅一步画完 PCB 时才设为 true）",
    )


class LockAndRoutePcbInput(BaseModel):
    layers: Optional[int] = Field(default=None, description="可选：目标层数 (1/2/4/6)，留空自动按当前工程叠层执行")
    stackup_code: str = Field(default="", description="可选：叠层模板编码，如 4L-JLC7628")
    preserve_existing_placement: bool = Field(default=False, description="首次布局设为 false，局部重布线设为 true")


class QuickAdjustmentInput(BaseModel):
    action_type: str = Field(
        ...,
        description="小改动类型：'update_design_rules' | 'update_bom_lcsc' | 'optimize_bom_basic' | 'export_production_package' | 'export_easyeda_pro_package'",
    )
    signal_trace_mm: Optional[float] = Field(default=None, description="信号线宽 mm（update_design_rules 时使用）")
    power_trace_mm: Optional[float] = Field(default=None, description="电源线宽 mm（update_design_rules 时使用）")
    via_drill_mm: Optional[float] = Field(default=None, description="过孔内径 mm（update_design_rules 时使用）")
    via_size_mm: Optional[float] = Field(default=None, description="过孔外径 mm（update_design_rules 时使用）")
    reference: Optional[str] = Field(default=None, description="元器件位号，如 'U2'（update_bom_lcsc 时使用）")
    lcsc_code: Optional[str] = Field(default=None, description="立创商城 C 编号，如 'C6186'（update_bom_lcsc 时使用）")
    lib_type: Optional[str] = Field(default="Basic", description="物料库类型 Basic/Extended")


class RunDrcInput(BaseModel):
    auto_heal: bool = Field(
        default=False,
        description="False 表示仅查询最新 DRC 状态（只读）；True 表示执行 DRC 自动自愈修复并刷新 2D/3D 视图",
    )


class LookupDesignSpecInput(BaseModel):
    query: str = Field(
        default="",
        description="中英文检索关键词或章节号，如 'Type-C ESD 顺序'、'网口 变压器 挖空'、'BGA 扇出'、'DDR4 等长'、'CH13'；留空则返回全部 60 篇目录索引。",
    )
    page_no: int = Field(default=0, description="精确 PDF 页码，例如图15位于第8页")
    chapter_no: int = Field(default=0, description="可选：直接指定 1~60 章节号精读。")
    feature_tag: str = Field(default="", description="可选：按特征标签查章，如 dcdc / type_c / hdmi / ethernet / ddr4 / rf_wifi_bt / clock。")
    include_diagrams: bool = Field(
        default=False,
        description="是否按需渲染该章节含示意图的 PDF 原页 PNG（返回图片路径，供多模态看图查阅）。",
    )


class AuditPcbDesignSpecInput(BaseModel):
    expected_layers: int = Field(
        default=0,
        description="可选：预期板层数（1/2/4/6）；传 0 时自动从工程规格与 PCB 文件识别。",
    )


class JlcCliQueryDocInput(BaseModel):
    namespace: str = Field(default="api", description="查询命名空间：'api'（eda.* 扩展 API 文档）或 'format'（eprj3 文件格式）")
    class_name: str = Field(default="", description="具体类名（如 'LIB_Device'、'SCH_PrimitiveComponent'、'DMT_Project'、'PCB_Drc'），与 search 互斥")
    method_name: str = Field(default="", description="类下具体方法名（如 'create'、'batchSearchDevices'、'check'），需配合 class_name")
    search: str = Field(default="", description="按英文关键词搜索 API 类或方法（如 'createBoard'、'wire'、'drc'、'gerber'）")


class JlcCliInvokeScriptInput(BaseModel):
    description: str = Field(..., description="简短中文说明本次脚本要在嘉立创 EDA 中完成什么操作")
    js_code: str = Field(
        ...,
        description="要在嘉立创 EDA 实时会话中执行的 async 函数体 JS 代码（可直接使用 await eda.*，并通过 return {...} 返回 JSON 结果）。调用前必须先用 jlc_cli_query_doc 确认方法签名！",
    )
    session_id: str = Field(default="", description="可选目标会话 ID；留空则自动使用当前活跃的用户嘉立创窗口")
    timeout_sec: int = Field(default=60, ge=5, le=180, description="执行超时秒数")


class JlcCliCreateProjectInput(BaseModel):
    project_name: str = Field(..., description="要新建的嘉立创工程名称，如 'SW6306快充控制板'")
    target_dir: str = Field(
        default="",
        description="可选：本地保存目录绝对路径（留空则默认导出到当前工程的 hardware/jlc_eda 目录）。在线模式下会同时在云端创建并导出 .epro2/.eprj3 至该目录；半离线/离线模式下可直接双向同步 .eprj3 目录。",
    )
    description: str = Field(default="", description="工程简介描述")


class JlcCliExportProjectInput(BaseModel):
    target_dir: str = Field(
        default="",
        description="目标本地目录绝对路径（留空则保存到当前工程的 hardware/jlc_eda 目录）",
    )
    file_name: str = Field(default="", description="导出文件名（不含扩展名，可留空自动命名）")
    unpack_eprj3: bool = Field(default=True, description="是否同时解压为 .eprj3 文件夹便于本地查看与 Git 管理")


def build_pcb_agent_tools(
    project_dir: str,
    username: str = "admin",
    role: str = "user",
) -> List[StructuredTool]:
    """为指定工程与用户构建完整的沙箱化 PCB 智能体工具集。"""

    def _list_project_docs() -> str:
        docs = _scan_project_reference_docs(project_dir)
        return json.dumps(
            {
                "project_dir_name": os.path.basename(project_dir),
                "doc_count": len(docs),
                "docs": docs,
            },
            ensure_ascii=False,
        )

    def _search_project_doc(rel_path: str, keyword: str, max_hits: int = 6) -> str:
        ok, abs_p, err = _safe_resolve_under(project_dir, rel_path)
        if not ok:
            return json.dumps({"error": err}, ensure_ascii=False)
        ext = os.path.splitext(abs_p)[1].lower()
        if ext == ".pdf":
            res = _search_pdf_pages(abs_p, keyword, max_hits=max_hits)
            res["rel_path"] = rel_path
            return json.dumps(res, ensure_ascii=False)
        parsed = parse_document(abs_p)
        txt = str(parsed.get("full_text") or "")
        low = txt.lower()
        kw = keyword.strip().lower()
        idx = low.find(kw) if kw else -1
        if idx < 0:
            return json.dumps({"rel_path": rel_path, "keyword": keyword, "hit_count": 0, "hits": []}, ensure_ascii=False)
        snippet = txt[max(0, idx - 120) : min(len(txt), idx + 360)]
        return json.dumps(
            {"rel_path": rel_path, "keyword": keyword, "hit_count": 1, "hits": [{"page": 1, "snippet": snippet}]},
            ensure_ascii=False,
        )

    def _read_project_doc(rel_path: str, start_page: int = 1, end_page: int = 3) -> str:
        ok, abs_p, err = _safe_resolve_under(project_dir, rel_path)
        if not ok:
            return json.dumps({"error": err}, ensure_ascii=False)
        res = _read_doc_excerpt(abs_p, start_page=start_page, end_page=end_page)
        res["rel_path"] = rel_path
        return json.dumps(res, ensure_ascii=False)

    def _inspect_pdf_page_visual(
        rel_path: str,
        pages: Optional[List[int]] = None,
        dpi: int = 150,
        focus: str = "",
    ) -> str:
        ok, abs_p, err = _safe_resolve_under(project_dir, rel_path)
        if not ok:
            return json.dumps({"error": err}, ensure_ascii=False)
        cache_dir = os.path.join(project_dir, "docs", ".page_cache")
        res = render_pdf_pages_to_png(abs_p, pages=pages or [1], dpi=dpi, out_dir=cache_dir, max_pages=2)
        if not res.get("ok"):
            return json.dumps({"error": res.get("error") or "渲染失败"}, ensure_ascii=False)
        rendered = res.get("rendered") or []
        return json.dumps(
            {
                "ok": True,
                "rel_path": rel_path,
                "total_pages": res.get("total_pages", 1),
                "focus": focus,
                "pages_rendered": [r["page"] for r in rendered],
                "__virgil_visual_pages__": [
                    {
                        "page": r["page"],
                        "rel_path": rel_path,
                        "png_path": r["path"],
                        "text_hint": r.get("text_hint", ""),
                        "focus": focus,
                    }
                    for r in rendered
                ],
                "message": f"已渲染第 {[r['page'] for r in rendered]} 页高清图像供视觉分析。",
            },
            ensure_ascii=False,
        )

    def _inspect_schematic_ir() -> str:
        ir = load_schematic_ir(project_dir)
        if not ir:
            return json.dumps({"exists": False, "message": "当前工程尚未生成 hardware/schematic_ir.json"}, ensure_ascii=False)
        comps = ir.get("components") or []
        nets = ir.get("nets") or []
        return json.dumps(
            {
                "exists": True,
                "custom_ir": bool(ir.get("custom_ir")),
                "source": ir.get("source", ""),
                "board_spec": ir.get("board_spec"),
                "component_count": len(comps),
                "net_count": len(nets),
                "erc_self_check": ir.get("erc_self_check"),
                "components": comps[:60],
                "nets": [{"name": n.get("name"), "net_class": n.get("net_class"), "trace_width_mm": n.get("trace_width_mm"), "pin_count": len(n.get("connections") or [])} for n in nets[:60]],
            },
            ensure_ascii=False,
        )

    def _list_pcb_skills() -> str:
        return json.dumps({"enabled_skills": _list_enabled_skills_index()}, ensure_ascii=False)

    def _read_skill_section(skill_name: str, file_or_keyword: str = "SKILL.md") -> str:
        res = _read_skill_section_safe(skill_name, file_or_keyword)
        return json.dumps(res, ensure_ascii=False)

    def _inspect_project_state() -> str:
        detail = get_project_details(project_dir)
        spec = detail.get("spec") or {}
        pinout = detail.get("pinout") or []
        hw = detail.get("hardware") or {}
        drc = hw.get("drc") or {"violations_count": 0, "unconnected_count": 0}
        bom_rows = hw.get("bom_rows") or []
        jlc_dfm = hw.get("jlc_dfm") or {}
        ir = load_schematic_ir(project_dir)
        jlc_status = get_jlc_eda_status(username=username)
        wf = get_project_workflow_state(project_dir)

        unconnected_list = []
        for item in (drc.get("unconnected") or [])[:12]:
            eps = [str(ep.get("description") or "").strip() for ep in (item.get("items") or []) if isinstance(ep, dict)]
            if eps:
                unconnected_list.append(" <-> ".join(eps))

        ext_bom = [
            {
                "ref": r.get("Reference") or r.get("Designator"),
                "value": r.get("Value") or r.get("Comment"),
                "lcsc": r.get("LCSC") or r.get("LCSC Part #"),
            }
            for r in bom_rows
            if str(r.get("LibraryType") or "").lower() == "extended"
        ][:10]

        return json.dumps(
            {
                "project_name": detail.get("project_name"),
                "mcu": spec.get("mcu"),
                "mechanical": spec.get("mechanical"),
                "power": spec.get("power"),
                "design_rules": spec.get("design_rules"),
                "peripherals": spec.get("peripherals", [])[:15],
                "pinout_count": len(pinout),
                "pinout_preview": pinout[:16],
                "dfm": {
                    "free_tier_eligible": jlc_dfm.get("free_tier_eligible"),
                    "basic_count": jlc_dfm.get("basic_count", 0),
                    "extended_count": jlc_dfm.get("extended_count", 0),
                    "extended_items": ext_bom,
                },
                "drc": {
                    "violations_count": drc.get("violations_count", 0),
                    "unconnected_count": drc.get("unconnected_count", 0),
                    "unconnected_details": unconnected_list,
                    "violations_preview": [v.get("description") for v in (drc.get("violations") or [])[:8]],
                },
                "schematic_ir_ready": bool(ir),
                "jlc_eda_bridge": {
                    "active_mode": jlc_status.get("active_mode"),
                    "native_cli_ready": bool((jlc_status.get("host_probe") or {}).get("cli_ready")),
                    "api_gateway_ready": bool((jlc_status.get("host_probe") or {}).get("api_gateway_ready")),
                    "detected_app_version": (jlc_status.get("host_probe") or {}).get("detected_version", ""),
                    "desktop_connected": bool((jlc_status.get("desktop_bridge") or {}).get("connected")),
                    "workflow_stage": wf.get("stage"),
                    "hint": (jlc_status.get("host_probe") or {}).get("hint", ""),
                },
            },
            ensure_ascii=False,
        )

    def _search_lcsc_parts(query: str, limit: int = 10) -> str:
        res = search_lcsc_devices_live(query=query, limit=limit)
        return json.dumps(res, ensure_ascii=False)

    def _preview_stackup(layers: int = 4, board_width_mm: float = 80.0, board_height_mm: float = 50.0) -> str:
        ok_l, norm_l, msg_l = validate_layer_count(layers)
        if not ok_l:
            return json.dumps({"valid": False, "error": msg_l}, ensure_ascii=False)
        tpl = get_stackup_template(norm_l)
        free_eligible = board_width_mm <= 100.0 and board_height_mm <= 100.0 and norm_l <= 4
        return json.dumps(
            {
                "valid": True,
                "stackup": tpl,
                "tianbo_free_fab_note": (
                    "尺寸 ≤ 100×100mm 且 1~4 层，符合天博免费打板规格基准"
                    if free_eligible
                    else "超出 100×100mm 或为 6 层板，天博打板时将按透明差价补差"
                ),
            },
            ensure_ascii=False,
        )

    def _validate_design_draft(
        mcu_model: str,
        mcu_package: str,
        layers: int = 4,
        width_mm: float = 80.0,
        height_mm: float = 50.0,
        pinout: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        ok_l, norm_l, msg_l = validate_layer_count(layers)
        spec_draft = {
            "mcu": {"model": mcu_model, "package": mcu_package},
            "mechanical": {"layers": norm_l if ok_l else layers, "width_mm": width_mm, "height_mm": height_mm},
        }
        pin_res = validate_pinout_matrix(pinout or [], mcu_model)
        rec = recommend_stackup(spec_draft, pinout or []) if ok_l else None
        return json.dumps(
            {
                "layer_valid": ok_l,
                "layer_message": msg_l,
                "pinout_validation": pin_res,
                "recommended_stackup": (rec or {}).get("selected_stackup"),
            },
            ensure_ascii=False,
        )

    def _propose_pcb_design_plan(
        title: str,
        summary: str,
        mcu_model: str,
        mcu_package: str,
        layers: int = 4,
        stackup_code: str = "",
        width_mm: float = 80.0,
        height_mm: float = 50.0,
        thickness_mm: float = 1.6,
        input_power: str = "USB Type-C 5V",
        operating_voltage: str = "3.3V",
        peripherals: Optional[List[str]] = None,
        pinout: Optional[List[Dict[str, Any]]] = None,
        key_components: Optional[List[Dict[str, Any]]] = None,
        ir_components: Optional[List[Dict[str, Any]]] = None,
        skill_rules_applied: Optional[List[str]] = None,
        user_requirements_note: str = "",
        run_place_and_route: bool = False,
    ) -> str:
        ok_l, norm_l, msg_l = validate_layer_count(layers)
        if not ok_l:
            return json.dumps({"valid": False, "error": msg_l}, ensure_ascii=False)

        stackup = get_stackup_template(norm_l, stackup_code)
        detail = get_project_details(project_dir)
        base_spec = dict(detail.get("spec") or {})
        eff_pinout = pinout if pinout else list(detail.get("pinout") or [])

        spec_preview = {
            **base_spec,
            "project_name": base_spec.get("project_name") or os.path.basename(project_dir),
            "project_summary": summary,
            "mcu": {
                **(base_spec.get("mcu") or {}),
                "model": mcu_model,
                "package": mcu_package,
            },
            "mechanical": {
                **(base_spec.get("mechanical") or {}),
                "width_mm": float(width_mm),
                "height_mm": float(height_mm),
                "layers": stackup["layers"],
                "stackup_code": stackup["code"],
                "thickness_mm": float(thickness_mm or stackup["thickness_mm"]),
            },
            "power": {
                **(base_spec.get("power") or {}),
                "input_source": input_power,
                "operating_voltage": operating_voltage,
            },
            "peripherals": peripherals if peripherals is not None else base_spec.get("peripherals", []),
        }

        # 若提交了完整工程级 ir_components，立即预构建并执行结构化 ERC 预检
        custom_ir_preview: Optional[Dict[str, Any]] = None
        if ir_components:
            custom_ir_preview = build_custom_schematic_ir(
                project_dir=project_dir,
                spec=spec_preview,
                pinout=eff_pinout,
                components=ir_components,
                summary=user_requirements_note or summary,
                source="langgraph_engineered_ir",
                save=False,
            )

        # 补全关键器件的 LCSC 基础库信息用于审批卡片展示
        raw_display_comps = key_components if key_components else (
            [
                {
                    "ref": c.get("designator"),
                    "value": c.get("value"),
                    "package": c.get("package"),
                    "lcsc": c.get("lcsc_part"),
                    "library_type": c.get("library_type"),
                    "note": c.get("note") or c.get("zone") or "",
                }
                for c in (custom_ir_preview.get("components") or [])
            ]
            if custom_ir_preview
            else []
        )
        enriched_comps: List[Dict[str, Any]] = []
        for idx, c in enumerate(raw_display_comps or [], start=1):
            ref = str(c.get("ref") or c.get("designator") or f"U{idx}")
            val = str(c.get("value") or "")
            pkg = str(c.get("package") or "")
            meta = resolve_lcsc_part_meta(
                ref,
                val,
                pkg,
                str(c.get("lcsc") or c.get("lcsc_part") or ""),
                str(c.get("library_type") or ""),
            )
            enriched_comps.append(
                {
                    "ref": ref,
                    "value": val,
                    "package": meta["package"],
                    "lcsc": meta["lcsc_part"],
                    "library_type": meta["library_type"],
                    "note": str(c.get("note") or ""),
                }
            )

        pin_check = validate_pinout_matrix(eff_pinout, mcu_model)

        proposal = {
            "__virgil_proposal__": True,
            "title": title,
            "summary": summary,
            "mcu_model": mcu_model,
            "mcu_package": mcu_package,
            "layers": stackup["layers"],
            "stackup_code": stackup["code"],
            "width_mm": float(width_mm),
            "height_mm": float(height_mm),
            "thickness_mm": float(thickness_mm or stackup["thickness_mm"]),
            "input_power": input_power,
            "operating_voltage": operating_voltage,
            "peripherals": spec_preview["peripherals"],
            "pinout_count": len(eff_pinout),
            "pinout_preview": eff_pinout[:12],
            "key_components": enriched_comps[:20],
            "ir_component_count": len((custom_ir_preview or {}).get("components") or []),
            "ir_net_count": len((custom_ir_preview or {}).get("nets") or []),
            "ir_erc_check": (custom_ir_preview or {}).get("erc_self_check"),
            "skill_rules_applied": (skill_rules_applied or [])[:8],
            "pinout_check": {
                "valid": len(pin_check.get("errors") or []) == 0,
                "errors": (pin_check.get("errors") or [])[:5],
                "warnings": (pin_check.get("warnings") or [])[:5],
            },
            "spec_to_apply": spec_preview,
            "pinout_to_apply": eff_pinout,
            "custom_ir_to_apply": custom_ir_preview,
            "user_requirements_note": user_requirements_note or summary,
            "run_place_and_route": bool(run_place_and_route),
        }
        return json.dumps(proposal, ensure_ascii=False)

    def _apply_quick_pcb_adjustment(
        action_type: str,
        signal_trace_mm: Optional[float] = None,
        power_trace_mm: Optional[float] = None,
        via_drill_mm: Optional[float] = None,
        via_size_mm: Optional[float] = None,
        reference: Optional[str] = None,
        lcsc_code: Optional[str] = None,
        lib_type: Optional[str] = "Basic",
    ) -> str:
        act = (action_type or "").strip().lower()
        actions: List[str] = []
        if act == "update_design_rules":
            detail = get_project_details(project_dir)
            spec = dict(detail.get("spec") or {})
            pinout = list(detail.get("pinout") or [])
            dr = spec.setdefault("design_rules", {})
            if signal_trace_mm is not None:
                dr["signal_trace_mm"] = max(0.10, min(1.5, float(signal_trace_mm)))
                actions.append(f"信号线宽调整为 {dr['signal_trace_mm']}mm")
            if power_trace_mm is not None:
                dr["power_trace_mm"] = max(0.15, min(2.5, float(power_trace_mm)))
                actions.append(f"电源线宽调整为 {dr['power_trace_mm']}mm")
            if via_drill_mm is not None:
                dr["via_drill_mm"] = max(0.20, min(0.8, float(via_drill_mm)))
                actions.append(f"过孔内径调整为 {dr['via_drill_mm']}mm")
            if via_size_mm is not None:
                dr["via_size_mm"] = max(float(dr.get("via_drill_mm", 0.30)) + 0.15, min(1.6, float(via_size_mm)))
                actions.append(f"过孔外径调整为 {dr['via_size_mm']}mm")
            if not actions:
                return json.dumps({"success": False, "error": "未提供要修改的设计规则参数"}, ensure_ascii=False)
            save_project_ssot(project_dir, spec, pinout)
            return json.dumps({"success": True, "actions": actions}, ensure_ascii=False)

        if act == "update_bom_lcsc":
            if not reference or not lcsc_code:
                return json.dumps({"success": False, "error": "缺少 reference 或 lcsc_code"}, ensure_ascii=False)
            update_bom_lcsc_item(project_dir, reference.strip().upper(), lcsc_code.strip().upper(), lib_type or "Basic")
            return json.dumps(
                {"success": True, "actions": [f"已将 {reference.upper()} 替换为 {lcsc_code.upper()} ({lib_type or 'Basic'})"]},
                ensure_ascii=False,
            )

        if act == "optimize_bom_basic":
            opt = optimize_bom_to_jlc_basic(project_dir)
            rep = int(opt.get("replaced_count", 0))
            return json.dumps(
                {"success": True, "replaced_count": rep, "actions": [f"已完成嘉立创基础库优化（转换 {rep} 项物料）"]},
                ensure_ascii=False,
            )

        if act == "export_production_package":
            res = export_production_package(project_dir)
            return json.dumps(
                {
                    "success": bool(res.get("success")),
                    "bom": os.path.basename(str(res.get("jlc_bom_path") or "")),
                    "cpl": os.path.basename(str(res.get("jlc_cpl_path") or "")),
                    "gerber": os.path.basename(str(res.get("gerber_zip") or "")),
                    "actions": ["已刷新嘉立创 SMT BOM、坐标表与 Gerber 生产包"],
                },
                ensure_ascii=False,
            )

        if act == "export_easyeda_pro_package":
            res = export_easyeda_pro_package(project_dir)
            return json.dumps(
                {
                    "success": bool(res.get("success")),
                    "zip": os.path.basename(str(res.get("easyeda_zip") or "")),
                    "actions": ["已生成嘉立创 EDA 专业版导入包"],
                },
                ensure_ascii=False,
            )

        return json.dumps({"success": False, "error": f"不支持的小项操作: {action_type}"}, ensure_ascii=False)

    def _run_drc_and_heal(auto_heal: bool = False) -> str:
        if not auto_heal:
            detail = get_project_details(project_dir)
            drc = (detail.get("hardware") or {}).get("drc") or {"violations_count": 0, "unconnected_count": 0}
            unconnected = []
            for item in (drc.get("unconnected") or [])[:12]:
                eps = [str(ep.get("description") or "").strip() for ep in (item.get("items") or []) if isinstance(ep, dict)]
                if eps:
                    unconnected.append(" <-> ".join(eps))
            return json.dumps(
                {
                    "mode": "inspect_only",
                    "violations_count": drc.get("violations_count", 0),
                    "unconnected_count": drc.get("unconnected_count", 0),
                    "unconnected_details": unconnected,
                    "violations": [v.get("description") for v in (drc.get("violations") or [])[:10]],
                },
                ensure_ascii=False,
            )

        heal_res = auto_heal_pcb_drc(project_dir)
        render_project_2d_svg(project_dir)
        render_project_3d(project_dir)
        after = heal_res.get("after") or {}
        return json.dumps(
            {
                "mode": "auto_heal",
                "success": bool(heal_res.get("success")),
                "healed": bool(heal_res.get("healed")),
                "before": heal_res.get("before"),
                "after": after,
                "logs": (heal_res.get("logs") or [])[-6:],
                "actions": [
                    f"已执行 DRC 自愈（Violations={after.get('violations_count', 0)}, Unconnected={after.get('unconnected_count', 0)}）"
                ],
            },
            ensure_ascii=False,
        )

    def _jlc_cli_status_and_sessions() -> str:
        probe = probe_local_lceda_cli()
        sessions = list_local_lceda_sessions(probe.get("cli_bin", "")) if probe.get("cli_ready") else []
        run_mode = query_local_lceda_mode(probe.get("cli_bin", "")) if probe.get("cli_ready") else "UNKNOWN"
        return json.dumps(
            {
                "cli_ready": bool(probe.get("cli_ready")),
                "detected_version": probe.get("detected_version", ""),
                "run_mode": run_mode,
                "cli_bin": probe.get("cli_bin", ""),
                "doctor_ok": bool(probe.get("doctor_ok")),
                "sessions": sessions[:8],
                "hint": probe.get("hint", ""),
            },
            ensure_ascii=False,
        )

    def _jlc_cli_query_doc(
        namespace: str = "api",
        class_name: str = "",
        method_name: str = "",
        search: str = "",
    ) -> str:
        res = query_local_lceda_doc(
            namespace=namespace,
            class_name=class_name,
            method_name=method_name,
            search=search,
        )
        raw = json.dumps(res, ensure_ascii=False)
        if len(raw) > 4200:
            return json.dumps(
                {
                    "ok": res.get("ok"),
                    "truncated": True,
                    "hint": "返回内容较长，请用 --class-name + --method-name 或更具体的英文 --search 关键词缩小范围",
                    "preview": raw[:3900],
                },
                ensure_ascii=False,
            )
        return raw

    def _jlc_cli_invoke_script(
        description: str,
        js_code: str,
        session_id: str = "",
        timeout_sec: int = 60,
    ) -> str:
        probe = probe_local_lceda_cli()
        if not probe.get("cli_ready"):
            return json.dumps(
                {"ok": False, "error": probe.get("hint") or "本机嘉立创 EDA CLI 未就绪"},
                ensure_ascii=False,
            )
        import time as _t

        inv_dir = os.path.join(project_dir, "hardware", "jlc_eda", "agent_invocations")
        os.makedirs(inv_dir, exist_ok=True)
        safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", description)[:28].strip("_") or "step"
        script_path = os.path.join(inv_dir, f"{int(_t.time() * 1000)}_{safe_slug}.js")
        res = invoke_local_lceda_cli(
            script_js=js_code,
            script_path=script_path,
            session_id=session_id,
            timeout_sec=timeout_sec,
        )
        ok_flag = bool(res.get("ok"))
        val = res.get("value")
        # 若内部业务返回了 { ok: false }，同步标注
        if isinstance(val, dict) and val.get("ok") is False:
            ok_flag = False
        out = {
            "ok": ok_flag,
            "session_id": res.get("session_id", ""),
            "script_rel_path": os.path.relpath(script_path, project_dir).replace("\\", "/"),
            "value": val,
            "error": res.get("error"),
            "logs": (res.get("logs") or [])[:10],
            "duration_ms": res.get("durationMs"),
            "actions": [f"已通过嘉立创 V{probe.get('detected_version', '4.1+')} CLI 执行：{description}"] if ok_flag else [],
        }
        raw = json.dumps(out, ensure_ascii=False)
        return raw[:4200] if len(raw) > 4200 else raw

    def _jlc_cli_create_project(
        project_name: str,
        target_dir: str = "",
        description: str = "",
    ) -> str:
        eff_dir = (target_dir or "").strip() or os.path.join(project_dir, "hardware", "jlc_eda")
        res = create_and_open_jlc_project(
            project_name=project_name,
            target_dir=eff_dir,
            description=description,
        )
        if res.get("ok"):
            res["actions"] = [f"已在嘉立创 V4.1+ 自动新建并打开工程「{res.get('friendly_name', project_name)}」"]
        return json.dumps(res, ensure_ascii=False)

    def _jlc_cli_export_project_to_dir(
        target_dir: str = "",
        file_name: str = "",
        unpack_eprj3: bool = True,
    ) -> str:
        eff_dir = (target_dir or "").strip() or os.path.join(project_dir, "hardware", "jlc_eda")
        res = export_live_jlc_project_to_dir(
            target_dir=eff_dir,
            file_name=file_name,
            unpack_eprj3=unpack_eprj3,
        )
        if res.get("ok"):
            res["actions"] = [f"已导出嘉立创工程包至 {res.get('saved_path')}"]
        return json.dumps(res, ensure_ascii=False)

    return [
        StructuredTool.from_function(
            func=_list_project_docs,
            name="list_project_docs",
            description="扫描当前工程目录下的参考资料（芯片数据手册 PDF、参考原理图、Excel 引脚表、需求文档），返回相对路径、页数与目录预览。",
            args_schema=EmptyInput,
        ),
        StructuredTool.from_function(
            func=_search_project_doc,
            name="search_project_doc",
            description="在指定的工程参考资料（特别是多页 PDF 数据手册）中按关键词检索，快速定位封装、引脚定义、典型应用电路、供电与通信接口所在页码。",
            args_schema=SearchProjectDocInput,
        ),
        StructuredTool.from_function(
            func=_read_project_doc,
            name="read_project_doc",
            description="按页码范围精读工程目录中的参考资料（PDF/Word/Excel/Markdown），单次最多连续读 6 页。若页面包含原理图或引脚封装图，请紧接着用 inspect_pdf_page_visual 视觉精读。",
            args_schema=ReadProjectDocInput,
        ),
        StructuredTool.from_function(
            func=_inspect_pdf_page_visual,
            name="inspect_pdf_page_visual",
            description="将芯片数据手册 PDF 的指定页（或参考电路图 PNG/JPG）渲染为高清图像并直接交给多模态视觉模型识别，精准读取典型应用原理图、封装引脚图与推荐 PCB Layout 图（单次最多 2 页）。",
            args_schema=InspectPdfVisualInput,
        ),
        StructuredTool.from_function(
            func=_inspect_schematic_ir,
            name="inspect_schematic_ir",
            description="读取当前工程完整的 hardware/schematic_ir.json（所有器件位号、LCSC 编号、功能分区 zone、引脚连接与 ERC 自检结果）。",
            args_schema=EmptyInput,
        ),
        StructuredTool.from_function(
            func=_list_pcb_skills,
            name="list_pcb_skills",
            description="列出平台当前已启用的 PCB 设计技能库（如 pcb-design-skill 16 章节、pcb-design-instruction 专题规范）及所有可查阅的章节文件。",
            args_schema=EmptyInput,
        ),
        StructuredTool.from_function(
            func=_read_skill_section,
            name="read_skill_section",
            description="按需查阅指定 PCB Skill 的具体章节或检索工艺规范（如叠层阻抗、线宽线距、过孔、阻焊、DC-DC 热回路、嘉立创基础库与 DFM 检查清单）。",
            args_schema=ReadSkillSectionInput,
        ),
        StructuredTool.from_function(
            func=lambda query="", chapter_no=0, feature_tag="", include_diagrams=False, page_no=0: json.dumps(
                __import__("core.design_spec_engine", fromlist=["lookup_design_spec"]).lookup_design_spec(
                    query=query,
                    chapter_no=chapter_no, page_no=page_no,
                    feature_tag=feature_tag,
                    include_diagrams=include_diagrams,
                ),
                ensure_ascii=False,
            ),
            name="lookup_design_spec",
            description="【企业原理图规范 (SCH-STD-01~12) + 60 篇 PCB 设计规范全量按需精查】检索已编译入库的企业级原理图制图/降额规范及全部 60 篇 PCB 设计规范，可按需渲染原页示意图 PNG 查阅。",
            args_schema=LookupDesignSpecInput,
        ),
        StructuredTool.from_function(
            func=lambda: json.dumps(
                __import__("core.schematic_spec_auditor", fromlist=["audit_project_schematic_spec"]).audit_project_schematic_spec(
                    project_dir,
                ),
                ensure_ascii=False,
            ),
            name="audit_schematic_design_spec",
            description="【0-LLM 确定性原理图制图与规范审计】扫描工程 .esch2/.kicad_sch/erc.json/schematic_ir.json，核查 SCH-P0-01~03（原生 ERC=0、图框越界/标题栏压占=0、禁四线十字交叉节点=0）与 SCH-P1-01~03（单页密度、自解释网名、Layout 批注）。",
            args_schema=EmptyInput,
        ),
        StructuredTool.from_function(
            func=lambda expected_layers=0: json.dumps(
                __import__("core.pcb_spec_auditor", fromlist=["audit_project_pcb_spec"]).audit_project_pcb_spec(
                    project_dir,
                    expected_layers=(expected_layers if expected_layers > 0 else None),
                ),
                ensure_ascii=False,
            ),
            name="audit_pcb_design_spec",
            description="【0-LLM 确定性 PCB 规范几何审计】直接扫描工程 .epcb2/.kicad_pcb 物理坐标，核查 6 项 P0 一票否决红线（极细线宽/过孔钻孔孔环/锐角酸角/越界器件/多层板缺GND平面/走线越边）与 8 项 P1 工程规范（功率载流/ESD距离/晶振隔离/差分等长等）。",
            args_schema=AuditPcbDesignSpecInput,
        ),
        StructuredTool.from_function(
            func=_inspect_project_state,
            name="inspect_project_state",
            description="读取当前工程的 spec.json、pinout.json、BOM 基础库/扩展库清单、最新 DRC 违规与未连接网络明细，以及嘉立创 EDA CLI 桥接状态。",
            args_schema=EmptyInput,
        ),
        StructuredTool.from_function(
            func=_search_lcsc_parts,
            name="search_lcsc_parts",
            description="实时检索立创商城真实器件库与基础库对照表（优先直连本机嘉立创官方库），获取准确的立创 C 编号、封装与 Basic/Extended 类别。",
            args_schema=SearchLcscInput,
        ),
        StructuredTool.from_function(
            func=_preview_stackup,
            name="preview_stackup",
            description="校验 1~6 层板约束并规划嘉立创标准叠层与 50Ω 单端 / 90Ω、100Ω 差分阻抗推荐参数。",
            args_schema=PreviewStackupInput,
        ),
        StructuredTool.from_function(
            func=_validate_design_draft,
            name="validate_design_draft",
            description="对拟定的主控、层数与引脚表执行只读冲突预检与叠层推荐（不修改工程文件），用于提交设计提案前自查纠错。",
            args_schema=ValidateDesignDraftInput,
        ),
        StructuredTool.from_function(
            func=_propose_pcb_design_plan,
            name="propose_pcb_design_plan",
            description="当用户要求从零设计 PCB、依据参考资料重构电路板、更换主控/层数或大规模更新原理图与引脚并生成 PCB 时调用。此工具会生成结构化方案并暂停等待用户在界面点击确认，批准后自动执行嘉立创 CLI 落图/布线与 DRC 自愈。",
            args_schema=ProposePcbDesignPlanInput,
        ),
        StructuredTool.from_function(
            func=lambda layers=None, stackup_code="", preserve_existing_placement=False: json.dumps(
                (lambda _lock, _pr, _aud: {
                    "success": bool(_pr.get("success") and _aud.get("ran") and _aud.get("passed")),
                    "schematic_locked": True,
                    "stage": (_pr.get("workflow") or {}).get("stage", "pcb_routed"),
                    "message": _pr.get("message") or _pr.get("error") or "",
                    "pcb_spec_audit": {
                        "passed": bool(_aud.get("ran") and _aud.get("passed")),
                        "p0_count": _aud.get("p0_count", 0),
                        "p1_count": _aud.get("p1_count", 0),
                        "summary": _aud.get("summary", ""),
                    },
                })(
                    __import__("core.jlc_eda_cli", fromlist=["confirm_schematic_lock"]).confirm_schematic_lock(
                        project_dir, username=username, locked=True
                    ),
                    __import__("core.jlc_eda_cli", fromlist=["run_jlc_place_route_stage"]).run_jlc_place_route_stage(
                        project_dir=project_dir,
                        username=username,
                        layers=layers,
                        stackup_code=stackup_code,
                        preserve_existing_placement=preserve_existing_placement,
                        auto_lock_schematic_if_ready=True,
                        eda_mode=eda_mode,
                    ),
                    __import__("core.pcb_spec_auditor", fromlist=["audit_project_pcb_spec"]).audit_project_pcb_spec(
                        project_dir
                    ),
                ),
                ensure_ascii=False,
            ),
            name="lock_schematic_and_route_pcb",
            description="【Gate 2 锁定原理图并启动 Stage B PCB 布局布线】当用户已审阅确认 Stage A 原理图无误并要求开始画 PCB 时调用：自动锁定原理图、执行 1~6 层分区布局、Freerouting v2.6 自动布线、原生 DRC、企业 PCB 规范红线审计、2D/3D 渲染与 Gerber/BOM/CPL 生产包导出。",
            args_schema=LockAndRoutePcbInput,
        ),
        StructuredTool.from_function(
            func=_apply_quick_pcb_adjustment,
            name="apply_quick_pcb_adjustment",
            description="仅用于低风险小项工程微调（修改线宽/过孔规则、替换单个 BOM 立创 C 编号、一键优化基础库、导出 Gerber/BOM/CPL 生产包或嘉立创导入包），无需中断等待审批。",
            args_schema=QuickAdjustmentInput,
        ),
        StructuredTool.from_function(
            func=_run_drc_and_heal,
            name="run_drc_and_heal",
            description="查询最新 DRC 违规与未连接飞线明细（auto_heal=False），或在用户明确要求修复 DRC/未连接网络时执行自动自愈闭环（auto_heal=True）。",
            args_schema=RunDrcInput,
        ),
        StructuredTool.from_function(
            func=_jlc_cli_status_and_sessions,
            name="jlc_cli_status_and_sessions",
            description="探测本机嘉立创 EDA 专业版 V4.1+ 原生 CLI 状态及当前活跃编辑器窗口会话列表（sessionId、窗口标题、打开工程路径）。",
            args_schema=EmptyInput,
        ),
        StructuredTool.from_function(
            func=_jlc_cli_query_doc,
            name="jlc_cli_query_doc",
            description="运行时查询本机嘉立创 EDA 专业版 V4.1+ 的真实官方 eda.* 扩展 API 文档或 eprj3 格式规范。写任何嘉立创自动化 JS 脚本前必须先调用本工具确认准确类名、方法名与参数签名。",
            args_schema=JlcCliQueryDocInput,
        ),
        StructuredTool.from_function(
            func=_jlc_cli_invoke_script,
            name="jlc_cli_invoke_script",
            description="直接调用本机嘉立创 EDA 专业版 V4.1+ 原生 CLI (`LCEDA-Pro invoke --session <id> --code-file`) 在实时嘉立创窗口中执行经文档核实的 eda.* JS 脚本（如建工程、搜索放置立创器件、连线、查 DRC、导出生产包）。脚本必须以 return 返回 JSON 结果。",
            args_schema=JlcCliInvokeScriptInput,
        ),
        StructuredTool.from_function(
            func=_jlc_cli_create_project,
            name="jlc_cli_create_project",
            description="无需用户手动操作，直接通过嘉立创 V4.1+ CLI 自动新建工程、打开工程、创建原理图/PCB 并激活原理图画布，同时可指定本地目标目录导出 .epro2/.eprj3 工程文件。",
            args_schema=JlcCliCreateProjectInput,
        ),
        StructuredTool.from_function(
            func=_jlc_cli_export_project_to_dir,
            name="jlc_cli_export_project_to_dir",
            description="将嘉立创 EDA 当前打开的工程导出为 .epro2 归档文件（并可选解包为 .eprj3 本地文件夹）保存到用户指定的本地目录。",
            args_schema=JlcCliExportProjectInput,
        ),
    ]
