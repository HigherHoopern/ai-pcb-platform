import {
  Plus,
  Cpu,
  CircuitBoard,
  Code2,
  ShieldCheck,
  ArrowRight,
  CheckCircle2,
  AlertTriangle,
  Sparkles,
  FileCode2,
  Layers,
  FolderOpen,
  BookOpen,
} from 'lucide-react';
import { NavTabId, useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';

export function DashboardView() {
  const user = useStudioStore((s) => s.user);
  const projects = useStudioStore((s) => s.projects);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const activeDetail = useStudioStore((s) => s.activeDetail);
  const selectProject = useStudioStore((s) => s.selectProject);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const setNewProjectModalOpen = useStudioStore((s) => s.setNewProjectModalOpen);
  const setCopilotOpen = useStudioStore((s) => s.setCopilotOpen);
  const latestAudit = useStudioStore((s) => s.latestAudit);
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
        pushToast(`已加载本地工程目录：${res.path.split('/').pop()}`, 'success');
      } else {
        pushToast(res.error || '打开本地目录失败', 'warn');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '当前环境不支持调用本机目录选择器', 'warn');
    }
  };

  const workflowSteps: Array<{
    step: string;
    tab: NavTabId;
    title: string;
    desc: string;
    icon: React.ReactNode;
    done?: boolean;
  }> = [
    {
      step: '01',
      tab: 'spec',
      title: '定义需求与芯片引脚',
      desc: '可视化芯片引脚图分配外设，自动同步 bsp_pinout.h',
      icon: <Cpu className="w-4 h-4" aria-hidden="true" />,
      done: (activeDetail?.pinout?.length ?? 0) > 0,
    },
    {
      step: '02',
      tab: 'pcb',
      title: '原理图与 PCB 硬件设计',
      desc: '2D/原理图交互缩放、立创抓库、自动布线与桌面 KiCad 协同',
      icon: <CircuitBoard className="w-4 h-4" aria-hidden="true" />,
      done: Boolean(activeDetail?.hardware?.primary_pcb),
    },
    {
      step: '03',
      tab: 'firmware',
      title: 'C99 固件开发与仿真',
      desc: '引脚宏覆盖率追踪、PlatformIO/ARM-GCC 构建与波形逻辑分析',
      icon: <Code2 className="w-4 h-4" aria-hidden="true" />,
      done: (activeDetail?.firmware?.files?.length ?? 0) > 1,
    },
    {
      step: '04',
      tab: 'verify',
      title: '6 步质检与嘉立创投产',
      desc: 'ERC/DRC/DFM/固件四维签核，一键导出 Gerber、BOM 与 CPL',
      icon: <ShieldCheck className="w-4 h-4" aria-hidden="true" />,
      done: Boolean(latestAudit?.signoff_ready),
    },
  ];

  return (
    <div className="max-w-6xl mx-auto p-5 sm:p-6 space-y-6">
      {/* Hero Banner — Product-First, Calm & Actionable */}
      <section className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-5 sm:p-6 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div className="space-y-1.5">
          <div className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-[var(--brand-soft)] text-[var(--brand-ink)] text-[11px] font-semibold">
            <Layers className="w-3 h-3" aria-hidden="true" />
            软硬协同工作台 · 单一引脚事实源
          </div>
          <h1 className="text-lg sm:text-xl font-bold tracking-tight text-[var(--ink-primary)]">
            {activeDetail ? `当前工程：${activeDetail.project_name}` : '欢迎使用 Vulcan Studio'}
          </h1>
          <p className="text-xs text-[var(--ink-secondary)] max-w-2xl leading-relaxed">
            {activeDetail?.spec?.project_summary ||
              '从自然语言需求或可视化芯片引脚出发，一站式完成原理图、PCB 版图、C99 嵌入式固件与嘉立创打样交付。'}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => setNewProjectModalOpen(true)}
            className="inline-flex items-center gap-1.5 px-4 h-9 rounded-xl bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-semibold shadow-xs transition cursor-pointer"
          >
            <Plus className="w-4 h-4" aria-hidden="true" />
            新建硬件工程
          </button>
          {user?.role === 'admin' && (
            <button
              type="button"
              onClick={() => void handleOpenLocalFolder()}
              className="inline-flex items-center gap-1.5 px-3.5 h-9 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-xs font-medium text-[var(--ink-primary)] transition cursor-pointer"
            >
              <FolderOpen className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
              打开本地目录
            </button>
          )}
          <button
            type="button"
            onClick={() => setCopilotOpen(true)}
            className="inline-flex items-center gap-1.5 px-3.5 h-9 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-xs font-medium text-[var(--ink-primary)] transition cursor-pointer"
          >
            <Sparkles className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
            让 AI 协助设计
          </button>
          <a
            href="/static/user_guide.html"
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1.5 px-3 h-9 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] text-xs font-medium text-[var(--ink-secondary)] transition"
          >
            <BookOpen className="w-3.5 h-3.5" aria-hidden="true" />
            新手教程
          </a>
        </div>
      </section>

      {/* Guided 4-Step R&D Flow */}
      <section className="space-y-2.5">
        <h2 className="text-xs font-semibold text-[var(--ink-muted)] tracking-wide">推荐研发路径</h2>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          {workflowSteps.map((st) => (
            <button
              key={st.step}
              type="button"
              onClick={() => setActiveTab(st.tab)}
              className="group text-left p-4 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--brand-primary)] transition cursor-pointer flex flex-col justify-between gap-3"
            >
              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-2 text-[var(--brand-ink)]">
                  <span className="w-7 h-7 rounded-lg bg-[var(--brand-soft)] flex items-center justify-center">
                    {st.icon}
                  </span>
                  <span className="font-mono-code text-[11px] font-bold opacity-75">STEP {st.step}</span>
                </span>
                {st.done ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-500" aria-hidden="true" />
                ) : (
                  <ArrowRight className="w-3.5 h-3.5 text-[var(--ink-muted)] group-hover:translate-x-0.5 transition-transform" aria-hidden="true" />
                )}
              </div>
              <div>
                <div className="text-xs font-semibold text-[var(--ink-primary)]">{st.title}</div>
                <p className="text-[11px] text-[var(--ink-muted)] mt-1 leading-relaxed">{st.desc}</p>
              </div>
            </button>
          ))}
        </div>
      </section>

      {/* My Projects Grid */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold text-[var(--ink-muted)] tracking-wide">
            我的工程目录（{projects.length}）
          </h2>
          {activeDetail && (
            <button
              type="button"
              onClick={() => setActiveTab('pcb')}
              className="text-xs font-medium text-[var(--brand-ink)] hover:underline inline-flex items-center gap-1 cursor-pointer"
            >
              进入当前 PCB 画布 <ArrowRight className="w-3.5 h-3.5" aria-hidden="true" />
            </button>
          )}
        </div>

        {projects.length === 0 ? (
          <div className="p-10 rounded-2xl border border-dashed border-[var(--border-strong)] text-center space-y-3 bg-[var(--surface-panel)]">
            <div className="text-sm font-semibold text-[var(--ink-primary)]">尚无硬件工程</div>
            <p className="text-xs text-[var(--ink-muted)]">点击下方按钮基于模板或自定义芯片创建您的第一个 PCB 与固件项目。</p>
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
                          当前激活
                        </span>
                      )}
                    </div>
                    <div className="text-[11px] font-mono-code text-[var(--brand-ink)]">
                      {p.mcu} · {p.dimensions} · {p.pin_count} 引脚
                    </div>
                    <p className="text-[11px] text-[var(--ink-muted)] line-clamp-2 leading-relaxed">
                      {p.summary || '软硬件协同开发工程'}
                    </p>
                  </div>

                  <div className="pt-2.5 border-t border-[var(--border-hairline)] flex items-center justify-between text-[11px]">
                    <div className="flex items-center gap-2.5">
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
                        {p.has_pcb ? `${drcTotal} DRC` : '待生成 PCB'}
                      </span>
                      <span className="inline-flex items-center gap-1 text-[var(--ink-muted)]">
                        <FileCode2 className="w-3.5 h-3.5" aria-hidden="true" />
                        {p.fw_file_count ?? 0} 固件文件
                      </span>
                    </div>

                    <div className="flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        onClick={async () => {
                          if (!isActive) await selectProject(p.project_dir);
                          setActiveTab('pcb');
                        }}
                        className="px-2 py-0.5 rounded-md border border-[var(--border-hairline)] hover:border-[var(--brand-primary)] text-[var(--ink-secondary)] hover:text-[var(--brand-ink)] cursor-pointer"
                      >
                        PCB
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          if (!isActive) await selectProject(p.project_dir);
                          setActiveTab('firmware');
                        }}
                        className="px-2 py-0.5 rounded-md border border-[var(--border-hairline)] hover:border-[var(--brand-primary)] text-[var(--ink-secondary)] hover:text-[var(--brand-ink)] cursor-pointer"
                      >
                        固件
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
