import { Layers, CheckCircle2, AlertTriangle, Factory, Crown, Zap } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';

export function StatusBar() {
  const user = useStudioStore((s) => s.user);
  const detail = useStudioStore((s) => s.activeDetail);
  const billingOverview = useStudioStore((s) => s.billingOverview);
  const tianboQuota = useStudioStore((s) => s.tianboQuota);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);

  const layers = detail?.spec?.mechanical?.layers ?? 2;
  const drcErr = (detail?.hardware?.drc?.violations_count ?? 0) + (detail?.hardware?.drc?.unconnected_count ?? 0);
  const sub = billingOverview?.subscription;
  const isPro = (sub?.plan_tier || user?.plan_tier) === 'pro';
  const fabRem = tianboQuota?.remaining_count ?? 5;
  const fabLim = tianboQuota?.monthly_limit ?? 5;

  return (
    <footer className="h-7 shrink-0 w-full border-t border-[var(--border-hairline)] bg-[var(--surface-panel)] px-3 flex items-center justify-between gap-4 text-[11px] text-[var(--ink-muted)] select-none overflow-hidden">
      <div className="flex items-center gap-3 min-w-0">
        <button
          type="button"
          onClick={() => setActiveTab('spec')}
          className="inline-flex items-center gap-1 hover:text-[var(--ink-primary)] cursor-pointer font-mono-code"
        >
          <Layers className="w-3 h-3 text-sky-500" aria-hidden="true" />
          <span>{layers}层</span>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('pcb')}
          className={`inline-flex items-center gap-1 shrink-0 cursor-pointer ${
            drcErr === 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'
          }`}
        >
          {drcErr === 0 ? (
            <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
          ) : (
            <AlertTriangle className="w-3 h-3" aria-hidden="true" />
          )}
          <span>{drcErr} DRC</span>
        </button>
      </div>

      <div className="flex items-center gap-3 shrink-0">
        <button
          type="button"
          onClick={() => setActiveTab('fab')}
          className="hidden sm:inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400 hover:underline cursor-pointer"
        >
          <Factory className="w-3 h-3" aria-hidden="true" />
          <span>打板 {fabRem}/{fabLim}</span>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('billing')}
          className="inline-flex items-center gap-1 hover:text-[var(--ink-primary)] cursor-pointer font-mono-code"
        >
          {isPro ? (
            <Crown className="w-3 h-3 text-amber-500" aria-hidden="true" />
          ) : (
            <Zap className="w-3 h-3 text-sky-500" aria-hidden="true" />
          )}
          <span>
            {sub ? `${sub.used_tokens_display}/${sub.included_tokens_display}` : '0/1.000B'}
          </span>
        </button>
      </div>
    </footer>
  );
}
