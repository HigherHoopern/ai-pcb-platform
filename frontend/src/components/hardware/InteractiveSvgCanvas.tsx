import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  ZoomIn,
  ZoomOut,
  Maximize2,
  RotateCcw,
  Layers,
  Crosshair,
  RefreshCw,
} from 'lucide-react';
import { buildFileUrl, getStoredToken } from '@/lib/apiClient';

interface InteractiveSvgCanvasProps {
  filePath?: string;
  emptyText: string;
  mode: 'pcb' | 'schematic';
  highlightQuery?: string;
  refreshNonce?: number;
  onRefresh?: () => void;
  onSelectToken?: (token: string) => void;
}

export function InteractiveSvgCanvas({
  filePath,
  emptyText,
  mode,
  highlightQuery,
  refreshNonce = 0,
  onRefresh,
  onSelectToken,
}: InteractiveSvgCanvasProps) {
  const [svgMarkup, setSvgMarkup] = useState<string>('');
  const [loading, setLoading] = useState(false);
  const [loadErr, setLoadErr] = useState('');
  const [scale, setScale] = useState(0.94);
  const [offset, setOffset] = useState({ x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const [darkBoardBg, setDarkBoardBg] = useState(mode === 'pcb');
  const [layerToggles, setLayerToggles] = useState({
    topCopper: true,
    bottomCopper: true,
    innerCopper: true,
    silkscreen: true,
    edge: true,
  });
  const [hasInnerLayer, setHasInnerLayer] = useState(false);
  const [hoveredLabel, setHoveredLabel] = useState('');

  const dragStartRef = useRef({ x: 0, y: 0, ox: 0, oy: 0 });
  const viewportRef = useRef<HTMLDivElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);

  const resetView = useCallback(() => {
    setScale(0.94);
    setOffset({ x: 0, y: 0 });
  }, []);

  useEffect(() => {
    if (!filePath) {
      setSvgMarkup('');
      setLoadErr('');
      return;
    }
    let cancelled = false;
    setLoading(true);
    setLoadErr('');
    const url = buildFileUrl(filePath, true);
    const headers: Record<string, string> = {};
    const tok = getStoredToken();
    if (tok) headers['X-Vulcan-Token'] = tok;

    fetch(url, { headers, credentials: 'same-origin' })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.text();
      })
      .then((text) => {
        if (cancelled) return;
        if (text.includes('<svg')) {
          setSvgMarkup(text);
          resetView();
        } else {
          setLoadErr('SVG 文件内容为空或格式无效');
          setSvgMarkup('');
        }
      })
      .catch((err) => {
        if (!cancelled) setLoadErr(err instanceof Error ? err.message : '加载矢量图失败');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [filePath, refreshNonce, resetView]);

  // Apply interactive layer filters & cross-probe highlighting directly inside SVG DOM
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || !svgMarkup) return;
    const svg = stage.querySelector('svg');
    if (!svg) return;

    // Normalize SVG responsive sizing so board fills viewport cleanly instead of tiny 18% thumbnail
    svg.removeAttribute('width');
    svg.removeAttribute('height');
    svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');

    // Layer visibility (handles native layered vector SVGs cleanly + KiCad CLI fallback)
    if (mode === 'schematic') {
      // 隐藏嘉立创原理图 SVG 内嵌背景网格（含合并多页的 pN_gridBg），保证全部图页统一为干净纯色纸底
      svg.querySelectorAll('#gridBg, [id$="_gridBg"]').forEach((el) => {
        (el as SVGElement).style.display = 'none';
      });
      setHasInnerLayer(false);
    } else if (mode === 'pcb') {
      const fCuGroup = svg.querySelector('#f_cu') as SVGElement | null;
      const bCuGroup = svg.querySelector('#b_cu') as SVGElement | null;
      const inCuGroup = svg.querySelector('#in_cu') as SVGElement | null;
      const silkGroup = svg.querySelector('#silkscreen') as SVGElement | null;
      const edgeGroup = svg.querySelector('#edge_cuts') as SVGElement | null;
      const substrateGroup = svg.querySelector('#board_substrate') as SVGElement | null;

      const hasNativeGroups = Boolean(fCuGroup || bCuGroup || silkGroup || edgeGroup);
      setHasInnerLayer(Boolean(inCuGroup && inCuGroup.childNodes.length > 0));

      if (hasNativeGroups) {
        if (fCuGroup) fCuGroup.style.display = layerToggles.topCopper ? '' : 'none';
        if (bCuGroup) bCuGroup.style.display = layerToggles.bottomCopper ? '' : 'none';
        if (inCuGroup) inCuGroup.style.display = layerToggles.innerCopper ? '' : 'none';
        if (silkGroup) silkGroup.style.display = layerToggles.silkscreen ? '' : 'none';
        if (edgeGroup) edgeGroup.style.display = layerToggles.edge ? '' : 'none';
        if (substrateGroup) substrateGroup.style.opacity = layerToggles.edge ? '' : '0.28';
      } else {
        const elements = svg.querySelectorAll('g, path, line, circle, rect, text');
        elements.forEach((el) => {
          const htmlEl = el as SVGElement;
          const id = (htmlEl.getAttribute('id') || '').toLowerCase();
          const cls = (htmlEl.getAttribute('class') || '').toLowerCase();
          const stroke = (htmlEl.getAttribute('stroke') || '').toLowerCase();
          const fill = (htmlEl.getAttribute('fill') || '').toLowerCase();
          const isTop =
            id.includes('f_cu') ||
            id.includes('f.cu') ||
            cls.includes('f-cu') ||
            stroke.includes('#c83434') ||
            stroke.includes('#ef4444') ||
            stroke.includes('#dc2626') ||
            fill.includes('#c83434');
          const isBot =
            id.includes('b_cu') ||
            id.includes('b.cu') ||
            cls.includes('b-cu') ||
            stroke.includes('#3b82f6') ||
            stroke.includes('#2563eb') ||
            stroke.includes('#4d7fc4');
          const isSilk =
            htmlEl.tagName.toLowerCase() === 'text' ||
            id.includes('silks') ||
            stroke.includes('#f2eda1') ||
            stroke.includes('#e2e8f0');
          const isEdge = id.includes('edge') || stroke.includes('#d0d2cd') || stroke.includes('#eab308');

          let visible = true;
          if (isTop && !layerToggles.topCopper) visible = false;
          if (isBot && !layerToggles.bottomCopper) visible = false;
          if (isSilk && !layerToggles.silkscreen) visible = false;
          if (isEdge && !layerToggles.edge) visible = false;
          htmlEl.style.opacity = visible ? '' : '0.04';
        });
      }
    }

    // Cross-probe highlight matching text/reference labels inside SVG
    const q = (highlightQuery || '').trim().toUpperCase();
    svg.querySelectorAll('.cross-probe-highlight').forEach((n) => n.classList.remove('cross-probe-highlight'));
    if (q) {
      svg.querySelectorAll('text, tspan').forEach((tn) => {
        const txt = (tn.textContent || '').trim().toUpperCase();
        if (txt && (txt === q || txt.includes(q))) {
          tn.classList.add('cross-probe-highlight');
        }
      });
    }
  }, [svgMarkup, layerToggles, highlightQuery, mode]);

  const handleWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.16 : 0.86;
    setScale((prev) => Math.max(0.35, Math.min(8, +(prev * factor).toFixed(3))));
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    setDragging(true);
    dragStartRef.current = { x: e.clientX, y: e.clientY, ox: offset.x, oy: offset.y };
    (e.currentTarget as HTMLDivElement).setPointerCapture(e.pointerId);
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (dragging) {
      setOffset({
        x: dragStartRef.current.ox + (e.clientX - dragStartRef.current.x),
        y: dragStartRef.current.oy + (e.clientY - dragStartRef.current.y),
      });
      return;
    }
    const target = e.target as SVGElement | null;
    if (target && (target.tagName === 'text' || target.tagName === 'tspan')) {
      const txt = (target.textContent || '').trim();
      if (txt && txt.length <= 28) setHoveredLabel(txt);
    } else if (hoveredLabel) {
      setHoveredLabel('');
    }
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragging) return;
    const moved = Math.hypot(e.clientX - dragStartRef.current.x, e.clientY - dragStartRef.current.y);
    setDragging(false);
    if (moved < 4 && onSelectToken) {
      const target = e.target as SVGElement | null;
      if (target && (target.tagName === 'text' || target.tagName === 'tspan')) {
        const txt = (target.textContent || '').trim();
        if (txt && txt.length <= 24) onSelectToken(txt);
      }
    }
  };

  return (
    <div className="flex flex-col h-full min-h-[460px] rounded-xl border border-[var(--border-hairline)] overflow-hidden bg-[var(--surface-panel)]">
      {/* Compact Canvas Control Bar */}
      <div
        role="toolbar"
        aria-label="画布缩放与图层控制"
        className="px-3 py-1.5 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/50 flex flex-wrap items-center justify-between gap-2 text-xs"
      >
        <div className="flex items-center gap-1" role="group" aria-label="缩放控制">
          <button
            type="button"
            onClick={() => setScale((s) => Math.max(0.35, +(s * 0.82).toFixed(2)))}
            aria-label="缩小"
            title="缩小"
            className="px-2 h-7 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] cursor-pointer flex items-center"
          >
            <ZoomOut className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
          <span className="px-2 font-mono-code text-[11px] text-[var(--ink-secondary)] min-w-[48px] text-center">
            {Math.round(scale * 100)}%
          </span>
          <button
            type="button"
            onClick={() => setScale((s) => Math.min(8, +(s * 1.22).toFixed(2)))}
            aria-label="放大"
            title="放大"
            className="px-2 h-7 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] cursor-pointer flex items-center"
          >
            <ZoomIn className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
          <button
            type="button"
            onClick={resetView}
            title="适应窗口"
            className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[11px] cursor-pointer"
          >
            <Maximize2 className="w-3 h-3" aria-hidden="true" />
            适应窗口
          </button>
          <button
            type="button"
            onClick={() => {
              setScale(1);
              setOffset({ x: 0, y: 0 });
            }}
            title="重置 1:1"
            className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[11px] cursor-pointer"
          >
            <RotateCcw className="w-3 h-3" aria-hidden="true" />
            1:1
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="图层显隐">
          {mode === 'pcb' && (
            <>
              <Layers className="w-3.5 h-3.5 text-[var(--ink-muted)] mr-0.5 hidden sm:inline" aria-hidden="true" />
              {(
                [
                  ['topCopper', 'F.Cu 顶层', '#ef4444'],
                  ['bottomCopper', 'B.Cu 底层', '#3b82f6'],
                  ...(hasInnerLayer ? ([['innerCopper', '内电层', '#10b981']] as const) : []),
                  ['silkscreen', '丝印', '#facc15'],
                  ['edge', '板框', '#e879f9'],
                ] as const
              ).map(([key, label, dotColor]) => {
                const active = layerToggles[key];
                return (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setLayerToggles((prev) => ({ ...prev, [key]: !prev[key] }))}
                    className={`inline-flex items-center gap-1.5 px-2 h-7 rounded-md border text-[11px] font-medium transition cursor-pointer ${
                      active
                        ? 'border-[var(--brand-primary)]/50 bg-[var(--surface-panel)] text-[var(--ink-primary)] shadow-2xs'
                        : 'border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[var(--ink-muted)] opacity-55 line-through'
                    }`}
                  >
                    <span
                      className="w-2 h-2 rounded-full shrink-0"
                      style={{ backgroundColor: dotColor, opacity: active ? 1 : 0.35 }}
                      aria-hidden="true"
                    />
                    {label}
                  </button>
                );
              })}
            </>
          )}

          <button
            type="button"
            aria-pressed={darkBoardBg}
            onClick={() => setDarkBoardBg((v) => !v)}
            className="px-2 h-7 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[11px] font-medium cursor-pointer"
          >
            {darkBoardBg ? '深色底板' : '浅色底板'}
          </button>

          {onRefresh && (
            <button
              type="button"
              onClick={onRefresh}
              className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[11px] cursor-pointer"
            >
              <RefreshCw className="w-3 h-3" aria-hidden="true" />
              刷新矢量图
            </button>
          )}
        </div>
      </div>

      {/* Interactive Pan/Zoom Stage */}
      <div
        ref={viewportRef}
        onWheel={handleWheel}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerLeave={() => setDragging(false)}
        className={`relative flex-1 min-h-[540px] h-[66vh] overflow-hidden select-none ${
          dragging ? 'cursor-grabbing' : 'cursor-grab'
        } ${darkBoardBg ? 'bg-[#0b1220]' : 'bg-[#f8fafc]'}`}
        style={
          mode === 'pcb'
            ? {
                backgroundImage: darkBoardBg
                  ? 'radial-gradient(rgba(148,163,184,0.18) 1px, transparent 1px)'
                  : 'radial-gradient(rgba(15,23,42,0.12) 1px, transparent 1px)',
                backgroundSize: '18px 18px',
              }
            : undefined
        }
      >
        {loading && (
          <div className="absolute inset-0 flex items-center justify-center text-xs text-[var(--ink-muted)]">
            正在加载矢量图...
          </div>
        )}
        {!loading && loadErr && (
          <div className="absolute inset-0 flex items-center justify-center text-xs text-rose-500 p-6 text-center">
            {loadErr}
          </div>
        )}
        {!loading && !loadErr && !svgMarkup && (
          <div className="absolute inset-0 flex items-center justify-center text-xs text-[var(--ink-muted)] p-6 text-center">
            {emptyText}
          </div>
        )}

        {svgMarkup && (
          <div
            ref={stageRef}
            className="pcb-svg-stage absolute inset-0 flex items-center justify-center p-3"
            style={{
              transform: `translate(${offset.x}px, ${offset.y}px) scale(${scale})`,
              transformOrigin: 'center center',
            }}
            dangerouslySetInnerHTML={{ __html: svgMarkup }}
          />
        )}

        {/* Bottom-left Live Hint & Hover Readout */}
        <div className="pointer-events-none absolute bottom-2.5 left-3 flex items-center gap-2">
          <span className="px-2 py-0.5 rounded-md bg-slate-900/80 text-slate-200 text-[10px] font-mono-code backdrop-blur-xs">
            滚轮缩放 · 左键拖拽 · 点击丝印跨端定位
          </span>
          {hoveredLabel && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-sky-600 text-white text-[10px] font-mono-code font-semibold shadow">
              <Crosshair className="w-3 h-3" aria-hidden="true" />
              {hoveredLabel}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
