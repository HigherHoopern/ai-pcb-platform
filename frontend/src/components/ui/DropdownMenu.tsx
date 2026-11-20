import React, { useEffect, useRef, useState } from 'react';
import { ChevronDown } from 'lucide-react';

export interface DropdownMenuItem {
  id: string;
  label: string;
  desc?: string;
  icon?: React.ReactNode;
  disabled?: boolean;
  tone?: 'default' | 'danger' | 'primary';
  onClick: () => void;
}

interface DropdownMenuProps {
  label: string;
  icon?: React.ReactNode;
  items: DropdownMenuItem[];
  align?: 'left' | 'right';
  buttonClassName?: string;
}

export function DropdownMenu({
  label,
  icon,
  items,
  align = 'right',
  buttonClassName = '',
}: DropdownMenuProps) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDocDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDocDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDocDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  return (
    <div ref={wrapRef} className="relative inline-block">
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className={
          buttonClassName ||
          'inline-flex items-center gap-1 sm:gap-1.5 px-2 sm:px-2.5 h-8 rounded-lg text-xs font-medium border border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)] transition cursor-pointer whitespace-nowrap'
        }
      >
        {icon}
        <span className="max-w-[56px] sm:max-w-[140px] truncate">{label}</span>
        <ChevronDown className={`w-3.5 h-3.5 opacity-70 shrink-0 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
      </button>

      {open && (
        <div
          role="menu"
          className={`absolute z-40 mt-1.5 min-w-[216px] rounded-xl border border-[var(--border-strong)] bg-[var(--surface-panel)] shadow-xl p-1.5 space-y-0.5 ${
            align === 'right' ? 'right-0' : 'left-0'
          }`}
        >
          {items.map((item) => (
            <button
              key={item.id}
              type="button"
              role="menuitem"
              disabled={item.disabled}
              onClick={() => {
                setOpen(false);
                item.onClick();
              }}
              className={`w-full text-left px-2.5 py-2 rounded-lg flex items-start gap-2.5 transition cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed ${
                item.tone === 'danger'
                  ? 'text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40'
                  : item.tone === 'primary'
                    ? 'text-[var(--brand-ink)] hover:bg-[var(--brand-soft)]'
                    : 'text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)]'
              }`}
            >
              {item.icon && <span className="mt-0.5 shrink-0 opacity-85">{item.icon}</span>}
              <span className="min-w-0">
                <span className="block text-xs font-medium leading-tight">{item.label}</span>
                {item.desc && (
                  <span className="block text-[11px] text-[var(--ink-muted)] mt-0.5 leading-snug">
                    {item.desc}
                  </span>
                )}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
