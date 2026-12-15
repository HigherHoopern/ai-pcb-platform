import React, { useCallback, useEffect, useState } from 'react';
import {
  Cpu,
  Users,
  Factory,
  BarChart3,
  LogOut,
  ExternalLink,
  Loader2,
  Server,
  ChevronDown,
  ChevronUp,
  Menu,
  X,
  PanelLeftClose,
  PanelLeftOpen,
} from 'lucide-react';
import { apiFetch, clearStoredAuth, getCloudApiBase, setCloudApiBase, setStoredToken } from '@/lib/apiClient';
import { AuthUser } from '@/types/api';
import {
  applyPaletteToDom,
  getInitialPalette,
  PaletteId,
  subscribePaletteStorageSync,
} from '@/lib/themePalettes';
import { SidebarPalettePicker } from '@/components/ui/SidebarPalettePicker';
import { SidebarUserFooter } from '@/components/ui/SidebarUserFooter';
import { AdminConsoleView, AdminPortalTab } from './AdminConsoleView';

interface AdminToast {
  id: string;
  text: string;
  tone: 'info' | 'success' | 'warn' | 'error';
}

export function AdminApp() {
  const [authState, setAuthState] = useState<'checking' | 'authenticated' | 'unauthenticated'>('checking');
  const [adminUser, setAdminUser] = useState<AuthUser | null>(null);
  const [tab, setTab] = useState<AdminPortalTab>('tier_models');
  const [palette, setPalette] = useState<PaletteId>(getInitialPalette);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [toasts, setToasts] = useState<AdminToast[]>([]);

  // Login form state
  const [username, setUsername] = useState('admin');
  const [password, setPassword] = useState('');
  const [loginErr, setLoginErr] = useState('');
  const [loggingIn, setLoggingIn] = useState(false);
  const [showServerCfg, setShowServerCfg] = useState(false);
  const [serverUrl, setServerUrl] = useState(() => getCloudApiBase());

  const pushToast = useCallback((text: string, tone: AdminToast['tone'] = 'info') => {
    const id = `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
    setToasts((prev) => [...prev.slice(-4), { id, text, tone }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4200);
  }, []);

  useEffect(() => {
    apiFetch<{ authenticated: boolean; user?: AuthUser }>('/api/auth/me', { skipAuthRedirect: true })
      .then((res) => {
        if (res.authenticated && res.user && res.user.role === 'admin') {
          setAdminUser(res.user);
          setAuthState('authenticated');
        } else {
          setAuthState('unauthenticated');
        }
      })
      .catch(() => {
        setAuthState('unauthenticated');
      });
  }, []);

  useEffect(() => {
    applyPaletteToDom(palette);
    return subscribePaletteStorageSync((next) => setPalette(next));
  }, []);

  const handleSelectPalette = (next: PaletteId) => {
    applyPaletteToDom(next);
    setPalette(next);
  };

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoginErr('');
    if (!username.trim() || !password) return;
    if (showServerCfg) {
      setCloudApiBase(serverUrl.trim());
    }
    setLoggingIn(true);
    try {
      const res = await apiFetch<{ success?: boolean; token?: string; user?: AuthUser; error?: string }>(
        '/api/auth/login',
        {
          method: 'POST',
          skipAuthRedirect: true,
          body: JSON.stringify({ username: username.trim(), password }),
        },
      );
      if (!res.success || !res.token || !res.user) {
        setLoginErr(res.error || '用户名或密码错误');
        return;
      }
      if (res.user.role !== 'admin') {
        clearStoredAuth();
        await apiFetch('/api/auth/logout', { method: 'POST', skipAuthRedirect: true }).catch(() => {});
        setLoginErr('该账号不是超级管理员，无法进入管理后台');
        return;
      }
      setStoredToken(res.token);
      setAdminUser(res.user);
      setAuthState('authenticated');
      setPassword('');
    } catch (err) {
      setLoginErr(err instanceof Error ? err.message : '登录失败');
    } finally {
      setLoggingIn(false);
    }
  };

  const handleLogout = async () => {
    await apiFetch('/api/auth/logout', { method: 'POST', skipAuthRedirect: true }).catch(() => {});
    clearStoredAuth();
    setAdminUser(null);
    setAuthState('unauthenticated');
  };

  if (authState === 'checking') {
    return (
      <div className="h-dvh w-screen flex items-center justify-center bg-[var(--surface-canvas)] text-[var(--ink-secondary)] text-xs gap-2">
        <Loader2 className="w-4 h-4 animate-spin text-[var(--brand-ink)]" aria-hidden="true" />
        <span>加载管理后台...</span>
      </div>
    );
  }

  if (authState === 'unauthenticated') {
    return (
      <div className="min-h-dvh w-full flex items-center justify-center p-4 bg-[var(--surface-canvas)] text-[var(--ink-primary)]">
        <div className="w-full max-w-[400px] rounded-2xl border border-[var(--border-strong)] bg-[var(--surface-panel)] shadow-2xl p-7 space-y-5">
          <div>
            <h1 className="text-lg font-bold tracking-tight text-[var(--ink-primary)]">Vulcan Studio 管理后台</h1>
            <p className="text-xs text-[var(--ink-muted)] mt-1">超级管理员登录</p>
          </div>

          <form onSubmit={handleLogin} className="space-y-4">
            <div className="space-y-1.5">
              <label htmlFor="admin-login-user" className="block text-xs font-medium text-[var(--ink-secondary)]">
                管理员账号
              </label>
              <input
                id="admin-login-user"
                name="username"
                type="text"
                autoComplete="username"
                spellCheck={false}
                autoCorrect="off"
                autoCapitalize="none"
                required
                autoFocus
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                className="w-full h-10 px-3.5 rounded-xl bg-[var(--surface-canvas)] border border-[var(--border-strong)] text-sm text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)] focus:border-[var(--brand-primary)] focus:outline-none"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="admin-login-pw" className="block text-xs font-medium text-[var(--ink-secondary)]">
                密码
              </label>
              <input
                id="admin-login-pw"
                name="password"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="请输入管理员密码"
                className="w-full h-10 px-3.5 rounded-xl bg-[var(--surface-canvas)] border border-[var(--border-strong)] text-sm text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)] focus:border-[var(--brand-primary)] focus:outline-none"
              />
            </div>

            <div className="pt-0.5">
              <button
                type="button"
                onClick={() => setShowServerCfg((v) => !v)}
                className="inline-flex items-center gap-1.5 text-[11px] text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer"
              >
                <Server className="w-3 h-3" aria-hidden="true" />
                <span>服务器地址</span>
                {showServerCfg ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
              </button>
              {showServerCfg && (
                <input
                  type="url"
                  value={serverUrl}
                  onChange={(e) => setServerUrl(e.target.value)}
                  placeholder="留空同源，或填 https://api.example.com"
                  className="mt-2 w-full h-9 px-3 rounded-lg bg-[var(--surface-canvas)] border border-[var(--border-strong)] text-xs font-mono-code text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)] focus:border-[var(--brand-primary)] focus:outline-none"
                />
              )}
            </div>

            {loginErr && (
              <div
                role="alert"
                className="px-3 py-2 rounded-lg bg-[var(--status-err-bg)] border border-[var(--status-err-ink)]/40 text-xs text-[var(--status-err-ink)]"
              >
                {loginErr}
              </div>
            )}

            <button
              type="submit"
              disabled={loggingIn}
              className="w-full h-10 rounded-xl bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] disabled:opacity-60 text-[var(--brand-on-primary)] text-sm font-semibold flex items-center justify-center gap-2 transition cursor-pointer"
            >
              {loggingIn && <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />}
              <span>{loggingIn ? '验证中...' : '进入管理后台'}</span>
            </button>
          </form>
        </div>
      </div>
    );
  }

  const navTabs: Array<{ id: AdminPortalTab; label: string; icon: React.ReactNode }> = [
    { id: 'tier_models', label: '版本模型配置', icon: <Cpu className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'users', label: '用户与配额', icon: <Users className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'usage_logs', label: 'Token 与提问日志', icon: <BarChart3 className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'fab_orders', label: '天博打板审单', icon: <Factory className="w-4 h-4 shrink-0" aria-hidden="true" /> },
  ];

  const renderSidebarContent = (isMobile = false) => {
    const isCollapsed = !isMobile && sidebarCollapsed;
    const itemLayoutClass = isCollapsed ? 'justify-center px-0' : 'gap-2.5 px-3';
    return (
    <div className="h-full flex flex-col justify-between p-2.5">
      <nav aria-label="后台导航" className="space-y-1">
        {navTabs.map((item) => {
          const active = tab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              aria-current={active ? 'page' : undefined}
              title={isCollapsed ? item.label : undefined}
              onClick={() => {
                setTab(item.id);
                if (isMobile) setMobileNavOpen(false);
              }}
              className={`w-full flex items-center ${itemLayoutClass} py-2.5 rounded-lg text-xs font-medium transition cursor-pointer ${
                active
                  ? 'bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold'
                  : 'text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]'
              }`}
            >
              {item.icon}
              {!isCollapsed && <span className="truncate">{item.label}</span>}
            </button>
          );
        })}
      </nav>

      {/* 侧边栏底部：用户工作台快捷入口 + 5套界面配色选择器 + 收起侧栏 + 管理员用户信息卡片 */}
      <div className="pt-2 mt-2 border-t border-[var(--border-hairline)] space-y-1.5 shrink-0">
        <a
          href="/"
          target="_blank"
          rel="noreferrer"
          title={isCollapsed ? '用户工作台' : undefined}
          className={`w-full flex items-center ${itemLayoutClass} py-2 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]`}
        >
          <ExternalLink className="w-4 h-4 shrink-0" aria-hidden="true" />
          {!isCollapsed && <span className="truncate">用户工作台</span>}
        </a>

        <SidebarPalettePicker
          palette={palette}
          onSelect={handleSelectPalette}
          collapsed={isCollapsed}
        />

        {!isMobile && (
          <button
            type="button"
            onClick={() => setSidebarCollapsed((v) => !v)}
            aria-label={sidebarCollapsed ? '展开侧栏' : '收起侧栏'}
            title={sidebarCollapsed ? '展开侧栏' : '收起侧栏'}
            className="w-full flex items-center justify-center gap-1.5 py-1.5 rounded-lg text-[11px] text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer"
          >
            {sidebarCollapsed ? (
              <PanelLeftOpen className="w-4 h-4" aria-hidden="true" />
            ) : (
              <PanelLeftClose className="w-4 h-4" aria-hidden="true" />
            )}
            {!sidebarCollapsed && <span>收起侧栏</span>}
          </button>
        )}

        <SidebarUserFooter
          displayName={adminUser?.display_name || adminUser?.username || '管理员'}
          username={adminUser?.username}
          badgeText="超管"
          subtitle={adminUser?.username ? `@${adminUser.username}` : '超级管理员'}
          collapsed={isCollapsed}
          actions={[
            {
              id: 'open-studio',
              label: '打开用户工作台',
              icon: <ExternalLink className="w-3.5 h-3.5" />,
              href: '/',
              target: '_blank',
            },
            {
              id: 'logout',
              label: '退出登录',
              icon: <LogOut className="w-3.5 h-3.5" />,
              tone: 'danger',
              onClick: () => void handleLogout(),
            },
          ]}
        />
      </div>
    </div>
    );
  };

  return (
    <div className="h-dvh w-screen overflow-hidden flex flex-col bg-[var(--surface-canvas)] text-[var(--ink-primary)]">
      {/* Minimal Top Header */}
      <header className="h-12 shrink-0 w-full border-b border-[var(--border-hairline)] bg-[var(--surface-panel)] px-4 flex items-center justify-between gap-3 z-30">
        <div className="flex items-center gap-2.5 min-w-0">
          <button
            type="button"
            onClick={() => setMobileNavOpen(true)}
            aria-label="打开菜单"
            className="lg:hidden w-8 h-8 rounded-lg flex items-center justify-center text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer shrink-0"
          >
            <Menu className="w-4 h-4" aria-hidden="true" />
          </button>
          <span className="font-bold text-sm tracking-tight text-[var(--ink-primary)] truncate">
            Vulcan Studio 管理后台
          </span>
        </div>

        <span className="inline-flex items-center px-2 py-0.5 rounded-md bg-[var(--brand-soft)] text-[var(--brand-ink)] text-[11px] font-semibold">
          控制台
        </span>
      </header>

      {/* Body: Left Sidebar Toolbar + Main Workspace */}
      <div className="flex-1 min-h-0 flex overflow-hidden relative">
        <aside
          className={`hidden lg:flex flex-col shrink-0 border-r border-[var(--border-hairline)] bg-[var(--surface-panel)] transition-all duration-150 ${
            sidebarCollapsed ? 'w-14' : 'w-56'
          }`}
        >
          {renderSidebarContent(false)}
        </aside>

        {mobileNavOpen && (
          <div className="lg:hidden fixed inset-0 z-40 flex">
            <div
              className="fixed inset-0 bg-slate-950/50 backdrop-blur-xs"
              onClick={() => setMobileNavOpen(false)}
            />
            <aside className="relative z-10 w-60 max-w-[80vw] h-full bg-[var(--surface-panel)] border-r border-[var(--border-strong)] shadow-2xl flex flex-col">
              <div className="h-12 px-4 border-b border-[var(--border-hairline)] flex items-center justify-between">
                <span className="text-xs font-bold text-[var(--ink-primary)]">Vulcan Studio 管理后台</span>
                <button
                  type="button"
                  onClick={() => setMobileNavOpen(false)}
                  aria-label="关闭菜单"
                  className="w-7 h-7 rounded-lg flex items-center justify-center text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] cursor-pointer"
                >
                  <X className="w-4 h-4" aria-hidden="true" />
                </button>
              </div>
              <div className="flex-1 overflow-y-auto">{renderSidebarContent(true)}</div>
            </aside>
          </div>
        )}

        <main className="flex-1 min-w-0 min-h-0 overflow-y-auto">
          <AdminConsoleView activeTab={tab} onToast={pushToast} onPasswordReset={(target) => {
            if (target === adminUser?.username) {
              setUsername(target);
              setLoginErr('密码已更新，请使用新密码登录');
              void handleLogout();
            }
          }} />
        </main>
      </div>

      {/* Standalone Toasts */}
      {toasts.length > 0 && (
        <div
          aria-live="polite"
          className="fixed bottom-4 right-4 z-50 flex flex-col gap-2 max-w-sm pointer-events-none"
        >
          {toasts.map((t) => (
            <div
              key={t.id}
              className={`pointer-events-auto px-3.5 py-2.5 rounded-xl border text-xs font-medium shadow-lg backdrop-blur-md ${
                t.tone === 'success'
                  ? 'bg-emerald-950/90 border-emerald-500/50 text-emerald-100'
                  : t.tone === 'error'
                    ? 'bg-rose-950/90 border-rose-500/50 text-rose-100'
                    : t.tone === 'warn'
                      ? 'bg-amber-950/90 border-amber-500/50 text-amber-100'
                      : 'bg-slate-900/90 border-slate-700 text-slate-100'
              }`}
            >
              {t.text}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
