import React, { useCallback, useEffect, useState } from 'react';
import { KeyRound, RefreshCw, Shield, Trash2, UserPlus, UserCheck, UserX } from 'lucide-react';
import { ModalDialog } from '@/components/ui/ModalDialog';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';
import { AuthUser } from '@/types/api';

export function AdminUsersModal() {
  const open = useStudioStore((s) => s.adminUsersModalOpen);
  const setOpen = useStudioStore((s) => s.setAdminUsersModalOpen);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [users, setUsers] = useState<AuthUser[]>([]);
  const [loading, setLoading] = useState(false);

  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [role, setRole] = useState<'user' | 'admin'>('user');
  const [creating, setCreating] = useState(false);

  const loadUsers = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiFetch<{ users?: AuthUser[] }>('/api/admin/users');
      setUsers(res.users || []);
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '加载用户列表失败', 'error');
    } finally {
      setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    if (open) void loadUsers();
  }, [open, loadUsers]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) return;
    setCreating(true);
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/admin/users/create', {
        method: 'POST',
        body: JSON.stringify({
          username: username.trim(),
          password,
          display_name: displayName.trim() || username.trim(),
          role,
        }),
      });
      if (res.success) {
        pushToast(res.message || '账号创建成功', 'success');
        setUsername('');
        setPassword('');
        setDisplayName('');
        setRole('user');
        await loadUsers();
      } else {
        pushToast(res.error || '创建失败', 'error');
      }
    } catch (e2) {
      pushToast(e2 instanceof Error ? e2.message : '创建失败', 'error');
    } finally {
      setCreating(false);
    }
  };

  const handleResetPw = async (u: AuthUser) => {
    const newPw = window.prompt(`为用户「${u.username}」设置新密码（至少 6 位）：`);
    if (!newPw) return;
    try {
      const res = await apiFetch<{ success?: boolean; message?: string }>('/api/admin/users/reset_password', {
        method: 'POST',
        body: JSON.stringify({ username: u.username, new_password: newPw }),
      });
      pushToast(res.message || '密码已重置', res.success ? 'success' : 'error');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '重置失败', 'error');
    }
  };

  const handleToggleActive = async (u: AuthUser) => {
    try {
      const res = await apiFetch<{ success?: boolean; message?: string }>('/api/admin/users/toggle_active', {
        method: 'POST',
        body: JSON.stringify({ username: u.username, active: !u.active }),
      });
      pushToast(res.message || '状态已更新', res.success ? 'success' : 'error');
      await loadUsers();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '操作失败', 'error');
    }
  };

  const handleDelete = async (u: AuthUser) => {
    if (!window.confirm(`确认删除账号「${u.username}」？此操作不可撤销。`)) return;
    try {
      const res = await apiFetch<{ success?: boolean; message?: string }>('/api/admin/users/delete', {
        method: 'POST',
        body: JSON.stringify({ username: u.username }),
      });
      pushToast(res.message || '已删除账号', res.success ? 'success' : 'error');
      await loadUsers();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '删除失败', 'error');
    }
  };

  return (
    <ModalDialog
      open={open}
      onClose={() => setOpen(false)}
      title="用户与权限管理控制台"
      subtitle="管理员可创建普通研发账号、重置密码、启停账号（每个普通用户自动隔离在独立工程空间）"
      maxWidthClass="w-[min(860px,calc(100vw-2rem))]"
    >
      <div className="space-y-5 text-xs">
        <form
          onSubmit={handleCreate}
          className="p-4 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-subtle)]/50 space-y-3"
        >
          <div className="font-semibold text-[var(--ink-primary)] flex items-center gap-1.5">
            <UserPlus className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
            <span>新建平台账号</span>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
            <input
              type="text"
              required
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="用户名 (如 zhangsan)"
              className="px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)]"
            />
            <input
              type="password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="初始密码 (≥ 6 位)"
              className="px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)]"
            />
            <input
              type="text"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              placeholder="姓名 / 部门备注"
              className="px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)]"
            />
            <div className="flex items-center gap-2">
              <select
                value={role}
                onChange={(e) => setRole(e.target.value as 'user' | 'admin')}
                className="flex-1 px-2.5 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)]"
              >
                <option value="user">普通用户</option>
                <option value="admin">管理员</option>
              </select>
              <button
                type="submit"
                disabled={creating}
                className="px-3.5 py-2 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold whitespace-nowrap disabled:opacity-60 cursor-pointer"
              >
                {creating ? '创建中' : '创建'}
              </button>
            </div>
          </div>
        </form>

        <div className="rounded-xl border border-[var(--border-hairline)] overflow-hidden">
          <div className="px-4 py-2.5 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/60 flex items-center justify-between">
            <span className="font-semibold text-[var(--ink-primary)]">
              平台账号列表（共 {users.length} 人）
            </span>
            <button
              type="button"
              onClick={() => void loadUsers()}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] cursor-pointer"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
              刷新
            </button>
          </div>
          <div className="table-wrapper max-h-80" tabIndex={0} role="region" aria-label="平台账号列表">
            <table className="vulcan-table stack-mobile">
              <thead>
                <tr>
                  <th>用户名 / 备注</th>
                  <th>角色</th>
                  <th>状态</th>
                  <th>工程数</th>
                  <th>最近登录</th>
                  <th className="text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {users.map((u) => (
                  <tr key={u.username}>
                    <th>
                      <div className="font-semibold text-[var(--ink-primary)]">{u.username}</div>
                      <div className="text-[11px] font-normal text-[var(--ink-muted)]">{u.display_name || '-'}</div>
                    </th>
                    <td data-label="角色">
                      {u.role === 'admin' ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)] font-semibold">
                          <Shield className="w-3 h-3" aria-hidden="true" /> 管理员
                        </span>
                      ) : (
                        <span className="inline-flex items-center px-2 py-0.5 rounded-full bg-[var(--brand-soft)] text-[var(--brand-ink)] font-medium">
                          普通用户
                        </span>
                      )}
                    </td>
                    <td data-label="状态">
                      <span
                        className={`inline-flex items-center px-2 py-0.5 rounded-full font-medium ${
                          u.active
                            ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                            : 'bg-[var(--status-err-bg)] text-[var(--status-err-ink)]'
                        }`}
                      >
                        {u.active ? '已启用' : '已停用'}
                      </span>
                    </td>
                    <td data-label="工程数" className="font-mono-code">
                      {u.project_count ?? 0}
                    </td>
                    <td data-label="最近登录" className="font-mono-code text-[var(--ink-muted)]">
                      {u.last_login_at || '从未登录'}
                    </td>
                    <td data-label="操作" className="text-right">
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => void handleResetPw(u)}
                          title="重置密码"
                          className="p-1.5 rounded-md border border-[var(--border-hairline)] hover:bg-[var(--surface-subtle)] text-[var(--ink-secondary)] cursor-pointer"
                        >
                          <KeyRound className="w-3.5 h-3.5" aria-hidden="true" />
                        </button>
                        {u.username !== 'admin' && (
                          <>
                            <button
                              type="button"
                              onClick={() => void handleToggleActive(u)}
                              title={u.active ? '停用账号' : '启用账号'}
                              className="p-1.5 rounded-md border border-[var(--border-hairline)] hover:bg-[var(--surface-subtle)] text-[var(--ink-secondary)] cursor-pointer"
                            >
                              {u.active ? (
                                <UserX className="w-3.5 h-3.5 text-amber-500" aria-hidden="true" />
                              ) : (
                                <UserCheck className="w-3.5 h-3.5 text-emerald-500" aria-hidden="true" />
                              )}
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleDelete(u)}
                              title="删除账号"
                              className="p-1.5 rounded-md border border-[var(--border-hairline)] hover:bg-rose-50 dark:hover:bg-rose-950/40 text-rose-500 cursor-pointer"
                            >
                              <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                            </button>
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </ModalDialog>
  );
}
