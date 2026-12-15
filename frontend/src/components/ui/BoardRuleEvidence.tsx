import type { BoardRuleFinding } from '@/types/api';

const inks: Record<string, string> = { 板边: '#94a3b8', 封装: '#64748b', 净距: '#dc2626' };
const netColors = ['#0284c7', '#d97706', '#059669', '#7c3aed', '#db2777'];

export function BoardRuleEvidence({ findings }: { findings: BoardRuleFinding[] }) {
  return <section aria-label="设计规范局部审图" className="space-y-1.5">
    {findings.map((r, index) => {
      const diagram = r.diagram;
      const [x0, y0, x1, y1] = diagram?.bounds || [0, 0, 1, 1];
      const width = Math.max(1, x1 - x0), height = Math.max(1, y1 - y0);
      const y = (v: number) => diagram?.y_up ? y0 + y1 - v : v;
      const unit = Math.max(width / 330, height / 160);
      const color = (net: string) => netColors[Math.max(0, r.nets.indexOf(net)) % netColors.length];
      return <details key={index} className="border border-[var(--border-hairline)] rounded-lg px-2 py-1.5">
        <summary className="cursor-pointer text-[11px] focus-visible:outline-2">
          {r.title} · <strong>{r.status}</strong> · {r.source}
        </summary>
        <p className="my-1.5 text-[11px]">{r.text}</p>
        {r.previous && <p className="my-1.5 text-[11px] text-[var(--ink-muted)]">上次 · {r.previous.status} · {r.previous.text}</p>}
        {diagram && <figure className="m-0">
          <svg role="img" aria-label={r.title + '，实际器件位置与已解析走线'} viewBox={`${x0} ${y0} ${width} ${height}`}
            className="w-full h-44 bg-[var(--surface-canvas)] rounded border border-[var(--border-hairline)]">
            {diagram.paths.map((p, i) => <polyline key={i} points={p.xy.map(([a, b]) => `${a},${y(b)}`).join(' ')}
              fill="none" stroke={inks[p.kind] || color(p.net || '')} strokeDasharray={p.kind === '净距' ? '4 2' : undefined}
              strokeWidth={p.kind === '净距' ? 2.5 : 1.3} vectorEffect="non-scaling-stroke"><title>{[p.kind,p.net,p.layer].filter(Boolean).join(' · ')}</title></polyline>)}
            {diagram.marks.map((m,i) => <g key={i}>
              <circle cx={m.xy[0]} cy={y(m.xy[1])} r={unit * (m.pad ? 1.6 : 2.4)} fill="currentColor"><title>{[m.label,m.layer].filter(Boolean).join(' · ')}</title></circle>
              {!m.pad && <text x={m.xy[0]} y={y(m.xy[1])-3*unit} fontSize={10*unit} textAnchor="middle" fill="currentColor">{m.label}</text>}
            </g>)}
          </svg>
          <figcaption className="text-[10px] text-[var(--ink-muted)]">{width.toFixed(1)} × {height.toFixed(1)} mm
            {r.nets.map(n => <span className="inline-block ml-2" key={n}><span style={{color:color(n)}} aria-hidden="true">━ </span>{n}</span>)}
            {diagram.truncated && ' · 仅显示部分走线'}
          </figcaption>
        </figure>}
      </details>;
    })}
  </section>;
}
