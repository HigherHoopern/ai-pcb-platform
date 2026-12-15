import { useState, type MouseEventHandler, type ReactNode } from 'react';
import { AlertTriangle, CheckCircle2, CircuitBoard, Crown, Eye, EyeOff, Loader2, Save, Zap } from 'lucide-react';
import type { PlanTier } from '@/types/api';

export const modelLabelClass = 'block text-[11px] font-medium text-[var(--ink-muted)]';
export const modelInputClass = 'w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[var(--ink-primary)]';
export const modelSelectClass = 'w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[var(--ink-primary)]';
export type ConnectionResult = { ok: boolean; text: string };

const tiers = {
  standard: { title: '标准版模型', icon: Zap, color: 'text-sky-500' },
  pro: { title: '专业版模型', icon: Crown, color: 'text-amber-500' },
  custom: { title: '定制版模型', icon: CircuitBoard, color: 'text-[var(--brand-primary)]' },
};

export function TierModelCard({ tier, updatedAt, children }: {
  tier: PlanTier | 'custom'; updatedAt?: string; children: ReactNode;
}) {
  const { title, icon: Icon, color } = tiers[tier];
  const titleId = `tm-${tier}-title`;
  return (
    <section aria-labelledby={titleId} className={`min-w-0 rounded-2xl border p-5 space-y-4 ${tier === 'pro'
      ? 'border-amber-500/40 bg-gradient-to-br from-[var(--surface-panel)] to-amber-500/5'
      : 'border-[var(--border-hairline)] bg-[var(--surface-panel)]'}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id={titleId} className="flex items-center gap-2 text-sm font-bold text-[var(--ink-primary)]">
          <Icon className={`w-4 h-4 ${color}`} aria-hidden="true" />{title}
        </h2>
        {updatedAt && <span className="text-[10px] font-mono-code text-[var(--ink-muted)]">{updatedAt.slice(0, 16).replace('T', ' ')}</span>}
      </div>
      {children}
    </section>
  );
}

export function ModelKeyField({ id, value, placeholder, hint, onChange }: {
  id: string; value: string; placeholder: string; hint?: string; onChange: (value: string) => void;
}) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="sm:col-span-2 min-w-0 space-y-1">
      <div className="flex flex-wrap items-center justify-between gap-1">
        <label htmlFor={id} className={modelLabelClass}>API Key</label>
        {hint && <span id={id + '-hint'} className="text-[10px] font-medium text-emerald-600 dark:text-emerald-400">{hint}</span>}
      </div>
      <div className="relative flex items-center">
        <input id={id} name="api_key" type={visible ? 'text' : 'password'} spellCheck={false}
          autoComplete="new-password" aria-describedby={hint ? id + '-hint' : undefined}
          placeholder={placeholder} value={value} onChange={e => onChange(e.target.value)}
          className="w-full h-9 pl-3 pr-9 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[var(--ink-primary)]" />
        <button type="button" onClick={() => setVisible(!visible)} aria-pressed={visible}
          aria-label={visible ? '隐藏密钥' : '显示密钥'}
          className="absolute right-2 p-1 text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer">
          {visible ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
        </button>
      </div>
    </div>
  );
}

interface ActionsProps {
  result: ConnectionResult | null;
  saving: boolean;
  testing: boolean;
  testLabel?: string;
  onTest: MouseEventHandler<HTMLButtonElement>;
  onSave?: () => void;
}

export function TierModelActions({ result, saving, testing, testLabel = '测试 API 连接', onTest, onSave }: ActionsProps) {
  return (
    <>
      <div role="status" aria-live="polite" className="empty:sr-only">
        {result && (
          <div className={`px-3 py-2 rounded-lg text-[11px] flex items-start gap-1.5 border ${result.ok
            ? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-500/30'
            : 'bg-rose-500/10 text-rose-600 dark:text-rose-400 border-rose-500/30'}`}>
            {result.ok ? <CheckCircle2 className="w-3.5 h-3.5 shrink-0" /> : <AlertTriangle className="w-3.5 h-3.5 shrink-0" />}
            <span className="min-w-0 break-words">{result.text}</span>
          </div>
        )}
      </div>
      <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
        <button type="button" disabled={saving || testing} onClick={onTest}
          className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] text-xs font-medium text-[var(--ink-primary)] cursor-pointer disabled:opacity-60">
          {testing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Zap className="w-3.5 h-3.5 text-amber-500" />}
          {testing ? '测试中…' : testLabel}
        </button>
        <button type={onSave ? 'button' : 'submit'} disabled={saving || testing} onClick={onSave}
          className="inline-flex items-center gap-1.5 px-4 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-semibold cursor-pointer disabled:opacity-60">
          {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
          {saving ? '保存中…' : '保存'}
        </button>
      </div>
    </>
  );
}
