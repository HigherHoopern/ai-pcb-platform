import { useCallback, useEffect, useId, useRef, useState } from 'react';
import {
  Cpu,
  Download,
  Trash2,
  RefreshCw,
  Play,
  Pause,
  RotateCcw,
  StepForward,
  Plug,
  Unplug,
  Binary,
  Terminal,
  Sparkles,
  CheckCircle2,
  AlertTriangle,
  Copy,
  X,
} from 'lucide-react';
import { apiFetch } from '@/lib/apiClient';
import { PyocdActionResult, PyocdDoctorResult } from '@/types/api';
import { useStudioStore } from '@/store/useStudioStore';

interface PyocdDebugPanelProps {
  projectDir: string;
  onClose?: () => void;
}

type PendingDestructiveAction = {
  kind: 'flash' | 'erase';
  title: string;
  detail: string;
} | null;

export function PyocdDebugPanel({ projectDir, onClose }: PyocdDebugPanelProps) {
  const pushToast = useStudioStore((s) => s.pushToast);
  const setCopilotDraft = useStudioStore((s) => s.setCopilotDraft);
  const setCopilotOpen = useStudioStore((s) => s.setCopilotOpen);

  const [doctor, setDoctor] = useState<PyocdDoctorResult | null>(null);
  const [loadingDoctor, setLoadingDoctor] = useState(false);
  const [busyCmd, setBusyCmd] = useState('');
  const [targetOverride, setTargetOverride] = useState('');
  const [selectedProbe, setSelectedProbe] = useState('');
  const [addrOrSymbol, setAddrOrSymbol] = useState('0x20000000');
  const [memLength, setMemLength] = useState(64);
  const [registers, setRegisters] = useState<Record<string, string> | null>(null);
  const [faultRegs, setFaultRegs] = useState<Record<string, string> | null>(null);
  const [consoleLog, setConsoleLog] = useState<string>('');
  const [pendingConfirm, setPendingConfirm] = useState<PendingDestructiveAction>(null);

  const confirmDialogRef = useRef<HTMLDialogElement>(null);
  const confirmTitleId = useId();

  const appendLog = useCallback((line: string) => {
    const ts = new Date().toLocaleTimeString('zh-CN', { hour12: false });
    setConsoleLog((prev) => {
      const next = prev ? `${prev}\n[${ts}] ${line}` : `[${ts}] ${line}`;
      return next.length > 16000 ? next.slice(-16000) : next;
    });
  }, []);

  const refreshDoctor = useCallback(async () => {
    if (!projectDir) return;
    setLoadingDoctor(true);
    try {
      const res = await apiFetch<PyocdDoctorResult>(
        `/api/firmware/debug/doctor?project_dir=${encodeURIComponent(projectDir)}&target=${encodeURIComponent(targetOverride.trim())}`,
      );
      setDoctor(res);
      if (!targetOverride && res.target_info?.target) {
        setTargetOverride(res.target_info.target);
      }
      if (!selectedProbe && res.probes?.length > 0) {
        setSelectedProbe(res.probes[0].unique_id);
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'pyOCD 环境体检失败', 'error');
    } finally {
      setLoadingDoctor(false);
    }
  }, [projectDir, pushToast, selectedProbe, targetOverride]);

  useEffect(() => {
    void refreshDoctor();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectDir]);

  // Open native modal <dialog> cleanly when destructive confirmation is requested
  useEffect(() => {
    const dlg = confirmDialogRef.current;
    if (!dlg) return;
    if (pendingConfirm && !dlg.open) {
      dlg.showModal();
    }
  }, [pendingConfirm]);

  const executeFlashOrErase = useCallback(
    async (kind: 'flash' | 'erase') => {
      if (!projectDir) return;
      setBusyCmd(kind === 'flash' ? '烧录中' : '擦除中');
      try {
        const endpoint = kind === 'flash' ? '/api/firmware/debug/flash' : '/api/firmware/debug/erase';
        const payload =
          kind === 'flash'
            ? {
                project_dir: projectDir,
                target: targetOverride.trim(),
                probe_id: selectedProbe,
                verify: true,
                reset_after: true,
                confirm: true,
              }
            : {
                project_dir: projectDir,
                target: targetOverride.trim(),
                probe_id: selectedProbe,
                mode: 'chip',
                confirm: true,
              };
        const res = await apiFetch<PyocdActionResult>(endpoint, {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        if (res.success) {
          appendLog(`✓ ${res.message || (kind === 'flash' ? '烧录成功' : '擦除完成')}`);
          pushToast(res.message || (kind === 'flash' ? '固件烧录成功' : 'Flash 擦除完成'), 'success');
        } else {
          const err = res.error || res.message || '操作失败';
          appendLog(`✗ ${err}${res.pack_hint ? `\n  提示：${res.pack_hint}` : ''}`);
          pushToast(err, 'warn');
        }
      } catch (e) {
        const msg = e instanceof Error ? e.message : '请求失败';
        appendLog(`✗ ${msg}`);
        pushToast(msg, 'error');
      } finally {
        setBusyCmd('');
      }
    },
    [appendLog, projectDir, pushToast, selectedProbe, targetOverride],
  );

  const handleConfirmDialogClose = () => {
    const dlg = confirmDialogRef.current;
    const choice = dlg?.returnValue || '';
    if (dlg) {
      // Reset returnValue so Esc/dismiss never leaks a previous selection
      dlg.returnValue = '';
    }
    const action = pendingConfirm;
    setPendingConfirm(null);
    if (choice === 'confirm' && action) {
      void executeFlashOrErase(action.kind);
    }
  };

  const runDebugAction = async (
    action: string,
    extra: Record<string, unknown> = {},
  ) => {
    if (!projectDir) return;
    setBusyCmd(action);
    try {
      const res = await apiFetch<PyocdActionResult>('/api/firmware/debug/action', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: projectDir,
          action,
          target: targetOverride.trim(),
          probe_id: selectedProbe,
          ...extra,
        }),
      });
      if (res.success) {
        if (res.registers) setRegisters(res.registers);
        if (res.fault_registers) setFaultRegs(res.fault_registers);
        const lines: string[] = [`✓ [${action}] ${res.message || '执行成功'}`];
        if (res.core && Object.keys(res.core).length > 0) {
          lines.push(
            `  Core: ${Object.entries(res.core)
              .map(([k, v]) => `${k}=${v}`)
              .join('  ')}`,
          );
        }
        if (res.hexdump) lines.push(res.hexdump);
        if (typeof res.text === 'string' && res.text.length > 0) {
          lines.push(`--- RTT CH${res.channel ?? 0} ---\n${res.text}`);
        }
        appendLog(lines.join('\n'));
      } else {
        const err = res.error || '调试操作失败';
        appendLog(`✗ [${action}] ${err}${res.pack_hint ? `\n  提示：${res.pack_hint}` : ''}`);
        pushToast(err, 'warn');
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : '调试请求失败';
      appendLog(`✗ [${action}] ${msg}`);
      pushToast(msg, 'error');
    } finally {
      setBusyCmd('');
    }
  };

  const handleAskVirgilAnalyzeDebug = () => {
    const parts: string[] = [
      `请结合当前固件源码与以下 pyOCD 在线调试现场，帮我定位异常原因并提出 C 代码修复建议（目标 MCU: ${targetOverride || doctor?.target_info?.mcu_raw || '未知'}）：`,
    ];
    if (registers) {
      parts.push(
        '核心寄存器：\n' +
          Object.entries(registers)
            .map(([k, v]) => `${k.toUpperCase()}=${v}`)
            .join(', '),
      );
    }
    if (faultRegs && Object.keys(faultRegs).length > 0) {
      parts.push(
        'Cortex-M Fault 状态寄存器：\n' +
          Object.entries(faultRegs)
            .map(([k, v]) => `${k}=${v}`)
            .join(', '),
      );
    }
    if (consoleLog) {
      parts.push(`最近调试控制台日志：\n\`\`\`\n${consoleLog.slice(-1800)}\n\`\`\``);
    }
    setCopilotDraft(parts.join('\n\n'));
    setCopilotOpen(true);
  };

  const isHexLike = /^0x[0-9a-f]+$|^\d+$/i.test(addrOrSymbol.trim());
  const pyocdReady = Boolean(doctor?.pyocd_available);
  const hasProbes = (doctor?.probe_count || 0) > 0;
  const hasImage = Boolean(doctor?.latest_image);

  return (
    <div className="shrink-0 rounded-xl border border-[var(--brand-primary)]/40 bg-[var(--surface-panel)] p-3.5 space-y-3 text-xs">
      {/* Header & Environment Status */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 font-semibold text-[var(--ink-primary)]">
            <Cpu className="w-4 h-4 text-[var(--brand-ink)]" aria-hidden="true" />
            跨平台 pyOCD 烧录 & SWD 在线硬件调试
          </span>
          {doctor && (
            <span
              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-mono-code text-[11px] ${
                pyocdReady
                  ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                  : 'bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)]'
              }`}
            >
              {pyocdReady ? (
                <>
                  <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
                  pyOCD {doctor.pyocd_version} ({doctor.platform})
                </>
              ) : (
                <>
                  <AlertTriangle className="w-3 h-3" aria-hidden="true" />
                  未安装 pyOCD ({doctor.platform})
                </>
              )}
            </span>
          )}
          {doctor && (
            <span className="px-2 py-0.5 rounded-md bg-[var(--surface-subtle)] text-[var(--ink-secondary)] font-mono-code text-[11px]">
              探针: {doctor.probe_count} 个
            </span>
          )}
          {doctor?.latest_image ? (
            <span className="px-2 py-0.5 rounded-md bg-[var(--surface-subtle)] text-[var(--ink-secondary)] font-mono-code text-[11px]">
              镜像: {doctor.latest_image.name} ({Math.max(1, Math.round(doctor.latest_image.size_bytes / 1024))}KB)
            </span>
          ) : (
            <span className="px-2 py-0.5 rounded-md bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)] text-[11px]">
              尚无编译镜像，请先编译
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={loadingDoctor || Boolean(busyCmd)}
            onClick={() => void refreshDoctor()}
            className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] font-medium cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loadingDoctor ? 'animate-spin' : ''}`} aria-hidden="true" />
            刷新探针
          </button>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              aria-label="收起 pyOCD 调试面板"
              className="w-7 h-7 rounded-lg inline-flex items-center justify-center text-[var(--ink-muted)] hover:text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)] cursor-pointer"
            >
              <X className="w-3.5 h-3.5" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {/* Install Guidance Banner if pyOCD is missing */}
      {doctor && !pyocdReady && (
        <div className="rounded-lg border border-amber-500/35 bg-[var(--status-warn-bg)] px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--status-warn-ink)]">
          <div>
            当前宿主机 Python 环境尚未安装 <code className="font-mono-code font-semibold">pyocd</code>
            （支持 macOS / Linux / Windows，原生驱动 ST-Link / DAPLink / CMSIS-DAP / J-Link，无需 Keil）。
          </div>
          <button
            type="button"
            onClick={() => {
              void navigator.clipboard?.writeText(doctor.install_cmd || 'pip install pyocd');
              pushToast('已复制安装命令：pip install pyocd', 'info');
            }}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-[var(--surface-panel)] border border-[var(--border-strong)] text-[var(--ink-primary)] font-mono-code cursor-pointer"
          >
            <Copy className="w-3 h-3" aria-hidden="true" />
            {doctor.install_cmd || 'pip install pyocd'}
          </button>
        </div>
      )}

      {/* Target, Probe Selector & Flash/Erase Controls */}
      <div className="grid grid-cols-1 md:grid-cols-12 gap-2 items-end">
        <label className="md:col-span-4 space-y-1">
          <span className="text-[11px] text-[var(--ink-muted)]">
            目标芯片 (pyOCD Target{doctor?.target_info?.mcu_raw ? ` · ${doctor.target_info.mcu_raw}` : ''})
          </span>
          <input
            value={targetOverride}
            onChange={(e) => setTargetOverride(e.target.value)}
            placeholder="如 stm32g030c8tx / py32f030x8 / cortex_m"
            className="w-full h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-xs"
          />
        </label>

        <label className="md:col-span-4 space-y-1">
          <span className="text-[11px] text-[var(--ink-muted)]">USB SWD 调试器探针</span>
          <select
            value={selectedProbe}
            onChange={(e) => setSelectedProbe(e.target.value)}
            className="w-full h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-xs"
          >
            <option value="">自动选择首个已连接探针</option>
            {(doctor?.probes || []).map((p) => (
              <option key={p.unique_id} value={p.unique_id}>
                {p.description} ({p.unique_id.slice(0, 12)})
              </option>
            ))}
          </select>
        </label>

        <div className="md:col-span-4 flex flex-wrap items-center justify-end gap-1.5">
          <button
            type="button"
            disabled={!pyocdReady || !hasImage || Boolean(busyCmd)}
            onClick={() =>
              setPendingConfirm({
                kind: 'flash',
                title: '确认烧录固件到目标 MCU Flash？',
                detail: `目标芯片：${targetOverride || doctor?.target_info?.target || 'cortex_m'}\n烧录镜像：${doctor?.latest_image?.rel_path || '最新编译产物'}\n烧录后将自动校验并复位运行。`,
              })
            }
            className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-[var(--brand-on-primary)] font-semibold disabled:opacity-50 cursor-pointer"
          >
            <Download className="w-3.5 h-3.5" aria-hidden="true" />
            {busyCmd === '烧录中' ? '烧录中...' : '一键烧录 Flash'}
          </button>

          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() =>
              setPendingConfirm({
                kind: 'erase',
                title: '确认整片擦除目标 MCU Flash？',
                detail: `目标芯片：${targetOverride || doctor?.target_info?.target || 'cortex_m'}\n此操作将清空片上全部程序与参数数据，不可撤销。`,
              })
            }
            className="inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-rose-500/40 bg-rose-500/10 text-rose-400 hover:bg-rose-500/20 font-medium disabled:opacity-50 cursor-pointer"
          >
            <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
            擦除 Flash
          </button>
        </div>
      </div>

      {/* Live SWD Debug Control Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-[var(--border-hairline)]">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() => void runDebugAction('connect')}
            className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] disabled:opacity-50 cursor-pointer"
          >
            <Plug className="w-3 h-3 text-emerald-500" aria-hidden="true" /> 连接
          </button>
          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() => void runDebugAction('halt')}
            className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] disabled:opacity-50 cursor-pointer"
          >
            <Pause className="w-3 h-3 text-amber-500" aria-hidden="true" /> 暂停
          </button>
          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() => void runDebugAction('resume')}
            className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] disabled:opacity-50 cursor-pointer"
          >
            <Play className="w-3 h-3 text-emerald-500" aria-hidden="true" /> 继续
          </button>
          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() => void runDebugAction('step')}
            className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] disabled:opacity-50 cursor-pointer"
          >
            <StepForward className="w-3 h-3 text-sky-500" aria-hidden="true" /> 单步
          </button>
          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() => void runDebugAction('reset')}
            className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] disabled:opacity-50 cursor-pointer"
          >
            <RotateCcw className="w-3 h-3" aria-hidden="true" /> 复位
          </button>
          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() => void runDebugAction('registers')}
            className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] disabled:opacity-50 cursor-pointer"
          >
            <Binary className="w-3 h-3 text-purple-400" aria-hidden="true" /> 读寄存器
          </button>
          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() => void runDebugAction('disconnect')}
            className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-hairline)] text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] disabled:opacity-50 cursor-pointer"
          >
            <Unplug className="w-3 h-3" aria-hidden="true" /> 断开
          </button>
        </div>

        {/* Memory / Breakpoint / RTT Query */}
        <div className="flex flex-wrap items-center gap-1.5">
          <input
            value={addrOrSymbol}
            onChange={(e) => setAddrOrSymbol(e.target.value)}
            placeholder="地址或符号 (0x20000000 / main)"
            aria-label="内存地址或 ELF 符号名"
            className="w-40 h-7 px-2 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[11px]"
          />
          <input
            type="number"
            min={1}
            max={4096}
            value={memLength}
            onChange={(e) => setMemLength(Math.max(1, Math.min(4096, Number(e.target.value) || 64)))}
            aria-label="读取字节长度"
            className="w-16 h-7 px-2 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[11px]"
          />
          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() =>
              void runDebugAction(
                'memory',
                isHexLike
                  ? { address: addrOrSymbol.trim(), length: memLength }
                  : { symbol: addrOrSymbol.trim(), length: memLength },
              )
            }
            className="px-2 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] disabled:opacity-50 cursor-pointer"
          >
            读内存
          </button>
          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() =>
              void runDebugAction(
                'breakpoint',
                isHexLike ? { address: addrOrSymbol.trim() } : { symbol: addrOrSymbol.trim() },
              )
            }
            className="px-2 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] disabled:opacity-50 cursor-pointer"
          >
            设断点
          </button>
          <button
            type="button"
            disabled={!pyocdReady || Boolean(busyCmd)}
            onClick={() => void runDebugAction('rtt', { rtt_channel: 0, duration_sec: 1.0 })}
            className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] disabled:opacity-50 cursor-pointer"
          >
            <Terminal className="w-3 h-3 text-emerald-500" aria-hidden="true" /> RTT 日志
          </button>
        </div>
      </div>

      {/* Registers Snapshot Grid */}
      {registers && Object.keys(registers).length > 0 && (
        <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] p-2.5 space-y-1.5">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-[11px] text-[var(--ink-primary)]">ARM Cortex-M 核心寄存器快照</span>
            <button
              type="button"
              onClick={handleAskVirgilAnalyzeDebug}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-[var(--brand-soft)] text-[var(--brand-ink)] text-[11px] font-semibold cursor-pointer"
            >
              <Sparkles className="w-3 h-3" aria-hidden="true" /> 让维吉尔分析寄存器/异常
            </button>
          </div>
          <div className="grid grid-cols-3 sm:grid-cols-6 gap-1.5 font-mono-code text-[11px]">
            {Object.entries(registers).map(([k, v]) => (
              <div
                key={k}
                className="px-2 py-1 rounded bg-[var(--surface-panel)] border border-[var(--border-hairline)] flex items-center justify-between"
              >
                <span className="text-[var(--ink-muted)] uppercase">{k}</span>
                <span className="text-[var(--ink-primary)]">{v}</span>
              </div>
            ))}
          </div>
          {faultRegs && Object.keys(faultRegs).length > 0 && (
            <div className="flex flex-wrap items-center gap-2 pt-1 font-mono-code text-[11px] text-amber-400">
              <span>Fault 状态:</span>
              {Object.entries(faultRegs).map(([k, v]) => (
                <span key={k} className="px-1.5 py-0.5 rounded bg-[var(--status-warn-bg)]">
                  {k}={v}
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Pack Hints / Probe Status */}
      {doctor?.target_info?.pack_hint && (
        <div className="text-[11px] text-[var(--ink-muted)] font-mono-code">
          CMSIS-Pack 提示：若目标型号未内置，请在终端运行 <code>{doctor.target_info.pack_hint}</code>
          {!hasProbes && pyocdReady ? ' · 当前未检测到已插入的 USB SWD 调试器' : ''}
        </div>
      )}

      {/* Live Debug Output Console */}
      {consoleLog && (
        <div className="space-y-1">
          <div className="flex items-center justify-between text-[11px] text-[var(--ink-muted)]">
            <span>pyOCD 硬件调试输出</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleAskVirgilAnalyzeDebug}
                className="inline-flex items-center gap-1 text-[var(--brand-ink)] hover:underline cursor-pointer"
              >
                <Sparkles className="w-3 h-3" aria-hidden="true" /> 发给维吉尔诊断
              </button>
              <button
                type="button"
                onClick={() => setConsoleLog('')}
                className="hover:text-[var(--ink-primary)] cursor-pointer"
              >
                清空
              </button>
            </div>
          </div>
          <pre
            aria-live="polite"
            className="rounded-lg border border-slate-800 bg-[#070b14] text-slate-200 p-2.5 max-h-40 overflow-y-auto font-mono-code text-[11px] whitespace-pre-wrap"
          >
            {consoleLog}
          </pre>
        </div>
      )}

      {/* Native <dialog> Destructive Confirmation Modal (modern-web-guidance: dialog) */}
      <dialog
        ref={confirmDialogRef}
        aria-labelledby={confirmTitleId}
        onClose={handleConfirmDialogClose}
        className="m-auto w-[min(440px,92vw)] rounded-2xl border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)] p-5 shadow-2xl"
      >
        <div className="space-y-3">
          <h1 id={confirmTitleId} className="text-sm font-semibold text-[var(--ink-primary)] flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-amber-500 shrink-0" aria-hidden="true" />
            <span>{pendingConfirm?.title || '确认硬件写入操作'}</span>
          </h1>
          <p className="text-xs text-[var(--ink-secondary)] whitespace-pre-line leading-relaxed">
            {pendingConfirm?.detail}
          </p>
          <form method="dialog" className="flex items-center justify-end gap-2 pt-2">
            <button
              type="submit"
              value="cancel"
              autoFocus
              className="px-3.5 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] text-[var(--ink-primary)] text-xs font-medium cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              value="confirm"
              className={`px-3.5 h-8 rounded-lg text-xs font-semibold cursor-pointer ${
                pendingConfirm?.kind === 'erase'
                  ? 'bg-rose-600 hover:bg-rose-700 text-white'
                  : 'bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-[var(--brand-on-primary)]'
              }`}
            >
              {pendingConfirm?.kind === 'erase' ? '确认整片擦除' : '确认烧录'}
            </button>
          </form>
        </div>
      </dialog>
    </div>
  );
}
