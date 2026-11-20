import { Cpu, CheckCircle2, AlertTriangle, Sparkles } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { sanitizeModelDisplay } from '@/lib/format';

export function StatusBar() {
  const detail = useStudioStore((s) => s.activeDetail);
  const preflight = useStudioStore((s) => s.preflight);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);

  const pinCount = detail?.pinout?.length ?? 0;
  const drcErr = (detail?.hardware?.drc?.violations_count ?? 0) + (detail?.hardware?.drc?.unconnected_count ?? 0);
  const unbound = detail?.firmware?.pin_coverage?.unbound ?? 0;
  const mem = detail?.firmware?.memory_usage;
  const mcu = detail?.spec?.mcu?.model || '--';
  const modelName = sanitizeModelDisplay(preflight?.active_llm?.model || preflight?.active_llm?.provider_name);

  return (
    <footer className="h-7 shrink-0 w-full border-t border-[var(--border-hairline)] bg-[var(--surface-panel)] px-3 flex items-center justify-between gap-4 text-[11px] text-[var(--ink-muted)] select-none overflow-hidden">
      <div className="flex items-center gap-3 min-w-0 overflow-hidden">
        <button
          type="button"
          onClick={() => setActiveTab('spec')}
          className="hover:text-[var(--ink-primary)] truncate cursor-pointer"
        >
          引脚定义 ({pinCount})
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
          <span>{drcErr} 项 DRC</span>
        </button>

        {unbound > 0 && (
          <button
            type="button"
            onClick={() => setActiveTab('firmware')}
            className="hidden sm:inline-flex items-center gap-1 text-amber-600 dark:text-amber-400 shrink-0 cursor-pointer"
          >
            <AlertTriangle className="w-3 h-3" aria-hidden="true" />
            <span>{unbound} 个引脚待写驱动</span>
          </button>
        )}

        {mem && mem.flash_pct !== undefined && (
          <span className="hidden md:inline font-mono-code truncate">
            Flash {mem.flash_pct}% · RAM {mem.ram_pct ?? 0}%
          </span>
        )}
      </div>

      <div className="flex items-center gap-3 shrink-0">
        <button
          type="button"
          onClick={() => setActiveTab('spec')}
          className="inline-flex items-center gap-1 font-mono-code hover:text-[var(--ink-primary)] cursor-pointer"
        >
          <Cpu className="w-3 h-3 text-[var(--brand-primary)]" aria-hidden="true" />
          <span className="truncate max-w-[140px]">{mcu}</span>
        </button>
        <button
          type="button"
          onClick={() => setActiveTab('settings')}
          className="hidden sm:inline-flex items-center gap-1 hover:text-[var(--ink-primary)] cursor-pointer"
        >
          <Sparkles className="w-3 h-3 text-[var(--brand-primary)]" aria-hidden="true" />
          <span className="truncate max-w-[150px]">{modelName}</span>
        </button>
      </div>
    </footer>
  );
}
