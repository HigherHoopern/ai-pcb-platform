import React, { useState } from 'react';
import { KeyRound } from 'lucide-react';
import { ModalDialog } from '@/components/ui/ModalDialog';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch, setStoredToken } from '@/lib/apiClient';

export function ChangePasswordModal() {
  const open = useStudioStore((s) => s.changePwModalOpen);
  const setOpen = useStudioStore((s) => s.setChangePwModalOpen);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [oldPw, setOldPw] = useState('');
  const [newPw, setNewPw] = useState('');
  const [confirmPw, setConfirmPw] = useState('');
  const [err, setErr] = useState('');
  const [saving, setSaving] = useState(false);

  const reset = () => {
    setOldPw('');
    setNewPw('');
    setConfirmPw('');
    setErr('');
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErr('');
    if (newPw.length < 6) {
      setErr('新密码长度至少需要 6 位');
      return;
    }
    if (newPw !== confirmPw) {
      setErr('两次输入的新密码不一致');
      return;
    }
    setSaving(true);
    try {
      const res = await apiFetch<{ success?: boolean; token?: string; message?: string; error?: string }>(
        '/api/auth/change_password',
        {
          method: 'POST',
          body: JSON.stringify({ old_password: oldPw, new_password: newPw }),
        },
      );
      if (res.success) {
        if (res.token) setStoredToken(res.token);
        pushToast(res.message || '密码已修改并更新登录会话', 'success');
        reset();
        setOpen(false);
      } else {
        setErr(res.error || '密码修改失败');
      }
    } catch (e2) {
      setErr(e2 instanceof Error ? e2.message : '修改失败');
    } finally {
      setSaving(false);
    }
  };

  return (
    <ModalDialog
      open={open}
      onClose={() => {
        reset();
        setOpen(false);
      }}
      title="修改登录密码"
      subtitle="修改成功后将立即签发新会话令牌"
      maxWidthClass="w-[min(440px,calc(100vw-2rem))]"
      footer={
        <>
          <button
            type="button"
            onClick={() => setOpen(false)}
            className="px-3.5 h-8 rounded-lg border border-[var(--border-strong)] text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer"
          >
            取消
          </button>
          <button
            type="submit"
            form="form-change-pw"
            disabled={saving}
            className="px-4 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-semibold flex items-center gap-1.5 disabled:opacity-60 cursor-pointer"
          >
            <KeyRound className="w-3.5 h-3.5" aria-hidden="true" />
            <span>{saving ? '保存中...' : '保存新密码'}</span>
          </button>
        </>
      }
    >
      <form id="form-change-pw" onSubmit={handleSubmit} className="space-y-3.5 text-xs">
        {err && (
          <div role="alert" className="p-2.5 rounded-lg bg-[var(--status-err-bg)] text-[var(--status-err-ink)] font-medium">
            {err}
          </div>
        )}
        <div className="space-y-1">
          <label htmlFor="cpw-old" className="block font-medium text-[var(--ink-secondary)]">原密码</label>
          <input
            id="cpw-old"
            type="password"
            required
            autoFocus
            value={oldPw}
            onChange={(e) => setOldPw(e.target.value)}
            placeholder="请输入当前密码"
            className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[var(--ink-primary)]"
          />
        </div>
        <div className="space-y-1">
          <label htmlFor="cpw-new" className="block font-medium text-[var(--ink-secondary)]">新密码（至少 6 位）</label>
          <input
            id="cpw-new"
            type="password"
            required
            value={newPw}
            onChange={(e) => setNewPw(e.target.value)}
            placeholder="请输入新密码"
            className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[var(--ink-primary)]"
          />
        </div>
        <div className="space-y-1">
          <label htmlFor="cpw-confirm" className="block font-medium text-[var(--ink-secondary)]">确认新密码</label>
          <input
            id="cpw-confirm"
            type="password"
            required
            value={confirmPw}
            onChange={(e) => setConfirmPw(e.target.value)}
            placeholder="请再次输入新密码"
            className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[var(--ink-primary)]"
          />
        </div>
      </form>
    </ModalDialog>
  );
}
