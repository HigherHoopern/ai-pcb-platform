import { useEffect, useState } from 'react';
import {
  ShieldCheck,
  Play,
  Wrench,
  Sparkles,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  Loader2,
  Save,
  Cpu,
  CircuitBoard,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';
import { getStatusLabel } from '@/lib/format';
import { AuditStep, FullAuditResult, ProjectDetail } from '@/types/api';

export function VerifyView() {
  const detail = useStudioStore((s) => s.activeDetail);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const audit = useStudioStore((s) => s.latestAudit);
  const setLatestAudit = useStudioStore((s) => s.setLatestAudit);
  const setActiveDetail = useStudioStore((s) => s.setActiveDetail);
  const setCopilotOpen = useStudioStore((s) => s.setCopilotOpen);
  const setCopilotDraft = useStudioStore((s) => s.setCopilotDraft);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [selectedStepId, setSelectedStepId] = useState('s1_pinout');
  const [running, setRunning] = useState(false);
  const [healing, setHealing] = useState(false);

  // Custom hard assertions
  const [maxWidth, setMaxWidth] = useState(100);
  const [maxHeight, setMaxHeight] = useState(100);
  const [maxFlash, setMaxFlash] = useState(85);
  const [maxRam, setMaxRam] = useState(85);
  const [reqNets, setReqNets] = useState('SWDIO,SWCLK');

  useEffect(() => {
    const cr = audit?.custom_rules as Record<string, unknown> | undefined;
    if (!cr) return;
    if (typeof cr.max_width_mm === 'number') setMaxWidth(cr.max_width_mm);
    if (typeof cr.max_height_mm === 'number') setMaxHeight(cr.max_height_mm);
    if (typeof cr.max_flash_pct === 'number') setMaxFlash(cr.max_flash_pct);
    if (typeof cr.max_ram_pct === 'number') setMaxRam(cr.max_ram_pct);
    if (typeof cr.required_nets === 'string') setReqNets(cr.required_nets);
    else if (Array.isArray(cr.required_nets)) setReqNets(cr.required_nets.join(','));
  }, [audit?.custom_rules]);

  const customEval = audit?.custom_evaluation;
  const customAssertions = customEval?.assertions || customEval?.items || [];
  const customPassedCount = customEval?.passed_count ?? customEval?.passed ?? customAssertions.filter((a) => a.passed).length;
  const customTotalCount = customEval?.total_count ?? customEval?.total ?? customAssertions.length;

  const steps: AuditStep[] = audit?.pipeline_steps || [];
  const currentStep = steps.find((s) => s.id === selectedStepId) || steps[0] || null;
  const hwGate = audit?.hardware_signoff;
  const fwGate = audit?.firmware_signoff;

  const STEP_TO_DIM: Record<string, string> = {
    s1_pinout: 'electrical_pinout',
    s2_schematic: 'schematic_audit',
    s3_pcb_drc: 'kicad_drc',
    s4_jlc_dfm: 'jlcpcb_dfm',
    s5_fw_gcc: 'firmware_co_verify',
  };
  const currentDim = currentStep && STEP_TO_DIM[currentStep.id]
    ? audit?.dimensions?.[STEP_TO_DIM[currentStep.id]]
    : undefined;

  const runFullAudit = async (onlySteps?: string[]) => {
    if (!activeProjectDir) return;
    setRunning(true);
    try {
      const res = await apiFetch<{ success?: boolean; audit?: FullAuditResult; detail?: ProjectDetail }>(
        '/api/verify/full_audit',
        {
          method: 'POST',
          body: JSON.stringify({
            project_dir: activeProjectDir,
            selected_steps: onlySteps,
          }),
        },
      );
      if (res.audit) setLatestAudit(res.audit);
      if (res.detail) setActiveDetail(res.detail);
      pushToast(`质检流水线完成：综合评分 ${res.audit?.overall_score ?? '-'} 分`, 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '质检执行失败', 'error');
    } finally {
      setRunning(false);
    }
  };

  const runAutoHeal = async (scope = 'all') => {
    if (!activeProjectDir) return;
    setHealing(true);
    try {
      const res = await apiFetch<{ success?: boolean; audit?: FullAuditResult; detail?: ProjectDetail; message?: string }>(
        '/api/verify/auto_correct',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, scope }),
        },
      );
      if (res.audit) setLatestAudit(res.audit);
      if (res.detail) setActiveDetail(res.detail);
      pushToast(res.message || '自动矫正闭环已完成', 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '自动矫正失败', 'error');
    } finally {
      setHealing(false);
    }
  };

  const handleSaveRules = async () => {
    if (!activeProjectDir) return;
    try {
      const res = await apiFetch<{ success?: boolean; audit?: FullAuditResult }>('/api/verify/custom_rules', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          rules: {
            max_width_mm: maxWidth,
            max_height_mm: maxHeight,
            max_flash_pct: maxFlash,
            max_ram_pct: maxRam,
            required_nets: reqNets
              .split(/[,，]/)
              .map((s) => s.trim())
              .filter(Boolean)
              .join(','),
          },
        }),
      });
      if (res.audit) setLatestAudit(res.audit);
      pushToast('专项验收规则已保存并完成即时复检', 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '保存规则失败', 'error');
    }
  };

  if (!detail) {
    return <div className="p-10 text-center text-xs text-[var(--ink-muted)]">请先选择工程</div>;
  }

  return (
    <div className="max-w-7xl mx-auto p-4 sm:p-5 space-y-5 text-xs">
      {/* Clean Score Summary Banner */}
      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-4">
          <div
            className={`w-14 h-14 rounded-2xl flex flex-col items-center justify-center border font-mono-code ${
              (audit?.overall_score ?? 0) >= 90
                ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)] border-emerald-300 dark:border-emerald-800'
                : (audit?.overall_score ?? 0) >= 70
                  ? 'bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)] border-amber-300 dark:border-amber-800'
                  : 'bg-[var(--status-err-bg)] text-[var(--status-err-ink)] border-rose-300 dark:border-rose-800'
            }`}
          >
            <span className="text-lg font-bold leading-none">{audit?.overall_score ?? '--'}</span>
            <span className="text-[10px] mt-0.5">综合分</span>
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-base font-bold text-[var(--ink-primary)]">
                质检签核 · {detail.project_name}
              </h1>
              <span
                className={`px-2 py-0.5 rounded-full text-[11px] font-semibold ${
                  audit?.signoff_ready
                    ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                    : 'bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)]'
                }`}
              >
                {audit?.signoff_ready ? '可签核' : '待优化'}
              </span>
            </div>
            <p className="text-[11px] text-[var(--ink-muted)] mt-1 font-mono-code">
              {detail.spec?.mcu?.model || '-'} · {detail.spec?.mechanical?.width_mm || '-'}×{detail.spec?.mechanical?.height_mm || '-'}mm · {detail.spec?.mechanical?.layers || 2}层
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={running}
            onClick={() => void runFullAudit()}
            className="inline-flex items-center gap-1.5 px-4 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold disabled:opacity-60 cursor-pointer"
          >
            {running ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Play className="w-3 h-3 fill-current" />}
            全流程检测
          </button>
          <button
            type="button"
            disabled={healing}
            onClick={() => void runAutoHeal('all')}
            className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] font-medium text-[var(--ink-primary)] cursor-pointer"
          >
            {healing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Wrench className="w-3.5 h-3.5 text-emerald-600" />}
            自动修复
          </button>
          <button
            type="button"
            onClick={() => {
              setCopilotDraft('请根据当前 S1–S6 质检报告，逐项修复所有未通过与告警项并复检签核。');
              setCopilotOpen(true);
            }}
            className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg border border-[var(--border-hairline)] bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold cursor-pointer"
          >
            <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
            维吉尔精修
          </button>
        </div>
      </div>

      {/* Dual Independent Release Gates: Hardware Fab Sign-Off (S1~S4) vs Firmware Delivery Sign-Off (S5~S6) */}
      {(hwGate || fwGate) && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {hwGate && (
            <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <CircuitBoard className="w-4 h-4 text-[var(--brand-ink)]" aria-hidden="true" />
                  <span className="font-bold text-[var(--ink-primary)]">硬件打样签核门禁 (S1～S4)</span>
                  <span
                    className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                      hwGate.ready
                        ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                        : hwGate.p0_blockers.length > 0
                          ? 'bg-[var(--status-err-bg)] text-[var(--status-err-ink)]'
                          : 'bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)]'
                    }`}
                  >
                    {hwGate.ready ? '可放行打样' : hwGate.p0_blockers.length > 0 ? 'P0 阻断打样' : '存在告警'}
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="font-mono-code font-bold text-sm text-[var(--ink-primary)]">{hwGate.score} 分</span>
                  <button
                    type="button"
                    disabled={running}
                    onClick={() => void runFullAudit(['s1_pinout', 's2_schematic', 's3_pcb_drc', 's4_jlc_dfm'])}
                    className="px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] text-[11px] font-medium cursor-pointer disabled:opacity-50"
                  >
                    仅测硬件 S1~S4
                  </button>
                </div>
              </div>
              <p className="text-[11px] text-[var(--ink-secondary)]">{hwGate.summary}</p>
              {hwGate.p0_blockers.length > 0 && (
                <ul className="space-y-1 text-[11px] text-[var(--status-err-ink)] bg-[var(--status-err-bg)]/40 border border-rose-500/30 rounded-lg p-2.5">
                  {hwGate.p0_blockers.map((b, idx) => (
                    <li key={idx} className="flex items-start gap-1.5">
                      <XCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
                      <span>[P0 阻断] {b}</span>
                    </li>
                  ))}
                </ul>
              )}
              {hwGate.warnings.length > 0 && (
                <ul className="space-y-1 text-[11px] text-[var(--status-warn-ink)]">
                  {hwGate.warnings.map((w, idx) => (
                    <li key={idx} className="flex items-start gap-1.5">
                      <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
                      <span>{w}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {fwGate && (
            <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Cpu className="w-4 h-4 text-emerald-500" aria-hidden="true" />
                  <span className="font-bold text-[var(--ink-primary)]">固件交付签核门禁 (S5～S6)</span>
                  <span
                    className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                      fwGate.ready
                        ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                        : fwGate.p0_blockers.length > 0
                          ? 'bg-[var(--status-err-bg)] text-[var(--status-err-ink)]'
                          : 'bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)]'
                    }`}
                  >
                    {fwGate.ready ? '固件可交付' : fwGate.p0_blockers.length > 0 ? '编译阻断' : '驱动待完善'}
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="font-mono-code font-bold text-sm text-[var(--ink-primary)]">{fwGate.score} 分</span>
                  <button
                    type="button"
                    disabled={running}
                    onClick={() => void runFullAudit(['s5_fw_gcc', 's6_fw_sim'])}
                    className="px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] text-[11px] font-medium cursor-pointer disabled:opacity-50"
                  >
                    仅测固件 S5~S6
                  </button>
                </div>
              </div>
              <p className="text-[11px] text-[var(--ink-secondary)]">{fwGate.summary}</p>
              {fwGate.p0_blockers.length > 0 && (
                <ul className="space-y-1 text-[11px] text-[var(--status-err-ink)] bg-[var(--status-err-bg)]/40 border border-rose-500/30 rounded-lg p-2.5">
                  {fwGate.p0_blockers.map((b, idx) => (
                    <li key={idx} className="flex items-start gap-1.5">
                      <XCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
                      <span>[P0 阻断] {b}</span>
                    </li>
                  ))}
                </ul>
              )}
              {fwGate.warnings.length > 0 && (
                <ul className="space-y-1 text-[11px] text-[var(--status-warn-ink)]">
                  {fwGate.warnings.map((w, idx) => (
                    <li key={idx} className="flex items-start gap-1.5">
                      <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
                      <span>{w}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}

      {/* CLEAN 6-STEP HORIZONTAL STEPPER (Zero Truncation, Zero Wrapped Buttons!) */}
      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
        <div className="p-3 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2">
          {steps.map((st) => {
            const stInfo = getStatusLabel(st.status);
            const active = currentStep?.id === st.id;
            return (
              <button
                key={st.id}
                type="button"
                onClick={() => setSelectedStepId(st.id)}
                className={`text-left p-2.5 rounded-xl border transition cursor-pointer flex flex-col justify-between gap-1.5 ${
                  active
                    ? 'border-[var(--brand-primary)] bg-[var(--surface-panel)] ring-1 ring-[var(--brand-primary)]/40 shadow-xs'
                    : 'border-[var(--border-hairline)] bg-[var(--surface-panel)]/70 hover:border-[var(--border-strong)]'
                }`}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="font-mono-code font-bold text-[11px] text-[var(--brand-ink)]">{st.step_num}</span>
                  <span
                    className={`px-1.5 py-0.5 rounded-full text-[10px] font-semibold ${
                      stInfo.tone === 'ok'
                        ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                        : stInfo.tone === 'warn'
                          ? 'bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)]'
                          : 'bg-[var(--status-err-bg)] text-[var(--status-err-ink)]'
                    }`}
                  >
                    {stInfo.text}
                  </span>
                </div>
                <div className="font-semibold text-[var(--ink-primary)] leading-snug">{st.title}</div>
                <div className="text-[11px] font-mono-code text-[var(--ink-muted)]">{st.score} 分</div>
              </button>
            );
          })}
        </div>

        {/* Selected Step Detail Inspector */}
        {currentStep && (
          <div className="p-4 space-y-3">
            <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <ShieldCheck className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
                  <span className="text-sm font-bold text-[var(--ink-primary)]">
                    {currentStep.step_num} · {currentStep.title}
                  </span>
                  {currentStep.mode && (
                    <span className="px-2 py-0.5 rounded-md bg-[var(--surface-subtle)] text-[var(--ink-secondary)] font-mono-code text-[10px]">
                      模式: {currentStep.mode === 'static_fallback' ? '云端静态规则预检' : '真实工具链验真'}
                    </span>
                  )}
                  {currentStep.elapsed_ms !== undefined && (
                    <span className="text-[11px] font-mono-code text-[var(--ink-muted)]">{currentStep.elapsed_ms}ms</span>
                  )}
                </div>
                <p className="text-xs text-[var(--ink-secondary)] leading-relaxed">{currentStep.summary}</p>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <button
                  type="button"
                  disabled={running}
                  onClick={() => void runFullAudit([currentStep.id])}
                  className="px-3 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] font-medium whitespace-nowrap cursor-pointer"
                >
                  单步复测
                </button>
                {currentStep.heal_scope && (
                  <button
                    type="button"
                    disabled={healing}
                    onClick={() => void runAutoHeal(currentStep.heal_scope)}
                    className="px-3 h-8 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold whitespace-nowrap cursor-pointer"
                  >
                    自动矫正此项
                  </button>
                )}
              </div>
            </div>

            {currentDim?.checks && currentDim.checks.length > 0 && (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2 pt-2 border-t border-[var(--border-hairline)]">
                {currentDim.checks.map((chk, idx) => (
                  <div
                    key={idx}
                    className="px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] flex items-start gap-2"
                  >
                    {chk.passed ? (
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0 mt-0.5" aria-hidden="true" />
                    ) : (
                      <AlertTriangle className="w-3.5 h-3.5 text-amber-500 shrink-0 mt-0.5" aria-hidden="true" />
                    )}
                    <div className="min-w-0">
                      <div className="font-medium text-[var(--ink-primary)]">{chk.title}</div>
                      {chk.detail && <div className="text-[11px] text-[var(--ink-muted)] mt-0.5">{chk.detail}</div>}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Custom Verification Hard Assertions (WCAG AA High-Contrast Light & Dark!) */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-5 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-[var(--ink-primary)]">参数化硬约束阈值</span>
            <button
              type="button"
              onClick={() => void handleSaveRules()}
              className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg bg-[var(--brand-primary)] text-white font-semibold cursor-pointer"
            >
              <Save className="w-3.5 h-3.5" aria-hidden="true" /> 保存并复检
            </button>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <label className="space-y-1">
              <span className="block text-[11px] font-medium text-[var(--ink-secondary)]">最大板长 (mm)</span>
              <input type="number" value={maxWidth} onChange={(e) => setMaxWidth(Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[var(--ink-primary)]" />
            </label>
            <label className="space-y-1">
              <span className="block text-[11px] font-medium text-[var(--ink-secondary)]">最大板宽 (mm)</span>
              <input type="number" value={maxHeight} onChange={(e) => setMaxHeight(Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[var(--ink-primary)]" />
            </label>
            <label className="space-y-1">
              <span className="block text-[11px] font-medium text-[var(--ink-secondary)]">Flash 占用上限 (%)</span>
              <input type="number" value={maxFlash} onChange={(e) => setMaxFlash(Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[var(--ink-primary)]" />
            </label>
            <label className="space-y-1">
              <span className="block text-[11px] font-medium text-[var(--ink-secondary)]">SRAM 占用上限 (%)</span>
              <input type="number" value={maxRam} onChange={(e) => setMaxRam(Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[var(--ink-primary)]" />
            </label>
            <label className="space-y-1 col-span-2">
              <span className="block text-[11px] font-medium text-[var(--ink-secondary)]">必含关键信号网络（逗号分隔）</span>
              <input value={reqNets} onChange={(e) => setReqNets(e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[var(--ink-primary)]" />
            </label>
          </div>
        </div>

        <div className="lg:col-span-7 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 space-y-2.5">
          <div className="font-semibold text-[var(--ink-primary)]">
            专项约束校验明细 ({customPassedCount}/{customTotalCount})
          </div>
          <div className="space-y-2 max-h-64 overflow-y-auto">
            {customAssertions.length === 0 ? (
              <div className="p-4 text-center text-[var(--ink-muted)]">点击“运行全流程检测”查看全部硬约束断言结果</div>
            ) : (
              customAssertions.map((item, i) => (
                <div
                  key={item.id || i}
                  className="p-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] flex items-center justify-between gap-3"
                >
                  <div className="flex items-start gap-2 min-w-0">
                    {item.passed ? (
                      <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0 mt-0.5" aria-hidden="true" />
                    ) : item.hard ? (
                      <XCircle className="w-4 h-4 text-rose-500 shrink-0 mt-0.5" aria-hidden="true" />
                    ) : (
                      <AlertTriangle className="w-4 h-4 text-amber-500 shrink-0 mt-0.5" aria-hidden="true" />
                    )}
                    <div className="min-w-0">
                      <div className="font-medium text-[var(--ink-primary)]">{item.title}</div>
                      {item.detail && <div className="text-[11px] text-[var(--ink-muted)] mt-0.5">{item.detail}</div>}
                    </div>
                  </div>
                  <span
                    className={`px-2 py-0.5 rounded-full text-[10px] font-semibold shrink-0 ${
                      item.passed
                        ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                        : 'bg-[var(--status-err-bg)] text-[var(--status-err-ink)]'
                    }`}
                  >
                    {item.passed ? 'PASS' : 'FAIL'}
                  </span>
                </div>
              ))
            )}
          </div>
        </div>
      </div>

      {/* Collapsible Execution Log */}
      {audit?.execution_log && audit.execution_log.length > 0 && (
        <details className="rounded-xl border border-[var(--border-hairline)] overflow-hidden bg-[var(--surface-panel)]">
          <summary className="px-4 py-2.5 cursor-pointer font-semibold text-[var(--ink-primary)] bg-[var(--surface-subtle)]/40">
            查看质检执行日志 ({audit.execution_log.length} 行)
          </summary>
          <pre className="code-surface-dark p-3.5 text-[11px] font-mono-code max-h-56 overflow-y-auto leading-relaxed">
            {audit.execution_log.join('\n')}
          </pre>
        </details>
      )}
    </div>
  );
}
