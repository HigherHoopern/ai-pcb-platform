import { useState } from 'react';
import { Activity, Play, Loader2, Terminal } from 'lucide-react';
import { apiFetch } from '@/lib/apiClient';
import { FirmwareSimResult } from '@/types/api';

interface FirmwareSimulatorPanelProps {
  projectDir: string;
  onHighlightPin?: (pin: string, net?: string) => void;
}

export function FirmwareSimulatorPanel({ projectDir, onHighlightPin }: FirmwareSimulatorPanelProps) {
  const [tempC, setTempC] = useState(26.5);
  const [adcMv, setAdcMv] = useState(1200);
  const [vbatMv, setVbatMv] = useState(3300);
  const [buttonPressed, setButtonPressed] = useState(false);
  const [ticks, setTicks] = useState(12);
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<FirmwareSimResult | null>(null);
  const [err, setErr] = useState('');

  const runSim = async () => {
    if (!projectDir) return;
    setRunning(true);
    setErr('');
    try {
      const res = await apiFetch<FirmwareSimResult>('/api/firmware/simulate', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: projectDir,
          temp_c: tempC,
          adc_mv: adcMv,
          vbat_mv: vbatMv,
          button_pressed: buttonPressed,
          ticks,
        }),
      });
      setResult(res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : '仿真运行失败');
    } finally {
      setRunning(false);
    }
  };

  const renderDigitalWave = (waveformStr?: string, active?: boolean) => {
    const raw = (waveformStr || '').trim();
    const bits: number[] = [];
    for (const ch of raw) {
      if (ch === '▔' || ch === '1' || ch === 'H' || ch === '▀') bits.push(1);
      else if (ch === '▁' || ch === '0' || ch === 'L' || ch === '_') bits.push(0);
      else if (ch === '∿' || ch === '~') bits.push(0.5);
    }
    if (bits.length === 0) {
      for (let i = 0; i < 12; i++) bits.push(active ? (i % 2 === 0 ? 1 : 0) : 0);
    }

    const w = 240;
    const h = 24;
    const step = w / Math.max(1, bits.length);
    const pts: string[] = [];
    bits.forEach((b, i) => {
      const x1 = i * step;
      const x2 = (i + 1) * step;
      const y = b === 1 ? 4 : b === 0 ? h - 4 : h / 2 + (i % 2 === 0 ? -4 : 4);
      pts.push(`${x1.toFixed(1)},${y.toFixed(1)}`, `${x2.toFixed(1)},${y.toFixed(1)}`);
    });

    return (
      <svg viewBox={`0 0 ${w} ${h}`} className="w-56 h-6 shrink-0" aria-hidden="true">
        <line x1={0} y1={h / 2} x2={w} y2={h / 2} stroke="rgba(148,163,184,0.22)" strokeDasharray="3 3" />
        <polyline
          fill="none"
          stroke={active ? '#10b981' : '#38bdf8'}
          strokeWidth={1.8}
          points={pts.join(' ')}
        />
      </svg>
    );
  };

  return (
    <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden text-xs">
      <div className="px-4 py-2.5 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Activity className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
          <span className="font-semibold text-[var(--ink-primary)]">C99 状态机实时仿真与引脚逻辑分析仪</span>
        </div>
        <button
          type="button"
          onClick={() => void runSim()}
          disabled={running || !projectDir}
          className="inline-flex items-center gap-1.5 px-3 h-7 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold disabled:opacity-50 cursor-pointer"
        >
          {running ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Play className="w-3 h-3 fill-current" />}
          <span>{running ? '正在执行真实 C99 仿真...' : '运行状态机仿真'}</span>
        </button>
      </div>

      {/* Stimulus Sliders */}
      <div className="p-4 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 border-b border-[var(--border-hairline)] bg-[var(--surface-canvas)]/50">
        <label className="space-y-1">
          <span className="flex justify-between text-[11px] text-[var(--ink-secondary)]">
            <span>环境温度</span>
            <strong className="font-mono-code text-[var(--ink-primary)]">{tempC}°C</strong>
          </span>
          <input type="range" min={-10} max={85} step={0.5} value={tempC} onChange={(e) => setTempC(parseFloat(e.target.value))} className="w-full" />
        </label>
        <label className="space-y-1">
          <span className="flex justify-between text-[11px] text-[var(--ink-secondary)]">
            <span>传感器 ADC</span>
            <strong className="font-mono-code text-[var(--ink-primary)]">{adcMv} mV</strong>
          </span>
          <input type="range" min={0} max={3300} step={50} value={adcMv} onChange={(e) => setAdcMv(parseInt(e.target.value, 10))} className="w-full" />
        </label>
        <label className="space-y-1">
          <span className="flex justify-between text-[11px] text-[var(--ink-secondary)]">
            <span>电池电压 VBAT</span>
            <strong className="font-mono-code text-[var(--ink-primary)]">{vbatMv} mV</strong>
          </span>
          <input type="range" min={2600} max={4200} step={50} value={vbatMv} onChange={(e) => setVbatMv(parseInt(e.target.value, 10))} className="w-full" />
        </label>
        <label className="space-y-1">
          <span className="flex justify-between text-[11px] text-[var(--ink-secondary)]">
            <span>仿真节拍数</span>
            <strong className="font-mono-code text-[var(--ink-primary)]">{ticks} Ticks</strong>
          </span>
          <input type="range" min={4} max={24} step={2} value={ticks} onChange={(e) => setTicks(parseInt(e.target.value, 10))} className="w-full" />
        </label>
        <label className="flex items-center gap-2 pt-3 cursor-pointer text-[var(--ink-primary)] font-medium">
          <input type="checkbox" checked={buttonPressed} onChange={(e) => setButtonPressed(e.target.checked)} />
          <span>模拟按键按下 (KEY1)</span>
        </label>
      </div>

      {/* Result Area */}
      <div className="p-4 space-y-3">
        {err && <div className="p-2.5 rounded-lg bg-[var(--status-err-bg)] text-[var(--status-err-ink)]">{err}</div>}

        {!result ? (
          <div className="py-6 text-center text-[var(--ink-muted)]">
            调整上方激励参数后点击「运行状态机仿真」，系统将在宿主机真实编译工程 C99 状态机并捕获所有硬件引脚波形。
          </div>
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2 p-3 rounded-xl bg-[var(--surface-subtle)]/60 border border-[var(--border-hairline)]">
              <div className="space-y-0.5">
                <div className="font-semibold text-[var(--ink-primary)]">{result.fsm?.label || result.fsm?.state}</div>
                <div className="text-[11px] text-[var(--ink-muted)]">{result.fsm?.description}</div>
              </div>
              <div className="flex items-center gap-2 font-mono-code text-[11px]">
                <span className="px-2 py-0.5 rounded-full bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)] font-semibold">
                  {result.host_sandbox?.compiled ? '真实 C99 沙箱通过' : '静态模型推演'}
                </span>
                {result.host_sandbox?.elapsed_ms !== undefined && (
                  <span className="text-[var(--ink-muted)]">{result.host_sandbox.elapsed_ms}ms</span>
                )}
              </div>
            </div>

            {result.pin_waveforms && result.pin_waveforms.length > 0 && (
              <div className="divide-y divide-[var(--border-hairline)] rounded-xl border border-[var(--border-hairline)] overflow-hidden">
                {result.pin_waveforms.map((w) => (
                  <div
                    key={`${w.pin}-${w.net_name}`}
                    onClick={() => onHighlightPin?.(w.pin, w.net_name)}
                    className="px-3 py-2 flex flex-wrap items-center justify-between gap-3 bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)]/60 cursor-pointer"
                  >
                    <div className="flex items-center gap-2 min-w-[180px]">
                      <span className="px-1.5 py-0.5 rounded bg-[var(--brand-soft)] text-[var(--brand-ink)] font-mono-code font-bold text-[11px]">
                        {w.pin}
                      </span>
                      <span className="font-mono-code font-semibold text-[var(--ink-primary)]">{w.net_name}</span>
                      <span className="text-[10px] text-[var(--ink-muted)]">{w.function}</span>
                    </div>
                    <div className="flex items-center gap-3">
                      {renderDigitalWave(w.waveform, w.active)}
                      <span className="text-[11px] font-mono-code text-[var(--ink-secondary)] min-w-[110px] text-right">
                        {w.level || (w.active ? 'HIGH' : 'LOW')}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {result.host_sandbox?.uart_log && result.host_sandbox.uart_log.length > 0 && (
              <div className="rounded-xl overflow-hidden border border-[var(--border-hairline)]">
                <div className="px-3 py-1.5 bg-slate-900 text-slate-300 text-[11px] font-mono-code flex items-center gap-1.5">
                  <Terminal className="w-3.5 h-3.5 text-sky-400" aria-hidden="true" />
                  <span>仿真 UART 输出日志</span>
                </div>
                <pre className="code-surface-dark p-3 text-[11px] font-mono-code max-h-36 overflow-y-auto leading-relaxed">
                  {result.host_sandbox.uart_log.join('\n')}
                </pre>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
