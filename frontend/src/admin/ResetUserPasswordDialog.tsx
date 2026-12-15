import { useState, type FormEvent } from 'react';
import { ModalDialog } from '@/components/ui/ModalDialog';
import { apiFetch } from '@/lib/apiClient';

interface Props {
  username: string;
  onClose: () => void;
  onSaved: (username: string) => void;
}

export function ResetUserPasswordDialog({ username, onClose, onSaved }: Props) {
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const form = new FormData(event.currentTarget);
    const password = form.get('password');
    if (password !== form.get('confirmation')) {
      setError('两次输入的密码不一致');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const result = await apiFetch<{ success: boolean; error?: string }>('/api/admin/users/reset_password', {
        method: 'POST',
        body: JSON.stringify({ username, new_password: password }),
      });
      if (!result.success) throw new Error(result.error || '重置密码失败');
      onSaved(username);
    } catch (err) {
      setError(err instanceof Error ? err.message : '重置密码失败');
    } finally {
      setSaving(false);
    }
  }

  const inputClass = 'w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]';
  return (
    <ModalDialog open onClose={onClose} title={`重置密码 · ${username}`}
      maxWidthClass="w-[min(440px,calc(100vw-2rem))]">
      <form method="post" onSubmit={submit} onChange={() => setError('')} className="space-y-3 text-xs">
        <p className="text-[var(--ink-secondary)]">保存后，此账号需要用新密码重新登录。</p>
        <input type="text" name="username" autoComplete="username" value={username} readOnly hidden />
        <div className="space-y-1">
          <label htmlFor="admin-reset-password" className="block font-medium">新密码（至少 6 位）</label>
          <input id="admin-reset-password" name="password" type="password" autoComplete="new-password" required minLength={6} className={inputClass} />
        </div>
        <div className="space-y-1">
          <label htmlFor="admin-reset-confirmation" className="block font-medium">确认新密码</label>
          <input id="admin-reset-confirmation" name="confirmation" type="password" autoComplete="new-password" required minLength={6} className={inputClass} />
        </div>
        {error && <p role="alert" className="text-[var(--status-err-ink)]">{error}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onClose} className="h-8 px-3 rounded-lg border border-[var(--border-strong)] cursor-pointer">取消</button>
          <button type="submit" disabled={saving} className="h-8 px-3 rounded-lg bg-[var(--brand-primary)] text-white font-semibold cursor-pointer disabled:opacity-60">
            {saving ? '保存中…' : '保存新密码'}
          </button>
        </div>
      </form>
    </ModalDialog>
  );
}
