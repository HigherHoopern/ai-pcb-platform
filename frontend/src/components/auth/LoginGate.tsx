import React, { useState } from 'react';
import {
  Eye,
  EyeOff,
  Lock,
  LogIn,
  User,
  UserPlus,
  Crown,
  Zap,
  Server,
  ChevronDown,
  ChevronUp,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { getCloudApiBase, setCloudApiBase } from '@/lib/apiClient';
import { PlanTier } from '@/types/api';

export function LoginGate() {
  const login = useStudioStore((s) => s.login);
  const register = useStudioStore((s) => s.register);
  const authError = useStudioStore((s) => s.authError);

  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [username, setUsername] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  const [planTier, setPlanTier] = useState<PlanTier>('standard');
  const [showPw, setShowPw] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const [showServerCfg, setShowServerCfg] = useState(false);
  const [cloudBase, setCloudBase] = useState(getCloudApiBase());

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) return;
    setCloudApiBase(cloudBase);
    setSubmitting(true);
    if (mode === 'register') {
      await register(username.trim(), password, displayName.trim() || username.trim(), planTier);
    } else {
      await login(username.trim(), password);
    }
    setSubmitting(false);
  };

  return (
    <div
      id="turbopcb-login-gate"
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-[#0b1120] text-[#f8fafc] overflow-y-auto"
      style={{ colorScheme: 'dark' }}
    >
      <div className="w-full max-w-sm rounded-2xl border border-slate-800 bg-[#0f172a] shadow-2xl overflow-hidden my-auto">
        <div className="px-6 pt-6 pb-4 border-b border-slate-800/80">
          <h1 className="text-lg font-bold text-[#f8fafc] tracking-tight">Vulcan Studio</h1>

          <div className="grid grid-cols-2 gap-1 mt-4 p-1 rounded-xl bg-[#0b1120] border border-slate-800 text-xs">
            <button
              type="button"
              onClick={() => setMode('login')}
              className={`py-1.5 rounded-lg font-medium transition cursor-pointer ${
                mode === 'login' ? 'bg-sky-600 text-white' : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              登录
            </button>
            <button
              type="button"
              onClick={() => setMode('register')}
              className={`py-1.5 rounded-lg font-medium transition cursor-pointer ${
                mode === 'register' ? 'bg-sky-600 text-white' : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              注册
            </button>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          {authError && (
            <div
              role="alert"
              className="p-3 rounded-xl bg-rose-500/15 border border-rose-500/40 text-xs text-rose-200"
            >
              {authError}
            </div>
          )}

          <div className="space-y-1.5">
            <label htmlFor="turbopcb-auth-username" className="block text-xs font-medium text-slate-300">
              用户名
            </label>
            <div className="relative">
              <User className="w-4 h-4 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" aria-hidden="true" />
              <input
                id="turbopcb-auth-username"
                name="username"
                type="text"
                autoComplete="username"
                spellCheck={false}
                autoCorrect="off"
                autoCapitalize="none"
                enterKeyHint="next"
                autoFocus
                required
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="输入用户名"
                className="w-full pl-9 pr-3 py-2 rounded-xl bg-[#0b1120] border border-slate-700/80 text-sm text-[#f8fafc] placeholder:text-slate-500 focus:border-sky-400"
              />
            </div>
          </div>

          {mode === 'register' && (
            <div className="space-y-1.5">
              <label htmlFor="turbopcb-auth-displayname" className="block text-xs font-medium text-slate-300">
                昵称
              </label>
              <input
                id="turbopcb-auth-displayname"
                name="name"
                type="text"
                autoComplete="name"
                enterKeyHint="next"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
                placeholder="输入昵称"
                className="w-full px-3 py-2 rounded-xl bg-[#0b1120] border border-slate-700/80 text-sm text-[#f8fafc] placeholder:text-slate-500 focus:border-sky-400"
              />
            </div>
          )}

          <div className="space-y-1.5">
            <label htmlFor="turbopcb-auth-password" className="block text-xs font-medium text-slate-300">
              密码
            </label>
            <div className="relative">
              <Lock className="w-4 h-4 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" aria-hidden="true" />
              <input
                id="turbopcb-auth-password"
                name={mode === 'register' ? 'new-password' : 'current-password'}
                type={showPw ? 'text' : 'password'}
                autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
                enterKeyHint="done"
                minLength={mode === 'register' ? 6 : undefined}
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={mode === 'register' ? '至少 6 位密码' : '输入密码'}
                className="w-full pl-9 pr-10 py-2 rounded-xl bg-[#0b1120] border border-slate-700/80 text-sm text-[#f8fafc] placeholder:text-slate-500 focus:border-sky-400"
              />
              <button
                type="button"
                onClick={() => setShowPw((v) => !v)}
                aria-label={showPw ? '隐藏密码' : '显示密码'}
                className="absolute inset-y-0 right-0 pr-3 flex items-center text-slate-400 hover:text-slate-200 cursor-pointer"
              >
                {showPw ? <EyeOff className="w-4 h-4" aria-hidden="true" /> : <Eye className="w-4 h-4" aria-hidden="true" />}
              </button>
            </div>
          </div>

          {mode === 'register' && (
            <div className="space-y-1.5">
              <span className="block text-xs font-medium text-slate-300">订阅版本</span>
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => setPlanTier('standard')}
                  className={`p-2.5 rounded-xl border text-left transition cursor-pointer ${
                    planTier === 'standard'
                      ? 'border-sky-400 bg-sky-500/15'
                      : 'border-slate-700/80 bg-[#0b1120] hover:border-slate-500'
                  }`}
                >
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-sky-300">
                    <Zap className="w-3.5 h-3.5" aria-hidden="true" /> 标准版 ¥199/月
                  </div>
                  <div className="text-[11px] text-slate-400 mt-1">1B Token · 免费打板 5次/月</div>
                </button>
                <button
                  type="button"
                  onClick={() => setPlanTier('pro')}
                  className={`p-2.5 rounded-xl border text-left transition cursor-pointer ${
                    planTier === 'pro'
                      ? 'border-amber-400 bg-amber-500/15'
                      : 'border-slate-700/80 bg-[#0b1120] hover:border-slate-500'
                  }`}
                >
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-amber-300">
                    <Crown className="w-3.5 h-3.5" aria-hidden="true" /> 专业版 ¥599/月
                  </div>
                  <div className="text-[11px] text-slate-400 mt-1">旗舰引擎 · 优先审单</div>
                </button>
              </div>
            </div>
          )}

          <div>
            <button
              type="button"
              onClick={() => setShowServerCfg((v) => !v)}
              className="flex items-center gap-1.5 text-[11px] text-slate-400 hover:text-slate-200 cursor-pointer"
            >
              <Server className="w-3.5 h-3.5" aria-hidden="true" />
              <span>服务器地址</span>
              {showServerCfg ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
            </button>
            {showServerCfg && (
              <div className="mt-2">
                <label htmlFor="turbopcb-cloud-base" className="sr-only">
                  后端地址
                </label>
                <input
                  id="turbopcb-cloud-base"
                  name="cloud_api_base"
                  type="url"
                  spellCheck={false}
                  value={cloudBase}
                  onChange={(e) => setCloudBase(e.target.value)}
                  placeholder="http://127.0.0.1:18960"
                  className="w-full px-3 py-2 rounded-lg bg-[#0b1120] border border-slate-700/80 text-xs font-mono-code text-slate-200 placeholder:text-slate-500"
                />
              </div>
            )}
          </div>

          <button
            id="btn-vulcan-login-submit"
            type="submit"
            disabled={submitting}
            className="w-full py-2.5 px-4 rounded-xl bg-[#0284c7] hover:bg-[#0369a1] disabled:opacity-60 text-white text-sm font-semibold transition flex items-center justify-center gap-2 cursor-pointer"
          >
            {mode === 'register' ? (
              <UserPlus className="w-4 h-4" aria-hidden="true" />
            ) : (
              <LogIn className="w-4 h-4" aria-hidden="true" />
            )}
            <span>{submitting ? '正在连接...' : mode === 'register' ? '注册账号' : '登录'}</span>
          </button>
        </form>
      </div>
    </div>
  );
}
