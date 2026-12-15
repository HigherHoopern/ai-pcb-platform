#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 全版本共享 · 企业级 PCB 设计规范引擎 (Design Spec Engine)

将 220 页 / 60 篇 / 356 张示意图的《设计规范.pdf》以「零漏调 + 超低 Token + 可机检 + 可查图」的方式
沉淀为标准版 / 专业版 / 定制版 / 独立 Critic / 质检签核共用的底层规范底座：
  1. 确定性电路特征探测 (`detect_board_features`)：从 spec.json / schematic_ir.json / pinout / 对话上下文
     精准识别本板实际存在的电源、接口、存储器、高速与封装特征，自动屏蔽无关专题；
  2. 分工序 + 预算封顶强制注入 (`format_design_spec_for_prompt`)：按 spec / schematic / placement /
     routing / dfm / critic 分阶段精准投喂命中的规则卡片（硬控 ~1.2K~2.6K Token，较全书压缩 >96%）；
  3. 按需精查与示意图渲染 (`lookup_design_spec`)：毫秒级 SQLite 全文检索全部 60 篇原文与 220 页内容，
     并支持按需将含示意图的 PDF 原页渲染为高清 PNG 缓存供多模态查阅；
  4. 机读参数化约束 (`get_parametric_constraints`)：为叠层引擎、布线引擎与 PCB 几何审计器提供统一数值基准。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KB_DIR = os.path.join(PLATFORM_ROOT, "config", "design_spec_kb")
RULE_CARDS_PATH = os.path.join(KB_DIR, "rule_cards.json")
CHAPTERS_PATH = os.path.join(KB_DIR, "chapters.json")
PARAMETRIC_RULES_PATH = os.path.join(KB_DIR, "parametric_rules.json")
SQLITE_INDEX_PATH = os.path.join(KB_DIR, "spec_index.sqlite")
DIAGRAMS_CACHE_DIR = os.path.join(KB_DIR, "diagrams_cache")
SOURCE_PDF_PATH = os.path.join(PLATFORM_ROOT, "docs", "设计规范.pdf")

_CACHE: Dict[str, Tuple[float, Any]] = {}


def _load_json_cached(path: str, default: Any) -> Any:
    if not os.path.isfile(path):
        return default
    mtime = os.path.getmtime(path)
    hit = _CACHE.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        _CACHE[path] = (mtime, data)
        return data
    except Exception:
        return default


def load_spec_cards(only_enabled: bool = True) -> List[Dict[str, Any]]:
    data = _load_json_cached(RULE_CARDS_PATH, {})
    cards = data.get("cards") if isinstance(data, dict) else []
    if not isinstance(cards, list):
        return []
    if only_enabled:
        return [c for c in cards if isinstance(c, dict) and c.get("enabled", True)]
    return [c for c in cards if isinstance(c, dict)]


def load_spec_chapters() -> List[Dict[str, Any]]:
    data = _load_json_cached(CHAPTERS_PATH, {})
    chs = data.get("chapters") if isinstance(data, dict) else []
    return [c for c in chs if isinstance(c, dict)] if isinstance(chs, list) else []


def load_parametric_rules() -> Dict[str, Any]:
    data = _load_json_cached(PARAMETRIC_RULES_PATH, {})
    return data if isinstance(data, dict) else {}


def get_kb_overview() -> Dict[str, Any]:
    data = _load_json_cached(RULE_CARDS_PATH, {})
    meta = dict(data.get("meta") or {}) if isinstance(data, dict) else {}
    cards = load_spec_cards(only_enabled=False)
    enabled_cards = [c for c in cards if c.get("enabled", True)]
    p0_cards = [c for c in enabled_cards if str(c.get("severity") or "").upper() == "P0"]
    sch_overview: Dict[str, Any] = {}
    try:
        from core.schematic_spec_engine import get_schematic_kb_overview

        sch_overview = get_schematic_kb_overview()
    except Exception:
        sch_overview = {}
    return {
        "available": len(cards) > 0,
        "source_pdf": meta.get("source_pdf", "docs/设计规范.pdf"),
        "total_pages": int(meta.get("total_pages", 220)),
        "total_chapters": int(meta.get("total_chapters", len(cards))),
        "total_cards": len(cards),
        "enabled_cards": len(enabled_cards),
        "p0_cards": len(p0_cards),
        "total_diagrams": int(meta.get("total_diagrams", 0)),
        "supplemented_chapters": meta.get("supplemented_chapters") or [],
        "compiled_at": meta.get("compiled_at", ""),
        "schematic_spec_kb": sch_overview,
    }


# ==============================================================================
# 确定性电路特征探测器 (Feature Detector) — 精确词边界，杜绝误触发
# ==============================================================================
FEATURE_PATTERNS: Dict[str, List[str]] = {
    "dcdc": [
        r"\bdc[-_]?dc\b", r"\bbuck\b", r"\bboost\b", r"\bbuck[-_]?boost\b", r"开关电源", r"降压", r"升压", r"升降压",
        r"快充", r"充电宝", r"移动电源", r"\bsw6306\b", r"\bsc88\d+\b", r"\btps54\d+\b", r"\btps63\d+\b",
        r"\bmp23\d+\b", r"\bmp1584\b", r"\bxl40\d+\b", r"\blm2596\b", r"\bsyj\b", r"\bsym?\d{4}\b",
        r"\bbq257\d+\b", r"\bmt3608\b", r"\bip53\d+\b", r"\bsw_node\b", r"\bbuck_sw\b",
    ],
    "ldo": [
        r"\bldo\b", r"线性稳压", r"\bams1117\b", r"\bme6211\b", r"\bxc6206\b", r"\brt9013\b",
        r"\btps7[a-z0-9]+\b", r"\bht7333\b", r"\bsgm2019\b", r"\bmic5205\b",
    ],
    "pmu": [
        r"\bpmu\b", r"\bpmic\b", r"\brk80[689]\b", r"\baxp\d{3}\b", r"\bea3036\b", r"\btps65\d+\b", r"电源管理芯片",
    ],
    "usb": [
        r"\busb\s*[23]?\.?0?\b", r"\busb_d[pm]\b", r"\busb_d[\+\-]\b", r"\busb[-_]?otg\b", r"\busb[-_]?host\b",
        r"\busb[-_]?hub\b", r"\bch340\b", r"\bcp2102\b", r"\bft232\b", r"\bch334\b", r"\bvl817\b",
    ],
    "type_c": [
        r"type[-_\s]?c", r"\busb[-_]?c\b", r"\busb[-_]?pd\b", r"\bpd\s*快充\b", r"\bpd\s*[23]\.[01]\b",
        r"\bcc1\b", r"\bcc2\b", r"\bvbus_c\b", r"\bch224\b", r"\bhusb238\b", r"\bfusb302\b", r"\btps659\d+\b",
    ],
    "hdmi": [r"\bhdmi\b", r"\btmds\b", r"\bhpd\b", r"\bddc_scl\b"],
    "dp": [r"\bdisplayport\b", r"\bdp\s*1\.[24]\b", r"\bdp_aux\b", r"\bdp_tx\b", r"\bdp_lane\b", r"\bminidp\b"],
    "lvds": [r"\blvds\b", r"\blvds_tx\b", r"\blvds_rx\b"],
    "rgblcd": [r"\brgb\s*lcd\b", r"\brgb888\b", r"\brgb565\b", r"\bltdc\b", r"\blcd_de\b", r"\blcd_vsync\b", r"\blcd_hsync\b"],
    "edp": [r"\bedp\b", r"\be-dp\b", r"\bedp_aux\b", r"\bedp_tx\b"],
    "mipi": [r"\bmipi\b", r"\bdsi\b", r"\bcsi\b", r"\bmipi_d[0-3]\b", r"\bmipi_clk\b"],
    "sd_tf": [r"\bsd\s*卡\b", r"\btf\s*卡\b", r"\bmicrosd\b", r"\bsdio\b", r"\bsdmmc\b", r"\bsd_clk\b", r"\bsd_cmd\b", r"\btf_card\b"],
    "sim": [r"sim\s*卡", r"\busim\b", r"\bnano[-_]?sim\b", r"\bmicro[-_]?sim\b", r"\bsim_clk\b", r"\bsim_rst\b", r"4g\s*模组", r"\bec20\b", r"\bair780\b"],
    "camera": [r"\bcamera\b", r"摄像头", r"\bdvp\b", r"\bov2640\b", r"\bov5640\b", r"\bimx\d{3}\b", r"\bcam_pclk\b", r"\bcam_mclk\b"],
    "sata_ide": [r"\bsata\b", r"\bmsata\b", r"\bide接口\b", r"\bsata_tx\b", r"\bsata_rx\b"],
    "ethernet": [
        r"\bethernet\b", r"以太网", r"网口", r"百兆", r"千兆", r"\brj45\b", r"\brmii\b", r"\brgmii\b",
        r"\bmdio\b", r"\bphy\b", r"\blan8720\b", r"\brtl8211\b", r"\bw5500\b", r"\bch395\b", r"\bhr911105\b",
    ],
    "rs232_can_485": [
        r"\brs[-_]?232\b", r"\brs[-_]?485\b", r"\bcan\s*总线\b", r"\bcan[-_]?fd\b", r"\bcanh\b", r"\bcanl\b",
        r"\bcan_h\b", r"\bcan_l\b", r"\b485_a\b", r"\b485_b\b", r"\bmax3232\b", r"\bmax485\b", r"\bsp3485\b",
        r"\bsit3485\b", r"\btja1050\b", r"\btja1051\b", r"\bsnj?65hvd\b", r"\bsit1040\b", r"\bmcp2515\b",
    ],
    "rca": [r"\brca\b", r"莲花座", r"\bcvbs\b", r"\bspdif\b", r"\bav接口\b"],
    "vga": [r"\bvga\b", r"\bvga_hsync\b", r"\bvga_vsync\b", r"\bgm7123\b", r"\badv7123\b"],
    "pcie": [r"\bpcie\b", r"\bminipcie\b", r"\bpci[-_]?express\b", r"\bm\.2\b", r"\bnvme\b", r"\bpcie_tx\b", r"\bpcie_rx\b"],
    "optical": [r"\bsfp\b", r"\bqsfp\b", r"光口", r"光模块", r"光纤收发"],
    "optocoupler": [r"光耦", r"\boptocoupler\b", r"\bpc817\b", r"\bel817\b", r"\btlp\d{3}\b", r"\b6n137\b", r"\bacpl\b", r"\biso\d{4}\b"],
    "audio": [r"音频", r"\baudio\b", r"\bi2s\b", r"\bcodec\b", r"\b耳机\b", r"\b麦克风\b", r"\bmic_p\b", r"\bmic_n\b", r"\bes8311\b", r"\bwm8960\b", r"\bheadphone\b"],
    "amp": [r"功放", r"喇叭", r"\bspeaker\b", r"\bspk_p\b", r"\bspk_n\b", r"\btpa31\d+\b", r"\bmax983\d+\b", r"\bns4150\b", r"\bpam8403\b", r"\blm386\b"],
    "rf_wifi_bt": [
        r"\bwi[-_]?fi\b", r"蓝牙", r"\bble\b", r"\bbluetooth\b", r"\bzigbee\b", r"\blora\b", r"\bgps\b",
        r"\bgnss\b", r"\b2\.4g\b", r"\b5\.8g\b", r"\brf_ant\b", r"天线", r"\besp32\b", r"\besp8266\b",
        r"\bnrf52\d+\b", r"\bsx126\d\b", r"\bsx127\d\b", r"\bap6212\b", r"\bantenna\b",
    ],
    "clock": [r"晶振", r"晶体", r"(?:^|[^a-z0-9])xtal", r"(?:^|[^a-z0-9])osc(?:[^a-z]|$)", r"(?:^|[^a-z0-9])hse(?:[^a-z0-9]|$)", r"(?:^|[^a-z0-9])lse(?:[^a-z0-9]|$)", r"\bclock\b", r"clk_out", r"时钟", r"\b8mhz\b", r"\b12mhz\b", r"\b16mhz\b", r"\b24mhz\b", r"\b25mhz\b", r"\b32\.768k\b"],
    "reset": [r"复位", r"nrst", r"resetn", r"mcu_rst", r"sys_rst", r"(?:^|[^a-z0-9])reset(?:[^a-z0-9]|$)"],
    "flash": [r"\bflash\b", r"\bw25q\d+\b", r"\bgd25q\d+\b", r"\bqspi\b", r"\bnor\s*flash\b", r"\bnand\s*flash\b", r"\bmx25l\b", r"\bspi_flash\b"],
    "emmc": [r"\bemmc\b", r"\bemmc_clk\b", r"\bemmc_cmd\b", r"\bhs400\b", r"\bhs200\b"],
    "sdram": [r"\bsdram\b", r"\bw9825g\b", r"\bis42s\b", r"\bfmc_sd\b"],
    "ddr": [r"\bddr[123]?\b", r"\bddr3l\b", r"\bddr_dq\b", r"\bddr_dqs\b"],
    "ddr4": [r"\bddr4\b", r"\bvddq_1v2\b"],
    "lpddr4": [r"\blpddr4x?\b", r"\blpddr3\b", r"\blpddr5\b"],
    "bga": [r"\bbga\b", r"\bfbg[a-z0-9]*\b", r"\blfbga\b", r"\btfbga\b", r"\bwlcsp\b", r"\brk35\d{2}\b", r"\ballwinner\b", r"\bi\.?mx\d\b"],
    "high_speed_8g": [
        r"\b10g\b", r"\b8gbps\b", r"\b10gbps\b", r"\bpcie\s*gen[345]\b", r"\busb\s*3\.[12]\b",
        r"\busb4\b", r"\bhdmi\s*2\.[01]\b", r"\bdp\s*1\.4\b", r"\bsfp\+\b", r"\bserdes\b",
    ],
    "impedance": [
        r"阻抗", r"叠层", r"\bstackup\b", r"\b50[ωrΩ]\b", r"\b90[ωrΩ]\b", r"\b100[ωrΩ]\b", r"差分",
    ],
}

# 触发阻抗规范的隐式特征集合
_IMPEDANCE_IMPLYING_FEATURES: Set[str] = {
    "usb", "type_c", "hdmi", "dp", "lvds", "edp", "mipi", "sata_ide",
    "ethernet", "pcie", "optical", "rf_wifi_bt", "ddr", "ddr4", "lpddr4", "high_speed_8g",
}

# 需要 ≥4 层叠层的高速/复杂特征
_FOUR_LAYER_FEATURES: Set[str] = {
    "hdmi", "dp", "edp", "mipi", "sata_ide", "ethernet", "pcie", "optical",
    "emmc", "ddr", "ddr4", "lpddr4", "bga", "high_speed_8g", "pmu",
}


def _collect_project_context_blobs(
    project_dir: str = "",
    spec: Optional[Dict[str, Any]] = None,
    schematic_ir: Optional[Dict[str, Any]] = None,
    pinout: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[List[Dict[str, Any]]]]:
    eff_spec = spec
    eff_ir = schematic_ir
    eff_pinout = pinout
    if project_dir and os.path.isdir(project_dir):
        if eff_spec is None:
            for cand in (
                os.path.join(project_dir, "hardware", "requirement_spec.json"),
                os.path.join(project_dir, "spec.json"),
            ):
                if os.path.isfile(cand):
                    try:
                        with open(cand, "r", encoding="utf-8") as f:
                            eff_spec = json.load(f)
                        break
                    except Exception:
                        pass
        if eff_ir is None:
            ir_p = os.path.join(project_dir, "hardware", "schematic_ir.json")
            if os.path.isfile(ir_p):
                try:
                    with open(ir_p, "r", encoding="utf-8") as f:
                        eff_ir = json.load(f)
                except Exception:
                    pass
    return eff_spec, eff_ir, eff_pinout


def detect_board_features(
    context_text: str = "",
    *,
    spec: Optional[Dict[str, Any]] = None,
    schematic_ir: Optional[Dict[str, Any]] = None,
    pinout: Optional[List[Dict[str, Any]]] = None,
    project_dir: str = "",
) -> Dict[str, Any]:
    """确定性探测当前板卡实际涉及的电路专题标签，绝不靠 LLM 猜测。"""
    eff_spec, eff_ir, eff_pinout = _collect_project_context_blobs(
        project_dir=project_dir, spec=spec, schematic_ir=schematic_ir, pinout=pinout
    )

    chunks: List[str] = []
    if context_text:
        chunks.append(str(context_text))
    if isinstance(eff_spec, dict) and eff_spec:
        try:
            chunks.append(json.dumps(eff_spec, ensure_ascii=False))
        except Exception:
            pass
    if isinstance(eff_pinout, list) and eff_pinout:
        try:
            chunks.append(json.dumps(eff_pinout, ensure_ascii=False))
        except Exception:
            pass

    ir_nets: List[str] = []
    ir_comps: List[str] = []
    has_crystal_comp = False
    has_bga_fp = False
    has_mcu = False
    if isinstance(eff_ir, dict):
        for comp in (eff_ir.get("components") or []):
            if not isinstance(comp, dict):
                continue
            ref = str(comp.get("designator") or comp.get("ref") or "")
            name = str(comp.get("name") or "")
            val = str(comp.get("value") or "")
            fp = str(comp.get("package") or comp.get("footprint") or "")
            cat = str(comp.get("category") or "")
            desc = str(comp.get("description") or comp.get("note") or "")
            ir_comps.append(f"{ref} {name} {val} {fp} {cat} {desc}")
            if re.match(r"^[YX]\d+$", ref.upper()) or "crystal" in (cat + " " + name).lower() or "xtal" in (val + " " + name).lower():
                has_crystal_comp = True
            if "bga" in fp.lower() or "wlcsp" in fp.lower():
                has_bga_fp = True
            if any(k in (cat + " " + name + " " + val).lower() for k in ("mcu", "stm32", "esp32", "gd32", "rp2040", "nrf52", "ch32")):
                has_mcu = True
            pin_map = comp.get("pins") or comp.get("pin_nets") or {}
            if isinstance(pin_map, dict):
                for pnet in pin_map.values():
                    if pnet:
                        ir_nets.append(str(pnet))
        if ir_comps:
            chunks.append(" ".join(ir_comps))
        if ir_nets:
            chunks.append(" ".join(sorted(set(ir_nets))))

    corpus = "\n".join(chunks).lower()

    features: Set[str] = {"always_on"}
    reasons: Dict[str, List[str]] = {"always_on": ["通用布局/布线/EMC/DFM底座规范"]}
    _neg_re = re.compile(r"(?:规避|避免|禁止|不用|不要|无需|不含|无|非)[^，。；;\n]{0,12}$")

    for tag, pats in FEATURE_PATTERNS.items():
        hits: List[str] = []
        for pat in pats:
            for m in re.finditer(pat, corpus, re.I):
                prefix = corpus[max(0, m.start() - 16): m.start()]
                if _neg_re.search(prefix):
                    continue
                tok = m.group(0).strip()
                if tok and tok not in hits:
                    hits.append(tok)
                if len(hits) >= 3:
                    break
            if len(hits) >= 3:
                break
        if hits:
            features.add(tag)
            reasons[tag] = hits

    # 结构化补充触发
    if has_crystal_comp:
        features.add("clock")
        reasons.setdefault("clock", []).append("IR含晶振位号(Y*/X*)")
    if has_bga_fp:
        features.add("bga")
        reasons.setdefault("bga", []).append("IR含BGA/WLCSP封装")
    if has_mcu:
        features.add("reset")
        reasons.setdefault("reset", []).append("IR含MCU主控")
    if features & _IMPEDANCE_IMPLYING_FEATURES:
        features.add("impedance")
        reasons.setdefault("impedance", []).append("存在受控阻抗接口")

    # 识别板层数建议
    has_high_speed = bool(features & (_FOUR_LAYER_FEATURES | {"usb", "type_c", "rf_wifi_bt"}))
    rec_layers = 4 if (features & _FOUR_LAYER_FEATURES or "dcdc" in features and "type_c" in features) else 2
    if features & {"ddr4", "lpddr4", "pcie", "high_speed_8g"}:
        rec_layers = 6

    return {
        "features": sorted(features),
        "reasons": reasons,
        "has_high_speed": has_high_speed,
        "recommended_min_layers": rec_layers,
    }


# ==============================================================================
# 分工序 + Token 预算封顶规则卡片选择与渲染
# ==============================================================================
_STAGE_ALIASES: Dict[str, Set[str]] = {
    "all": {"spec", "schematic", "placement", "routing", "dfm"},
    "spec": {"spec", "schematic"},
    "schematic": {"schematic", "spec"},
    "schematic_ir": {"schematic", "spec"},
    "placement": {"placement", "dfm"},
    "routing": {"routing", "dfm"},
    "pcb": {"placement", "routing", "dfm"},
    "pcb_refine": {"placement", "routing", "dfm"},
    "dfm": {"dfm", "placement", "routing"},
    "critic": {"schematic", "spec", "dfm"},
}


def select_spec_cards(
    context_text: str = "",
    *,
    stage: str = "all",
    spec: Optional[Dict[str, Any]] = None,
    schematic_ir: Optional[Dict[str, Any]] = None,
    pinout: Optional[List[Dict[str, Any]]] = None,
    project_dir: str = "",
    max_cards: int = 16,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """按当前电路特征 + 当前设计工序精准筛选命中的企业设计规范卡片。"""
    detection = detect_board_features(
        context_text=context_text,
        spec=spec,
        schematic_ir=schematic_ir,
        pinout=pinout,
        project_dir=project_dir,
    )
    active_features = set(detection["features"])
    stage_key = str(stage or "all").strip().lower()
    allowed_stages = _STAGE_ALIASES.get(stage_key, _STAGE_ALIASES["all"])

    cards = load_spec_cards(only_enabled=True)
    scored: List[Tuple[int, int, Dict[str, Any]]] = []

    for c in cards:
        c_stages = {str(s).lower() for s in (c.get("stages") or [])}
        if not (c_stages & allowed_stages):
            continue
        c_tags = {str(t).lower() for t in (c.get("feature_tags") or [])}
        matched_specific = (c_tags - {"always_on"}) & active_features
        is_always = "always_on" in c_tags

        if not matched_specific and not is_always:
            continue

        sev = str(c.get("severity") or "P1").upper()
        sev_bonus = 20 if sev == "P0" else 0
        # 电路专属专题优先于通用底座（确保 DC-DC / Type-C / 网口 / DDR 永远先入选）
        if matched_specific:
            score = 100 + sev_bonus + 5 * len(matched_specific)
        else:
            score = 50 + sev_bonus

        # 工序精确首阶段加权
        if stage_key in c_stages:
            score += 10
        # 跳过纯科普章（CH48/CH52/CH53/CH58）在紧凑模式下抢占配额
        if int(c.get("chapter_no") or 0) in (48, 52, 53, 58):
            score -= 25

        scored.append((score, -int(c.get("chapter_no") or 0), c))

    scored.sort(key=lambda x: (-x[0], -x[1]))
    selected = [x[2] for x in scored[:max_cards]]
    return selected, detection


def format_design_spec_for_prompt(
    context_text: str = "",
    *,
    stage: str = "all",
    spec: Optional[Dict[str, Any]] = None,
    schematic_ir: Optional[Dict[str, Any]] = None,
    pinout: Optional[List[Dict[str, Any]]] = None,
    project_dir: str = "",
    compact: bool = False,
    max_cards: Optional[int] = None,
    max_chars: Optional[int] = None,
) -> str:
    """将命中的企业 60 篇设计规范卡片格式化为带 Token 预算上限的强制约束块。

    - 全量 60 篇 PDF 约 103,500 字（~75K Token）；
    - 本函数按电路特征 + 工序精准过滤并严格截断在 `max_chars` 内（默认 full=4800 字 / compact=2400 字，
      仅占原文 2%~4%），同时附带 `lookup_design_spec` 工具提示以便按需调阅任意章原文与示意图。
    """
    eff_max_cards = max_cards if max_cards is not None else (10 if compact else 15)
    eff_max_chars = max_chars if max_chars is not None else (2400 if compact else 4800)

    selected, detection = select_spec_cards(
        context_text=context_text,
        stage=stage,
        spec=spec,
        schematic_ir=schematic_ir,
        pinout=pinout,
        project_dir=project_dir,
        max_cards=eff_max_cards,
    )
    if not selected:
        return ""

    feat_display = [f for f in detection["features"] if f != "always_on"]
    feat_str = ", ".join(feat_display[:10]) if feat_display else "通用单板"
    stage_label = {
        "spec": "方案/叠层规格冻结",
        "schematic": "原理图架构与网表设计",
        "schematic_ir": "原理图 IR 构建",
        "placement": "PCB 布局规划",
        "routing": "PCB 布线与阻抗控制",
        "pcb": "PCB 布局布线与 DFM",
        "pcb_refine": "PCB 布局布线精修",
        "dfm": "DFM 制版与组装审查",
        "critic": "独立审校逐条核验",
        "all": "全流程硬件设计",
    }.get(str(stage or "all").lower(), str(stage))

    header_lines = [
        f"## 企业级 PCB 设计规范底座（60 篇全量知识库 · 自动路由强制生效）",
        f"- **当前工序**：`{stage_label}` ｜ **自动探测特征**：`{feat_str}` ｜ **本阶段命中**：{len(selected)}/60 篇（P0 红线将由质检签核一票否决）",
    ]
    if str(stage or "").lower() == "critic":
        header_lines.append("- **审校要求**：请逐条对照下方 `P0` 规范红线核验当前设计并给出位号/网络证据；违反 `P0` 条款必须判 FAIL。")

    footer_line = (
        "\n> 📘 **按需精查与原图查阅**：若需查阅 60 篇中任意专题完整条文或原文示意图（如 BGA/Type-C/HDMI 挖空、网口变压器隔离、DDR4 拓扑等），"
        "请调用 `lookup_design_spec(query=\"专题或关键词\", include_diagrams=True)`。"
    )

    out_lines: List[str] = list(header_lines)
    cur_len = sum(len(x) + 1 for x in out_lines) + len(footer_line)

    for c in selected:
        cid = c.get("id", "SPEC")
        sev = c.get("severity", "P1")
        title = c.get("title", "")
        pages = c.get("pdf_pages") or []
        page_tag = f"p.{pages[0]}-{pages[1]}" if len(pages) == 2 else ""
        diag_tag = f"·含{c.get('diagram_count', 0)}图" if c.get("has_diagram") else ""
        auto_ids = c.get("auto_check_ids") or []
        auto_tag = f" [机检:{','.join(auto_ids)}]" if auto_ids else ""

        block: List[str] = [f"### [{cid} · {sev}] {title} ({page_tag}{diag_tag}){auto_tag}"]
        summary = str(c.get("summary") or "").strip()
        if summary:
            block.append(f"- 要点：{summary}")
        if not compact:
            for d in (c.get("dos") or [])[:3]:
                block.append(f"  - ✅ {d}")
            for dn in (c.get("donts") or [])[:1]:
                block.append(f"  - ❌ {dn}")
        else:
            for chk in (c.get("check_items") or c.get("dos") or [])[:2]:
                block.append(f"  - 核查：{chk}")

        block_text = "\n".join(block)
        if cur_len + len(block_text) + 1 > eff_max_chars:
            # 预算将满时压缩为单行摘要，避免硬切破坏结构
            one_liner = f"- **[{cid} · {sev}] {title}**：{summary}"
            if cur_len + len(one_liner) + 1 <= eff_max_chars:
                out_lines.append(one_liner)
                cur_len += len(one_liner) + 1
            else:
                break
        else:
            out_lines.append(block_text)
            cur_len += len(block_text) + 1

    out_lines.append(footer_line.strip())
    return "\n".join(out_lines)


# ==============================================================================
# 按需精查与原页示意图渲染 (`lookup_design_spec`)
# ==============================================================================
def _render_pdf_page_diagram(page_no: int, dpi: int = 144) -> Optional[str]:
    """将 PDF 指定页按需渲染为 PNG 并缓存于 `config/design_spec_kb/diagrams_cache/`。"""
    if page_no < 1 or not os.path.isfile(SOURCE_PDF_PATH):
        return None
    os.makedirs(DIAGRAMS_CACHE_DIR, exist_ok=True)
    out_png = os.path.join(DIAGRAMS_CACHE_DIR, f"page_{page_no:03d}.png")
    if os.path.isfile(out_png) and os.path.getsize(out_png) > 1024:
        return out_png
    try:
        import fitz  # PyMuPDF

        doc = fitz.open(SOURCE_PDF_PATH)
        try:
            if page_no > len(doc):
                return None
            page = doc[page_no - 1]
            pix = page.get_pixmap(dpi=dpi)
            pix.save(out_png)
            return out_png
        finally:
            doc.close()
    except Exception:
        return None


def lookup_design_spec(
    query: str = "",
    *,
    chapter_no: int = 0,
    page_no: int = 0,
    feature_tag: str = "",
    include_diagrams: bool = False,
    max_results: int = 3,
    max_excerpt_chars: int = 1800,
) -> Dict[str, Any]:
    """按章节号、专题标签或中英文关键词检索 60 篇企业 PCB 设计规范全文并可选导出原文示意图 PNG。"""
    q = str(query or "").strip()
    ft = str(feature_tag or "").strip().lower()
    eff_ch = int(chapter_no or 0)

    # 支持 query="CH13" / "13" / "SPEC-CH13" 直接定位章节
    if not eff_ch and q:
        m = re.match(r"^(?:SPEC-)?(?:CH)?0?(\d{1,2})$", q.upper())
        if m:
            cand = int(m.group(1))
            if 1 <= cand <= 60:
                eff_ch = cand

    # 支持 query="SCH-STD-02" 等原理图专项规范直查
    sch_lookup_results: List[Dict[str, Any]] = []
    if q and not eff_ch and not ft:
        try:
            from core.schematic_spec_engine import lookup_schematic_spec

            sch_res = lookup_schematic_spec(q, max_results=max(2, int(max_results or 3)))
            if sch_res.get("ok") and sch_res.get("results"):
                sch_lookup_results = list(sch_res["results"])
                if re.match(r"^SCH[-_]", q.upper()):
                    return {
                        "ok": True,
                        "query": q,
                        "chapter_no": 0,
                        "feature_tag": "",
                        "matched_count": len(sch_lookup_results),
                        "results": [],
                        "schematic_spec_results": sch_lookup_results,
                    }
        except Exception:
            sch_lookup_results = []

    chapters = load_spec_chapters()
    cards_by_ch = {int(c.get("chapter_no") or 0): c for c in load_spec_cards(only_enabled=False)}
    if not chapters:
        return {
            "ok": False,
            "error": "尚未编译企业设计规范知识库（config/design_spec_kb/chapters.json 不存在），请运行 scripts/compile_design_spec_kb.py",
            "results": [],
        }

    matched: List[Tuple[float, Dict[str, Any]]] = []

    if page_no:
        matched = [(1000.0, ch) for ch in chapters if ch["start_page"] <= page_no <= ch["end_page"]
                   and (not eff_ch or ch["chapter_no"] == eff_ch)]
        if not matched:
            return {"ok": False, "error": "所选页不在指定章节内", "results": []}
    elif eff_ch > 0:
        for ch in chapters:
            if int(ch.get("chapter_no") or 0) == eff_ch:
                matched.append((1000.0, ch))
                break
    elif ft:
        for ch in chapters:
            tags = {str(t).lower() for t in (ch.get("feature_tags") or [])}
            if ft in tags:
                matched.append((500.0, ch))
    elif q:
        q_low = q.lower()
        # 切分中英文检索词（兼顾空格分词与常见技术词）
        tokens = [t for t in re.split(r"[\s,，、/|+]+", q_low) if len(t) >= 1]
        # 尝试先用 SQLite FTS5 加分
        fts_hits: Set[int] = set()
        if os.path.isfile(SQLITE_INDEX_PATH):
            try:
                conn = sqlite3.connect(SQLITE_INDEX_PATH)
                cur = conn.cursor()
                safe_fts = " OR ".join(re.sub(r'["\'\(\)\*:\-]', " ", t).strip() for t in tokens if len(t) >= 2)
                if safe_fts.strip():
                    for row in cur.execute(
                        "SELECT code FROM chapters_fts WHERE chapters_fts MATCH ? LIMIT 12",
                        (safe_fts,),
                    ):
                        cm = re.search(r"(\d+)", str(row[0]))
                        if cm:
                            fts_hits.add(int(cm.group(1)))
                conn.close()
            except Exception:
                pass

        for ch in chapters:
            cno = int(ch.get("chapter_no") or 0)
            title_l = str(ch.get("title") or "").lower()
            sec_l = str(ch.get("section") or "").lower()
            tags_l = " ".join(str(t).lower() for t in (ch.get("feature_tags") or []))
            txt_l = str(ch.get("cleaned_text") or "").lower()
            card = cards_by_ch.get(cno) or {}
            sum_l = str(card.get("summary") or "").lower()

            score = 0.0
            if cno in fts_hits:
                score += 15.0
            if q_low in title_l:
                score += 60.0
            elif q_low in tags_l:
                score += 45.0
            elif q_low in sum_l:
                score += 30.0
            elif q_low in txt_l:
                score += 20.0

            for tok in tokens:
                if len(tok) < 2 and not tok.isascii():
                    continue
                if tok in title_l:
                    score += 22.0
                if tok in tags_l:
                    score += 18.0
                if tok in sec_l:
                    score += 8.0
                if tok in sum_l:
                    score += 12.0
                cnt = txt_l.count(tok)
                if cnt > 0:
                    score += min(15.0, 4.0 + cnt * 1.5)

            if score > 0:
                matched.append((score, ch))
    else:
        # 无参数时返回全部 60 篇目录索引摘要
        return {
            "ok": True,
            "query": "",
            "total_chapters": len(chapters),
            "catalog": [
                {
                    "chapter_no": c["chapter_no"],
                    "code": c["code"],
                    "section": c["section"],
                    "title": c["title"],
                    "severity": c["severity"],
                    "feature_tags": c["feature_tags"],
                    "pages": [c["start_page"], c["end_page"]],
                    "diagrams": c["diagram_count"],
                }
                for c in chapters
            ],
        }

    matched.sort(key=lambda x: (-x[0], int(x[1].get("chapter_no") or 0)))
    top = [x[1] for x in matched[: max(1, min(int(max_results or 3), 8))]]

    results: List[Dict[str, Any]] = []
    for ch in top:
        cno = int(ch["chapter_no"])
        card = cards_by_ch.get(cno) or {}
        text = str(ch.get("cleaned_text") or "")
        if page_no:
            import fitz
            with fitz.open(SOURCE_PDF_PATH) as pdf:
                text = pdf[page_no - 1].get_text()
        excerpt = text if len(text) <= max_excerpt_chars else (text[:max_excerpt_chars].rstrip() + "\n...(已截断，可按页或章节细查)")
        diagrams: List[Dict[str, Any]] = []
        if include_diagrams:
            for pno in ([page_no] if page_no else list(ch.get("pages_with_diagrams") or [])[:3]):
                png_path = _render_pdf_page_diagram(int(pno))
                if png_path:
                    diagrams.append({"page": int(pno), "image_path": png_path})
        results.append(
            {
                "chapter_no": cno,
                "code": ch["code"],
                "section": ch["section"],
                "title": ch["title"],
                "severity": ch["severity"],
                "stages": ch["stages"],
                "feature_tags": ch["feature_tags"],
                "pdf_pages": [ch["start_page"], ch["end_page"]],
                "diagram_count": ch["diagram_count"],
                "pages_with_diagrams": ch.get("pages_with_diagrams") or [],
                "is_supplemented": bool(ch.get("is_supplemented")),
                "summary": card.get("summary", ""),
                "dos": card.get("dos") or [],
                "donts": card.get("donts") or [],
                "auto_check_ids": card.get("auto_check_ids") or [],
                "excerpt": excerpt,
                "rendered_diagrams": diagrams,
            }
        )

    return {
        "ok": True,
        "query": q,
        "chapter_no": eff_ch,
        "feature_tag": ft,
        "matched_count": len(results) + len(sch_lookup_results),
        "results": results,
        "schematic_spec_results": sch_lookup_results,
    }


# ==============================================================================
# 参数化工程约束接口（供叠层引擎、布线器与确定性审计器共用）
# ==============================================================================
def get_parametric_constraints(
    features: Optional[Sequence[str]] = None,
    *,
    layers: int = 4,
    copper_oz: str = "1oz",
) -> Dict[str, Any]:
    """根据当前板卡特征与层数/铜厚，输出机读数值约束（线宽/线距/阻抗/过孔/禁布区/等长）。"""
    rules = load_parametric_rules()
    feats = {str(f).lower() for f in (features or [])}
    oz_key = "2oz" if "2" in str(copper_oz) else ("0.5oz" if "0.5" in str(copper_oz) else "1oz")

    tw = rules.get("trace_width_mil") or {}
    cl = rules.get("clearance_mil") or {}
    imp = rules.get("impedance_targets_ohm") or {}
    lm = rules.get("length_match_mil") or {}
    curr = rules.get("copper_current_width_mil_per_amp") or {}

    min_trace_mil = float(tw.get("std_2oz_min", 6.0) if oz_key == "2oz" else tw.get("std_1oz_min", 4.0))
    if layers <= 2 and not (feats & _IMPEDANCE_IMPLYING_FEATURES):
        recommended_trace_mil = float(tw.get("two_layer_recommended", 8.0))
    else:
        recommended_trace_mil = min_trace_mil

    active_impedances: Dict[str, int] = {"single_ended_default": int(imp.get("single_ended_default", 50))}
    for k in ("usb", "type_c", "hdmi", "dp", "lvds", "edp", "mipi", "ethernet", "sata_ide", "pcie", "optical", "rs232_can_485", "rf_wifi_bt"):
        imp_key = {"sata_ide": "sata", "rs232_can_485": "rs485_can", "rf_wifi_bt": "rf_antenna"}.get(k, k)
        if k in feats and imp_key in imp:
            active_impedances[k] = int(imp[imp_key])

    return {
        "layers": int(layers),
        "copper_oz": oz_key,
        "mil_per_amp_10c_rise": float(curr.get(oz_key, 20.0)),
        "p0_min_trace_width_mil": float(tw.get("p0_fab_hard_min", 3.0)),
        "recommended_trace_width_mil": recommended_trace_mil,
        "min_clearance_mil": float(cl.get("std_2oz_min", 6.0) if oz_key == "2oz" else cl.get("std_1oz_min", 4.0)),
        "trace_to_board_edge_recommended_mil": float(cl.get("trace_to_board_edge_recommended", 40.0)),
        "active_impedance_targets_ohm": active_impedances,
        "length_match_mil": lm,
        "via_rules": rules.get("via_rules") or {},
        "placement_keepout_mm": rules.get("placement_keepout_mm") or {},
        "creepage_mil": rules.get("creepage_mil") or {},
    }
