#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""天博科技 (Tianbo Tech) 每月 5 次免费 PCB 打板、防薅羊毛风控与超规补差价引擎

核心商用规则（对齐评审决策 #6）：
  1. 防多账号白嫖风控：
     - 仅限已付费激活订阅 (`paid_activated=True`) 且绑定唯一手机号 (`phone_bound=True`) 的账号享有每月 5 次免费打板额度
     - 按自然月 `YYYY-MM` 原子统计与次月 1 日自动重置，取消/驳回订单自动退还该次额度
  2. 常规打样规格全免 (¥0) + 超规补差价/转人工报价：
     - 全免基准：1 / 2 / 4 / 6 层板、尺寸 ≤ 100×100mm、数量 5 片、外层铜厚 1oz、板厚 ≤ 1.6mm
     - 超出基准（如 >100×100mm、片数 >5、2oz 厚铜、2.0mm 板厚）：自动计算透明超规差价或转天博人工报价，依然可使用月度免费券抵扣基础打板费
  3. 生产包自动归档与天博 ERP 适配器：
     - 自动调用 `STORAGE_ADAPTER.archive_fab_bundle` 归档 Gerber，并通过 `TianboErpAdapter` 预留工厂 ERP 实时推送与回调验签
"""

import os
import hmac
import json
import math
import uuid
import hashlib
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List

from core.turbopcb_db import db_session
from core.billing_engine import get_or_create_subscription
from core.stackup_engine import validate_layer_count, MAX_SUPPORTED_LAYERS
from core.storage_adapter import STORAGE_ADAPTER

TIANBO_FREE_MONTHLY_QUOTA = 5
FREE_MAX_DIM_MM = 100.0
FREE_STANDARD_QTY = 5
FREE_MAX_THICKNESS_MM = 1.6

COUNTED_QUOTA_STATUSES = ("submitted", "reviewing", "in_production", "shipped", "delivered")
VALID_ORDER_STATUSES = ("submitted", "reviewing", "in_production", "shipped", "delivered", "rejected", "cancelled")
ALLOWED_SOLDER_MASKS = ("Green", "Black", "Blue", "Red", "White", "Matte Black", "Yellow")
ALLOWED_SURFACE_FINISHES = ("ENIG", "HASL_LeadFree", "HASL", "OSP")
ALLOWED_COPPER_OZ = ("1oz", "2oz")

STATUS_LABELS = {
    "submitted": "已提交待审单",
    "reviewing": "天博工程审单中",
    "in_production": "板厂排产制造中",
    "shipped": "已发货运输中",
    "delivered": "已签收完成",
    "rejected": "审单驳回（已退还额度）",
    "cancelled": "用户取消（已退还额度）",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _current_billing_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _next_month_first_day(billing_month: str) -> str:
    try:
        y, m = [int(x) for x in billing_month.split("-")]
        if m == 12:
            return f"{y + 1:04d}-01-01"
        return f"{y:04d}-{m + 1:02d}-01"
    except Exception:
        return ""


def calculate_tianbo_surcharge(
    layers: int,
    width_mm: float,
    height_mm: float,
    thickness_mm: float = 1.6,
    copper_oz: str = "1oz",
    quantity: int = 5,
    surface_finish: str = "ENIG",
) -> Dict[str, Any]:
    """计算天博科技免费打板规格边界与超规补差价明细"""
    breakdown: List[Dict[str, Any]] = []
    surcharge = 0.0
    manual_quote = False

    w = float(width_mm or 60.0)
    h = float(height_mm or 40.0)
    th = float(thickness_mm or 1.6)
    qty = max(5, int(quantity or 5))
    ly = int(layers or 2)

    if w > 150.0 or h > 150.0:
        manual_quote = True
        breakdown.append({
            "item": "超大尺寸工程评估",
            "amount_cny": 0.0,
            "reason": f"尺寸 {w:.1f}×{h:.1f}mm 超过 150×150mm 自动报价线，提交后由天博工程人员人工核价补差",
        })
    elif w > FREE_MAX_DIM_MM or h > FREE_MAX_DIM_MM:
        fee = 45.0 if ly >= 4 else 30.0
        surcharge += fee
        breakdown.append({
            "item": "超 100×100mm 尺寸差价",
            "amount_cny": fee,
            "reason": f"板框 {w:.1f}×{h:.1f}mm 超出 100×100mm 常规免费线（基础打样费已免，仅补面积差价）",
        })

    if qty > FREE_STANDARD_QTY:
        extra_packs = math.ceil((qty - FREE_STANDARD_QTY) / 5.0)
        unit_fee = 25.0 if ly >= 4 else 12.0
        fee = round(extra_packs * unit_fee, 2)
        surcharge += fee
        breakdown.append({
            "item": f"超出 5 片增印费（共 {qty} 片）",
            "amount_cny": fee,
            "reason": f"前 5 片全免，超出 {qty - FREE_STANDARD_QTY} 片按 ¥{unit_fee:.0f}/5片 补差",
        })

    if str(copper_oz).strip().lower() == "2oz":
        fee = 60.0
        surcharge += fee
        breakdown.append({
            "item": "2oz 加厚铜箔工艺差价",
            "amount_cny": fee,
            "reason": "1oz 铜厚免费，2oz 大电流厚铜需补基材与蚀刻差价",
        })

    if th > FREE_MAX_THICKNESS_MM + 0.05:
        fee = 30.0
        surcharge += fee
        breakdown.append({
            "item": f"超厚板 ({th:.1f}mm) 差价",
            "amount_cny": fee,
            "reason": "0.8~1.6mm 标准板厚免费，2.0mm 需补板材差价",
        })

    is_fully_free = (not manual_quote) and (surcharge == 0.0)
    quote_mode = "manual_quote" if manual_quote else ("free_instant" if is_fully_free else "surcharge_auto")

    return {
        "is_fully_free": is_fully_free,
        "surcharge_cny": round(surcharge, 2),
        "quote_mode": quote_mode,
        "free_baseline_desc": "≤100×100mm · 1~6层 · 5片 · 1oz铜厚 · ≤1.6mm板厚（全免 ¥0）",
        "breakdown": breakdown,
    }


def _decorate_order(row) -> Dict[str, Any]:
    d = dict(row)
    d["is_free_quota"] = bool(d.get("is_free_quota", 1))
    d["status_label"] = STATUS_LABELS.get(d.get("status", "submitted"), d.get("status", ""))
    try:
        d["surcharge_breakdown"] = json.loads(d.get("surcharge_breakdown_json") or "[]")
    except Exception:
        d["surcharge_breakdown"] = []
    return d


def get_monthly_fab_quota(
    username: str,
    billing_month: str = "",
    role: str = "user",
) -> Dict[str, Any]:
    uname = (username or "admin").strip().lower()
    month = (billing_month or _current_billing_month()).strip()
    sub = get_or_create_subscription(uname, role=role)
    limit = int(sub.get("free_fab_quota_monthly") or TIANBO_FREE_MONTHLY_QUOTA)

    placeholders = ",".join("?" for _ in COUNTED_QUOTA_STATUSES)
    with db_session() as conn:
        row = conn.execute(
            f"""
            SELECT COUNT(*) AS used_cnt
            FROM tianbo_fab_orders
            WHERE username = ?
              AND billing_month = ?
              AND is_free_quota = 1
              AND status IN ({placeholders})
            """,
            (uname, month, *COUNTED_QUOTA_STATUSES),
        ).fetchone()
        used = int(row["used_cnt"] or 0) if row else 0

    remaining = max(0, limit - used)
    sub_active = sub.get("status") == "active"
    paid_ok = bool(sub.get("paid_activated", True)) or role == "admin"
    phone_ok = bool(sub.get("phone_bound", False)) or role == "admin"

    return {
        "username": uname,
        "provider": "天博科技 (Tianbo Tech PCB Fab)",
        "billing_month": month,
        "monthly_limit": limit,
        "used_count": used,
        "remaining_count": remaining,
        "subscription_active": sub_active,
        "paid_activated": paid_ok,
        "phone_bound": phone_ok,
        "phone_masked": sub.get("phone_masked", ""),
        "eligible_for_free": sub_active and paid_ok and phone_ok and remaining > 0,
        "plan_tier": sub.get("plan_tier", "standard"),
        "priority_review": sub.get("plan_tier") == "pro",
        "reset_date": _next_month_first_day(month),
    }


def check_project_fab_eligibility(
    project_dir: str,
    username: str,
    role: str = "user",
) -> Dict[str, Any]:
    from core.project_manager import get_project_details

    quota = get_monthly_fab_quota(username, role=role)
    detail = get_project_details(project_dir) if (project_dir and os.path.isdir(project_dir)) else {}
    spec = detail.get("spec") or {}
    mech = spec.get("mechanical") or {}
    hw = detail.get("hardware") or {}

    layers = int(mech.get("layers") or 2)
    width_mm = float(mech.get("width_mm") or 60.0)
    height_mm = float(mech.get("height_mm") or 40.0)
    thickness_mm = float(mech.get("thickness_mm") or 1.6)
    ok_layers, norm_layers, layer_msg = validate_layer_count(layers)

    drc = hw.get("drc") or {}
    drc_v = int(drc.get("violations_count", 0) or 0)
    drc_u = int(drc.get("unconnected_count", 0) or 0)
    has_pcb = bool(hw.get("primary_pcb"))
    has_gerber = bool(hw.get("gerber_zip"))
    surcharge_preview = calculate_tianbo_surcharge(
        layers=norm_layers if ok_layers else layers,
        width_mm=width_mm,
        height_mm=height_mm,
        thickness_mm=thickness_mm,
        copper_oz="1oz",
        quantity=5,
    )

    checks = [
        {
            "id": "anti_abuse_identity",
            "title": "付费订阅激活与唯一手机号防刷验证",
            "passed": quota["paid_activated"] and quota["phone_bound"],
            "detail": (
                f"已激活订阅并绑定手机号 ({quota['phone_masked'] or '管理员豁免'})"
                if (quota["paid_activated"] and quota["phone_bound"])
                else (
                    "请先在下方绑定您的唯一手机号以解锁每月 5 次天博免费打板权益"
                    if not quota["phone_bound"]
                    else "当前账号尚未完成付费订阅激活，请先前往订阅中心激活套餐"
                )
            ),
        },
        {
            "id": "monthly_quota",
            "title": "天博科技本月免费打板配额",
            "passed": quota["remaining_count"] > 0,
            "detail": f"本月剩余 {quota['remaining_count']} / {quota['monthly_limit']} 次免费打板（下月 {quota['reset_date']} 自动重置）",
        },
        {
            "id": "layers_limit",
            "title": f"板卡层数与免费工艺边界（≤ {MAX_SUPPORTED_LAYERS} 层）",
            "passed": ok_layers,
            "detail": (
                f"{layers} 层板 ({width_mm:.0f}×{height_mm:.0f}mm) · "
                + ("完全符合 ¥0 全免规格" if surcharge_preview["is_fully_free"] else f"预计超规补差价 ¥{surcharge_preview['surcharge_cny']:.2f}")
                if ok_layers
                else layer_msg
            ),
        },
        {
            "id": "pcb_ready",
            "title": "PCB 版图与生产包状态",
            "passed": has_pcb,
            "detail": (
                "已检测到 PCB 与 Gerber 生产包"
                if (has_pcb and has_gerber)
                else ("已检测到 PCB，提交打板时将自动导出最新 Gerber/BOM/CPL" if has_pcb else "请先完成原理图与 AI 自动布局布线")
            ),
        },
        {
            "id": "drc_clean",
            "title": "DRC 电气与制造规则检查",
            "passed": drc_v == 0 and drc_u == 0,
            "detail": f"Violations: {drc_v} | Unconnected: {drc_u}" + (" (建议先执行 DRC 自愈至双零)" if (drc_v > 0 or drc_u > 0) else " (0 违规通过)"),
        },
    ]

    can_submit = quota["eligible_for_free"] and ok_layers and has_pcb
    return {
        "success": True,
        "can_submit": can_submit,
        "quota": quota,
        "surcharge_preview": surcharge_preview,
        "board_summary": {
            "project_name": detail.get("project_name") or os.path.basename(project_dir or ""),
            "layers": norm_layers if ok_layers else layers,
            "width_mm": width_mm,
            "height_mm": height_mm,
            "thickness_mm": thickness_mm,
            "drc_violations": drc_v,
            "drc_unconnected": drc_u,
            "gerber_zip": hw.get("gerber_zip") or "",
            "jlc_bom_file": hw.get("jlc_bom_file") or "",
            "jlc_cpl_file": hw.get("jlc_cpl_file") or "",
        },
        "checks": checks,
    }


class TianboErpAdapter:
    """天博科技板厂生产 ERP 外部推送与回调验签适配器"""

    @staticmethod
    def verify_webhook_signature(raw_body: bytes, provided_sig: str) -> bool:
        secret = os.environ.get("TIANBO_FAB_WEBHOOK_SECRET", "").strip()
        if not secret:
            return False
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, (provided_sig or "").strip())

    @staticmethod
    def push_order(order: Dict[str, Any]) -> Dict[str, Any]:
        webhook_url = os.environ.get("TIANBO_FAB_WEBHOOK_URL", "").strip()
        if not webhook_url:
            return {
                "pushed": False,
                "mode": "internal_queue",
                "external_erp_id": f"TB-ERP-LOCAL-{order['order_id'][-6:]}",
                "message": "已入队至天博科技内部打板审单中心（配置 TIANBO_FAB_WEBHOOK_URL 后将实时直推天博工厂 ERP）",
            }
        try:
            body = json.dumps(order, ensure_ascii=False).encode("utf-8")
            headers = {"Content-Type": "application/json", "User-Agent": "TurboPCB-TianboAdapter/1.0"}
            secret = os.environ.get("TIANBO_FAB_WEBHOOK_SECRET", "").strip()
            if secret:
                headers["X-Tianbo-Signature"] = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
            req = urllib.request.Request(webhook_url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp_data = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
            return {
                "pushed": True,
                "mode": "live_erp_webhook",
                "external_erp_id": str(resp_data.get("erp_order_id") or resp_data.get("id") or ""),
                "message": "已实时推送至天博科技工厂 ERP 系统",
            }
        except Exception as e:
            return {
                "pushed": False,
                "mode": "webhook_retry_queued",
                "external_erp_id": "",
                "message": f"天博 ERP 推送暂遇网络波动，订单已安全持久化待重试：{e}",
            }


def submit_tianbo_fab_order(
    username: str,
    project_dir: str,
    order_params: Dict[str, Any],
    role: str = "user",
) -> Dict[str, Any]:
    """提交天博科技免费打板订单：强校验付费激活 + 唯一手机号 + 月度 5 次原子配额 + 超规差价核算 + 生产包归档"""
    from core.project_manager import get_project_details
    from core.scaffold_generator import export_production_package

    uname = (username or "admin").strip().lower()
    if not project_dir or not os.path.isdir(project_dir):
        return {"success": False, "error": "请先选择有效的 PCB 工程目录"}

    sub = get_or_create_subscription(uname, role=role)
    if sub.get("status") != "active" or (not sub.get("paid_activated", True) and role != "admin"):
        return {
            "success": False,
            "error": "天博科技每月 5 次免费打板仅向已付费激活订阅的账号开放，请先前往订阅中心激活套餐。",
        }
    if not sub.get("phone_bound") and role != "admin":
        return {
            "success": False,
            "phone_required": True,
            "error": "为防止多账号刷单滥用，申请天博科技每月 5 次免费打板前请先绑定唯一手机号。",
        }

    detail = get_project_details(project_dir)
    spec = detail.get("spec") or {}
    mech = spec.get("mechanical") or {}
    hw = detail.get("hardware") or {}

    layers = int(order_params.get("layers") or mech.get("layers") or 2)
    ok_l, norm_l, msg_l = validate_layer_count(layers)
    if not ok_l:
        return {"success": False, "error": msg_l}

    contact = str(order_params.get("shipping_contact") or "").strip()
    phone = str(order_params.get("shipping_phone") or "").strip()
    address = str(order_params.get("shipping_address") or "").strip()
    if not contact or not phone or not address:
        return {"success": False, "error": "请完整填写收件人姓名、联系电话与收货地址"}

    gerber_path = hw.get("gerber_zip") or ""
    bom_path = hw.get("jlc_bom_file") or hw.get("bom_file") or ""
    cpl_path = hw.get("jlc_cpl_file") or ""
    if not gerber_path or not os.path.isfile(gerber_path):
        prod = export_production_package(project_dir)
        if prod.get("success"):
            gerber_path = prod.get("gerber_zip") or gerber_path
            bom_path = prod.get("jlc_bom_path") or bom_path
            cpl_path = prod.get("jlc_cpl_path") or cpl_path

    drc = hw.get("drc") or {}
    drc_v = int(drc.get("violations_count", 0) or 0)
    drc_u = int(drc.get("unconnected_count", 0) or 0)
    allow_drc_warn = bool(order_params.get("allow_drc_warnings", False))
    if (drc_v > 0 or drc_u > 0) and not allow_drc_warn:
        return {
            "success": False,
            "error": f"当前 PCB 尚存在 DRC 告警 (Violations: {drc_v}, Unconnected: {drc_u})，请先执行自动 DRC 修复或勾选「已知晓风险仍提交审单」。",
        }

    billing_month = _current_billing_month()
    limit = int(sub.get("free_fab_quota_monthly") or TIANBO_FREE_MONTHLY_QUOTA)
    solder_mask = str(order_params.get("solder_mask") or "Green").strip()
    if solder_mask not in ALLOWED_SOLDER_MASKS:
        solder_mask = "Green"
    surface_finish = str(order_params.get("surface_finish") or "ENIG").strip()
    if surface_finish not in ALLOWED_SURFACE_FINISHES:
        surface_finish = "ENIG"
    copper_oz = str(order_params.get("copper_oz") or "1oz").strip()
    if copper_oz not in ALLOWED_COPPER_OZ:
        copper_oz = "1oz"
    quantity = max(5, min(50, int(order_params.get("quantity") or 5)))
    width_mm = round(float(order_params.get("width_mm") or mech.get("width_mm") or 60.0), 2)
    height_mm = round(float(order_params.get("height_mm") or mech.get("height_mm") or 40.0), 2)
    thickness_mm = round(float(order_params.get("thickness_mm") or mech.get("thickness_mm") or 1.6), 2)
    notes = str(order_params.get("notes") or "").strip()[:500]
    project_name = str(order_params.get("project_name") or detail.get("project_name") or os.path.basename(project_dir))

    # 核算是否完全符合 ¥0 全免规格或需超规补差价
    surcharge_info = calculate_tianbo_surcharge(
        layers=norm_l,
        width_mm=width_mm,
        height_mm=height_mm,
        thickness_mm=thickness_mm,
        copper_oz=copper_oz,
        quantity=quantity,
        surface_finish=surface_finish,
    )
    surcharge_cny = float(surcharge_info["surcharge_cny"])
    quote_mode = str(surcharge_info["quote_mode"])

    now_str = _now_iso()
    order_id = f"TB-{billing_month.replace('-', '')}-{uuid.uuid4().hex[:6].upper()}"
    placeholders = ",".join("?" for _ in COUNTED_QUOTA_STATUSES)

    with db_session() as conn:
        row = conn.execute(
            f"""
            SELECT COUNT(*) AS used_cnt
            FROM tianbo_fab_orders
            WHERE username = ?
              AND billing_month = ?
              AND is_free_quota = 1
              AND status IN ({placeholders})
            """,
            (uname, billing_month, *COUNTED_QUOTA_STATUSES),
        ).fetchone()
        used = int(row["used_cnt"] or 0) if row else 0
        if used >= limit:
            return {
                "success": False,
                "quota_exhausted": True,
                "error": (
                    f"您 {billing_month} 月的天博科技 {limit} 次免费打板额度已全部使用完毕"
                    f"（下月 {_next_month_first_day(billing_month)} 将自动重置为 {limit} 次）。"
                ),
                "quota": get_monthly_fab_quota(uname, billing_month, role=role),
            }

        conn.execute(
            """
            INSERT INTO tianbo_fab_orders (
                order_id, username, billing_month, project_name, project_dir,
                layers, width_mm, height_mm, thickness_mm, copper_oz,
                solder_mask, surface_finish, quantity, is_free_quota, price_cny,
                surcharge_cny, surcharge_breakdown_json, quote_mode,
                gerber_path, bom_path, cpl_path, drc_violations, drc_unconnected,
                shipping_contact, shipping_phone, shipping_address, notes,
                status, tracking_number, external_erp_id, review_comment,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'submitted', '', '', '', ?, ?)
            """,
            (
                order_id,
                uname,
                billing_month,
                project_name,
                project_dir,
                norm_l,
                width_mm,
                height_mm,
                thickness_mm,
                copper_oz,
                solder_mask,
                surface_finish,
                quantity,
                surcharge_cny,
                surcharge_cny,
                json.dumps(surcharge_info["breakdown"], ensure_ascii=False),
                quote_mode,
                gerber_path,
                bom_path,
                cpl_path,
                drc_v,
                drc_u,
                contact,
                phone,
                address,
                notes,
                now_str,
                now_str,
            ),
        )
        created_row = conn.execute(
            "SELECT * FROM tianbo_fab_orders WHERE order_id = ?",
            (order_id,),
        ).fetchone()

    order_dict = _decorate_order(created_row)
    archive_res = STORAGE_ADAPTER.archive_fab_bundle(order_id, gerber_path)
    erp_res = TianboErpAdapter.push_order({**order_dict, "artifact_archive": archive_res})
    if erp_res.get("external_erp_id"):
        with db_session() as conn:
            conn.execute(
                "UPDATE tianbo_fab_orders SET external_erp_id = ?, updated_at = ? WHERE order_id = ?",
                (erp_res["external_erp_id"], _now_iso(), order_id),
            )
            order_dict["external_erp_id"] = erp_res["external_erp_id"]

    new_quota = get_monthly_fab_quota(uname, billing_month, role=role)
    price_note = (
        "¥0 全免"
        if surcharge_info["is_fully_free"]
        else ("基础费全免，超规需人工核价" if quote_mode == "manual_quote" else f"基础费全免，超规补差价 ¥{surcharge_cny:.2f}")
    )
    return {
        "success": True,
        "order": order_dict,
        "surcharge": surcharge_info,
        "artifact_archive": archive_res,
        "quota": new_quota,
        "erp_sync": erp_res,
        "message": (
            f"天博科技打板单 {order_id} 提交成功！（{norm_l} 层板 {width_mm}×{height_mm}mm × {quantity} 片 · {price_note}）"
            f"本月剩余免费打板额度：{new_quota['remaining_count']} / {new_quota['monthly_limit']} 次。"
        ),
    }


def list_fab_orders(username: str, is_admin: bool = False, all_users: bool = False) -> List[Dict[str, Any]]:
    uname = (username or "admin").strip().lower()
    with db_session() as conn:
        if is_admin and all_users:
            rows = conn.execute(
                "SELECT * FROM tianbo_fab_orders ORDER BY created_at DESC LIMIT 200"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tianbo_fab_orders WHERE username = ? ORDER BY created_at DESC LIMIT 100",
                (uname,),
            ).fetchall()
    return [_decorate_order(r) for r in rows]


def cancel_fab_order(username: str, order_id: str, is_admin: bool = False) -> Dict[str, Any]:
    uname = (username or "").strip().lower()
    oid = (order_id or "").strip()
    with db_session() as conn:
        row = conn.execute("SELECT * FROM tianbo_fab_orders WHERE order_id = ?", (oid,)).fetchone()
        if not row:
            return {"success": False, "error": f"打板订单 `{oid}` 不存在"}
        if not is_admin and row["username"] != uname:
            return {"success": False, "error": "无权操作他人打板订单"}
        if row["status"] not in ("submitted", "reviewing"):
            return {"success": False, "error": f"当前订单状态为 `{STATUS_LABELS.get(row['status'], row['status'])}`，已进入生产无法取消"}
        conn.execute(
            "UPDATE tianbo_fab_orders SET status = 'cancelled', review_comment = '用户主动取消，已退还当月免费打板额度', updated_at = ? WHERE order_id = ?",
            (_now_iso(), oid),
        )
        updated = conn.execute("SELECT * FROM tianbo_fab_orders WHERE order_id = ?", (oid,)).fetchone()

    quota = get_monthly_fab_quota(row["username"], row["billing_month"])
    return {
        "success": True,
        "order": _decorate_order(updated),
        "quota": quota,
        "message": f"订单 {oid} 已取消，已退还 1 次当月免费打板额度（当前剩余 {quota['remaining_count']}/{quota['monthly_limit']} 次）。",
    }


def admin_update_fab_order_status(
    order_id: str,
    new_status: str,
    tracking_number: str = "",
    review_comment: str = "",
    external_erp_id: str = "",
) -> Dict[str, Any]:
    oid = (order_id or "").strip()
    st = (new_status or "").strip().lower()
    if st not in VALID_ORDER_STATUSES:
        return {"success": False, "error": f"无效订单状态：{new_status}"}
    with db_session() as conn:
        row = conn.execute("SELECT * FROM tianbo_fab_orders WHERE order_id = ?", (oid,)).fetchone()
        if not row:
            return {"success": False, "error": f"打板订单 `{oid}` 不存在"}
        conn.execute(
            """
            UPDATE tianbo_fab_orders
            SET status = ?,
                tracking_number = CASE WHEN ? != '' THEN ? ELSE tracking_number END,
                review_comment = CASE WHEN ? != '' THEN ? ELSE review_comment END,
                external_erp_id = CASE WHEN ? != '' THEN ? ELSE external_erp_id END,
                updated_at = ?
            WHERE order_id = ?
            """,
            (
                st,
                tracking_number.strip(),
                tracking_number.strip(),
                review_comment.strip(),
                review_comment.strip(),
                external_erp_id.strip(),
                external_erp_id.strip(),
                _now_iso(),
                oid,
            ),
        )
        updated = conn.execute("SELECT * FROM tianbo_fab_orders WHERE order_id = ?", (oid,)).fetchone()

    order_dict = _decorate_order(updated)
    return {
        "success": True,
        "order": order_dict,
        "message": f"天博打板单 {oid} 状态已更新为「{order_dict['status_label']}」",
    }
