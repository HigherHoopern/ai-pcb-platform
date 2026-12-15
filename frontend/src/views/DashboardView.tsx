import {
  Plus,
  Cpu,
  CircuitBoard,
  Factory,
  Crown,
  ArrowRight,
  CheckCircle2,
  AlertTriangle,
  Sparkles,
  FolderOpen,
  Zap,
  Cable,
} from 'lucide-react';
import { NavTabId, useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';

export function DashboardView() {
  const user = useStudioStore((s) => s.user);
  const projects = useStudioStore((s) => s.projects);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const activeDetail = useStudioStore((s) => s.activeDetail);
  const billingOverview = useStudioStore((s) => s.billingOverview);
  const jlcEdaStatus = useStudioStore((s) => s.jlcEdaStatus);
  const tianboQuota = useStudioStore((s) => s.tianboQuota);
  const selectProject = useStudioStore((s) => s.selectProject);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const setNewProjectModalOpen = useStudioStore((s) => s.setNewProjectModalOpen);
  const setCopilotOpen = useStudioStore((s) => s.setCopilotOpen);
  const pushToast = useStudioStore((s) => s.pushToast);

  const handleOpenLocalFolder = async () => {
    try {
      const res = await apiFetch<{ success?: boolean; path?: string; cancelled?: boolean; error?: string }>(
        '/api/projects/pick_native_folder',
        { method: 'POST' },
      );
      if (res.cancelled) return;
      if (res.success && res.path) {
        await selectProject(res.path);
        pushToast(`已加载：${res.path.split('/').pop()}`, 'success');
      } else {
        pushToast(res.error || '打开目录失败', 'warn');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '不支持打开本地目录', 'warn');
    }
  };

  const sub = billingOverview?.subscription;
  const isPro = sub?.plan_tier === 'pro' || user?.plan_tier === 'pro';
  const fabRem = tianboQuota?.remaining_count ?? user?.tianbo_free_fab_remaining ?? 5;
  const fabLim = tianboQuota?.monthly_limit ?? user?.tianbo_free_fab_limit ?? 5;

  const isEdaOnline =
    jlcEdaStatus?.active_mode === 'desktop_wss_bridge' ||
    jlcEdaStatus?.active_mode === 'desktop_api_gateway' ||
    jlcEdaStatus?.active_mode === 'local_api_gateway';
  const edaChannelLabel =
    jlcEdaStatus?.active_mode === 'desktop_wss_bridge'
      ? 'CLI 桥接'
      : jlcEdaStatus?.active_mode === 'desktop_api_gateway' || jlcEdaStatus?.active_mode === 'local_api_gateway'
        ? 'API Gateway'
        : '云端引擎';

  const workflowSteps: Array<{
    step: string;
    tab: NavTabId;
    title: string;
    icon: React.ReactNode;
    done?: boolean;
  }> = [
    {
      step: '01',
      tab: 'spec',
      title: '规格与引脚',
      icon: <Cpu className="w-4 h-4" aria-hidden="true" />,
      done: (activeDetail?.pinout?.length ?? 0) > 0,
    },
    {
      step: '02',
      tab: 'pcb',
      title: '画原理图',
      icon: <Cable className="w-4 h-4" aria-hidden="true" />,
      done: Boolean(activeDetail?.hardware?.primary_sch),
    },
    {
      step: '03',
      tab: 'pcb',
      title: '布局布线',
      icon: <CircuitBoard className="w-4 h-4" aria-hidden="true" />,
      done: Boolean(activeDetail?.hardware?.primary_pcb),
    },
    {
      step: '04',
      tab: 'fab',
      title: `免费打板 (${fabRem}/${fabLim})`,
      icon: <Factory className="w-4 h-4" aria-hidden="true" />,
      done: Boolean(activeDetail?.hardware?.gerber_zip),
    },
  ];

  return (
    <div className="max-w-6xl mx-auto p-5 sm:p-6 space-y-6">
      {/* Header */}
      <section className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] px-5 py-4 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div className="space-y-1 min-w-0">
          <h1 className="text-lg sm:text-xl font-bold tracking-tight text-[var(--ink-primary)] truncate">
            {activeDetail ? activeDetail.project_name : '工作台'}
          </h1>
          {activeDetail?.spec?.project_summary && (
            <p className="text-xs text-[var(--ink-secondary)] max-w-2xl line-clamp-1">
              {activeDetail.spec.project_summary}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => setNewProjectModalOpen(true)}
            className="inline-flex items-center gap-1.5 px-4 h-9 rounded-xl bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-semibold shadow-xs transition cursor-pointer"
          >
            <Plus className="w-4 h-4" aria-hidden="true" />
            新建工程
          </button>
          {user?.role === 'admin' && (
            <button
              type="button"
              onClick={() => void handleOpenLocalFolder()}
              className="inline-flex items-center gap-1.5 px-3.5 h-9 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-xs font-medium text-[var(--ink-primary)] transition cursor-pointer"
            >
              <FolderOpen className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
              本地目录
            </button>
          )}
          <button
            type="button"
            onClick={() => setCopilotOpen(true)}
            className="inline-flex items-center gap-1.5 px-3.5 h-9 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-xs font-medium text-[var(--ink-primary)] transition cursor-pointer"
          >
            <Sparkles className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
            维吉尔
          </button>
        </div>
      </section>

      {/* KPI Strip */}
      <section className="grid grid-cols-1 md:grid-cols-3 gap-3.5">
        <button
          type="button"
          onClick={() => setActiveTab('billing')}
          className="text-left rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--brand-primary)] p-4 transition cursor-pointer space-y-2"
        >
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-[var(--ink-secondary)] flex items-center gap-1.5">
              {isPro ? <Crown className="w-3.5 h-3.5 text-amber-500" /> : <Zap className="w-3.5 h-3.5 text-sky-500" />}
              {isPro ? '专业版' : '标准版'}
            </span>
            <span className="font-mono-code text-[11px] text-[var(--ink-muted)]">Token</span>
          </div>
          <div className="text-base font-bold font-mono-code text-[var(--ink-primary)]">
            {sub?.used_tokens_display || '0'} / {sub?.included_tokens_display || '1.000B'}
          </div>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('pcb')}
          className="text-left rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--brand-primary)] p-4 transition cursor-pointer space-y-2"
        >
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-[var(--ink-secondary)] flex items-center gap-1.5">
              <CircuitBoard className="w-3.5 h-3.5 text-sky-500" />
              嘉立创 EDA
            </span>
            <span className="font-mono-code text-[11px] text-emerald-600 dark:text-emerald-400">
              {isEdaOnline ? '在线' : '就绪'}
            </span>
          </div>
          <div className="text-base font-bold text-[var(--ink-primary)] truncate">
            {edaChannelLabel}
          </div>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('fab')}
          className="text-left rounded-xl border border-emerald-500/35 bg-emerald-500/5 hover:border-emerald-500 p-4 transition cursor-pointer space-y-2"
        >
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-emerald-700 dark:text-emerald-300 flex items-center gap-1.5">
              <Factory className="w-3.5 h-3.5" />
              免费打板
            </span>
            <span className="font-mono-code text-[11px] text-emerald-600 dark:text-emerald-400">
              {tianboQuota?.billing_month || '本月'}
            </span>
          </div>
          <div className="text-base font-bold font-mono-code text-[var(--ink-primary)]">
            {fabRem} / {fabLim} 次
          </div>
        </button>
      </section>

      {/* 4-Step Flow */}
      <section className="space-y-2.5">
        <h2 className="text-xs font-semibold text-[var(--ink-muted)] tracking-wide">设计流程</h2>
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          {workflowSteps.map((st) => (
            <button
              key={st.step}
              type="button"
              onClick={() => setActiveTab(st.tab)}
              className="group text-left px-4 py-3.5 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--brand-primary)] transition cursor-pointer flex items-center justify-between gap-2"
            >
              <div className="flex items-center gap-2.5 min-w-0">
                <span className="w-7 h-7 rounded-lg bg-[var(--brand-soft)] text-[var(--brand-ink)] flex items-center justify-center shrink-0">
                  {st.icon}
                </span>
                <div className="min-w-0">
                  <div className="font-mono-code text-[10px] font-semibold text-[var(--ink-muted)]">{st.step}</div>
                  <div className="text-xs font-semibold text-[var(--ink-primary)] truncate">{st.title}</div>
                </div>
              </div>
              {st.done ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0" aria-hidden="true" />
              ) : (
                <ArrowRight className="w-3.5 h-3.5 text-[var(--ink-muted)] group-hover:translate-x-0.5 transition-transform shrink-0" aria-hidden="true" />
              )}
            </button>
          ))}
        </div>
      </section>

      {/* Projects Grid */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold text-[var(--ink-muted)] tracking-wide">
            工程列表（{projects.length}）
          </h2>
          {activeDetail && (
            <button
              type="button"
              onClick={() => setActiveTab('pcb')}
              className="text-xs font-medium text-[var(--brand-ink)] hover:underline inline-flex items-center gap-1 cursor-pointer"
            >
              进入画布 <ArrowRight className="w-3.5 h-3.5" aria-hidden="true" />
            </button>
          )}
        </div>

        {projects.length === 0 ? (
          <div className="p-10 rounded-2xl border border-dashed border-[var(--border-strong)] text-center space-y-3 bg-[var(--surface-panel)]">
            <div className="text-sm font-semibold text-[var(--ink-primary)]">暂无工程</div>
            <button
              type="button"
              onClick={() => setNewProjectModalOpen(true)}
              className="inline-flex items-center gap-1.5 px-4 h-8 rounded-lg bg-[var(--brand-primary)] text-white text-xs font-semibold cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" aria-hidden="true" /> 新建工程
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3.5">
            {projects.map((p) => {
              const isActive = p.project_dir === activeProjectDir;
              const drcTotal = (p.drc_violations ?? 0) + (p.drc_unconnected ?? 0);
              return (
                <div
                  key={p.project_dir}
                  onClick={() => void selectProject(p.project_dir)}
                  className={`p-4 rounded-xl border transition cursor-pointer flex flex-col justify-between gap-3 ${
                    isActive
                      ? 'border-[var(--brand-primary)] bg-[var(--surface-panel)] ring-1 ring-[var(--brand-primary)]/40 shadow-xs'
                      : 'border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--border-strong)]'
                  }`}
                >
                  <div className="space-y-1.5">
                    <div className="flex items-start justify-between gap-2">
                      <h3 className="text-sm font-bold text-[var(--ink-primary)] truncate">{p.project_name}</h3>
                      {isActive && (
                        <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-[var(--brand-soft)] text-[var(--brand-ink)] shrink-0">
                          当前
                        </span>
                      )}
                    </div>
                    <div className="text-[11px] font-mono-code text-[var(--brand-ink)]">
                      {p.mcu} · {p.dimensions} · {p.pin_count} Pin
                    </div>
                    {p.summary && (
                      <p className="text-[11px] text-[var(--ink-muted)] line-clamp-2 leading-relaxed">
                        {p.summary}
                      </p>
                    )}
                  </div>

                  <div className="pt-2.5 border-t border-[var(--border-hairline)] flex items-center justify-between text-[11px]">
                    <span
                      className={`inline-flex items-center gap-1 font-medium ${
                        drcTotal === 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-amber-600 dark:text-amber-400'
                      }`}
                    >
                      {drcTotal === 0 ? (
                        <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
                      ) : (
                        <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
                      )}
                      {p.has_pcb ? `${drcTotal} DRC` : '待布板'}
                    </span>

                    <div className="flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        onClick={async () => {
                          if (!isActive) await selectProject(p.project_dir);
                          setActiveTab('pcb');
                        }}
                        className="px-2 py-0.5 rounded-md border border-[var(--border-hairline)] hover:border-[var(--brand-primary)] text-[var(--ink-secondary)] hover:text-[var(--brand-ink)] cursor-pointer"
                      >
                        画布
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          if (!isActive) await selectProject(p.project_dir);
                          setActiveTab('fab');
                        }}
                        className="px-2 py-0.5 rounded-md border border-emerald-500/40 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10 cursor-pointer"
                      >
                        打板
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
