import { useEffect, useState } from 'react';
import { CheckCircle2, XCircle, Save, Zap, Lock, Loader2, GitBranch } from 'lucide-react';
import { apiFetch } from '@/lib/apiClient';
import { useStudioStore } from '@/store/useStudioStore';
import { sanitizeModelDisplay } from '@/lib/format';

interface ProviderCfg {
  id?: string;
  name: string;
  base_url: string;
  api_key: string;
  default_model: string;
}

interface RouteCfg {
  label?: string;
  provider: string;
  model: string;
  temperature?: number;
}

interface ConfigPayload {
  settings?: {
    llm?: {
      active_provider?: string;
      providers?: Record<string, ProviderCfg>;
      routing?: Record<string, RouteCfg>;
      [key: string]: unknown;
    };
  };
}

const DEFAULT_ROUTES: Record<string, RouteCfg> = {
  req_distill: { label: '1. 需求解析与引脚矩阵提炼', provider: 'default', model: '' },
  skill_distill: { label: '2. 技术文档与资料蒸馏 (Skill)', provider: 'default', model: '' },
  pinmux_review: { label: '3. 软硬件引脚冲突与架构审查', provider: 'default', model: '' },
};

export function SettingsView() {
  const user = useStudioStore((s) => s.user);
  const preflight = useStudioStore((s) => s.preflight);
  const pushToast = useStudioStore((s) => s.pushToast);

  const isAdmin = user?.role === 'admin';
  const [rawLlmMeta, setRawLlmMeta] = useState<Record<string, unknown>>({});
  const [activeProvider, setActiveProvider] = useState('ollama');
  const [providers, setProviders] = useState<Record<string, ProviderCfg>>({});
  const [routing, setRouting] = useState<Record<string, RouteCfg>>(DEFAULT_ROUTES);
  const [selectedId, setSelectedId] = useState('ollama');
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);

  useEffect(() => {
    apiFetch<ConfigPayload>('/api/config')
      .then((res) => {
        const llm = res.settings?.llm;
        if (!llm) return;
        setRawLlmMeta(llm);
        if (llm.providers) {
          setProviders(llm.providers);
          const act = llm.active_provider || Object.keys(llm.providers)[0] || 'ollama';
          setActiveProvider(act);
          setSelectedId(act);
        }
        if (llm.routing && typeof llm.routing === 'object') {
          setRouting({ ...DEFAULT_ROUTES, ...llm.routing });
        }
      })
      .catch(() => {
        // Ignore
      });
  }, []);

  const currentProvider = providers[selectedId];

  const updateField = (field: keyof ProviderCfg, value: string) => {
    if (!isAdmin || !currentProvider) return;
    setProviders((prev) => ({
      ...prev,
      [selectedId]: { ...prev[selectedId], [field]: value },
    }));
  };

  const updateRouteField = (routeKey: string, field: 'provider' | 'model', value: string) => {
    if (!isAdmin) return;
    setRouting((prev) => ({
      ...prev,
      [routeKey]: {
        ...(prev[routeKey] || DEFAULT_ROUTES[routeKey] || { provider: 'default', model: '' }),
        [field]: value,
      },
    }));
  };

  const handleSave = async () => {
    if (!isAdmin) return;
    setSaving(true);
    try {
      await apiFetch('/api/config/save', {
        method: 'POST',
        body: JSON.stringify({
          llm: {
            ...rawLlmMeta,
            active_provider: activeProvider,
            providers,
            routing,
          },
        }),
      });
      pushToast('模型服务商与分场景路由配置已保存', 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '保存失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async () => {
    if (!isAdmin || !currentProvider) return;
    setTesting(true);
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/config/llm/test', {
        method: 'POST',
        body: JSON.stringify({
          provider_id: selectedId,
          base_url: currentProvider.base_url,
          api_key: currentProvider.api_key,
          model: currentProvider.default_model,
        }),
      });
      pushToast(res.message || res.error || (res.success ? '模型连通性测试通过' : '连接失败'), res.success ? 'success' : 'error');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '测试失败', 'error');
    } finally {
      setTesting(false);
    }
  };

  return (
    <div className="max-w-6xl mx-auto p-4 sm:p-5 space-y-5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-base font-bold text-[var(--ink-primary)]">系统设置与工具链状态</h1>
          <p className="text-[11px] text-[var(--ink-muted)] mt-0.5">
            查看本机 / 云端 EDA 与编译环境健康度，配置全局大模型与分场景算力路由
          </p>
        </div>
        {isAdmin && (
          <button
            type="button"
            disabled={saving}
            onClick={() => void handleSave()}
            className="inline-flex items-center gap-1.5 px-4 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold disabled:opacity-60 cursor-pointer"
          >
            {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" aria-hidden="true" />}
            保存配置
          </button>
        )}
      </div>

      {!isAdmin && (
        <div className="p-3 rounded-xl border border-amber-300 dark:border-amber-800 bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)] flex items-center gap-2 font-medium">
          <Lock className="w-4 h-4 shrink-0" aria-hidden="true" />
          <span>当前以普通用户身份登录，全局大模型算力密钥已脱敏锁定（只读）。如需调整模型请联系系统管理员。</span>
        </div>
      )}

      {/* Toolchain Health Grid */}
      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 space-y-3">
        <div className="font-semibold text-[var(--ink-primary)]">宿主机 EDA 与嵌入式工具链状态</div>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
          {(preflight?.tools || []).map((t) => (
            <div
              key={t.id}
              className="p-3 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)] space-y-1"
            >
              <div className="flex items-center justify-between">
                <span className="font-semibold text-[var(--ink-primary)]">{t.name}</span>
                {t.status ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-500" aria-hidden="true" />
                ) : (
                  <XCircle className="w-4 h-4 text-amber-500" aria-hidden="true" />
                )}
              </div>
              <div className="text-[11px] font-mono-code text-[var(--ink-muted)] truncate">
                {t.status ? t.desc || t.version || '已就绪' : '未安装（自动启用纯 Python 云端兜底）'}
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* LLM Providers */}
      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 grid grid-cols-1 lg:grid-cols-12 gap-4">
        <div className="lg:col-span-4 space-y-2">
          <div className="font-semibold text-[var(--ink-primary)]">大模型服务商</div>
          {Object.entries(providers).map(([pid, p]) => {
            const selected = pid === selectedId;
            const isDefault = pid === activeProvider;
            return (
              <button
                key={pid}
                type="button"
                onClick={() => setSelectedId(pid)}
                className={`w-full text-left p-3 rounded-xl border transition cursor-pointer flex items-center justify-between gap-2 ${
                  selected
                    ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/40'
                    : 'border-[var(--border-hairline)] bg-[var(--surface-canvas)] hover:border-[var(--border-strong)]'
                }`}
              >
                <div className="min-w-0">
                  <div className="font-semibold text-[var(--ink-primary)] truncate">
                    {sanitizeModelDisplay(p.name || pid)}
                  </div>
                  <div className="text-[11px] font-mono-code text-[var(--ink-muted)] truncate">{p.default_model}</div>
                </div>
                {isDefault && (
                  <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold whitespace-nowrap bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)] shrink-0">
                    当前默认
                  </span>
                )}
              </button>
            );
          })}
        </div>

        <div className="lg:col-span-8 space-y-3">
          {currentProvider && (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="font-semibold text-sm text-[var(--ink-primary)]">
                  {sanitizeModelDisplay(currentProvider.name || selectedId)}
                </div>
                {isAdmin && (
                  <label className="inline-flex items-center gap-1.5 text-[var(--ink-secondary)] cursor-pointer">
                    <input
                      type="checkbox"
                      checked={activeProvider === selectedId}
                      onChange={() => setActiveProvider(selectedId)}
                    />
                    <span>设为全局默认服务商</span>
                  </label>
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <label className="space-y-1">
                  <span className="block text-[11px] text-[var(--ink-secondary)] font-medium">API Base URL</span>
                  <input
                    disabled={!isAdmin}
                    value={currentProvider.base_url || ''}
                    onChange={(e) => updateField('base_url', e.target.value)}
                    className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code disabled:opacity-65"
                  />
                </label>
                <label className="space-y-1">
                  <span className="block text-[11px] text-[var(--ink-secondary)] font-medium">API Key</span>
                  <input
                    type="password"
                    disabled={!isAdmin}
                    value={currentProvider.api_key || ''}
                    onChange={(e) => updateField('api_key', e.target.value)}
                    className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code disabled:opacity-65"
                  />
                </label>
                <label className="space-y-1 sm:col-span-2">
                  <span className="block text-[11px] text-[var(--ink-secondary)] font-medium">默认模型名称 (Model ID)</span>
                  <div className="flex gap-2">
                    <input
                      disabled={!isAdmin}
                      value={currentProvider.default_model || ''}
                      onChange={(e) => updateField('default_model', e.target.value)}
                      className="flex-1 px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code disabled:opacity-65"
                    />
                    {isAdmin && (
                      <button
                        type="button"
                        disabled={testing}
                        onClick={() => void handleTest()}
                        className="inline-flex items-center gap-1 px-3.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] font-medium cursor-pointer"
                      >
                        {testing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Zap className="w-3.5 h-3.5 text-amber-500" />}
                        测试连接
                      </button>
                    )}
                  </div>
                </label>
              </div>
            </>
          )}
        </div>
      </div>

      {/* Per-Task Model Routing (Preserves & Edits llm.routing!) */}
      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 font-semibold text-[var(--ink-primary)]">
            <GitBranch className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
            <span>分场景模型路由</span>
          </div>
          <span className="text-[11px] text-[var(--ink-muted)]">
            可为需求解析、资料蒸馏成 Skill 与架构检查分别指定独立模型
          </span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          {Object.entries(routing).map(([rKey, rCfg]) => (
            <div
              key={rKey}
              className="p-3 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)] space-y-2"
            >
              <div className="font-semibold text-[var(--ink-primary)]">
                {rCfg.label || DEFAULT_ROUTES[rKey]?.label || rKey}
              </div>
              <label className="block space-y-1">
                <span className="text-[11px] text-[var(--ink-muted)]">指定服务商</span>
                <select
                  disabled={!isAdmin}
                  value={rCfg.provider || 'default'}
                  onChange={(e) => updateRouteField(rKey, 'provider', e.target.value)}
                  className="w-full h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-xs disabled:opacity-65"
                >
                  <option value="default">跟随全局默认服务商</option>
                  {Object.entries(providers).map(([pid, p]) => (
                    <option key={pid} value={pid}>
                      {sanitizeModelDisplay(p.name || pid)}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block space-y-1">
                <span className="text-[11px] text-[var(--ink-muted)]">指定模型名（留空用服务商默认）</span>
                <input
                  disabled={!isAdmin}
                  value={rCfg.model || ''}
                  onChange={(e) => updateRouteField(rKey, 'model', e.target.value)}
                  placeholder="默认模型"
                  className="w-full h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code text-xs disabled:opacity-65"
                />
              </label>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
