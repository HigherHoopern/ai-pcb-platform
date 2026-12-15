import React, { useCallback, useEffect, useState } from 'react';
import {
  CheckCircle2,
  AlertTriangle,
  Truck,
  Package,
  RefreshCw,
  Loader2,
  XCircle,
  ShieldCheck,
  Sparkles,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';
import { TianboFabOrder, TianboQuota, TianboSurchargeQuote } from '@/types/api';

interface EligibilityResponse {
  can_submit: boolean;
  quota: TianboQuota;
  surcharge_preview?: TianboSurchargeQuote;
  board_summary: {
    project_name: string;
    layers: number;
    width_mm: number;
    height_mm: number;
    thickness_mm: number;
    drc_violations: number;
    drc_unconnected: number;
    gerber_zip: string;
  };
  checks: Array<{ id: string; title: string; passed: boolean; detail: string }>;
}

const STATUS_BADGE: Record<string, string> = {
  submitted: 'bg-sky-500/15 text-sky-600 dark:text-sky-400',
  reviewing: 'bg-indigo-500/15 text-indigo-600 dark:text-indigo-400',
  in_production: 'bg-amber-500/15 text-amber-600 dark:text-amber-400',
  shipped: 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400',
  delivered: 'bg-emerald-500/20 text-emerald-700 dark:text-emerald-300',
  rejected: 'bg-rose-500/15 text-rose-600 dark:text-rose-400',
  cancelled: 'bg-slate-500/15 text-[var(--ink-muted)]',
};

export function TianboFabView() {
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const activeDetail = useStudioStore((s) => s.activeDetail);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const refreshTurboPcbStatus = useStudioStore((s) => s.refreshTurboPcbStatus);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [elig, setElig] = useState<EligibilityResponse | null>(null);
  const [orders, setOrders] = useState<TianboFabOrder[]>([]);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  // Fabrication & Shipping Form State
  const [layers, setLayers] = useState('2');
  const [thickness, setThickness] = useState('1.6');
  const [copperOz, setCopperOz] = useState('1oz');
  const [solderMask, setSolderMask] = useState('Green');
  const [surfaceFinish, setSurfaceFinish] = useState('ENIG');
  const [quantity, setQuantity] = useState('5');
  const [contact, setContact] = useState('');
  const [phone, setPhone] = useState('');
  const [address, setAddress] = useState('');
  const [notes, setNotes] = useState('');
  const [allowDrcWarnings, setAllowDrcWarnings] = useState(false);
  const [bindPhoneInput, setBindPhoneInput] = useState('');
  const [bindingPhone, setBindingPhone] = useState(false);
  const [liveQuote, setLiveQuote] = useState<TianboSurchargeQuote | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [eligRes, ordRes] = await Promise.all([
        apiFetch<EligibilityResponse>(
          `/api/tianbo/eligibility?project_dir=${encodeURIComponent(activeProjectDir || '')}`,
        ),
        apiFetch<{ orders?: TianboFabOrder[] }>('/api/tianbo/orders'),
      ]);
      setElig(eligRes);
      setOrders(ordRes.orders || []);
      if (eligRes.board_summary) {
        setLayers(String(Math.min(6, eligRes.board_summary.layers || 2)));
        setThickness(String(eligRes.board_summary.thickness_mm || 1.6));
      }
      if (eligRes.surcharge_preview) {
        setLiveQuote(eligRes.surcharge_preview);
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '加载天博打板中心数据失败', 'error');
    } finally {
      setLoading(false);
    }
  }, [activeProjectDir, pushToast]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    const w = elig?.board_summary?.width_mm || 60;
    const h = elig?.board_summary?.height_mm || 40;
    apiFetch<{ quote?: TianboSurchargeQuote }>('/api/tianbo/quote', {
      method: 'POST',
      body: JSON.stringify({
        layers: Number(layers),
        width_mm: w,
        height_mm: h,
        thickness_mm: Number(thickness),
        copper_oz: copperOz,
        quantity: Number(quantity),
        surface_finish: surfaceFinish,
      }),
    })
      .then((res) => {
        if (res.quote) setLiveQuote(res.quote);
      })
      .catch(() => {
        // non-fatal
      });
  }, [layers, thickness, copperOz, quantity, surfaceFinish, elig?.board_summary?.width_mm, elig?.board_summary?.height_mm]);

  const handleBindPhone = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!bindPhoneInput.trim()) return;
    setBindingPhone(true);
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/auth/bind_phone', {
        method: 'POST',
        body: JSON.stringify({ phone_number: bindPhoneInput.trim() }),
      });
      if (res.success) {
        pushToast(res.message || '手机号绑定成功！', 'success');
        setBindPhoneInput('');
        await Promise.all([loadData(), refreshTurboPcbStatus()]);
      } else {
        pushToast(res.error || '绑定失败', 'error');
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '绑定手机号失败', 'error');
    } finally {
      setBindingPhone(false);
    }
  };

  const handleSubmitOrder = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeProjectDir) {
      pushToast('请先选择或创建一个 PCB 工程', 'warn');
      return;
    }
    setSubmitting(true);
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/tianbo/orders/submit', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          project_name: activeDetail?.project_name || elig?.board_summary?.project_name || '',
          layers: Number(layers),
          thickness_mm: Number(thickness),
          copper_oz: copperOz,
          solder_mask: solderMask,
          surface_finish: surfaceFinish,
          quantity: Number(quantity),
          shipping_contact: contact.trim(),
          shipping_phone: phone.trim(),
          shipping_address: address.trim(),
          notes: notes.trim(),
          allow_drc_warnings: allowDrcWarnings,
        }),
      });
      if (res.success) {
        pushToast(res.message || '天博科技免费打板订单提交成功！', 'success');
        setNotes('');
        await Promise.all([loadData(), refreshTurboPcbStatus()]);
      } else {
        pushToast(res.error || '提交打板订单失败', 'error');
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '提交打板订单失败', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancelOrder = async (orderId: string) => {
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>(
        `/api/tianbo/orders/${encodeURIComponent(orderId)}/cancel`,
        { method: 'POST' },
      );
      if (res.success) {
        pushToast(res.message || '已取消订单并退还当月免费额度', 'success');
        await Promise.all([loadData(), refreshTurboPcbStatus()]);
      } else {
        pushToast(res.error || '取消失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '取消失败', 'error');
    }
  };

  const quota = elig?.quota;
  const totalSlots = quota?.monthly_limit ?? 5;
  const usedSlots = quota?.used_count ?? 0;
  const remainingSlots = quota?.remaining_count ?? 5;

  return (
    <div className="max-w-6xl mx-auto p-5 sm:p-6 space-y-6">
      {/* Header & Monthly Quota */}
      <section className="rounded-2xl border border-emerald-500/35 bg-gradient-to-br from-[var(--surface-panel)] via-[var(--surface-panel)] to-emerald-500/10 px-5 py-4 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="text-lg font-bold tracking-tight text-[var(--ink-primary)]">
            天博免费打板
          </h1>
          <span className="font-mono-code text-xs text-[var(--ink-muted)]">
            {quota?.billing_month || '本月'}
          </span>
          {quota?.priority_review && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-600 dark:text-amber-400 text-[11px] font-semibold">
              <Sparkles className="w-3 h-3" aria-hidden="true" /> 优先审单
            </span>
          )}
        </div>

        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] px-4 py-3 min-w-[220px] space-y-2 shrink-0">
          <div className="flex items-center justify-between text-xs">
            <span className="text-[var(--ink-muted)]">本月剩余</span>
            <span className="font-mono-code font-bold text-sm text-emerald-600 dark:text-emerald-400">
              {remainingSlots} / {totalSlots}
            </span>
          </div>
          <div className="grid grid-cols-5 gap-1.5" aria-label={`本月已用 ${usedSlots} 次，剩余 ${remainingSlots} 次`}>
            {Array.from({ length: totalSlots }).map((_, idx) => {
              const isFreeRemaining = idx < remainingSlots;
              return (
                <div
                  key={idx}
                  className={`h-2 rounded-full ${
                    isFreeRemaining ? 'bg-emerald-500' : 'bg-[var(--border-strong)] opacity-50'
                  }`}
                />
              );
            })}
          </div>
          <div className="text-[11px] text-[var(--ink-muted)] flex items-center justify-between">
            <span>已用 {usedSlots}</span>
            <span>重置 {quota?.reset_date || '次月 1 日'}</span>
          </div>
        </div>
      </section>

      {/* Main Split: Pre-Flight Eligibility + Accessible Shipping/Fab Form */}
      <div className="grid grid-cols-1 lg:grid-cols-5 gap-5">
        {/* Left: Eligibility & Pre-check */}
        <section className="lg:col-span-2 rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold text-[var(--ink-primary)] flex items-center gap-1.5">
              <ShieldCheck className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
              投板检查
            </h2>
            <button
              type="button"
              onClick={() => void loadData()}
              className="p-1.5 rounded-lg hover:bg-[var(--surface-subtle)] text-[var(--ink-muted)] cursor-pointer"
              aria-label="刷新"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            </button>
          </div>

          <div className="rounded-xl bg-[var(--surface-canvas)] border border-[var(--border-hairline)] p-3 text-xs space-y-1">
            <div className="text-[11px] text-[var(--ink-muted)]">当前工程</div>
            <div className="font-bold text-[var(--ink-primary)]">
              {elig?.board_summary?.project_name || activeDetail?.project_name || '未选择'}
            </div>
            {elig?.board_summary && (
              <div className="font-mono-code text-[11px] text-[var(--ink-secondary)]">
                {elig.board_summary.width_mm} × {elig.board_summary.height_mm} mm · {elig.board_summary.layers}层 · {elig.board_summary.thickness_mm}mm
              </div>
            )}
          </div>

          <div className="space-y-2.5">
            {(elig?.checks || []).map((chk) => (
              <div
                key={chk.id}
                className="flex items-start gap-2.5 p-2.5 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-xs"
              >
                {chk.passed ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0 mt-0.5" aria-hidden="true" />
                ) : (
                  <AlertTriangle className="w-4 h-4 text-amber-500 shrink-0 mt-0.5" aria-hidden="true" />
                )}
                <div className="min-w-0">
                  <div className="font-semibold text-[var(--ink-primary)]">{chk.title}</div>
                  <div className="text-[11px] text-[var(--ink-muted)] mt-0.5 leading-relaxed">{chk.detail}</div>
                </div>
              </div>
            ))}
          </div>

          {quota && !quota.phone_bound && (
            <form
              onSubmit={handleBindPhone}
              className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 space-y-2 text-xs"
            >
              <label htmlFor="tianbo-bind-phone" className="block font-semibold text-amber-700 dark:text-amber-300">
                绑定手机号开启免费打板
              </label>
              <div className="flex gap-2">
                <input
                  id="tianbo-bind-phone"
                  type="tel"
                  autoComplete="tel"
                  inputMode="tel"
                  required
                  value={bindPhoneInput}
                  onChange={(e) => setBindPhoneInput(e.target.value)}
                  placeholder="输入手机号"
                  className="flex-1 min-w-0 h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-xs text-[var(--ink-primary)]"
                />
                <button
                  type="submit"
                  disabled={bindingPhone}
                  className="px-3 h-8 rounded-lg bg-amber-500 hover:bg-amber-600 text-slate-950 font-semibold text-xs cursor-pointer disabled:opacity-60 whitespace-nowrap"
                >
                  {bindingPhone ? '绑定中' : '绑定'}
                </button>
              </div>
            </form>
          )}

          <button
            type="button"
            onClick={() => setActiveTab('pcb')}
            className="w-full h-9 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] text-xs font-medium text-[var(--ink-primary)] cursor-pointer"
          >
            返回画布
          </button>
        </section>

        {/* Right: Tianbo Fab & Shipping Form (autofill-address-form compliant) */}
        <form
          onSubmit={handleSubmitOrder}
          className="lg:col-span-3 rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-5 space-y-4"
        >
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <h2 className="text-sm font-bold text-[var(--ink-primary)] flex items-center gap-1.5">
              <Package className="w-4 h-4 text-emerald-500" aria-hidden="true" />
              工艺与收货信息
            </h2>
            <span
              className={`font-mono-code text-xs font-bold ${
                liveQuote?.is_fully_free !== false
                  ? 'text-emerald-600 dark:text-emerald-400'
                  : 'text-amber-600 dark:text-amber-400'
              }`}
            >
              {liveQuote?.quote_mode === 'manual_quote'
                ? '超规需人工核价'
                : liveQuote && !liveQuote.is_fully_free
                  ? `超规差价 ¥${liveQuote.surcharge_cny.toFixed(2)}`
                  : '免费 · ¥0'}
            </span>
          </div>

          {liveQuote && !liveQuote.is_fully_free && liveQuote.breakdown.length > 0 && (
            <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-3 text-[11px] space-y-1 text-amber-800 dark:text-amber-200">
              <div className="font-semibold">超规差价明细</div>
              {liveQuote.breakdown.map((b) => (
                <div key={b.item} className="flex items-center justify-between gap-2">
                  <span>• {b.item}</span>
                  <span className="font-mono-code font-bold shrink-0">
                    {b.amount_cny > 0 ? `+¥${b.amount_cny.toFixed(2)}` : '人工报价'}
                  </span>
                </div>
              ))}
            </div>
          )}

          <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 text-xs">
            <div>
              <label htmlFor="fab-layers" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                层数
              </label>
              <select
                id="fab-layers"
                name="layers"
                value={layers}
                onChange={(e) => setLayers(e.target.value)}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              >
                <option value="1">1 层</option>
                <option value="2">2 层</option>
                <option value="4">4 层</option>
                <option value="6">6 层</option>
              </select>
            </div>

            <div>
              <label htmlFor="fab-thickness" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                板厚
              </label>
              <select
                id="fab-thickness"
                name="thickness"
                value={thickness}
                onChange={(e) => setThickness(e.target.value)}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              >
                <option value="0.8">0.8 mm</option>
                <option value="1.0">1.0 mm</option>
                <option value="1.2">1.2 mm</option>
                <option value="1.6">1.6 mm</option>
                <option value="2.0">2.0 mm</option>
              </select>
            </div>

            <div>
              <label htmlFor="fab-qty" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                数量
              </label>
              <select
                id="fab-qty"
                name="quantity"
                value={quantity}
                onChange={(e) => setQuantity(e.target.value)}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              >
                <option value="5">5 片</option>
                <option value="10">10 片</option>
                <option value="20">20 片</option>
              </select>
            </div>

            <div>
              <label htmlFor="fab-mask" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                阻焊颜色
              </label>
              <select
                id="fab-mask"
                name="solder_mask"
                value={solderMask}
                onChange={(e) => setSolderMask(e.target.value)}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              >
                <option value="Green">绿色</option>
                <option value="Black">黑色</option>
                <option value="Blue">蓝色</option>
                <option value="Red">红色</option>
                <option value="White">白色</option>
              </select>
            </div>

            <div>
              <label htmlFor="fab-finish" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                表面处理
              </label>
              <select
                id="fab-finish"
                name="surface_finish"
                value={surfaceFinish}
                onChange={(e) => setSurfaceFinish(e.target.value)}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              >
                <option value="ENIG">沉金 ENIG</option>
                <option value="HASL_LeadFree">无铅喷锡</option>
                <option value="HASL">有铅喷锡</option>
                <option value="OSP">OSP</option>
              </select>
            </div>

            <div>
              <label htmlFor="fab-copper" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                铜厚
              </label>
              <select
                id="fab-copper"
                name="copper_oz"
                value={copperOz}
                onChange={(e) => setCopperOz(e.target.value)}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              >
                <option value="1oz">1 oz</option>
                <option value="2oz">2 oz</option>
              </select>
            </div>
          </div>

          <div className="border-t border-[var(--border-hairline)] pt-3 grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
            <div>
              <label htmlFor="tianbo-recipient-name" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                收件人 *
              </label>
              <input
                id="tianbo-recipient-name"
                name="name"
                type="text"
                autoComplete="name"
                enterKeyHint="next"
                required
                value={contact}
                onChange={(e) => setContact(e.target.value)}
                placeholder="姓名"
                className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              />
            </div>

            <div>
              <label htmlFor="tianbo-recipient-phone" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                手机号 *
              </label>
              <input
                id="tianbo-recipient-phone"
                name="tel"
                type="tel"
                autoComplete="tel"
                inputMode="tel"
                enterKeyHint="next"
                required
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                placeholder="13800138000"
                className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              />
            </div>

            <div className="sm:col-span-2">
              <label htmlFor="tianbo-shipping-address" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                收货地址 *
              </label>
              <textarea
                id="tianbo-shipping-address"
                name="street-address"
                autoComplete="street-address"
                rows={2}
                required
                value={address}
                onChange={(e) => setAddress(e.target.value)}
                placeholder="省市区、街道门牌"
                className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)] resize-y"
              />
            </div>

            <div className="sm:col-span-2">
              <label htmlFor="tianbo-order-notes" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                备注
              </label>
              <input
                id="tianbo-order-notes"
                name="notes"
                type="text"
                enterKeyHint="done"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="可选"
                className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              />
            </div>
          </div>

          {((elig?.board_summary?.drc_violations ?? 0) > 0 || (elig?.board_summary?.drc_unconnected ?? 0) > 0) && (
            <label className="flex items-center gap-2 text-xs text-amber-600 dark:text-amber-400 cursor-pointer">
              <input
                type="checkbox"
                checked={allowDrcWarnings}
                onChange={(e) => setAllowDrcWarnings(e.target.checked)}
              />
              <span>忽略 DRC 告警继续提交</span>
            </label>
          )}

          <button
            type="submit"
            disabled={submitting || !quota?.eligible_for_free}
            className="w-full h-10 rounded-xl bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white text-xs font-semibold flex items-center justify-center gap-2 cursor-pointer transition"
          >
            {submitting ? <Loader2 className="w-4 h-4 animate-spin" /> : <Truck className="w-4 h-4" />}
            <span>
              {quota?.eligible_for_free
                ? liveQuote && !liveQuote.is_fully_free && liveQuote.surcharge_cny > 0
                  ? `提交打板（差价 ¥${liveQuote.surcharge_cny.toFixed(0)}）`
                  : `提交打板（剩 ${remainingSlots}/${totalSlots} · ¥0）`
                : '本月免费额度已用尽'}
            </span>
          </button>
        </form>
      </div>

      {/* Order History (responsive-table compliant) */}
      <section className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-bold text-[var(--ink-primary)]">打板订单</h2>
        </div>

        <div
          tabIndex={0}
          role="region"
          aria-labelledby="tianbo-orders-caption"
          className="overflow-auto max-h-96 rounded-xl border border-[var(--border-hairline)]"
        >
          <table className="w-full text-left text-xs border-separate border-spacing-0">
            <caption id="tianbo-orders-caption" className="sr-only">
              打板订单列表
            </caption>
            <thead className="sticky top-0 z-10 bg-[var(--surface-subtle)] text-[11px] text-[var(--ink-muted)]">
              <tr>
                <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">单号</th>
                <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">工程与规格</th>
                <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">状态</th>
                <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">物流</th>
                <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)] text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {orders.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-3 py-8 text-center text-[var(--ink-muted)]">
                    暂无订单
                  </td>
                </tr>
              ) : (
                orders.map((ord) => (
                  <tr key={ord.order_id} className="hover:bg-[var(--surface-subtle)]/40">
                    <th scope="row" className="px-3 py-2.5 font-mono-code font-semibold text-[var(--ink-primary)] border-b border-[var(--border-hairline)] whitespace-nowrap">
                      {ord.order_id}
                    </th>
                    <td className="px-3 py-2.5 border-b border-[var(--border-hairline)]">
                      <div className="font-semibold text-[var(--ink-primary)]">{ord.project_name}</div>
                      <div className="text-[11px] text-[var(--ink-muted)] font-mono-code">
                        {ord.layers}层 · {ord.width_mm}×{ord.height_mm}mm · {ord.thickness_mm}mm · {ord.solder_mask} · {ord.surface_finish} × {ord.quantity}片
                      </div>
                    </td>
                    <td className="px-3 py-2.5 border-b border-[var(--border-hairline)] whitespace-nowrap">
                      <span className={`px-2 py-0.5 rounded-full text-[11px] font-semibold ${STATUS_BADGE[ord.status] || ''}`}>
                        {ord.status_label}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 font-mono-code text-[var(--ink-secondary)] border-b border-[var(--border-hairline)] whitespace-nowrap">
                      {ord.tracking_number || '--'}
                    </td>
                    <td className="px-3 py-2.5 border-b border-[var(--border-hairline)] text-right whitespace-nowrap space-x-1.5">
                      {(ord.status === 'submitted' || ord.status === 'reviewing') && (
                        <button
                          type="button"
                          onClick={() => void handleCancelOrder(ord.order_id)}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-[var(--border-strong)] text-[11px] text-[var(--ink-secondary)] hover:text-rose-500 cursor-pointer"
                        >
                          <XCircle className="w-3 h-3" aria-hidden="true" /> 取消
                        </button>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
