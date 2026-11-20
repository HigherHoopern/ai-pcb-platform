import React, { useEffect, useId, useRef } from 'react';
import { X } from 'lucide-react';

interface ModalDialogProps {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle?: string;
  maxWidthClass?: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
}

/**
 * Native <dialog> modal adhering to modern-web-guidance `dialog`:
 * - Uses showModal() for built-in top-layer, inert background, focus return, and Esc dismiss
 * - No redundant role="dialog" or aria-modal attributes
 * - Includes closedby="any" + pointer-bounds light-dismiss fallback for Safari/older browsers
 */
export function ModalDialog({
  open,
  onClose,
  title,
  subtitle,
  maxWidthClass = 'w-[min(640px,calc(100vw-2rem))]',
  children,
  footer,
}: ModalDialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const pressedOutsideRef = useRef(false);

  useEffect(() => {
    const dlg = ref.current;
    if (!dlg) return;
    if (open && !dlg.open) {
      dlg.showModal();
    } else if (!open && dlg.open) {
      dlg.close();
    }
  }, [open]);

  useEffect(() => {
    const dlg = ref.current;
    if (!dlg) return;
    const handleClose = () => {
      dlg.returnValue = '';
      onClose();
    };
    dlg.addEventListener('close', handleClose);
    return () => dlg.removeEventListener('close', handleClose);
  }, [onClose]);

  const isOutside = (e: React.PointerEvent<HTMLDialogElement>) => {
    const dlg = ref.current;
    if (!dlg) return false;
    const r = dlg.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };

  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      {...({ closedby: 'any' } as Record<string, string>)}
      className={`vulcan-dialog ${maxWidthClass}`}
      onPointerDown={(e) => {
        if (!('closedBy' in HTMLDialogElement.prototype)) {
          pressedOutsideRef.current = isOutside(e);
        }
      }}
      onPointerUp={(e) => {
        if (!('closedBy' in HTMLDialogElement.prototype) && pressedOutsideRef.current && isOutside(e)) {
          ref.current?.close();
        }
        pressedOutsideRef.current = false;
      }}
    >
      <div className="flex items-center justify-between gap-3 px-5 py-3.5 border-b border-[var(--border-hairline)] bg-[var(--surface-panel)]">
        <div className="min-w-0">
          <h2 id={titleId} className="text-sm font-semibold text-[var(--ink-primary)] truncate">
            {title}
          </h2>
          {subtitle && (
            <p className="text-xs text-[var(--ink-muted)] mt-0.5 truncate">{subtitle}</p>
          )}
        </div>
        <button
          type="button"
          onClick={() => ref.current?.close()}
          aria-label="关闭窗口"
          className="w-7 h-7 rounded-lg flex items-center justify-center text-[var(--ink-muted)] hover:text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)] transition cursor-pointer shrink-0"
        >
          <X className="w-4 h-4" aria-hidden="true" />
        </button>
      </div>
      <div className="p-5 overflow-y-auto flex-1 bg-[var(--surface-panel)]">
        {children}
      </div>
      {footer && (
        <div className="px-5 py-3 border-t border-[var(--border-hairline)] bg-[var(--surface-subtle)]/60 flex items-center justify-end gap-2">
          {footer}
        </div>
      )}
    </dialog>
  );
}
