import {
  Cpu,
  Menu,
  Plus,
  Search,
  Sparkles,
  Users,
  KeyRound,
  LogOut,
  Sun,
  Moon,
  Play,
  CheckCircle2,
  AlertCircle,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { DropdownMenu } from '@/components/ui/DropdownMenu';

export function TopHeader() {
  const user = useStudioStore((s) => s.user);
  const theme = useStudioStore((s) => s.theme);
  const toggleTheme = useStudioStore((s) => s.toggleTheme);
  const projects = useStudioStore((s) => s.projects);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const selectProject = useStudioStore((s) => s.selectProject);
  const preflight = useStudioStore((s) => s.preflight);
  const copilotOpen = useStudioStore((s) => s.copilotOpen);
  const setCopilotOpen = useStudioStore((s) => s.setCopilotOpen);
  const setCommandPaletteOpen = useStudioStore((s) => s.setCommandPaletteOpen);
  const setNewProjectModalOpen = useStudioStore((s) => s.setNewProjectModalOpen);
  const setMobileNavOpen = useStudioStore((s) => s.setMobileNavOpen);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const setChangePwModalOpen = useStudioStore((s) => s.setChangePwModalOpen);
  const setAdminUsersModalOpen = useStudioStore((s) => s.setAdminUsersModalOpen);
  const logout = useStudioStore((s) => s.logout);

  const isAdmin = user?.role === 'admin';
  const readyToolsCount = preflight?.tools?.filter((t) => t.status).length ?? 0;
  const totalToolsCount = preflight?.tools?.length ?? 0;

  return (
    <header className="h-12 shrink-0 w-full border-b border-[var(--border-hairline)] bg-[var(--surface-panel)] px-2.5 sm:px-3 flex items-center justify-between gap-1.5 sm:gap-2 z-30">
      {/* Left: Mobile Drawer Trigger + Brand + Single Project Switcher */}
      <div className="flex items-center gap-1.5 sm:gap-2 min-w-0 flex-1 sm:flex-initial">
        <button
          type="button"
          onClick={() => setMobileNavOpen(true)}
          aria-label="展开导航菜单"
          className="lg:hidden w-8 h-8 rounded-lg flex items-center justify-center text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer shrink-0"
        >
          <Menu className="w-4 h-4" aria-hidden="true" />
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('dashboard')}
          className="flex items-center gap-2 sm:pr-2 cursor-pointer shrink-0"
        >
          <span className="w-7 h-7 rounded-lg bg-[var(--brand-primary)] text-white flex items-center justify-center shadow-xs">
            <Cpu className="w-4 h-4" aria-hidden="true" />
          </span>
          <span className="font-bold text-sm tracking-tight text-[var(--ink-primary)] hidden sm:inline">
            Vulcan Studio
          </span>
        </button>

        <span className="h-4 w-px bg-[var(--border-hairline)] hidden sm:inline-block shrink-0" />

        <div className="flex items-center gap-1.5 min-w-0 flex-1 sm:flex-initial sm:w-52 md:w-56">
          <label htmlFor="top-project-select" className="sr-only">当前工程</label>
          <select
            id="top-project-select"
            value={activeProjectDir}
            onChange={(e) => void selectProject(e.target.value)}
            className="h-8 w-full min-w-0 px-2 sm:px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-xs font-medium text-[var(--ink-primary)] truncate cursor-pointer"
          >
            {projects.length === 0 ? (
              <option value="">暂无工程</option>
            ) : (
              projects.map((p) => (
                <option key={p.project_dir} value={p.project_dir}>
                  {p.project_name} ({p.mcu})
                </option>
              ))
            )}
          </select>
        </div>
      </div>

      {/* Center: Compact Command Search */}
      <button
        type="button"
        onClick={() => setCommandPaletteOpen(true)}
        className="hidden md:flex items-center justify-between gap-4 h-8 w-52 xl:w-72 px-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-muted)] hover:border-[var(--border-strong)] transition cursor-pointer shrink-0"
      >
        <span className="flex items-center gap-2 truncate">
          <Search className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
          <span className="truncate">搜索页面、工程或命令...</span>
        </span>
        <kbd className="text-[10px] font-mono-code px-1.5 py-0.5 rounded bg-[var(--surface-panel)] border border-[var(--border-hairline)] text-[var(--ink-muted)]">
          ⌘K
        </kbd>
      </button>

      {/* Right: Single Primary Action + Copilot + Compact Health + User Menu */}
      <div className="flex items-center gap-1 sm:gap-1.5 shrink-0">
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
          onClick={() => setActiveTab('pipeline')}
          aria-label="一键构建"
          className="inline-flex items-center justify-center gap-1 px-2 sm:px-2.5 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-semibold transition cursor-pointer whitespace-nowrap"
        >
          <Play className="w-3 h-3 fill-current" aria-hidden="true" />
          <span className="hidden sm:inline">一键构建</span>
        </button>

        <button
          type="button"
          aria-pressed={copilotOpen}
          aria-label="智能助手"
          onClick={() => setCopilotOpen(!copilotOpen)}
          className={`inline-flex items-center justify-center gap-1.5 px-2 sm:px-2.5 h-8 rounded-lg border text-xs font-medium transition cursor-pointer whitespace-nowrap ${
            copilotOpen
              ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)] text-[var(--brand-ink)]'
              : 'border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] hover:bg-[var(--surface-subtle)]'
          }`}
        >
          <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
          <span className="hidden md:inline">智能助手</span>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('settings')}
          title={
            totalToolsCount > 0
              ? `工具链状态：${readyToolsCount}/${totalToolsCount} 就绪（点击查看详情）`
              : '正在检测本地/云端工具链'
          }
          aria-label="查看工具链与环境状态"
          className="hidden xl:inline-flex items-center gap-1 px-2 h-8 rounded-lg border border-[var(--border-hairline)] text-[11px] text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] cursor-pointer"
        >
          {preflight?.all_ready ? (
            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500" aria-hidden="true" />
          ) : (
            <AlertCircle className="w-3.5 h-3.5 text-amber-500" aria-hidden="true" />
          )}
          <span className="font-mono-code">
            {totalToolsCount > 0 ? `${readyToolsCount}/${totalToolsCount}` : '环境'}
          </span>
        </button>

        <button
          type="button"
          onClick={toggleTheme}
          title={theme === 'dark' ? '切换浅色外观' : '切换深色外观'}
          aria-label={theme === 'dark' ? '切换浅色外观' : '切换深色外观'}
          className="w-8 h-8 rounded-lg border border-[var(--border-hairline)] flex items-center justify-center text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer"
        >
          {theme === 'dark' ? <Sun className="w-3.5 h-3.5" aria-hidden="true" /> : <Moon className="w-3.5 h-3.5" aria-hidden="true" />}
        </button>

        <DropdownMenu
          label={user?.display_name || user?.username || '账号'}
          align="right"
          items={[
            ...(isAdmin
              ? [
                  {
                    id: 'admin-users',
                    label: '用户与权限管理',
                    desc: '创建普通用户、重置密码、启停账号',
                    icon: <Users className="w-3.5 h-3.5" />,
                    onClick: () => setAdminUsersModalOpen(true),
                  },
                ]
              : []),
            {
              id: 'change-pw',
              label: '修改登录密码',
              icon: <KeyRound className="w-3.5 h-3.5" />,
              onClick: () => setChangePwModalOpen(true),
            },
            {
              id: 'logout',
              label: '退出登录',
              icon: <LogOut className="w-3.5 h-3.5" />,
              tone: 'danger',
              onClick: () => void logout(),
            },
          ]}
        />
      </div>
    </header>
  );
}
