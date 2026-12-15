import React, { useEffect, useId, useRef, useState } from 'react';
import { ChevronsUpDown } from 'lucide-react';

export interface SidebarUserAction {
  id: string;
  label: string;
  icon?: React.ReactNode;
  tone?: 'default' | 'danger' | 'primary';
  href?: string;
  target?: string;
  onClick?: () => void;
}

interface SidebarUserFooterProps {
  displayName: string;
  username?: string;
  subtitle?: string;
  badgeText?: string;
  collapsed?: boolean;
  actions: SidebarUserAction[];
}

function positionFallbackPopover(trigger: HTMLElement, panel: HTMLElement, placement: 'above' | 'side') {
  if (typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('position-area: block-start')) {
    panel.removeAttribute('data-fallback-pos');
    panel.style.left = '';
    panel.style.top = '';
    return;
  }
  const rect = trigger.getBoundingClientRect();
  const pw = panel.offsetWidth || 228;
  const ph = panel.offsetHeight || 190;
  const margin = 8;

  let left = placement === 'side' ? rect.right + margin : rect.left;
  let top = placement === 'side' ? rect.bottom - ph : rect.top - ph - margin;

  if (left + pw > window.innerWidth - margin) {
    left = Math.max(margin, window.innerWidth - pw - margin);
  }
  if (top < margin) {
    top = placement === 'side' ? margin : Math.min(window.innerHeight - ph - margin, rect.bottom + margin);
  }
  panel.setAttribute('data-fallback-pos', 'true');
  panel.style.left = `${Math.round(left)}px`;
  panel.style.top = `${Math.round(top)}px`;
}

export function SidebarUserFooter({
  displayName,
  username,
  subtitle,
  badgeText,
  collapsed = false,
  actions,
}: SidebarUserFooterProps) {
  const reactId = useId().replace(/:/g, '');
  const popoverId = `user-popover-${reactId}`;
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [isOpen, setIsOpen] = useState(false);

  const placement: 'above' | 'side' = collapsed ? 'side' : 'above';
  const safeName = (displayName || username || '账号').trim();
  const avatarLetter = safeName.slice(0, 1).toUpperCase();

  useEffect(() => {
    const panel = panelRef.current;
    if (!panel) return;
    const onToggle = (e: Event) => {
      const te = e as ToggleEvent;
      const openNow = te.newState === 'open';
      setIsOpen(openNow);
      if (openNow && triggerRef.current) {
        positionFallbackPopover(triggerRef.current, panel, placement);
      }
    };
    panel.addEventListener('toggle', onToggle);
    return () => panel.removeEventListener('toggle', onToggle);
  }, [placement]);

  const closePopover = () => {
    const panel = panelRef.current as (HTMLDivElement & { hidePopover?: () => void }) | null;
    try {
      panel?.hidePopover?.();
    } catch {
      // Ignore
    }
  };

  return (
    <div className="w-full">
      <button
        ref={triggerRef}
        type="button"
        aria-expanded={isOpen}
        aria-label={`当前账号：${safeName}`}
        title={collapsed ? `${safeName}${subtitle ? ` · ${subtitle}` : ''}` : undefined}
        popoverTarget={popoverId}
        className={`w-full flex items-center ${
          collapsed ? 'justify-center px-0 py-1.5' : 'justify-between gap-2 px-2 py-1.5'
        } rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)]/70 hover:bg-[var(--surface-subtle)] hover:border-[var(--border-strong)] transition cursor-pointer ${
          isOpen ? 'bg-[var(--surface-subtle)] border-[var(--border-strong)]' : ''
        }`}
      >
        <span className="flex items-center gap-2 min-w-0">
          <span
            className="w-7 h-7 rounded-lg bg-[var(--brand-primary)] text-[var(--brand-on-primary)] font-bold text-xs flex items-center justify-center shrink-0 select-none"
            aria-hidden="true"
          >
            {avatarLetter}
          </span>
          {!collapsed && (
            <span className="min-w-0 text-left">
              <span className="flex items-center gap-1.5 min-w-0">
                <span className="text-xs font-semibold text-[var(--ink-primary)] truncate leading-tight">
                  {safeName}
                </span>
                {badgeText && (
                  <span className="px-1.5 py-0.2 rounded text-[10px] font-semibold bg-[var(--brand-soft)] text-[var(--brand-ink)] shrink-0 leading-tight">
                    {badgeText}
                  </span>
                )}
              </span>
              {(subtitle || username) && (
                <span className="block text-[10px] text-[var(--ink-muted)] truncate leading-tight mt-0.5 font-mono-code">
                  {subtitle || `@${username}`}
                </span>
              )}
            </span>
          )}
        </span>
        {!collapsed && (
          <ChevronsUpDown className="w-3.5 h-3.5 text-[var(--ink-muted)] shrink-0" aria-hidden="true" />
        )}
      </button>

      <div
        ref={panelRef}
        id={popoverId}
        data-placement={placement}
        popover="auto"
        className="sidebar-popover-panel space-y-1"
      >
        <div className="px-2.5 py-2 border-b border-[var(--border-hairline)]">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-bold text-[var(--ink-primary)] truncate">{safeName}</span>
            {badgeText && (
              <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-[var(--brand-soft)] text-[var(--brand-ink)] shrink-0">
                {badgeText}
              </span>
            )}
          </div>
          {username && (
            <div className="text-[11px] font-mono-code text-[var(--ink-muted)] mt-0.5 truncate">
              @{username}
            </div>
          )}
        </div>

        <div className="space-y-0.5">
          {actions.map((act) => {
            const cls = `w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-xs font-medium transition cursor-pointer ${
              act.tone === 'danger'
                ? 'text-[var(--status-err-ink)] hover:bg-[var(--status-err-bg)]'
                : act.tone === 'primary'
                  ? 'text-[var(--brand-ink)] hover:bg-[var(--brand-soft)]'
                  : 'text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)]'
            }`;

            if (act.href) {
              return (
                <a
                  key={act.id}
                  href={act.href}
                  target={act.target}
                  rel={act.target === '_blank' ? 'noreferrer' : undefined}
                  onClick={closePopover}
                  className={cls}
                >
                  {act.icon && <span className="shrink-0 opacity-90">{act.icon}</span>}
                  <span className="truncate">{act.label}</span>
                </a>
              );
            }

            return (
              <button
                key={act.id}
                type="button"
                onClick={() => {
                  closePopover();
                  act.onClick?.();
                }}
                className={cls}
              >
                {act.icon && <span className="shrink-0 opacity-90">{act.icon}</span>}
                <span className="truncate">{act.label}</span>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
