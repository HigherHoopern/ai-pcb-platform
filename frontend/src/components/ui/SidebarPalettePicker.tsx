import { useEffect, useId, useRef, useState } from 'react';
import { Check, ChevronUp, Palette } from 'lucide-react';
import { getPaletteMeta, PaletteId, THEME_PALETTES } from '@/lib/themePalettes';

interface SidebarPalettePickerProps {
  palette: PaletteId;
  onSelect: (id: PaletteId) => void;
  collapsed?: boolean;
}

function positionFallbackPopover(trigger: HTMLElement, panel: HTMLElement, placement: 'above' | 'side') {
  if (typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('position-area: block-start')) {
    panel.removeAttribute('data-fallback-pos');
    panel.style.left = '';
    panel.style.top = '';
    return;
  }
  const rect = trigger.getBoundingClientRect();
  const pw = panel.offsetWidth || 244;
  const ph = panel.offsetHeight || 280;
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

export function SidebarPalettePicker({ palette, onSelect, collapsed = false }: SidebarPalettePickerProps) {
  const reactId = useId().replace(/:/g, '');
  const popoverId = `palette-popover-${reactId}`;
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [isOpen, setIsOpen] = useState(false);

  const current = getPaletteMeta(palette);
  const placement: 'above' | 'side' = collapsed ? 'side' : 'above';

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

  const handleChoose = (id: PaletteId) => {
    onSelect(id);
    const panel = panelRef.current as (HTMLDivElement & { hidePopover?: () => void }) | null;
    try {
      panel?.hidePopover?.();
    } catch {
      // Ignore if already closed
    }
  };

  const darkPalettes = THEME_PALETTES.filter((p) => p.polarity === 'dark');
  const lightPalettes = THEME_PALETTES.filter((p) => p.polarity === 'light');

  const renderList = (list: typeof THEME_PALETTES) => (
    <div className="space-y-0.5">
      {list.map((item) => {
        const active = item.id === palette;
        return (
          <button
            key={item.id}
            type="button"
            aria-pressed={active}
            onClick={() => handleChoose(item.id)}
            className={`w-full flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg text-left transition cursor-pointer ${
              active
                ? 'bg-[var(--brand-soft)] text-[var(--brand-ink)]'
                : 'text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)]'
            }`}
          >
            <span className="flex items-center gap-2 min-w-0">
              <span className="inline-flex items-center -space-x-1 shrink-0" aria-hidden="true">
                {item.swatches.map((hex, idx) => (
                  <span
                    key={idx}
                    className="palette-swatch w-3.5 h-3.5 rounded-full border border-black/25 dark:border-white/25 shadow-2xs"
                    style={{ backgroundColor: hex }}
                  />
                ))}
              </span>
              <span className="text-xs font-medium leading-tight truncate">{item.name}</span>
            </span>
            {active ? (
              <Check className="w-3.5 h-3.5 shrink-0 text-[var(--brand-ink)]" aria-hidden="true" />
            ) : (
              <span className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
            )}
          </button>
        );
      })}
    </div>
  );

  return (
    <div className="w-full">
      <button
        ref={triggerRef}
        type="button"
        aria-expanded={isOpen}
        aria-label={current.name}
        title={collapsed ? current.name : undefined}
        popoverTarget={popoverId}
        className={`w-full flex items-center ${
          collapsed ? 'justify-center px-0 py-2' : 'justify-between gap-2 px-2.5 py-1.5'
        } rounded-lg border border-transparent text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] transition cursor-pointer ${
          isOpen ? 'bg-[var(--surface-subtle)] border-[var(--border-hairline)] text-[var(--ink-primary)]' : ''
        }`}
      >
        {collapsed ? (
          <span className="relative flex items-center justify-center">
            <Palette className="w-4 h-4 shrink-0" aria-hidden="true" />
            <span
              className="palette-swatch absolute -bottom-0.5 -right-1 w-2.5 h-2.5 rounded-full border border-[var(--surface-panel)]"
              style={{ backgroundColor: current.swatches[2] }}
              aria-hidden="true"
            />
          </span>
        ) : (
          <>
            <span className="flex items-center gap-2 min-w-0">
              <Palette className="w-3.5 h-3.5 shrink-0 text-[var(--ink-muted)]" aria-hidden="true" />
              <span className="text-xs font-medium text-[var(--ink-primary)] truncate">
                {current.name}
              </span>
            </span>
            <span className="flex items-center gap-1.5 shrink-0">
              <span className="inline-flex items-center -space-x-1" aria-hidden="true">
                {current.swatches.map((hex, idx) => (
                  <span
                    key={idx}
                    className="palette-swatch w-3 h-3 rounded-full border border-black/25 dark:border-white/25"
                    style={{ backgroundColor: hex }}
                  />
                ))}
              </span>
              <ChevronUp
                className={`w-3.5 h-3.5 text-[var(--ink-muted)] transition-transform ${isOpen ? 'rotate-180' : ''}`}
                aria-hidden="true"
              />
            </span>
          </>
        )}
      </button>

      <div
        ref={panelRef}
        id={popoverId}
        data-placement={placement}
        popover="auto"
        className="sidebar-popover-panel space-y-1"
      >
        {renderList(darkPalettes)}
        <div className="border-t border-[var(--border-hairline)] my-1" />
        {renderList(lightPalettes)}
      </div>
    </div>
  );
}
