import { useEffect, useState } from 'react';
import {
  Crown,
  Zap,
  Wallet,
  CheckCircle2,
  RefreshCw,
  CreditCard,
  AlertTriangle,
  Layers,
  Factory,
  Loader2,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';
import { PlanTier } from '@/types/api';

const RECHARGE_PRESETS = [50, 100, 300, 500];

export function BillingView() {
  const billingOverview = useStudioStore((s) => s.billingOverview);
  const refreshTurboPcbStatus = useStudioStore((s) => s.refreshTurboPcbStatus);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [billingCycle, setBillingCycle] = useState<'monthly' | 'yearly'>('monthly');
  const [payChannel, setPayChannel] = useState<'wechat_pay' | 'alipay' | 'stripe'>('wechat_pay');
  const [rechargeAmt, setRechargeAmt] = useState('100');
  const [busy, setBusy] = useState('');

  useEffect(() => {
    void refreshTurboPcbStatus();
  }, [refreshTurboPcbStatus]);

  const sub = billingOverview?.subscription;
  const plans = billingOverview?.plans || [];
  const recentUsage = billingOverview?.recent_usage || [];
  const recentTx = billingOverview?.recent_transactions || [];

  const handleSubscribe = async (tier: PlanTier) => {
    setBusy(`sub_${tier}`);
    try {
      await apiFetch('/api/billing/checkout', {
        method: 'POST',
        body: JSON.stringify({
          intent_type: 'subscription',
          channel: payChannel,
          plan_tier: tier,
          billing_cycle: billingCycle,
        }),
      });
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/billing/subscribe', {
        method: 'POST',
        body: JSON.stringify({
          plan_tier: tier,
          billing_cycle: billingCycle,
          payment_channel: payChannel,
        }),
      });
      if (res.success) {
        pushToast(res.message || '订阅套餐已生效', 'success');
        await refreshTurboPcbStatus();
      } else {
        pushToast(res.error || '订阅切换失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '订阅操作失败', 'error');
    } finally {
      setBusy('');
    }
  };

  const handleRecharge = async (e: React.FormEvent) => {
    e.preventDefault();
    const amt = Number(rechargeAmt);
    if (!Number.isFinite(amt) || amt <= 0) {
      pushToast('请输入有效的充值金额', 'warn');
      return;
    }
    setBusy('recharge');
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/billing/recharge', {
        method: 'POST',
        body: JSON.stringify({
          amount_cny: amt,
          payment_channel: payChannel,
        }),
      });
      if (res.success) {
        pushToast(res.message || `已充值 ¥${amt}`, 'success');
        await refreshTurboPcbStatus();
      } else {
        pushToast(res.error || '充值失败', 'error');
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '充值失败', 'error');
    } finally {
      setBusy('');
    }
  };

  const handleToggleOverage = async () => {
    if (!sub) return;
    setBusy('overage');
    try {
      await apiFetch('/api/billing/preferences', {
        method: 'POST',
        body: JSON.stringify({ overage_enabled: !sub.overage_enabled }),
      });
      pushToast(!sub.overage_enabled ? '已开启超出周期额度后按量计费' : '已关闭超额计费，用尽周期额度后自动暂停', 'info');
      await refreshTurboPcbStatus();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '更新设置失败', 'error');
    } finally {
      setBusy('');
    }
  };

  const usagePct = sub?.usage_percent ?? 0;
  const barColor =
    sub?.alert_level === 'overage'
      ? 'bg-rose-500'
      : sub?.alert_level === 'warn_95'
        ? 'bg-amber-500'
        : 'bg-sky-500';

  return (
    <div className="max-w-6xl mx-auto p-5 sm:p-6 space-y-6">
      {/* Header */}
      <section className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] px-5 py-4 flex items-center justify-between gap-4">
        <div className="flex items-center gap-2.5">
          <h1 className="text-lg font-bold tracking-tight text-[var(--ink-primary)]">订阅与额度</h1>
          <span
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold ${
              sub?.plan_tier === 'pro'
                ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                : 'bg-[var(--brand-soft)] text-[var(--brand-ink)]'
            }`}
          >
            {sub?.plan_tier === 'pro' ? <Crown className="w-3 h-3" aria-hidden="true" /> : <Zap className="w-3 h-3" aria-hidden="true" />}
            {sub?.plan_tier === 'pro' ? '专业版' : '标准版'}
          </span>
        </div>

        <button
          type="button"
          onClick={() => void refreshTurboPcbStatus()}
          className="inline-flex items-center gap-1.5 px-3 h-8 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-xs font-medium text-[var(--ink-primary)] cursor-pointer"
        >
          <RefreshCw className="w-3.5 h-3.5" aria-hidden="true" />
          刷新
        </button>
      </section>

      {/* Token Metering & Wallet Cards */}
      <section className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2 rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-5 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-bold text-[var(--ink-primary)]">Token 用量</h2>
                {(sub?.bonus_tokens ?? 0) > 0 && (
                  <span className="px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 text-[10px] font-mono-code font-semibold">
                    额外配额 +{sub?.bonus_tokens_display}
                  </span>
                )}
              </div>
              <p className="text-[11px] text-[var(--ink-muted)] mt-0.5 font-mono-code">
                {sub?.cycle_start?.slice(0, 10) || '--'} ~ {sub?.cycle_end?.slice(0, 10) || '--'}
              </p>
            </div>
            <span className="font-mono-code text-xs font-bold text-[var(--ink-primary)]">
              {sub?.used_tokens_display || '0'} / {sub?.included_tokens_display || '1.000B'}
            </span>
          </div>

          <div className="w-full h-2.5 rounded-full bg-[var(--surface-subtle)] overflow-hidden">
            <div
              className={`h-full rounded-full transition-all duration-300 ${barColor}`}
              style={{ width: `${Math.max(1.5, Math.min(100, usagePct))}%` }}
            />
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
            <div className="rounded-xl bg-[var(--surface-canvas)] border border-[var(--border-hairline)] p-3">
              <div className="text-[11px] text-[var(--ink-muted)]">已用等效</div>
              <div className="font-mono-code font-bold text-sm text-[var(--ink-primary)] mt-1">
                {sub?.used_tokens_display || '0'}
              </div>
            </div>
            <div className="rounded-xl bg-[var(--surface-canvas)] border border-[var(--border-hairline)] p-3">
              <div className="text-[11px] text-[var(--ink-muted)]">剩余额度</div>
              <div className="font-mono-code font-bold text-sm text-emerald-600 dark:text-emerald-400 mt-1">
                {sub?.remaining_included_display || '1.000B'}
              </div>
            </div>
            <div className="rounded-xl bg-[var(--surface-canvas)] border border-[var(--border-hairline)] p-3">
              <div className="text-[11px] text-[var(--ink-muted)]">超额消耗</div>
              <div className="font-mono-code font-bold text-sm text-amber-600 dark:text-amber-400 mt-1">
                {sub?.overage_tokens_display || '0'}
              </div>
            </div>
            <div className="rounded-xl bg-[var(--surface-canvas)] border border-[var(--border-hairline)] p-3">
              <div className="text-[11px] text-[var(--ink-muted)]">超额计费</div>
              <button
                type="button"
                disabled={busy === 'overage'}
                onClick={() => void handleToggleOverage()}
                className={`mt-1 inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-semibold cursor-pointer ${
                  sub?.overage_enabled
                    ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                    : 'bg-slate-500/15 text-[var(--ink-muted)]'
                }`}
              >
                {sub?.overage_enabled ? '已开启' : '已关闭'}
              </button>
            </div>
          </div>

          {sub?.alert_level === 'overage' && (
            <div role="alert" className="flex items-start gap-2 p-3 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-700 dark:text-amber-300">
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
              <span>已超出套餐额度，当前从钱包按量扣费。</span>
            </div>
          )}
        </div>

        {/* Wallet Recharge Card */}
        <form
          onSubmit={handleRecharge}
          className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-5 flex flex-col justify-between space-y-4"
        >
          <div className="space-y-2">
            <span className="text-xs font-semibold text-[var(--ink-secondary)] flex items-center gap-1.5">
              <Wallet className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
              账户余额
            </span>
            <div className="text-2xl font-bold font-mono-code text-[var(--ink-primary)]">
              ¥ {(sub?.wallet_balance_cny ?? 0).toFixed(2)}
            </div>
            <div className="flex flex-wrap gap-1.5 pt-1">
              {RECHARGE_PRESETS.map((amt) => (
                <button
                  key={amt}
                  type="button"
                  onClick={() => setRechargeAmt(String(amt))}
                  className={`px-2.5 py-1 rounded-lg text-xs font-mono-code border cursor-pointer ${
                    rechargeAmt === String(amt)
                      ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold'
                      : 'border-[var(--border-hairline)] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)]'
                  }`}
                >
                  ¥{amt}
                </button>
              ))}
            </div>
          </div>

          <div className="space-y-2.5">
            <div>
              <label htmlFor="wallet-recharge-amount" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                充值金额 (CNY)
              </label>
              <input
                id="wallet-recharge-amount"
                name="recharge_amount"
                type="number"
                inputMode="decimal"
                min={1}
                max={100000}
                step="1"
                required
                value={rechargeAmt}
                onChange={(e) => setRechargeAmt(e.target.value)}
                className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs font-mono-code text-[var(--ink-primary)]"
              />
            </div>
            <div>
              <label htmlFor="billing-pay-channel" className="block text-[11px] font-medium text-[var(--ink-muted)] mb-1">
                支付方式
              </label>
              <select
                id="billing-pay-channel"
                value={payChannel}
                onChange={(e) => setPayChannel(e.target.value as 'wechat_pay' | 'alipay' | 'stripe')}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              >
                <option value="wechat_pay">微信支付</option>
                <option value="alipay">支付宝</option>
                <option value="stripe">Stripe</option>
              </select>
            </div>
            <button
              type="submit"
              disabled={busy === 'recharge'}
              className="w-full h-9 rounded-xl bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-semibold flex items-center justify-center gap-1.5 disabled:opacity-60 cursor-pointer"
            >
              {busy === 'recharge' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <CreditCard className="w-3.5 h-3.5" />}
              立即充值
            </button>
          </div>
        </form>
      </section>

      {/* Plan Comparison */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-bold text-[var(--ink-primary)]">订阅方案</h2>
          <div className="inline-flex rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setBillingCycle('monthly')}
              className={`px-3 py-1 rounded-md cursor-pointer ${
                billingCycle === 'monthly' ? 'bg-[var(--brand-primary)] text-white font-semibold' : 'text-[var(--ink-secondary)]'
              }`}
            >
              按月
            </button>
            <button
              type="button"
              onClick={() => setBillingCycle('yearly')}
              className={`px-3 py-1 rounded-md cursor-pointer ${
                billingCycle === 'yearly' ? 'bg-[var(--brand-primary)] text-white font-semibold' : 'text-[var(--ink-secondary)]'
              }`}
            >
              按年
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {plans.map((plan) => {
            const isCurrent = sub?.plan_tier === plan.tier;
            const isPro = plan.tier === 'pro';
            const price = billingCycle === 'yearly' ? plan.yearly_price_cny : plan.monthly_price_cny;
            return (
              <div
                key={plan.tier}
                className={`rounded-2xl border p-5 flex flex-col justify-between space-y-4 ${
                  isPro
                    ? 'border-amber-500/45 bg-gradient-to-br from-[var(--surface-panel)] to-amber-500/5'
                    : 'border-[var(--border-hairline)] bg-[var(--surface-panel)]'
                }`}
              >
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      {isPro ? (
                        <Crown className="w-4 h-4 text-amber-500" aria-hidden="true" />
                      ) : (
                        <Zap className="w-4 h-4 text-sky-500" aria-hidden="true" />
                      )}
                      <h3 className="text-base font-bold text-[var(--ink-primary)]">{plan.name}</h3>
                    </div>
                    {isCurrent && (
                      <span className="px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 text-[11px] font-semibold">
                        当前方案
                      </span>
                    )}
                  </div>
                  <div className="flex items-baseline gap-1.5">
                    <span className="text-2xl font-bold font-mono-code text-[var(--ink-primary)]">¥{price}</span>
                    <span className="text-xs text-[var(--ink-muted)]">/ {billingCycle === 'yearly' ? '年' : '月'}</span>
                  </div>
                  <div className="flex flex-wrap gap-2 text-[11px]">
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[var(--surface-canvas)] border border-[var(--border-hairline)]">
                      <Layers className="w-3 h-3 text-sky-500" aria-hidden="true" /> ≤ {plan.max_layers} 层
                    </span>
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[var(--surface-canvas)] border border-[var(--border-hairline)]">
                      <Factory className="w-3 h-3 text-emerald-500" aria-hidden="true" /> 打板 {plan.free_fab_quota_monthly} 次/月
                    </span>
                  </div>
                  <ul className="space-y-1.5 pt-1 text-xs text-[var(--ink-secondary)]">
                    {plan.highlights.map((h) => (
                      <li key={h} className="flex items-start gap-2">
                        <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0 mt-0.5" aria-hidden="true" />
                        <span>{h}</span>
                      </li>
                    ))}
                  </ul>
                </div>

                <button
                  type="button"
                  disabled={busy === `sub_${plan.tier}`}
                  onClick={() => void handleSubscribe(plan.tier)}
                  className={`w-full h-9 rounded-xl text-xs font-semibold flex items-center justify-center gap-1.5 cursor-pointer transition ${
                    isCurrent
                      ? 'border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)]'
                      : isPro
                        ? 'bg-amber-500 hover:bg-amber-600 text-slate-950'
                        : 'bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white'
                  }`}
                >
                  {busy === `sub_${plan.tier}` && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                  {isCurrent ? '续费' : isPro ? '升级专业版' : '切换标准版'}
                </button>
              </div>
            );
          })}
        </div>
      </section>

      {/* Accessible Responsive Token Ledger & Transaction Tables */}
      <section className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 space-y-2">
          <div
            tabIndex={0}
            role="region"
            aria-labelledby="token-ledger-caption"
            className="overflow-auto max-h-72 rounded-lg border border-[var(--border-hairline)]"
          >
            <table className="w-full text-left text-xs border-separate border-spacing-0">
              <caption
                id="token-ledger-caption"
                className="text-left text-xs font-bold text-[var(--ink-primary)] px-3 py-2 bg-[var(--surface-panel)]"
              >
                Token 明细
              </caption>
              <thead className="sticky top-0 z-10 bg-[var(--surface-subtle)] text-[11px] text-[var(--ink-muted)]">
                <tr>
                  <th scope="col" className="px-3 py-2 font-semibold border-b border-[var(--border-hairline)]">引擎</th>
                  <th scope="col" className="px-3 py-2 font-semibold border-b border-[var(--border-hairline)]">倍率</th>
                  <th scope="col" className="px-3 py-2 font-semibold border-b border-[var(--border-hairline)] text-right">等效 Token</th>
                  <th scope="col" className="px-3 py-2 font-semibold border-b border-[var(--border-hairline)] text-right">费用</th>
                </tr>
              </thead>
              <tbody>
                {recentUsage.length === 0 ? (
                  <tr>
                    <td colSpan={4} className="px-3 py-6 text-center text-[var(--ink-muted)]">
                      暂无记录
                    </td>
                  </tr>
                ) : (
                  recentUsage.map((row) => (
                    <tr key={row.id} className="hover:bg-[var(--surface-subtle)]/50">
                      <th scope="row" className="px-3 py-2 font-mono-code font-medium text-[var(--ink-primary)] border-b border-[var(--border-hairline)] whitespace-nowrap">
                        {row.model_name}
                      </th>
                      <td className="px-3 py-2 font-mono-code text-[var(--ink-secondary)] border-b border-[var(--border-hairline)] whitespace-nowrap">
                        {row.weight_multiplier ?? 1}x
                      </td>
                      <td className="px-3 py-2 font-mono-code text-right text-[var(--ink-primary)] border-b border-[var(--border-hairline)] whitespace-nowrap">
                        {(row.weighted_tokens ?? row.total_tokens).toLocaleString()}
                      </td>
                      <td className="px-3 py-2 font-mono-code text-right border-b border-[var(--border-hairline)] whitespace-nowrap">
                        {row.overage_cost_cny > 0 ? `¥${row.overage_cost_cny.toFixed(4)}` : '¥0'}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 space-y-2">
          <div
            tabIndex={0}
            role="region"
            aria-labelledby="billing-tx-caption"
            className="overflow-auto max-h-72 rounded-lg border border-[var(--border-hairline)]"
          >
            <table className="w-full text-left text-xs border-separate border-spacing-0">
              <caption
                id="billing-tx-caption"
                className="text-left text-xs font-bold text-[var(--ink-primary)] px-3 py-2 bg-[var(--surface-panel)]"
              >
                资金流水
              </caption>
              <thead className="sticky top-0 z-10 bg-[var(--surface-subtle)] text-[11px] text-[var(--ink-muted)]">
                <tr>
                  <th scope="col" className="px-3 py-2 font-semibold border-b border-[var(--border-hairline)]">单号</th>
                  <th scope="col" className="px-3 py-2 font-semibold border-b border-[var(--border-hairline)]">说明</th>
                  <th scope="col" className="px-3 py-2 font-semibold border-b border-[var(--border-hairline)] text-right">金额</th>
                </tr>
              </thead>
              <tbody>
                {recentTx.length === 0 ? (
                  <tr>
                    <td colSpan={3} className="px-3 py-6 text-center text-[var(--ink-muted)]">
                      暂无记录
                    </td>
                  </tr>
                ) : (
                  recentTx.map((tx) => (
                    <tr key={tx.id} className="hover:bg-[var(--surface-subtle)]/50">
                      <th scope="row" className="px-3 py-2 font-mono-code font-medium text-[var(--ink-primary)] border-b border-[var(--border-hairline)] whitespace-nowrap">
                        {tx.id}
                      </th>
                      <td className="px-3 py-2 text-[var(--ink-secondary)] border-b border-[var(--border-hairline)]">
                        {tx.note}
                      </td>
                      <td className="px-3 py-2 font-mono-code text-right font-semibold border-b border-[var(--border-hairline)] whitespace-nowrap">
                        {tx.amount_cny >= 0 ? `+¥${tx.amount_cny.toFixed(2)}` : `-¥${Math.abs(tx.amount_cny).toFixed(2)}`}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </section>
    </div>
  );
}
