import React, { useState } from 'react';
import { Cpu, Eye, EyeOff, Lock, LogIn, ShieldCheck, User } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';

export function LoginGate() {
  const login = useStudioStore((s) => s.login);
  const authError = useStudioStore((s) => s.authError);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPw, setShowPw] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) return;
    setSubmitting(true);
    await login(username.trim(), password);
    setSubmitting(false);
  };

  return (
    <div
      id="vulcan-login-gate"
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-[#0b1120] text-[#f8fafc]"
      style={{ colorScheme: 'dark' }}
    >
      <div className="w-full max-w-md rounded-2xl border border-slate-700/80 bg-[#0f172a] shadow-2xl overflow-hidden">
        <div className="px-7 pt-7 pb-5 border-b border-slate-800 bg-gradient-to-br from-[#0f172a] via-[#0f172a] to-[#0c2d48]">
          <div className="flex items-center gap-3.5">
            <div className="w-11 h-11 rounded-xl bg-sky-500/15 border border-sky-400/40 flex items-center justify-center text-sky-400">
              <Cpu className="w-6 h-6" aria-hidden="true" />
            </div>
            <div>
              <h1 className="text-lg font-bold text-[#f8fafc] tracking-tight">Vulcan Studio</h1>
              <p className="text-xs text-slate-300 mt-0.5">通用 PCB 与嵌入式固件智能协同研发平台</p>
            </div>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="p-7 space-y-4">
          {authError && (
            <div
              role="alert"
              className="p-3 rounded-xl bg-rose-500/15 border border-rose-500/40 text-xs text-rose-200 font-medium"
            >
              {authError}
            </div>
          )}

          <div className="space-y-1.5">
            <label htmlFor="vulcan-login-username" className="block text-xs font-semibold text-slate-200">
              用户名
            </label>
            <div className="relative">
              <User className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2 pointer-events-none" aria-hidden="true" />
              <input
                id="vulcan-login-username"
                name="username"
                type="text"
                autoComplete="username"
                autoFocus
                required
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="请输入登录用户名"
                className="w-full pl-10 pr-3.5 py-2.5 rounded-xl bg-[#0b1120] border border-slate-700 text-sm text-[#f8fafc] placeholder:text-slate-500 focus:border-sky-400"
              />
            </div>
          </div>

          <div className="space-y-1.5">
            <label htmlFor="vulcan-login-password" className="block text-xs font-semibold text-slate-200">
              登录密码
            </label>
            <div className="relative">
              <Lock className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2 pointer-events-none" aria-hidden="true" />
              <input
                id="vulcan-login-password"
                name="password"
                type={showPw ? 'text' : 'password'}
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="请输入登录密码"
                className="w-full pl-10 pr-10 py-2.5 rounded-xl bg-[#0b1120] border border-slate-700 text-sm text-[#f8fafc] placeholder:text-slate-500 focus:border-sky-400"
              />
              <button
                type="button"
                onClick={() => setShowPw((v) => !v)}
                aria-label={showPw ? '隐藏密码' : '显示密码'}
                className="absolute inset-y-0 right-0 pr-3.5 flex items-center text-slate-400 hover:text-slate-200 cursor-pointer"
              >
                {showPw ? <EyeOff className="w-4 h-4" aria-hidden="true" /> : <Eye className="w-4 h-4" aria-hidden="true" />}
              </button>
            </div>
          </div>

          <button
            id="btn-vulcan-login-submit"
            type="submit"
            disabled={submitting}
            className="w-full py-2.5 px-4 rounded-xl bg-[#0284c7] hover:bg-[#0369a1] disabled:opacity-60 text-white text-sm font-semibold shadow-lg transition flex items-center justify-center gap-2 cursor-pointer mt-2"
          >
            <LogIn className="w-4 h-4" aria-hidden="true" />
            <span>{submitting ? '正在验证身份...' : '登录平台'}</span>
          </button>

          <div className="pt-3 border-t border-slate-800 flex items-center justify-between text-[11px] text-slate-400">
            <span className="flex items-center gap-1.5">
              <ShieldCheck className="w-3.5 h-3.5 text-emerald-400" aria-hidden="true" />
              多用户工作空间物理隔离
            </span>
            <span>需开通账号请联系系统管理员</span>
          </div>
        </form>
      </div>
    </div>
  );
}
