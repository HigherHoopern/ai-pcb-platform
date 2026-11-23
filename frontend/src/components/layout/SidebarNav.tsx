import {
  LayoutGrid,
  Cpu,
  CircuitBoard,
  Code2,
  ShieldCheck,
  Workflow,
  BookOpen,
  Settings,
  Users,
  ExternalLink,
  Package,
  PanelLeftClose,
  PanelLeftOpen,
  X,
} from 'lucide-react';
import { NavTabId, useStudioStore } from '@/store/useStudioStore';
import { apiFetch, triggerFileDownload } from '@/lib/apiClient';

interface NavItem {
  id: NavTabId;
  label: string;
  icon: React.ReactNode;
  badge?: string;
  badgeTone?: 'ok' | 'warn' | 'err';
}

export function SidebarNav() {
  const user = useStudioStore((s) => s.user);
  const activeTab = useStudioStore((s) => s.activeTab);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const collapsed = useStudioStore((s) => s.sidebarCollapsed);
  const setCollapsed = useStudioStore((s) => s.setSidebarCollapsed);
  const mobileOpen = useStudioStore((s) => s.mobileNavOpen);
  const setMobileOpen = useStudioStore((s) => s.setMobileNavOpen);
  const latestAudit = useStudioStore((s) => s.latestAudit);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const setAdminUsersModalOpen = useStudioStore((s) => s.setAdminUsersModalOpen);
  const pushToast = useStudioStore((s) => s.pushToast);

  const isAdmin = user?.role === 'admin';
  const score = latestAudit?.overall_score;
  const scoreTone: 'ok' | 'warn' | 'err' | undefined =
    score === undefined ? undefined : score >= 90 ? 'ok' : score >= 70 ? 'warn' : 'err';

  const designItems: NavItem[] = [
    { id: 'dashboard', label: '项目工作台', icon: <LayoutGrid className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'spec', label: '规格与芯片引脚', icon: <Cpu className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'pcb', label: 'PCB 硬件设计', icon: <CircuitBoard className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'firmware', label: 'C 固件与仿真', icon: <Code2 className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    {
      id: 'verify',
      label: '质检与签核',
      icon: <ShieldCheck className="w-4 h-4 shrink-0" aria-hidden="true" />,
      badge: score !== undefined ? `${score}分` : undefined,
      badgeTone: scoreTone,
    },
  ];

  const systemItems: NavItem[] = [
    { id: 'pipeline', label: '自动构建流水线', icon: <Workflow className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'skills', label: '规范库与知识蒸馏', icon: <BookOpen className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'settings', label: '系统与模型设置', icon: <Settings className="w-4 h-4 shrink-0" aria-hidden="true" /> },
  ];

  const handleOpenKicad = async () => {
    if (!activeProjectDir) {
      pushToast('请先选择或创建一个工程', 'warn');
      return;
    }
    try {
      const res = await apiFetch<{ success?: boolean; cloud_only?: boolean; message?: string; error?: string }>(
        '/api/projects/open_local',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, action: 'kicad' }),
        },
      );
      if (res.success) {
        pushToast(res.message || '已在桌面 KiCad 中打开当前 PCB', 'success');
      } else if (res.cloud_only) {
        pushToast('当前为远端云端环境，正在导出工程包供本机 KiCad 打开...', 'info');
        await handleExportBundle();
      } else {
        pushToast(res.error || '未能拉起 KiCad', 'warn');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '打开 KiCad 失败', 'error');
    }
  };

  const handleExportBundle = async () => {
    if (!activeProjectDir) {
      pushToast('请先选择工程', 'warn');
      return;
    }
    try {
      pushToast('正在打包全套软硬件交付包 (KiCad + Gerber + BOM + C 源码)...', 'info');
      const res = await apiFetch<{ success?: boolean; bundle?: { bundle_zip?: string; bundle_name?: string }; error?: string }>(
        '/api/projects/export_bundle',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir }),
        },
      );
      if (res.success && res.bundle?.bundle_zip) {
        triggerFileDownload(res.bundle.bundle_zip, res.bundle.bundle_name);
        pushToast(`交付包已生成：${res.bundle.bundle_name || 'Full_Release_Bundle.zip'}`, 'success');
      } else {
        pushToast(res.error || '打包失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '打包失败', 'error');
    }
  };

  const renderGroup = (title: string, items: NavItem[]) => (
    <div className="space-y-0.5">
      {!collapsed && (
        <div className="px-3 pt-3 pb-1 text-[11px] font-semibold text-[var(--ink-muted)] tracking-wide">
          {title}
        </div>
      )}
      {items.map((item) => {
        const active = activeTab === item.id;
        return (
          <button
            key={item.id}
            type="button"
            onClick={() => setActiveTab(item.id)}
            title={collapsed ? item.label : undefined}
            aria-current={active ? 'page' : undefined}
            className={`w-full flex items-center justify-between gap-2 px-3 py-2 rounded-lg text-xs font-medium transition cursor-pointer ${
              active
                ? 'bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold'
                : 'text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]'
            }`}
          >
            <span className="flex items-center gap-2.5 min-w-0">
              {item.icon}
              {!collapsed && <span className="truncate">{item.label}</span>}
            </span>
            {!collapsed && item.badge && (
              <span
                className={`px-1.5 py-0.5 rounded-full text-[10px] font-mono-code font-semibold shrink-0 ${
                  item.badgeTone === 'ok'
                    ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                    : item.badgeTone === 'warn'
                      ? 'bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)]'
                      : 'bg-[var(--status-err-bg)] text-[var(--status-err-ink)]'
                }`}
              >
                {item.badge}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );

  const navBody = (
    <div className="h-full flex flex-col justify-between p-2">
      <nav aria-label="主工作区导航" className="space-y-1 overflow-y-auto flex-1">
        {renderGroup('设计工作流', designItems)}
        {renderGroup('构建与规范', systemItems)}

        {isAdmin && (
          <div className="pt-1">
            <button
              type="button"
              onClick={() => {
                setMobileOpen(false);
                setAdminUsersModalOpen(true);
              }}
              title={collapsed ? '用户管理' : undefined}
              className="w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer"
            >
              <Users className="w-4 h-4 shrink-0 text-amber-500" aria-hidden="true" />
              {!collapsed && <span className="truncate">用户管理</span>}
            </button>
          </div>
        )}
      </nav>

      {/* Compact Desktop Bridge & Export Footer */}
      <div className="pt-2 mt-2 border-t border-[var(--border-hairline)] space-y-1">
        <button
          type="button"
          onClick={() => void handleOpenKicad()}
          title={collapsed ? '用 KiCad 打开当前 PCB' : undefined}
          className="w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer"
        >
          <ExternalLink className="w-4 h-4 shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
          {!collapsed && <span className="truncate">用 KiCad 打开</span>}
        </button>
        <button
          type="button"
          onClick={() => void handleExportBundle()}
          title={collapsed ? '导出交付包 ZIP' : undefined}
          className="w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer"
        >
          <Package className="w-4 h-4 shrink-0 text-[var(--brand-primary)]" aria-hidden="true" />
          {!collapsed && <span className="truncate">导出交付包 ZIP</span>}
        </button>
        <a
          href="/static/user_guide.html"
          target="_blank"
          rel="noreferrer"
          title={collapsed ? '新手使用指南 (HTML)' : undefined}
          className="w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]"
        >
          <BookOpen className="w-4 h-4 shrink-0 text-[var(--ink-muted)]" aria-hidden="true" />
          {!collapsed && <span className="truncate">新手使用指南 ↗</span>}
        </a>

        <button
          type="button"
          onClick={() => setCollapsed(!collapsed)}
          aria-label={collapsed ? '展开侧边栏' : '折叠侧边栏'}
          className="hidden lg:flex w-full items-center justify-center gap-1.5 py-1.5 rounded-lg text-[11px] text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer"
        >
          {collapsed ? <PanelLeftOpen className="w-4 h-4" aria-hidden="true" /> : <PanelLeftClose className="w-4 h-4" aria-hidden="true" />}
          {!collapsed && <span>收起侧栏</span>}
        </button>
      </div>
    </div>
  );

  return (
    <>
      {/* Desktop persistent sidebar */}
      <aside
        className={`hidden lg:flex flex-col shrink-0 border-r border-[var(--border-hairline)] bg-[var(--surface-panel)] transition-all duration-150 ${
          collapsed ? 'w-14' : 'w-52'
        }`}
      >
        {navBody}
      </aside>

      {/* Mobile / tablet overlay drawer (<1024px) */}
      {mobileOpen && (
        <div className="lg:hidden fixed inset-0 z-40 flex">
          <div
            className="fixed inset-0 bg-slate-950/50 backdrop-blur-xs"
            onClick={() => setMobileOpen(false)}
          />
          <aside className="relative z-10 w-60 max-w-[80vw] h-full bg-[var(--surface-panel)] border-r border-[var(--border-strong)] shadow-2xl flex flex-col">
            <div className="h-12 px-3 border-b border-[var(--border-hairline)] flex items-center justify-between">
              <span className="text-xs font-bold text-[var(--ink-primary)]">导航菜单</span>
              <button
                type="button"
                onClick={() => setMobileOpen(false)}
                aria-label="关闭菜单"
                className="w-7 h-7 rounded-lg flex items-center justify-center text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)]"
              >
                <X className="w-4 h-4" aria-hidden="true" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto">{navBody}</div>
          </aside>
        </div>
      )}
    </>
  );
}
