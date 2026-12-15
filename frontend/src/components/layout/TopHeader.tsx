import {
  Menu,
  Plus,
  Search,
  Sparkles,
  Crown,
  Zap,
  Factory,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';

export function TopHeader() {
  const user = useStudioStore((s) => s.user);
  const projects = useStudioStore((s) => s.projects);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const selectProject = useStudioStore((s) => s.selectProject);
  const tianboQuota = useStudioStore((s) => s.tianboQuota);
  const copilotOpen = useStudioStore((s) => s.copilotOpen);
  const setCopilotOpen = useStudioStore((s) => s.setCopilotOpen);
  const setCommandPaletteOpen = useStudioStore((s) => s.setCommandPaletteOpen);
  const setNewProjectModalOpen = useStudioStore((s) => s.setNewProjectModalOpen);
  const setMobileNavOpen = useStudioStore((s) => s.setMobileNavOpen);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);

  const isPro = user?.plan_tier === 'pro';
  const fabRem = tianboQuota?.remaining_count ?? user?.tianbo_free_fab_remaining ?? 5;
  const fabLim = tianboQuota?.monthly_limit ?? user?.tianbo_free_fab_limit ?? 5;

  return (
    <header className="h-12 shrink-0 w-full border-b border-[var(--border-hairline)] bg-[var(--surface-panel)] px-2.5 sm:px-3 flex items-center justify-between gap-2 z-30">
      <div className="flex items-center gap-2 min-w-0 flex-1 sm:flex-initial">
        <button
          type="button"
          onClick={() => setMobileNavOpen(true)}
          aria-label="菜单"
          className="lg:hidden w-8 h-8 rounded-lg flex items-center justify-center text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer shrink-0"
        >
          <Menu className="w-4 h-4" aria-hidden="true" />
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('dashboard')}
          className="flex items-center px-1 cursor-pointer shrink-0"
        >
          <span className="font-bold text-sm tracking-tight text-[var(--ink-primary)]">
            Vulcan Studio
          </span>
        </button>

        <span className="h-4 w-px bg-[var(--border-hairline)] hidden sm:inline-block shrink-0" />

        <div className="flex items-center min-w-0 flex-1 sm:flex-initial sm:w-48 md:w-56">
          <label htmlFor="top-project-select" className="sr-only">工程</label>
          <select
            id="top-project-select"
            value={activeProjectDir}
            onChange={(e) => void selectProject(e.target.value)}
            className="h-8 w-full min-w-0 px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-xs font-medium text-[var(--ink-primary)] truncate cursor-pointer"
          >
            {projects.length === 0 ? (
              <option value="">暂无工程</option>
            ) : (
              projects.map((p) => (
                <option key={p.project_dir} value={p.project_dir}>
                  {p.project_name}
                </option>
              ))
            )}
          </select>
        </div>
      </div>

      <button
        type="button"
        onClick={() => setCommandPaletteOpen(true)}
        className="hidden xl:flex items-center justify-between gap-4 h-8 w-52 px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-muted)] hover:border-[var(--border-strong)] transition cursor-pointer shrink-0"
      >
        <span className="flex items-center gap-2 truncate">
          <Search className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
          <span>搜索...</span>
        </span>
        <kbd className="text-[10px] font-mono-code px-1.5 py-0.5 rounded bg-[var(--surface-panel)] border border-[var(--border-hairline)]">
          ⌘K
        </kbd>
      </button>

      <div className="flex items-center gap-1.5 shrink-0">
        <button
          type="button"
          onClick={() => setActiveTab('billing')}
          className="hidden md:inline-flex items-center gap-1 px-2 h-8 rounded-lg border border-[var(--border-hairline)] bg-[var(--brand-soft)] text-[var(--brand-ink)] text-[11px] font-semibold cursor-pointer whitespace-nowrap"
        >
          {isPro ? <Crown className="w-3 h-3" aria-hidden="true" /> : <Zap className="w-3 h-3" aria-hidden="true" />}
          <span>{isPro ? '专业版' : '标准版'}</span>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('fab')}
          className="hidden lg:inline-flex items-center gap-1 px-2 h-8 rounded-lg border border-[var(--border-hairline)] bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)] text-[11px] font-semibold cursor-pointer whitespace-nowrap"
        >
          <Factory className="w-3 h-3" aria-hidden="true" />
          <span>打板 {fabRem}/{fabLim}</span>
        </button>

        <button
          type="button"
          onClick={() => setNewProjectModalOpen(true)}
          className="hidden sm:inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-xs font-medium text-[var(--ink-primary)] transition cursor-pointer whitespace-nowrap"
        >
          <Plus className="w-3.5 h-3.5" aria-hidden="true" />
          <span>新建</span>
        </button>

        <button
          type="button"
          aria-pressed={copilotOpen}
          aria-label="维吉尔"
          onClick={() => setCopilotOpen(!copilotOpen)}
          className={`inline-flex items-center justify-center gap-1.5 px-2.5 h-8 rounded-lg border text-xs font-medium transition cursor-pointer whitespace-nowrap ${
            copilotOpen
              ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)] text-[var(--brand-ink)]'
              : 'border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)]'
          }`}
        >
          <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
          <span className="hidden md:inline">维吉尔</span>
        </button>
      </div>
    </header>
  );
}
