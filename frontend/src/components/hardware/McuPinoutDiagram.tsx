import { useMemo, useState } from 'react';
import { Cpu, Crosshair, Plus, Trash2, Check, AlertTriangle } from 'lucide-react';
import { McuProfile, PinoutItem } from '@/types/api';

interface McuPinoutDiagramProps {
  mcuModel: string;
  mcuPackage: string;
  mcuProfile?: McuProfile;
  pinout: PinoutItem[];
  highlightedPin?: string;
  onUpdatePinout: (next: PinoutItem[]) => void;
  onCrossProbe: (pin: PinoutItem) => void;
}

const DEFAULT_FUNCTIONS = [
  'GPIO_Output',
  'GPIO_Input',
  'GPIO_EXTI0',
  'I2C1_SCL',
  'I2C1_SDA',
  'SPI1_SCK',
  'SPI1_MOSI',
  'SPI1_MISO',
  'USART1_TX',
  'USART1_RX',
  'ADC_IN0',
  'TIM2_CH1_PWM',
  'SYS_SWDIO',
  'SYS_SWCLK',
];

function buildChipPinList(mcuProfile: McuProfile | undefined, pinout: PinoutItem[], pkg: string): string[] {
  const base = mcuProfile?.all_pins && mcuProfile.all_pins.length > 0
    ? [...mcuProfile.all_pins]
    : ['PA0', 'PA1', 'PA2', 'PA3', 'PA4', 'PA5', 'PA6', 'PA7', 'PB0', 'PB1', 'PA8', 'PA9', 'PA10', 'PA13', 'PA14', 'PB6', 'PB7', 'NRST'];

  // Ensure any user-defined pin in pinout.json is also visible on the IC
  const set = new Set(base);
  pinout.forEach((p) => {
    if (p.pin && !set.has(p.pin)) {
      base.push(p.pin);
      set.add(p.pin);
    }
  });

  // Add realistic VDD / GND pins so the chip looks authentic
  if (!set.has('VDD')) base.unshift('VDD');
  if (!set.has('GND')) base.push('GND');

  // Pad to an even count (or multiple of 4 for QFN/LQFP)
  const isQuad = /QFP|QFN|BGA|UFQFPN/i.test(pkg);
  const step = isQuad ? 4 : 2;
  while (base.length % step !== 0) {
    base.push(`NC${base.length + 1}`);
  }
  return base;
}

export function McuPinoutDiagram({
  mcuModel,
  mcuPackage,
  mcuProfile,
  pinout,
  highlightedPin,
  onUpdatePinout,
  onCrossProbe,
}: McuPinoutDiagramProps) {
  const [editingPin, setEditingPin] = useState<string | null>(null);
  const [netInput, setNetInput] = useState('');
  const [funcInput, setFuncInput] = useState('GPIO_Output');
  const [descInput, setDescInput] = useState('');

  const isQuad = /QFP|QFN|UFQFPN/i.test(mcuPackage || mcuProfile?.package || '');
  const chipPins = useMemo(
    () => buildChipPinList(mcuProfile, pinout, mcuPackage || mcuProfile?.package || ''),
    [mcuProfile, pinout, mcuPackage],
  );

  const pinMap = useMemo(() => {
    const map = new Map<string, PinoutItem[]>();
    pinout.forEach((p) => {
      const arr = map.get(p.pin) || [];
      arr.push(p);
      map.set(p.pin, arr);
    });
    return map;
  }, [pinout]);

  const functionsCatalog = mcuProfile?.common_functions?.length
    ? mcuProfile.common_functions
    : DEFAULT_FUNCTIONS;

  const openEditor = (pinName: string) => {
    if (pinName === 'VDD' || pinName === 'GND' || pinName.startsWith('NC')) return;
    const existing = pinMap.get(pinName)?.[0];
    setEditingPin(pinName);
    setNetInput(existing?.net_name || `SIG_${pinName}`);
    setFuncInput(existing?.function || 'GPIO_Output');
    setDescInput(existing?.description || '');
  };

  const savePinEdit = () => {
    if (!editingPin) return;
    const cleanNet = netInput.trim() || `NET_${editingPin}`;
    const others = pinout.filter((p) => p.pin !== editingPin);
    const updated: PinoutItem = {
      pin: editingPin,
      net_name: cleanNet,
      function: funcInput.trim() || 'GPIO_Output',
      description: descInput.trim(),
    };
    onUpdatePinout([...others, updated]);
    setEditingPin(null);
  };

  const removePinAssignment = (pinName: string) => {
    onUpdatePinout(pinout.filter((p) => p.pin !== pinName));
    setEditingPin(null);
  };

  const getPinStyle = (pinName: string) => {
    const assigned = pinMap.get(pinName) || [];
    const isConflict = assigned.length > 1;
    const isHl = highlightedPin && highlightedPin.toUpperCase() === pinName.toUpperCase();
    if (pinName === 'VDD') return { fill: '#ef4444', stroke: '#b91c1c', label: 'VDD (3.3V)', kind: 'power' };
    if (pinName === 'GND') return { fill: '#475569', stroke: '#1e293b', label: 'GND', kind: 'gnd' };
    if (pinName.startsWith('NC')) return { fill: '#cbd5e1', stroke: '#94a3b8', label: 'NC', kind: 'nc' };
    if (isConflict) return { fill: '#f43f5e', stroke: '#be123c', label: '引脚冲突!', kind: 'conflict' };
    if (isHl) return { fill: '#0ea5e9', stroke: '#0369a1', label: assigned[0]?.net_name || pinName, kind: 'highlight' };
    if (assigned.length === 1) {
      const fn = (assigned[0].function || '').toUpperCase();
      if (fn.includes('SWD') || fn.includes('USB') || fn.includes('NRST')) {
        return { fill: '#f59e0b', stroke: '#b45309', label: assigned[0].net_name, kind: 'debug' };
      }
      return { fill: '#10b981', stroke: '#047857', label: assigned[0].net_name, kind: 'assigned' };
    }
    return { fill: '#e2e8f0', stroke: '#94a3b8', label: '', kind: 'free' };
  };

  // Compute SVG geometry cleanly for Dual (TSSOP/DIP) or Quad (QFN/LQFP)
  const perSide = isQuad ? Math.max(4, chipPins.length / 4) : Math.max(6, chipPins.length / 2);
  const pitch = 24;
  const bodyW = isQuad ? Math.max(150, perSide * pitch + 24) : 170;
  const bodyH = Math.max(150, perSide * pitch + 24);
  const padX = 148;
  const padY = isQuad ? 96 : 36;
  const svgW = bodyW + padX * 2;
  const svgH = bodyH + padY * 2;
  const bx = padX;
  const by = padY;

  type PlacedPin = {
    idx: number;
    name: string;
    side: 'left' | 'bottom' | 'right' | 'top';
    x: number;
    y: number;
  };

  const placedPins: PlacedPin[] = useMemo(() => {
    const out: PlacedPin[] = [];
    const n = perSide;
    if (isQuad) {
      const stepV = (bodyH - 28) / Math.max(1, n - 1);
      const stepH = (bodyW - 28) / Math.max(1, n - 1);
      chipPins.forEach((name, i) => {
        if (i < n) {
          out.push({ idx: i + 1, name, side: 'left', x: bx - 18, y: by + 14 + i * stepV });
        } else if (i < 2 * n) {
          const j = i - n;
          out.push({ idx: i + 1, name, side: 'bottom', x: bx + 14 + j * stepH, y: by + bodyH });
        } else if (i < 3 * n) {
          const j = i - 2 * n;
          out.push({ idx: i + 1, name, side: 'right', x: bx + bodyW, y: by + bodyH - 14 - j * stepV });
        } else {
          const j = i - 3 * n;
          out.push({ idx: i + 1, name, side: 'top', x: bx + bodyW - 14 - j * stepH, y: by - 18 });
        }
      });
    } else {
      const stepV = (bodyH - 28) / Math.max(1, n - 1);
      chipPins.forEach((name, i) => {
        if (i < n) {
          out.push({ idx: i + 1, name, side: 'left', x: bx - 18, y: by + 14 + i * stepV });
        } else {
          const j = i - n;
          out.push({ idx: i + 1, name, side: 'right', x: bx + bodyW, y: by + bodyH - 14 - j * stepV });
        }
      });
    }
    return out;
  }, [chipPins, isQuad, perSide, bodyW, bodyH, bx, by]);

  return (
    <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
      <div className="px-4 py-2.5 border-b border-[var(--border-hairline)] flex flex-wrap items-center justify-between gap-2 bg-[var(--surface-subtle)]/40">
        <div className="flex items-center gap-2">
          <Cpu className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
          <span className="text-xs font-semibold text-[var(--ink-primary)]">
            可视化芯片引脚分配图（点击任意管脚配置复用功能）
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-[11px] text-[var(--ink-muted)]">
          <span className="inline-flex items-center gap-1">
            <span className="w-2.5 h-2.5 rounded-xs bg-emerald-500 inline-block" /> 已分配外设
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="w-2.5 h-2.5 rounded-xs bg-amber-500 inline-block" /> 调试 / 专用
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="w-2.5 h-2.5 rounded-xs bg-red-500 inline-block" /> 电源 / 冲突
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="w-2.5 h-2.5 rounded-xs bg-slate-300 dark:bg-slate-600 inline-block" /> 空闲 GPIO
          </span>
        </div>
      </div>

      <div className="p-4 flex flex-col xl:flex-row items-center xl:items-start gap-4">
        <div className="flex-1 w-full overflow-x-auto flex justify-center">
          <svg
            viewBox={`0 0 ${svgW} ${svgH}`}
            className="max-w-full h-auto"
            style={{ maxHeight: '380px', minWidth: '420px' }}
            role="img"
            aria-label={`${mcuModel} ${mcuPackage} 芯片引脚图`}
          >
            {/* IC Package Body */}
            <rect
              x={bx}
              y={by}
              width={bodyW}
              height={bodyH}
              rx={10}
              fill="#1e293b"
              stroke="#475569"
              strokeWidth={2}
            />
            {/* Pin 1 Orientation Dot */}
            <circle cx={bx + 16} cy={by + 16} r={4.5} fill="#38bdf8" />
            {/* Silkscreen Labels inside IC */}
            <text
              x={bx + bodyW / 2}
              y={by + bodyH / 2 - 8}
              textAnchor="middle"
              fill="#f8fafc"
              fontSize={12}
              fontWeight={700}
              fontFamily="ui-monospace, monospace"
            >
              {mcuModel || 'MCU'}
            </text>
            <text
              x={bx + bodyW / 2}
              y={by + bodyH / 2 + 10}
              textAnchor="middle"
              fill="#94a3b8"
              fontSize={10}
              fontFamily="ui-monospace, monospace"
            >
              {mcuPackage || mcuProfile?.package || 'IC'} · {chipPins.length}P
            </text>
            {mcuProfile?.flash_kb && (
              <text
                x={bx + bodyW / 2}
                y={by + bodyH / 2 + 26}
                textAnchor="middle"
                fill="#64748b"
                fontSize={9}
                fontFamily="ui-monospace, monospace"
              >
                {mcuProfile.flash_kb}KB Flash / {mcuProfile.ram_kb}KB RAM
              </text>
            )}

            {/* Physical Pins */}
            {placedPins.map((p) => {
              const st = getPinStyle(p.name);
              const assigned = pinMap.get(p.name)?.[0];
              const isSelected = editingPin === p.name;
              const isHoriz = p.side === 'left' || p.side === 'right';
              const w = isHoriz ? 18 : 12;
              const h = isHoriz ? 12 : 18;
              const rx = isHoriz ? p.x : p.x - 6;
              const ry = isHoriz ? p.y - 6 : p.y;

              return (
                <g
                  key={`${p.idx}-${p.name}`}
                  className={st.kind === 'power' || st.kind === 'gnd' || st.kind === 'nc' ? 'opacity-80' : 'cursor-pointer'}
                  onClick={() => openEditor(p.name)}
                >
                  <rect
                    x={rx}
                    y={ry}
                    width={w}
                    height={h}
                    rx={2}
                    fill={st.fill}
                    stroke={isSelected ? '#0284c7' : st.stroke}
                    strokeWidth={isSelected ? 2.5 : 1}
                  />
                  {/* Pin label outside */}
                  {p.side === 'left' && (
                    <text
                      x={rx - 6}
                      y={p.y + 3.5}
                      textAnchor="end"
                      fontSize={10}
                      fontFamily="ui-monospace, monospace"
                      fill={assigned ? 'var(--ink-primary)' : 'var(--ink-muted)'}
                      fontWeight={assigned ? 700 : 500}
                    >
                      {assigned ? `${assigned.net_name} · ${p.name}` : p.name}
                    </text>
                  )}
                  {p.side === 'right' && (
                    <text
                      x={rx + w + 6}
                      y={p.y + 3.5}
                      textAnchor="start"
                      fontSize={10}
                      fontFamily="ui-monospace, monospace"
                      fill={assigned ? 'var(--ink-primary)' : 'var(--ink-muted)'}
                      fontWeight={assigned ? 700 : 500}
                    >
                      {assigned ? `${p.name} · ${assigned.net_name}` : p.name}
                    </text>
                  )}
                  {p.side === 'top' && (
                    <text
                      x={p.x}
                      y={ry - 6}
                      textAnchor="start"
                      fontSize={9.5}
                      fontFamily="ui-monospace, monospace"
                      fill={assigned ? 'var(--ink-primary)' : 'var(--ink-muted)'}
                      fontWeight={assigned ? 700 : 500}
                      transform={`rotate(-50 ${p.x} ${ry - 6})`}
                    >
                      {assigned ? `${p.name}:${assigned.net_name}` : p.name}
                    </text>
                  )}
                  {p.side === 'bottom' && (
                    <text
                      x={p.x}
                      y={ry + h + 10}
                      textAnchor="end"
                      fontSize={9.5}
                      fontFamily="ui-monospace, monospace"
                      fill={assigned ? 'var(--ink-primary)' : 'var(--ink-muted)'}
                      fontWeight={assigned ? 700 : 500}
                      transform={`rotate(-50 ${p.x} ${ry + h + 10})`}
                    >
                      {assigned ? `${p.name}:${assigned.net_name}` : p.name}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
        </div>

        {/* Right Side Inline Pin Inspector / Editor */}
        <div className="w-full xl:w-72 shrink-0 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)] p-3.5 text-xs space-y-3">
          {editingPin ? (
            <>
              <div className="flex items-center justify-between border-b border-[var(--border-hairline)] pb-2">
                <div>
                  <span className="text-[11px] text-[var(--ink-muted)]">正在配置管脚</span>
                  <div className="text-sm font-bold font-mono-code text-[var(--brand-ink)]">{editingPin}</div>
                </div>
                {pinMap.get(editingPin)?.[0] && (
                  <button
                    type="button"
                    onClick={() => onCrossProbe(pinMap.get(editingPin)![0])}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-[var(--brand-soft)] text-[var(--brand-ink)] text-[11px] font-medium cursor-pointer"
                  >
                    <Crosshair className="w-3 h-3" aria-hidden="true" />
                    三端定位
                  </button>
                )}
              </div>

              {mcuProfile?.special_pins?.[editingPin] && (
                <div className="p-2 rounded-lg bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)] text-[11px] flex items-start gap-1.5">
                  <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
                  <span>{mcuProfile.special_pins[editingPin]}</span>
                </div>
              )}

              <div className="space-y-2">
                <div className="space-y-1">
                  <label className="block text-[11px] font-medium text-[var(--ink-secondary)]">信号网络名 (Net)</label>
                  <input
                    type="text"
                    value={netInput}
                    onChange={(e) => setNetInput(e.target.value)}
                    placeholder="如 STATUS_LED / I2C1_SCL"
                    className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code"
                  />
                </div>
                <div className="space-y-1">
                  <label className="block text-[11px] font-medium text-[var(--ink-secondary)]">外设复用功能</label>
                  <select
                    value={funcInput}
                    onChange={(e) => setFuncInput(e.target.value)}
                    className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code"
                  >
                    {functionsCatalog.map((fn) => (
                      <option key={fn} value={fn}>{fn}</option>
                    ))}
                  </select>
                </div>
                <div className="space-y-1">
                  <label className="block text-[11px] font-medium text-[var(--ink-secondary)]">用途说明</label>
                  <input
                    type="text"
                    value={descInput}
                    onChange={(e) => setDescInput(e.target.value)}
                    placeholder="可选备注，将写入 bsp_pinout.h 注释"
                    className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)]"
                  />
                </div>
              </div>

              <div className="flex items-center justify-between gap-2 pt-1">
                {pinMap.has(editingPin) ? (
                  <button
                    type="button"
                    onClick={() => removePinAssignment(editingPin)}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-rose-300 dark:border-rose-800 text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/30 cursor-pointer"
                  >
                    <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                    释放引脚
                  </button>
                ) : (
                  <span />
                )}
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setEditingPin(null)}
                    className="px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] text-[var(--ink-secondary)] cursor-pointer"
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    onClick={savePinEdit}
                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-[var(--brand-primary)] text-white font-semibold cursor-pointer"
                  >
                    <Check className="w-3.5 h-3.5" aria-hidden="true" />
                    应用
                  </button>
                </div>
              </div>
            </>
          ) : (
            <div className="space-y-2.5 py-2">
              <div className="font-semibold text-[var(--ink-primary)]">交互式芯片引脚配置</div>
              <p className="text-[11px] text-[var(--ink-muted)] leading-relaxed">
                直接点击左侧封装图上的任意引脚，即可像 STM32CubeMX 一样可视化分配 GPIO / I2C / SPI / UART / ADC / PWM 外设功能，保存后自动同步原理图与 <code className="font-mono-code">bsp_pinout.h</code>。
              </p>
              <div className="pt-2 border-t border-[var(--border-hairline)] flex flex-wrap gap-1.5">
                {pinout.slice(0, 8).map((p) => (
                  <button
                    key={`${p.pin}-${p.net_name}`}
                    type="button"
                    onClick={() => openEditor(p.pin)}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--brand-primary)] font-mono-code text-[11px] cursor-pointer"
                  >
                    <span className="font-bold text-[var(--brand-ink)]">{p.pin}</span>
                    <span className="text-[var(--ink-muted)]">{p.net_name}</span>
                  </button>
                ))}
                <button
                  type="button"
                  onClick={() => {
                    const freePin = chipPins.find(
                      (c) => c !== 'VDD' && c !== 'GND' && !c.startsWith('NC') && !pinMap.has(c),
                    );
                    if (freePin) openEditor(freePin);
                  }}
                  className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-dashed border-[var(--brand-primary)] text-[var(--brand-ink)] text-[11px] cursor-pointer"
                >
                  <Plus className="w-3 h-3" aria-hidden="true" /> 分配空闲引脚
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
