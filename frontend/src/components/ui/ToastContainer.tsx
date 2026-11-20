import { CheckCircle2, AlertTriangle, XCircle, Info, X } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';

export function ToastContainer() {
  const toasts = useStudioStore((s) => s.toasts);
  const dismissToast = useStudioStore((s) => s.dismissToast);

  return (
    <div
      role="status"
      aria-live="polite"
      className="fixed bottom-9 right-4 z-50 flex flex-col gap-2 max-w-sm pointer-events-none"
    >
      {toasts.map((t) => {
        const icon =
          t.tone === 'success' ? (
            <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0" aria-hidden="true" />
          ) : t.tone === 'warn' ? (
            <AlertTriangle className="w-4 h-4 text-amber-500 shrink-0" aria-hidden="true" />
          ) : t.tone === 'error' ? (
            <XCircle className="w-4 h-4 text-rose-500 shrink-0" aria-hidden="true" />
          ) : (
            <Info className="w-4 h-4 text-[var(--brand-primary)] shrink-0" aria-hidden="true" />
          );

        return (
          <div
            key={t.id}
            className="pointer-events-auto flex items-start gap-2.5 px-3.5 py-2.5 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)] shadow-lg text-xs"
          >
            <span className="mt-0.5">{icon}</span>
            <span className="flex-1 leading-relaxed">{t.text}</span>
            <button
              type="button"
              onClick={() => dismissToast(t.id)}
              aria-label="关闭提示"
              className="text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer shrink-0"
            >
              <X className="w-3.5 h-3.5" aria-hidden="true" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
