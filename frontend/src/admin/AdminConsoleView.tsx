import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Shield,
  Zap,
  Plus,
  Pencil,
  Coins,
  RefreshCw,
  CheckCircle2,
  AlertTriangle,
  Loader2,
  Search,
  UserCheck,
  UserX,
  Trash2,
  Truck,
  XCircle,
  ClipboardCheck,
  Terminal,
} from 'lucide-react';
import { apiFetch } from '@/lib/apiClient';
import {
  AgyEffort,
  AntigravityCliStatus,
  AuthUser,
  CliEnginesProbeMap,
  DesignEngine,
  GeminiModelOption,
  PlanTier,
  ThinkingLevel,
  TianboFabOrder,
  TierModelConfig,
} from '@/types/api';
import { TierModelCard, TierModelActions, ModelKeyField, modelInputClass, modelLabelClass, modelSelectClass, type ConnectionResult } from './TierModelCard';
import { ModalDialog } from '@/components/ui/ModalDialog';
import { AdminUsageLogsPanel } from './AdminUsageLogsPanel';
import { GeminiModelPicker } from './GeminiModelPicker';
import { UserProjectUsageDialog } from './UserProjectUsageDialog';
import { ResetUserPasswordDialog } from './ResetUserPasswordDialog';

type ModelProtocol = 'openai' | 'openai_responses' | 'gemini' | 'anthropic';
type ModelProvider = 'openai' | 'google' | 'anthropic' | 'deepseek';
type ProviderPresets = Record<ModelProvider, { label: string; api_protocol: ModelProtocol; base_url: string }>;
interface CustomModelRoute {
  provider: ModelProvider;
  api_protocol: ModelProtocol;
  base_url: string;
  model_name: string;
  thinking_level: '' | 'low' | 'medium' | 'high' | 'xhigh';
  has_api_key: boolean;
  updated_at?: string;
  api_key_source?: 'saved' | 'server' | 'none';
}

export type AdminPortalTab = 'tier_models' | 'users' | 'usage_logs' | 'fab_orders';

interface AdminConsoleViewProps {
  activeTab: AdminPortalTab;
  onPasswordReset: (username: string) => void;
  onToast: (text: string, tone?: 'info' | 'success' | 'warn' | 'error') => void;
}

const DEFAULT_GEMINI_MODELS: GeminiModelOption[] = [
  { id: 'gemini-4-neon', label: 'Gemini 4 Neon（推荐旗舰）' },
  { id: 'gemini-4-carbon', label: 'Gemini 4 Carbon' },
  { id: 'gemini-4-argon', label: 'Gemini 4 Argon' },
  { id: 'gemini-4-hydrogen', label: 'Gemini 4 Hydrogen' },
  { id: 'gemini-3.8-flash', label: 'Gemini 3.8 Flash' },
  { id: 'gemini-3.7-flash', label: 'Gemini 3.7 Flash' },
  { id: 'gemini-3.6-flash', label: 'Gemini 3.6 Flash' },
  { id: 'gemini-3.5-flash', label: 'Gemini 3.5 Flash' },
  { id: 'gemini-3.5-flash-lite', label: 'Gemini 3.5 Flash Lite' },
];

const THINKING_LEVEL_OPTIONS: Array<{ value: ThinkingLevel; label: string }> = [
  { value: '', label: '默认（模型自适应）' },
  { value: 'minimal', label: 'Minimal（极速/极少思考）' },
  { value: 'low', label: 'Low（低强度思考）' },
  { value: 'medium', label: 'Medium（中等思考）' },
  { value: 'high', label: 'High（深度思考）' },
  { value: 'xhigh', label: 'XHigh（极致深度推理）' },
];

const AGY_EFFORT_OPTIONS: Array<{ value: AgyEffort; label: string }> = [
  { value: '', label: '默认（跟随模型设置）' },
  { value: 'low', label: 'Low' },
  { value: 'medium', label: 'Medium' },
  { value: 'high', label: 'High' },
  { value: 'xhigh', label: 'XHigh' },
  { value: 'max', label: 'Max' },
];

const EMPTY_TIER_CONFIG = (tier: PlanTier): TierModelConfig => ({
  plan_tier: tier,
  provider_name: tier === 'pro' ? '专业版旗舰引擎 (Google Gemini)' : '标准版模型引擎',
  api_protocol: tier === 'pro' ? 'gemini' : 'openai',
  base_url: tier === 'pro' ? 'https://generativelanguage.googleapis.com' : '',
  api_key: '',
  model_name: tier === 'pro' ? 'gemini-4-neon' : '',
  thinking_level: tier === 'pro' ? 'xhigh' : '',
  design_engine: 'codex_cli',
  agy_model: '',
  agy_effort: '',
  fallback_base_url: '',
  fallback_api_key: '',
  fallback_model_name: '',
  weight_multiplier: tier === 'pro' ? 4.0 : 1.0,
  cache_discount: 0.2,
  temperature: 0.2,
  max_tokens: tier === 'pro' ? 8192 : 4096,
  notes: '',
});

const TOKEN_M = 1_000_000;
const TOKEN_B = 1_000_000_000;
const quotaUnits = { Token: 1, M: TOKEN_M, B: TOKEN_B };

const FAB_STATUS_BADGE: Record<string, string> = {
  submitted: 'bg-sky-500/15 text-sky-600 dark:text-sky-400',
  reviewing: 'bg-indigo-500/15 text-indigo-600 dark:text-indigo-400',
  in_production: 'bg-amber-500/15 text-amber-600 dark:text-amber-400',
  shipped: 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400',
  delivered: 'bg-emerald-500/20 text-emerald-700 dark:text-emerald-300',
  rejected: 'bg-rose-500/15 text-rose-600 dark:text-rose-400',
  cancelled: 'bg-slate-500/15 text-[var(--ink-muted)]',
};

type FabFilterKey = 'all' | 'pending' | 'in_production' | 'shipped' | 'closed';

export function AdminConsoleView({ activeTab, onPasswordReset, onToast }: AdminConsoleViewProps) {
  // Tier Model Config State
  const [tierConfigs, setTierConfigs] = useState<Record<PlanTier, TierModelConfig>>({
    standard: EMPTY_TIER_CONFIG('standard'),
    pro: EMPTY_TIER_CONFIG('pro'),
  });
  const [envStatus, setEnvStatus] = useState<{ gemini_key_set?: boolean }>({});
  const [geminiModels, setGeminiModels] = useState<GeminiModelOption[]>(DEFAULT_GEMINI_MODELS);
  const [agyStatus, setAgyStatus] = useState<AntigravityCliStatus | null>(null);
  const [cliEngines, setCliEngines] = useState<CliEnginesProbeMap>({});
  const [customRoute, setCustomRoute] = useState<CustomModelRoute | null>(null);
  const [customKey, setCustomKey] = useState('');
  const [customEdited, setCustomEdited] = useState(false);
  const [providerPresets, setProviderPresets] = useState<ProviderPresets | null>(null);
  const [savingCustom, setSavingCustom] = useState(false);
  const [testingCustom, setTestingCustom] = useState(false);
  const [loadingModels, setLoadingModels] = useState(false);
  const [savingTier, setSavingTier] = useState<PlanTier | ''>('');
  const [testingTier, setTestingTier] = useState<PlanTier | ''>('');
  const [testingAgyTier, setTestingAgyTier] = useState<PlanTier | ''>('');
  const [customResult, setCustomResult] = useState<ConnectionResult | null>(null);
  const [testResult, setTestResult] = useState<Record<PlanTier, { ok: boolean; text: string } | null>>({
    standard: null,
    pro: null,
  });
  const [agyTestResult, setAgyTestResult] = useState<Record<PlanTier, { ok: boolean; text: string } | null>>({
    standard: null,
    pro: null,
  });

  // Users State
  const [users, setUsers] = useState<AuthUser[]>([]);
  const [loadingUsers, setLoadingUsers] = useState(false);
  const [userQuery, setUserQuery] = useState('');
  const [projectUser, setProjectUser] = useState('');
  const [passwordTarget, setPasswordTarget] = useState('');

  // Create User Modal State
  const [createOpen, setCreateOpen] = useState(false);
  const [cUsername, setCUsername] = useState('');
  const [cPassword, setCPassword] = useState('');
  const [cDisplayName, setCDisplayName] = useState('');
  const [cPhone, setCPhone] = useState('');
  const [cRole, setCRole] = useState<'user' | 'admin'>('user');
  const [cPlan, setCPlan] = useState<PlanTier>('standard');
  const [cBonus, setCBonus] = useState('0');
  const [cWallet, setCWallet] = useState('0');
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState('');

  // Edit User Modal State
  const [editTarget, setEditTarget] = useState<AuthUser | null>(null);
  const [eDisplayName, setEDisplayName] = useState('');
  const [ePhone, setEPhone] = useState('');
  const [eRole, setERole] = useState<'user' | 'admin'>('user');
  const [eActive, setEActive] = useState(true);
  const [ePlan, setEPlan] = useState<PlanTier>('standard');
  const [eMaxProjects, setEMaxProjects] = useState('20');
  const [eBonus, setEBonus] = useState('0');
  const [eWalletDelta, setEWalletDelta] = useState('0');
  const [eNote, setENote] = useState('');
  const [savingEdit, setSavingEdit] = useState(false);
  const [editError, setEditError] = useState('');

  // Extra Token Quota Modal State
  const [quotaTarget, setQuotaTarget] = useState<AuthUser | null>(null);
  const [qMode, setQMode] = useState<'delta' | 'set' | 'total'>('total');
  const [qAmount, setQAmount] = useState('');
  const [qUnit, setQUnit] = useState<'Token' | 'M' | 'B'>('Token');
  const [qResetUsage, setQResetUsage] = useState(false);
  const [qNote, setQNote] = useState('');
  const [savingQuota, setSavingQuota] = useState(false);
  const [quotaError, setQuotaError] = useState('');

  // Tianbo Fab Orders Review State
  const [fabOrders, setFabOrders] = useState<TianboFabOrder[]>([]);
  const [loadingOrders, setLoadingOrders] = useState(false);
  const [fabFilter, setFabFilter] = useState<FabFilterKey>('all');
  const [fabQuery, setFabQuery] = useState('');
  const [reviewOrder, setReviewOrder] = useState<TianboFabOrder | null>(null);
  const [rStatus, setRStatus] = useState('in_production');
  const [rTracking, setRTracking] = useState('');
  const [rErpId, setRErpId] = useState('');
  const [rComment, setRComment] = useState('');
  const [savingOrder, setSavingOrder] = useState(false);

  const loadTierConfigs = useCallback(async (refreshModels = false) => {
    setLoadingModels(true);
    try {
      const qs = refreshModels ? '?refresh_models=true' : '';
      const res = await apiFetch<{
        configs?: Record<PlanTier, TierModelConfig>;
        custom?: CustomModelRoute;
        custom_providers?: ProviderPresets;
        env_status?: { gemini_key_set?: boolean };
        gemini_models?: GeminiModelOption[];
        antigravity_cli?: AntigravityCliStatus;
        cli_engines?: CliEnginesProbeMap;
      }>(`/api/admin/tier_models${qs}`);
      if (res.custom) { setCustomRoute(res.custom); setCustomKey(''); setCustomEdited(false); setCustomResult(null); }
      if (res.custom_providers) setProviderPresets(res.custom_providers);
      if (res.configs) {
        setTierConfigs({
          standard: { ...EMPTY_TIER_CONFIG('standard'), ...(res.configs.standard || {}) },
          pro: { ...EMPTY_TIER_CONFIG('pro'), ...(res.configs.pro || {}) },
        });
      }
      if (res.env_status) {
        setEnvStatus(res.env_status);
      }
      if (Array.isArray(res.gemini_models) && res.gemini_models.length > 0) {
        setGeminiModels(res.gemini_models);
      }
      if (res.antigravity_cli) {
        setAgyStatus(res.antigravity_cli);
      }
      if (res.cli_engines) {
        setCliEngines(res.cli_engines);
      }
    } catch (e) {
      onToast(e instanceof Error ? e.message : '加载版本模型配置失败', 'error');
    } finally {
      setLoadingModels(false);
    }
  }, [onToast]);

  const loadUsers = useCallback(async () => {
    setLoadingUsers(true);
    try {
      const res = await apiFetch<{ users?: AuthUser[] }>('/api/admin/users');
      setUsers(res.users || []);
    } catch (e) {
      onToast(e instanceof Error ? e.message : '加载用户列表失败', 'error');
    } finally {
      setLoadingUsers(false);
    }
  }, [onToast]);

  const loadFabOrders = useCallback(async () => {
    setLoadingOrders(true);
    try {
      const res = await apiFetch<{ orders?: TianboFabOrder[] }>('/api/admin/tianbo/orders');
      setFabOrders(res.orders || []);
    } catch (e) {
      onToast(e instanceof Error ? e.message : '加载打板订单失败', 'error');
    } finally {
      setLoadingOrders(false);
    }
  }, [onToast]);

  useEffect(() => {
    void loadTierConfigs();
    void loadUsers();
    void loadFabOrders();
  }, [loadTierConfigs, loadUsers, loadFabOrders]);

  const submitCustomModel = async (form: HTMLFormElement, test: boolean) => {
    const fields = new FormData(form);
    setCustomResult(null);
    const save = !test || customEdited || Boolean(fields.get('api_key'));
    let saved = false;
    if (test) setTestingCustom(true);
    else setSavingCustom(true);
    try {
      if (save) {
        const result = await apiFetch<{ custom: CustomModelRoute }>('/api/admin/tier_models', {
          method: 'POST', body: JSON.stringify({ plan_tier: 'custom', ...Object.fromEntries(fields) }),
        });
        setCustomRoute(result.custom);
        setCustomKey('');
        setCustomEdited(false);
        saved = true;
      }
      if (!test) {
        onToast('定制版模型配置已保存', 'success');
        return;
      }
      const result = await apiFetch<{ success: boolean; model_name?: string; latency_ms?: number; error?: string }>('/api/admin/tier_models/test', {
        method: 'POST', body: JSON.stringify({ plan_tier: 'custom' }),
      });
      const prefix = saved ? '配置已保存。' : '';
      const latency = result.latency_ms == null ? '' : ` · ${result.latency_ms}ms`;
      const text = prefix + (result.success ? `已连接 ${result.model_name}${latency}` : result.error || '连接失败');
      setCustomResult({ ok: result.success, text });
      onToast(text, result.success ? 'success' : 'error');
    } catch (err) {
      const text = (saved ? '配置已保存。' : '') + (err instanceof Error ? err.message : '请求失败');
      setCustomResult({ ok: false, text });
      onToast(text, 'error');
    } finally {
      setTestingCustom(false);
      setSavingCustom(false);
    }
  };

  const updateTierField = <K extends keyof TierModelConfig>(
    tier: PlanTier,
    field: K,
    value: TierModelConfig[K],
  ) => {
    setTierConfigs((prev) => ({
      ...prev,
      [tier]: { ...prev[tier], [field]: value },
    }));
  };

  const handleProtocolChange = (tier: PlanTier, nextProto: TierModelConfig['api_protocol']) => {
    setTierConfigs((prev) => {
      const cur = prev[tier];
      let nextUrl = cur.base_url;
      let nextModel = cur.model_name;
      let nextThinking: ThinkingLevel = (cur.thinking_level as ThinkingLevel) || '';
      let nextMaxTokens = cur.max_tokens;
      if (nextProto === 'gemini') {
        if (!nextUrl || nextUrl.includes('openrouter.ai') || nextUrl.includes('api.anthropic.com')) {
          nextUrl = 'https://generativelanguage.googleapis.com';
        }
        if (!nextModel || nextModel.toLowerCase() === 'google/gemini-2.5-pro') {
          nextModel = 'gemini-4-neon';
        } else if (nextModel.toLowerCase().startsWith('google/')) {
          nextModel = nextModel.slice('google/'.length);
        }
        if (!nextThinking) {
          nextThinking = 'xhigh';
        }
        if (nextMaxTokens < 8192) {
          nextMaxTokens = 8192;
        }
      } else if (nextProto === 'anthropic') {
        if (!nextUrl || nextUrl.includes('generativelanguage.googleapis.com')) {
          nextUrl = 'https://api.anthropic.com/v1';
        }
        nextThinking = '';
      } else {
        nextThinking = '';
      }
      return {
        ...prev,
        [tier]: {
          ...cur,
          api_protocol: nextProto,
          base_url: nextUrl,
          model_name: nextModel,
          thinking_level: nextThinking,
          max_tokens: nextMaxTokens,
        },
      };
    });
  };

  const handleSaveTier = async (tier: PlanTier) => {
    setSavingTier(tier);
    try {
      const cfg = tierConfigs[tier];
      const res = await apiFetch<{
        success?: boolean;
        message?: string;
        configs?: Record<PlanTier, TierModelConfig>;
        error?: string;
      }>('/api/admin/tier_models', {
        method: 'POST',
        body: JSON.stringify(tier === 'pro' ? { plan_tier: tier, design_engine: cfg.design_engine, agy_model: cfg.agy_model, agy_effort: cfg.agy_effort } : cfg),
      });
      if (res.success) {
        if (res.configs) {
          setTierConfigs({
            standard: { ...EMPTY_TIER_CONFIG('standard'), ...(res.configs.standard || {}) },
            pro: { ...EMPTY_TIER_CONFIG('pro'), ...(res.configs.pro || {}) },
          });
        }
        onToast(res.message || '模型配置已保存', 'success');
      } else {
        onToast(res.error || '保存失败', 'error');
      }
    } catch (e) {
      onToast(e instanceof Error ? e.message : '保存失败', 'error');
    } finally {
      setSavingTier('');
    }
  };

  const handleTestTier = async (tier: PlanTier) => {
    setTestingTier(tier);
    setTestResult((prev) => ({ ...prev, [tier]: null }));
    try {
      const cfg = tierConfigs[tier];
      const res = await apiFetch<{
        success?: boolean;
        latency_ms?: number;
        model_name?: string;
        thinking_level?: string;
        error?: string;
      }>(
        '/api/admin/tier_models/test',
        {
          method: 'POST',
          body: JSON.stringify(cfg),
        },
      );
      if (res.success) {
        const modeTag = res.thinking_level ? ` (${res.thinking_level})` : '';
        const detailLabel = `${res.model_name || cfg.model_name}${modeTag} · ${res.latency_ms ?? 0}ms`;
        setTestResult((prev) => ({ ...prev, [tier]: { ok: true, text: `连通 · ${detailLabel}` } }));
        onToast(`${tier === 'pro' ? '专业版' : '标准版'}模型连通正常 (${detailLabel})`, 'success');
      } else {
        const msg = res.error || '连接失败';
        setTestResult((prev) => ({ ...prev, [tier]: { ok: false, text: msg } }));
        onToast(msg, 'error');
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : '测试失败';
      setTestResult((prev) => ({ ...prev, [tier]: { ok: false, text: msg } }));
      onToast(msg, 'error');
    } finally {
      setTestingTier('');
    }
  };

  const handleTestCliEngine = async (tier: PlanTier, targetEngine: 'antigravity_cli' | 'codex_cli' | 'claude_cli') => {
    setTestingAgyTier(tier);
    setAgyTestResult((prev) => ({ ...prev, [tier]: null }));
    const labelMap: Record<string, string> = {
      antigravity_cli: 'Antigravity CLI',
      codex_cli: 'Codex CLI',
      claude_cli: 'Claude Code CLI',
    };
    const label = labelMap[targetEngine] || targetEngine;
    try {
      const cfg = tierConfigs[tier];
      const payload =
        targetEngine === 'antigravity_cli'
          ? {
              plan_tier: tier,
              test_target: 'antigravity_cli',
              agy_model: cfg.agy_model || '',
              agy_effort: cfg.agy_effort || '',
            }
          : tier === 'pro' ? { plan_tier: tier, test_target: targetEngine } : {
              plan_tier: tier,
              test_target: targetEngine,
              base_url: cfg.base_url || '',
              api_key: cfg.api_key || '',
              model_name: cfg.model_name || '',
            };
      const res = await apiFetch<{
        success?: boolean;
        latency_ms?: number;
        model_name?: string;
        effort?: string;
        reply?: string;
        error?: string;
      }>('/api/admin/tier_models/test', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (res.success) {
        const model = tier === 'pro'
          ? (targetEngine === 'codex_cli' ? cfg.codex?.model_name : cfg.agy_model)
          : cfg.model_name;
        const detailLabel = [res.model_name || model || 'default', res.effort, `${res.latency_ms ?? 0}ms`].filter(Boolean).join(' · ');
        setAgyTestResult((prev) => ({ ...prev, [tier]: { ok: true, text: `${label} 连通正常 · ${detailLabel}` } }));
        onToast(`${label} 连通正常 (${detailLabel})`, 'success');
      } else {
        const msg = res.error || `${label} 连接失败`;
        setAgyTestResult((prev) => ({ ...prev, [tier]: { ok: false, text: msg } }));
        onToast(msg, 'error');
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : `${label} 测试失败`;
      setAgyTestResult((prev) => ({ ...prev, [tier]: { ok: false, text: msg } }));
      onToast(msg, 'error');
    } finally {
      setTestingAgyTier('');
    }
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!cUsername.trim() || !cPassword) return;
    setCreating(true);
    setCreateError('');
    try {
      const bonusTokens = Number(cBonus);
      const res = await apiFetch<{ success?: boolean; warning?: boolean; message?: string; error?: string }>('/api/admin/users/create', {
        method: 'POST',
        body: JSON.stringify({
          username: cUsername.trim(),
          password: cPassword,
          display_name: cDisplayName.trim() || cUsername.trim(),
          phone_number: cPhone.trim(),
          role: cRole,
          plan_tier: cPlan,
          bonus_tokens: bonusTokens,
          wallet_balance_cny: Math.max(0, Number(cWallet) || 0),
        }),
      });
      if (res.success) {
        onToast(res.message || '账号已创建', res.warning ? 'warn' : 'success');
        setCreateOpen(false);
        setCUsername('');
        setCPassword('');
        setCDisplayName('');
        setCPhone('');
        setCRole('user');
        setCPlan('standard');
        setCBonus('0');
        setCWallet('0');
        await loadUsers();
      } else {
        setCreateError(res.error || '创建失败');
      }
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : '创建失败');
    } finally {
      setCreating(false);
    }
  };

  const openEditUser = (u: AuthUser) => {
    setEditTarget(u);
    setEditError('');
    setEDisplayName(u.display_name || u.username);
    setEPhone(u.phone_number || '');
    setERole(u.role);
    setEActive(u.active);
    setEPlan(u.plan_tier || 'standard');
    setEMaxProjects(String(u.max_projects ?? 20));
    setEBonus(String(u.bonus_tokens ?? 0));
    setEWalletDelta('0');
    setENote('');
  };

  const handleSaveEditUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editTarget) return;
    setSavingEdit(true);
    setEditError('');
    try {
      const targetBonusTokens = Number(eBonus);
      const walletDelta = Number(eWalletDelta) || 0;
      const payload: Record<string, unknown> = {
        username: editTarget.username,
        note: eNote.trim(),
      };
      if (eDisplayName.trim() !== editTarget.display_name) payload.display_name = eDisplayName.trim();
      if (ePhone.trim() !== (editTarget.phone_number ?? '')) payload.phone_number = ePhone.trim();
      if (eRole !== editTarget.role) payload.role = eRole;
      if (eActive !== editTarget.active) payload.active = eActive;
      if (ePlan !== editTarget.plan_tier) payload.plan_tier = ePlan;
      if (Number(eMaxProjects) !== editTarget.max_projects) payload.max_projects = Number(eMaxProjects);
      if (targetBonusTokens !== (editTarget.bonus_tokens ?? 0)) payload.bonus_tokens = targetBonusTokens;
      if (walletDelta > 0) payload.wallet_delta_cny = walletDelta;

      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/admin/users/update', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (res.success) {
        onToast(res.message || '用户信息已更新', 'success');
        setEditTarget(null);
        await loadUsers();
      } else {
        setEditError(res.error || '更新失败');
      }
    } catch (err) {
      setEditError(err instanceof Error ? err.message : '更新失败');
    } finally {
      setSavingEdit(false);
    }
  };

  const openQuotaModal = (u: AuthUser) => {
    setQuotaTarget(u);
    setQMode('total');
    setQAmount(String(u.included_tokens ?? TOKEN_B));
    setQUnit('Token');
    setQResetUsage(false);
    setQNote('');
    setQuotaError('');
  };

  const handleSaveQuota = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!quotaTarget) return;
    setQuotaError('');
    setSavingQuota(true);
    try {
      const mult = quotaUnits[qUnit];
      const numericTokens = Math.round(Number(qAmount) * mult);
      if (!Number.isSafeInteger(numericTokens)) throw new Error('Token 数量超出范围');
      const body: Record<string, unknown> = {
        username: quotaTarget.username,
        reset_cycle_usage: qResetUsage,
        note: qNote.trim(),
      };
      if (qMode === 'delta') body.delta_tokens = numericTokens;
      else if (qMode === 'total') body.set_total_tokens = numericTokens;
      else body.set_bonus_tokens = numericTokens;

      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>(
        '/api/admin/billing/adjust_tokens',
        {
          method: 'POST',
          body: JSON.stringify(body),
        },
      );
      if (res.success) {
        onToast(res.message || '配额已更新', 'success');
        setQuotaTarget(null);
        await loadUsers();
      } else {
        setQuotaError(res.error || '调整配额失败');
      }
    } catch (err) {
      setQuotaError(err instanceof Error ? err.message : '调整配额失败');
    } finally {
      setSavingQuota(false);
    }
  };

  const handleToggleActive = async (u: AuthUser) => {
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/admin/users/toggle_active', {
        method: 'POST',
        body: JSON.stringify({ username: u.username, active: !u.active }),
      });
      onToast(res.message || res.error || '状态已更新', res.success ? 'success' : 'error');
      await loadUsers();
    } catch (e) {
      onToast(e instanceof Error ? e.message : '操作失败', 'error');
    }
  };

  const handleDeleteUser = async (u: AuthUser) => {
    if (!window.confirm(`确认删除账号「${u.username}」？删除后该账号会立即失去访问权限。项目文件和账单记录将保留，该用户名不能用于注册新账号。`)) return;
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/admin/users/delete', {
        method: 'POST',
        body: JSON.stringify({ username: u.username }),
      });
      onToast(res.message || res.error || '已删除账号', res.success ? 'success' : 'error');
      await loadUsers();
    } catch (e) {
      onToast(e instanceof Error ? e.message : '删除失败', 'error');
    }
  };

  // Tianbo Fab Order Review Handlers
  const quickUpdateFabOrder = async (order: TianboFabOrder, nextStatus: string, comment = '') => {
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>(
        `/api/admin/tianbo/orders/${encodeURIComponent(order.order_id)}/status`,
        {
          method: 'POST',
          body: JSON.stringify({
            status: nextStatus,
            tracking_number: order.tracking_number || '',
            review_comment: comment,
          }),
        },
      );
      if (res.success) {
        onToast(res.message || '订单状态已更新', 'success');
        await loadFabOrders();
      } else {
        onToast(res.error || '更新失败', 'error');
      }
    } catch (e) {
      onToast(e instanceof Error ? e.message : '更新失败', 'error');
    }
  };

  const openReviewModal = (ord: TianboFabOrder, presetStatus?: string) => {
    setReviewOrder(ord);
    setRStatus(presetStatus || (ord.status === 'submitted' ? 'in_production' : ord.status === 'in_production' ? 'shipped' : ord.status));
    setRTracking(ord.tracking_number || '');
    setRErpId(ord.external_erp_id || '');
    setRComment(ord.review_comment || '');
  };

  const handleSubmitReviewOrder = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!reviewOrder) return;
    setSavingOrder(true);
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>(
        `/api/admin/tianbo/orders/${encodeURIComponent(reviewOrder.order_id)}/status`,
        {
          method: 'POST',
          body: JSON.stringify({
            status: rStatus,
            tracking_number: rTracking.trim(),
            external_erp_id: rErpId.trim(),
            review_comment: rComment.trim(),
          }),
        },
      );
      if (res.success) {
        onToast(res.message || '打板单状态已更新', 'success');
        setReviewOrder(null);
        await loadFabOrders();
      } else {
        onToast(res.error || '更新失败', 'error');
      }
    } catch (err) {
      onToast(err instanceof Error ? err.message : '更新失败', 'error');
    } finally {
      setSavingOrder(false);
    }
  };

  const filteredUsers = useMemo(() => {
    const q = userQuery.trim().toLowerCase();
    if (!q) return users;
    return users.filter((u) =>
      `${u.username} ${u.display_name || ''} ${u.phone_number || ''} ${u.plan_tier || ''}`.toLowerCase().includes(q),
    );
  }, [users, userQuery]);

  const userStats = useMemo(() => {
    const total = users.length;
    const pro = users.filter((u) => u.plan_tier === 'pro').length;
    const std = total - pro;
    const disabled = users.filter((u) => !u.active).length;
    return { total, pro, std, disabled };
  }, [users]);

  const fabStats = useMemo(() => {
    const total = fabOrders.length;
    const pending = fabOrders.filter((o) => o.status === 'submitted' || o.status === 'reviewing').length;
    const producing = fabOrders.filter((o) => o.status === 'in_production').length;
    const shipped = fabOrders.filter((o) => o.status === 'shipped' || o.status === 'delivered').length;
    return { total, pending, producing, shipped };
  }, [fabOrders]);

  const filteredFabOrders = useMemo(() => {
    const q = fabQuery.trim().toLowerCase();
    return fabOrders.filter((o) => {
      if (fabFilter === 'pending' && o.status !== 'submitted' && o.status !== 'reviewing') return false;
      if (fabFilter === 'in_production' && o.status !== 'in_production') return false;
      if (fabFilter === 'shipped' && o.status !== 'shipped' && o.status !== 'delivered') return false;
      if (fabFilter === 'closed' && o.status !== 'rejected' && o.status !== 'cancelled') return false;
      if (!q) return true;
      return `${o.order_id} ${o.username} ${o.project_name} ${o.shipping_contact} ${o.shipping_phone} ${o.tracking_number}`
        .toLowerCase()
        .includes(q);
    });
  }, [fabOrders, fabFilter, fabQuery]);

  const renderTierCard = (tier: PlanTier) => {
    const cfg = tierConfigs[tier];
    const isPro = tier === 'pro';
    const isSaving = savingTier === tier;
    const isTesting = testingTier === tier;
    const testRes = testResult[tier];

    if (isPro) {
      const engine = cfg.design_engine === 'antigravity_cli' ? 'antigravity_cli' : 'codex_cli';
      const fieldClass = 'w-full h-9 px-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]';
      return <TierModelCard key={tier} tier={tier} updatedAt={cfg.updated_at}>
        <label className="block space-y-1">设计执行引擎
          <select className={fieldClass} value={engine} onChange={e => {
            updateTierField(tier, 'design_engine', e.target.value as DesignEngine);
            setAgyTestResult(prev => ({ ...prev, [tier]: null }));
          }}>
            <option value="codex_cli">Codex CLI{cfg.codex ? ` · ${cfg.codex.display_name} · ${cfg.codex.effort}` : ' · ChatGPT'}</option>
            <option value="antigravity_cli">Antigravity CLI · agy</option>
          </select>
        </label>
        {engine === 'antigravity_cli' && <>
          <label className="block space-y-1">模型
            <input className={fieldClass} value={cfg.agy_model || ''} placeholder="使用本机默认模型"
              list="pro-agy-models" onChange={e => updateTierField(tier, 'agy_model', e.target.value)} />
            <datalist id="pro-agy-models">{(agyStatus?.models || []).map(m => <option key={m.id} value={m.id} />)}</datalist>
          </label>
          <label className="block space-y-1">推理强度
            <select className={fieldClass} value={cfg.agy_effort || ''} onChange={e => updateTierField(tier, 'agy_effort', e.target.value as AgyEffort)}>
              <option value="">本机默认</option>
              {['low', 'medium', 'high', 'xhigh', 'max'].map(v => <option key={v}>{v}</option>)}
            </select>
          </label>
        </>}
        <TierModelActions result={agyTestResult[tier]} saving={isSaving} testing={testingAgyTier === tier}
          testLabel="测试 CLI 连接" onTest={() => void handleTestCliEngine(tier, engine)} onSave={() => void handleSaveTier(tier)} />
      </TierModelCard>;
    }

    return (
      <TierModelCard key={tier} tier={tier} updatedAt={cfg.updated_at}>
        {/* 设计执行引擎选择：支持 Antigravity CLI / Codex CLI / Claude Code CLI / 直连 API 四引擎切换，底层 API 配置完整保留 */}
        {(() => {
          const rawEng = cfg.design_engine || 'llm_api';
          const curEngine: DesignEngine =
            rawEng === 'antigravity_cli' || rawEng === 'codex_cli' || rawEng === 'claude_cli' ? rawEng : 'llm_api';
          const isCliMode = curEngine !== 'llm_api';
          const isAgyMode = curEngine === 'antigravity_cli';
          const isCodexOrClaude = curEngine === 'codex_cli' || curEngine === 'claude_cli';
          const isTestingCli = testingAgyTier === tier;
          const cliRes = agyTestResult[tier];
          const agyModels = agyStatus?.models || cliEngines.antigravity_cli?.models || [];
          const hasCurrentAgyModel = Boolean(cfg.agy_model && !agyModels.some((m) => m.id === cfg.agy_model));
          const activeProbe =
            curEngine === 'antigravity_cli'
              ? agyStatus || cliEngines.antigravity_cli
              : curEngine === 'codex_cli'
                ? cliEngines.codex_cli
                : curEngine === 'claude_cli'
                  ? cliEngines.claude_cli
                  : null;
          const cliShortName =
            curEngine === 'antigravity_cli' ? 'agy' : curEngine === 'codex_cli' ? 'codex' : 'claude';
          return (
            <div
              className={`rounded-xl border p-3 space-y-2.5 text-xs ${
                isCliMode
                  ? 'border-indigo-500/40 bg-indigo-500/5'
                  : 'border-[var(--border-hairline)] bg-[var(--surface-canvas)]'
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 font-semibold text-[var(--ink-primary)]">
                  <Terminal className="w-3.5 h-3.5 text-indigo-500" aria-hidden="true" />
                  <span>设计执行引擎</span>
                </div>
                {isCliMode && (
                  <span
                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium ${
                      activeProbe?.installed
                        ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                        : 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
                    }`}
                  >
                    {activeProbe?.installed
                      ? `本机 ${cliShortName} 已就绪${activeProbe.version ? ` · ${activeProbe.version}` : ''}`
                      : `未检测到本机 ${cliShortName}（将自动回退下方 API）`}
                  </span>
                )}
              </div>

              <select
                id={`tm-${tier}-engine`}
                aria-label="设计执行引擎"
                value={curEngine}
                onChange={(e) => {
                  updateTierField(tier, 'design_engine', e.target.value as DesignEngine);
                  setAgyTestResult((prev) => ({ ...prev, [tier]: null }));
                }}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)] font-medium"
              >
                <option value="llm_api">直连大模型 API（LangGraph 智能体）</option>
                <option value="antigravity_cli">本地 Antigravity CLI (agy) 自主设计引擎</option>
                <option value="codex_cli">本地 Codex CLI (codex) → 驱动下方本地/自定义模型</option>
                <option value="claude_cli">本地 Claude Code CLI (claude --bare) → 驱动下方本地/自定义模型</option>
              </select>

              {isAgyMode && (
                <div className="space-y-2.5 pt-0.5">
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    <div className="space-y-1">
                      <label htmlFor={`tm-${tier}-agy-model`} className={modelLabelClass}>
                        Antigravity 模型 (--model)
                      </label>
                      <select
                        id={`tm-${tier}-agy-model`}
                        value={cfg.agy_model || ''}
                        onChange={(e) => updateTierField(tier, 'agy_model', e.target.value)}
                        className="w-full h-8 px-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)] text-[11px]"
                      >
                        <option value="">默认（跟随本机 agy 默认模型）</option>
                        {hasCurrentAgyModel && cfg.agy_model && (
                          <option value={cfg.agy_model}>{cfg.agy_model}（当前配置）</option>
                        )}
                        {agyModels.map((m) => (
                          <option key={m.id} value={m.id}>
                            {m.label} ({m.id})
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="space-y-1">
                      <label htmlFor={`tm-${tier}-agy-effort`} className={modelLabelClass}>
                        推理强度 (--effort)
                      </label>
                      <select
                        id={`tm-${tier}-agy-effort`}
                        value={(cfg.agy_effort as AgyEffort) || ''}
                        onChange={(e) => updateTierField(tier, 'agy_effort', e.target.value as AgyEffort)}
                        className="w-full h-8 px-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)] text-[11px]"
                      >
                        {AGY_EFFORT_OPTIONS.map((opt) => (
                          <option key={opt.value || 'default'} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[10px] text-[var(--ink-muted)]">
                      下方 Gemini / API 配置已完整保留，可随时切回直连或作为回退链路
                    </span>
                    <button
                      type="button"
                      disabled={isTestingCli || !activeProbe?.installed}
                      onClick={() => void handleTestCliEngine(tier, 'antigravity_cli')}
                      className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-indigo-500/40 bg-indigo-500/10 hover:bg-indigo-500/15 text-[11px] font-medium text-indigo-700 dark:text-indigo-300 cursor-pointer disabled:opacity-50"
                    >
                      {isTestingCli ? (
                        <Loader2 className="w-3 h-3 animate-spin" />
                      ) : (
                        <Zap className="w-3 h-3" aria-hidden="true" />
                      )}
                      测试 agy
                    </button>
                  </div>
                </div>
              )}

              {isCodexOrClaude && (
                <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                  <span className="text-[10px] text-[var(--ink-muted)]">
                    {curEngine === 'codex_cli'
                      ? '直接驱动下方 Base URL (/v1/responses) 与 Model ID；无需额外配置，不可用时自动回退 LangGraph'
                      : '以 --bare 精简模式直连下方 Base URL (/v1/messages) 与 Model ID（低上下文占用，适配 32K 本地模型）'}
                  </span>
                  <button
                    type="button"
                    disabled={isTestingCli || !activeProbe?.installed}
                    onClick={() => void handleTestCliEngine(tier, curEngine)}
                    className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-indigo-500/40 bg-indigo-500/10 hover:bg-indigo-500/15 text-[11px] font-medium text-indigo-700 dark:text-indigo-300 cursor-pointer disabled:opacity-50 shrink-0"
                  >
                    {isTestingCli ? (
                      <Loader2 className="w-3 h-3 animate-spin" />
                    ) : (
                      <Zap className="w-3 h-3" aria-hidden="true" />
                    )}
                    {curEngine === 'codex_cli' ? '测试 Codex → 本地模型' : '测试 Claude → 本地模型'}
                  </button>
                </div>
              )}

              {isCliMode && cliRes && (
                <div
                  className={`px-2.5 py-1.5 rounded-lg text-[11px] flex items-center gap-1.5 ${
                    cliRes.ok
                      ? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border border-emerald-500/30'
                      : 'bg-rose-500/10 text-rose-600 dark:text-rose-400 border border-rose-500/30'
                  }`}
                >
                  {cliRes.ok ? (
                    <CheckCircle2 className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                  ) : (
                    <AlertTriangle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                  )}
                  <span className="truncate">{cliRes.text}</span>
                </div>
              )}
            </div>
          );
        })()}

        {cfg.design_engine && cfg.design_engine !== 'llm_api' && (
          <div className="text-[11px] font-medium text-[var(--ink-muted)] pt-0.5">
            {cfg.design_engine === 'antigravity_cli'
              ? '保留的底层模型 API 配置（直连模式或 agy 不可用时使用）'
              : '目标本地/自定义模型配置（由上方 Codex / Claude Code CLI 直接驱动，亦作回退链路）'}
          </div>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
          <div className="space-y-1">
            <label htmlFor={`tm-${tier}-name`} className={modelLabelClass}>
              内部名称
            </label>
            <input
              id={`tm-${tier}-name`}
              type="text"
              value={cfg.provider_name}
              onChange={(e) => updateTierField(tier, 'provider_name', e.target.value)}
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[var(--ink-primary)]"
            />
          </div>

          <div className="space-y-1">
            <label htmlFor={`tm-${tier}-proto`} className={modelLabelClass}>
              接口协议
            </label>
            <select
              id={`tm-${tier}-proto`}
              value={cfg.api_protocol}
              onChange={(e) => handleProtocolChange(tier, e.target.value as TierModelConfig['api_protocol'])}
              className={modelSelectClass}
            >
              <option value="openai">OpenAI 兼容</option>
              <option value="anthropic">Anthropic 原生</option>
              <option value="gemini">Google Gemini 原生</option>
            </select>
          </div>

          <div className="sm:col-span-2 space-y-1">
            <label htmlFor={`tm-${tier}-url`} className={modelLabelClass}>
              API Base URL
            </label>
            <input
              id={`tm-${tier}-url`}
              type="url"
              spellCheck={false}
              autoComplete="off"
              value={cfg.base_url}
              onChange={(e) => updateTierField(tier, 'base_url', e.target.value)}
              placeholder={
                cfg.api_protocol === 'gemini'
                  ? 'https://generativelanguage.googleapis.com（留空默认官方地址）'
                  : 'https://api.example.com/v1'
              }
              className={modelInputClass}
            />
          </div>

          <ModelKeyField id={`tm-${tier}-key`} value={cfg.api_key}
            onChange={value => updateTierField(tier, 'api_key', value)}
            hint={cfg.api_protocol === 'gemini' && envStatus.gemini_key_set && !cfg.api_key.trim()
              ? '已检测到 .env 密钥（留空自动使用）' : undefined}
            placeholder={cfg.api_protocol === 'gemini'
              ? envStatus.gemini_key_set ? '留空自动读取 .env 中的 GEMINI_API_KEY（已检测）' : '输入 Google AI Studio API Key（支持逗号多 Key）'
              : '支持多 Key 逗号分隔，内网服务可填 EMPTY'} />

          {cfg.api_protocol === 'gemini' && (
            <>
              <div className="space-y-1">
                <label htmlFor={`tm-${tier}-gpreset`} className={modelLabelClass}>
                  Gemini 预设型号
                </label>
                <select
                  id={`tm-${tier}-gpreset`}
                  value={geminiModels.some((m) => m.id === cfg.model_name) ? cfg.model_name : '__custom__'}
                  onChange={(e) => {
                    if (e.target.value !== '__custom__') {
                      updateTierField(tier, 'model_name', e.target.value);
                    }
                  }}
                  className={modelSelectClass}
                >
                  {geminiModels.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ))}
                  <option value="__custom__">自定义 Model ID（下方手动输入）</option>
                </select>
              </div>

              <div className="space-y-1">
                <label htmlFor={`tm-${tier}-thinking`} className={modelLabelClass}>
                  思考模式 (Thinking Mode)
                </label>
                <select
                  id={`tm-${tier}-thinking`}
                  value={(cfg.thinking_level as ThinkingLevel) || ''}
                  onChange={(e) => updateTierField(tier, 'thinking_level', e.target.value as ThinkingLevel)}
                  className={modelSelectClass}
                >
                  {THINKING_LEVEL_OPTIONS.map((opt) => (
                    <option key={opt.value || 'default'} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
            </>
          )}

          <div className="sm:col-span-2 space-y-1">
            <label htmlFor={`tm-${tier}-model`} className={modelLabelClass}>
              模型名称 (Model ID)
            </label>
            <input
              id={`tm-${tier}-model`}
              type="text"
              spellCheck={false}
              autoComplete="off"
              value={cfg.model_name}
              onChange={(e) => updateTierField(tier, 'model_name', e.target.value)}
              placeholder={
                cfg.api_protocol === 'gemini'
                  ? '如 gemini-4-neon / gemini-4-carbon / gemini-3.8-flash'
                  : isPro
                    ? '如 google/gemini-2.5-pro / claude-opus-4-6'
                    : '如 Qwen3.8-27B / deepseek-chat'
              }
              className={modelInputClass}
            />
          </div>

          <div className="grid grid-cols-3 sm:col-span-2 gap-2.5">
            <div className="space-y-1">
              <label htmlFor={`tm-${tier}-weight`} className={modelLabelClass}>
                Token 倍率
              </label>
              <input
                id={`tm-${tier}-weight`}
                type="number"
                step="0.1"
                min="0.1"
                max="100"
                value={cfg.weight_multiplier}
                onChange={(e) => updateTierField(tier, 'weight_multiplier', parseFloat(e.target.value) || 1.0)}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[var(--ink-primary)]"
              />
            </div>

            <div className="space-y-1">
              <label htmlFor={`tm-${tier}-temp`} className={modelLabelClass}>
                温度
              </label>
              <input
                id={`tm-${tier}-temp`}
                type="number"
                step="0.05"
                min="0"
                max="2"
                value={cfg.temperature}
                onChange={(e) => updateTierField(tier, 'temperature', parseFloat(e.target.value) || 0)}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[var(--ink-primary)]"
              />
            </div>

            <div className="space-y-1">
              <label htmlFor={`tm-${tier}-maxtok`} className={modelLabelClass}>
                最大输出
              </label>
              <input
                id={`tm-${tier}-maxtok`}
                type="number"
                step="256"
                min="256"
                max="131072"
                value={cfg.max_tokens}
                onChange={(e) => updateTierField(tier, 'max_tokens', parseInt(e.target.value, 10) || 4096)}
                className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-[var(--ink-primary)]"
              />
            </div>
          </div>
        </div>

        <details className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)] px-3 py-2 text-xs">
          <summary className="cursor-pointer select-none text-[11px] font-medium text-[var(--ink-secondary)]">
            备用故障路由（可选）
          </summary>
          <div className="pt-3 space-y-2.5">
            <input
              type="url"
              spellCheck={false}
              autoComplete="off"
              value={cfg.fallback_base_url}
              onChange={(e) => updateTierField(tier, 'fallback_base_url', e.target.value)}
              placeholder="备用 Base URL"
              className="w-full h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code text-[11px]"
            />
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              <input
                type="password"
                spellCheck={false}
                autoComplete="new-password"
                value={cfg.fallback_api_key}
                onChange={(e) => updateTierField(tier, 'fallback_api_key', e.target.value)}
                placeholder="备用 API Key"
                className="w-full h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code text-[11px]"
              />
              <input
                type="text"
                spellCheck={false}
                autoComplete="off"
                value={cfg.fallback_model_name}
                onChange={(e) => updateTierField(tier, 'fallback_model_name', e.target.value)}
                placeholder="备用 Model ID"
                className="w-full h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code text-[11px]"
              />
            </div>
          </div>
        </details>

        <TierModelActions result={testRes} saving={isSaving} testing={isTesting}
          onTest={() => void handleTestTier(tier)} onSave={() => void handleSaveTier(tier)} />
      </TierModelCard>
    );
  };

  return (
    <div className={`mx-auto p-5 sm:p-6 space-y-5 text-xs ${activeTab === 'tier_models' ? 'max-w-7xl' : 'max-w-6xl'}`}>
      {/* Tab 1: Tier Model Config */}
      {activeTab === 'tier_models' && (
        <section className="space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h1 className="text-base font-bold text-[var(--ink-primary)]">版本模型配置</h1>
            <button
              type="button"
              onClick={() => void loadTierConfigs(true)}
              className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[var(--ink-secondary)] cursor-pointer"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loadingModels ? 'animate-spin' : ''}`} />
              刷新
            </button>
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-2 2xl:grid-cols-3 items-start gap-4">
            {renderTierCard('standard')}
            {renderTierCard('pro')}
            {customRoute && providerPresets && (
              <TierModelCard tier="custom" updatedAt={customRoute.updated_at}>
                <form aria-labelledby="tm-custom-title" method="post"
                  onSubmit={e => { e.preventDefault(); void submitCustomModel(e.currentTarget, false); }}
                  onChange={() => { setCustomEdited(true); setCustomResult(null); }}>
                  <fieldset disabled={savingCustom || testingCustom || loadingModels} className="min-w-0 space-y-4">
                    <legend className="sr-only">定制版维吉尔模型配置</legend>
                    <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)] p-3 space-y-1 text-xs">
                      <div className="flex items-center gap-1.5 font-semibold text-[var(--ink-primary)]">
                        <Terminal className="w-3.5 h-3.5" />设计执行引擎
                      </div>
                      <p className="text-[var(--ink-secondary)]">定制版维吉尔 · LangGraph 和 pi 直连模型 API</p>
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                      <div className="space-y-1">
                        <label htmlFor="tm-custom-provider" className={modelLabelClass}>服务商</label>
                        <select id="tm-custom-provider" name="provider" className={modelSelectClass} value={customRoute.provider}
                          onChange={e => {
                            const provider = e.target.value as ModelProvider;
                            const preset = providerPresets[provider];
                            setCustomKey('');
                            setCustomRoute({ provider, api_protocol: preset.api_protocol, base_url: preset.base_url,
                              model_name: '', thinking_level: '', has_api_key: false, updated_at: customRoute.updated_at });
                          }}>
                          {Object.entries(providerPresets).map(([id, preset]) => <option key={id} value={id}>{preset.label}</option>)}
                        </select>
                      </div>
                      <div className="space-y-1">
                        <label htmlFor="tm-custom-proto" className={modelLabelClass}>接口协议</label>
                        <select id="tm-custom-proto" name="api_protocol" className={modelSelectClass} value={customRoute.api_protocol}
                          onChange={e => setCustomRoute({ ...customRoute, api_protocol: e.target.value as ModelProtocol })}>
                          <option value="openai">OpenAI Chat Completions</option>
                          <option value="openai_responses">OpenAI Responses</option>
                          <option value="gemini">Google Gemini 原生</option>
                          <option value="anthropic">Anthropic 原生</option>
                        </select>
                      </div>
                      <div className="sm:col-span-2 space-y-1">
                        <label htmlFor="tm-custom-url" className={modelLabelClass}>API Base URL</label>
                        <input id="tm-custom-url" name="base_url" required type="url" className={modelInputClass}
                          spellCheck={false} autoComplete="off" value={customRoute.base_url}
                          onChange={e => setCustomRoute({ ...customRoute, base_url: e.target.value, has_api_key: false })} />
                      </div>
                      <ModelKeyField key={customRoute.provider} id="tm-custom-key" value={customKey} onChange={setCustomKey}
                        hint={customRoute.has_api_key ? (customRoute.api_key_source === 'server' ? '当前使用服务器密钥' : '已保存密钥，留空保留') : undefined}
                        placeholder="输入此服务商的 API Key" />
                      {customRoute.provider === 'google' ? (
                        <GeminiModelPicker model={customRoute.model_name} presets={DEFAULT_GEMINI_MODELS}
                          baseUrl={customRoute.base_url} apiKey={customKey} useGeminiApi={customRoute.api_protocol === 'gemini'}
                          onChange={model_name => setCustomRoute({ ...customRoute, model_name })} />
                      ) : (
                        <div className="sm:col-span-2 space-y-1">
                          <label htmlFor="tm-custom-model" className={modelLabelClass}>模型名称 (Model ID)</label>
                          <input id="tm-custom-model" name="model_name" required maxLength={160} className={modelInputClass}
                            spellCheck={false} autoComplete="off" value={customRoute.model_name}
                            onChange={e => setCustomRoute({ ...customRoute, model_name: e.target.value })} />
                        </div>
                      )}
                      <div className="sm:col-span-2 space-y-1">
                        <label htmlFor="tm-custom-thinking" className={modelLabelClass}>思考模式 (Thinking Mode)</label>
                        <select id="tm-custom-thinking" name="thinking_level" className={modelSelectClass} value={customRoute.thinking_level}
                          onChange={e => setCustomRoute({ ...customRoute, thinking_level: e.target.value as CustomModelRoute['thinking_level'] })}>
                          {THINKING_LEVEL_OPTIONS.filter(opt => opt.value !== 'minimal').map(opt => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
                        </select>
                      </div>
                    </div>
                    <TierModelActions result={customResult} saving={savingCustom} testing={testingCustom}
                      testLabel={customEdited ? '保存并测试' : '测试 API 连接'}
                      onTest={e => {
                        const form = e.currentTarget.form;
                        if (form?.reportValidity()) void submitCustomModel(form, true);
                      }} />
                  </fieldset>
                </form>
              </TierModelCard>
            )}
          </div>
        </section>
      )}

      {/* Tab 2: Users & Token Quota */}
      {activeTab === 'users' && (
        <section className="space-y-4">
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5">
              <div className="text-[11px] text-[var(--ink-muted)]">总用户</div>
              <div className="text-lg font-bold font-mono-code text-[var(--ink-primary)] mt-0.5">{userStats.total}</div>
            </div>
            <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5">
              <div className="text-[11px] text-[var(--ink-muted)]">专业版</div>
              <div className="text-lg font-bold font-mono-code text-amber-600 dark:text-amber-400 mt-0.5">{userStats.pro}</div>
            </div>
            <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5">
              <div className="text-[11px] text-[var(--ink-muted)]">标准版</div>
              <div className="text-lg font-bold font-mono-code text-sky-600 dark:text-sky-400 mt-0.5">{userStats.std}</div>
            </div>
            <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5">
              <div className="text-[11px] text-[var(--ink-muted)]">已停用</div>
              <div className="text-lg font-bold font-mono-code text-[var(--ink-muted)] mt-0.5">{userStats.disabled}</div>
            </div>
          </div>

          <div className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
            <div className="px-4 py-3 border-b border-[var(--border-hairline)] flex flex-wrap items-center justify-between gap-2.5">
              <div className="relative w-64 max-w-full">
                <Search className="w-3.5 h-3.5 text-[var(--ink-muted)] absolute left-2.5 top-1/2 -translate-y-1/2" aria-hidden="true" />
                <input
                  type="search"
                  value={userQuery}
                  onChange={(e) => setUserQuery(e.target.value)}
                  placeholder="搜索用户名、昵称或手机号..."
                  className="w-full h-8 pl-8 pr-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
                />
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => void loadUsers()}
                  className="inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[var(--ink-secondary)] cursor-pointer"
                  aria-label="刷新用户"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${loadingUsers ? 'animate-spin' : ''}`} />
                </button>
                <button
                  type="button"
                  onClick={() => { setCreateError(''); setCPassword(''); setCreateOpen(true); }}
                  className="inline-flex items-center gap-1.5 px-3.5 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold cursor-pointer"
                >
                  <Plus className="w-3.5 h-3.5" aria-hidden="true" />
                  新建用户
                </button>
              </div>
            </div>

            <div
              tabIndex={0}
              role="region"
              aria-labelledby="admin-users-table-caption"
              className="overflow-auto max-h-[540px]"
            >
              <table className="w-full text-left text-xs border-separate border-spacing-0">
                <caption id="admin-users-table-caption" className="sr-only">
                  用户与 Token 配额列表
                </caption>
                <thead className="sticky top-0 z-10 bg-[var(--surface-subtle)] text-[11px] text-[var(--ink-muted)]">
                  <tr>
                    <th scope="col" className="px-3.5 py-2.5 font-semibold border-b border-[var(--border-hairline)]">用户</th>
                    <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">版本</th>
                    <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">Token 额度</th>
                    <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">余额</th>
                    <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">打板</th>
                    <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">状态</th>
                    <th scope="col" className="px-3.5 py-2.5 font-semibold border-b border-[var(--border-hairline)] text-right">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredUsers.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="px-4 py-8 text-center text-[var(--ink-muted)]">
                        暂无用户
                      </td>
                    </tr>
                  ) : (
                    filteredUsers.map((u) => (
                      <tr key={u.username} className="hover:bg-[var(--surface-subtle)]/40">
                        <th scope="row" className="px-3.5 py-2.5 font-normal border-b border-[var(--border-hairline)] whitespace-nowrap">
                          <div className="font-semibold text-[var(--ink-primary)] flex items-center gap-1.5">
                            <span>{u.username}</span>
                            {u.role === 'admin' && <Shield className="w-3 h-3 text-amber-500" aria-label="管理员" />}
                          </div>
                          <div className="text-[11px] text-[var(--ink-muted)]">
                            {u.display_name || '-'}
                            {u.phone_number ? ` · ${u.phone_number}` : ''}
                          </div>
                        </th>
                        <td className="px-3 py-2.5 border-b border-[var(--border-hairline)] whitespace-nowrap">
                          <span
                            className={`inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold ${
                              u.plan_tier === 'pro'
                                ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                                : 'bg-sky-500/15 text-sky-600 dark:text-sky-400'
                            }`}
                          >
                            {u.plan_tier === 'pro' ? '专业版' : '标准版'}
                          </span>
                        </td>
                        <td className="px-3 py-2.5 border-b border-[var(--border-hairline)] whitespace-nowrap">
                          <div className="font-mono-code font-medium text-[var(--ink-primary)]">
                            {u.used_tokens_display || '0'} / {u.included_tokens_display || '1.000B'}
                          </div>
                          {(u.bonus_tokens ?? 0) > 0 && (
                            <div className="text-[10px] font-mono-code text-emerald-600 dark:text-emerald-400">
                              额外 +{u.bonus_tokens_display}
                            </div>
                          )}
                        </td>
                        <td className="px-3 py-2.5 border-b border-[var(--border-hairline)] font-mono-code text-[var(--ink-secondary)] whitespace-nowrap">
                          ¥{(u.wallet_balance_cny ?? 0).toFixed(2)}
                        </td>
                        <td className="px-3 py-2.5 border-b border-[var(--border-hairline)] font-mono-code text-emerald-600 dark:text-emerald-400 whitespace-nowrap">
                          {u.tianbo_free_fab_remaining ?? 5}/{u.tianbo_free_fab_limit ?? 5}
                        </td>
                        <td className="px-3 py-2.5 border-b border-[var(--border-hairline)] whitespace-nowrap">
                          <span
                            className={`px-2 py-0.5 rounded-full text-[11px] font-medium ${
                              u.active
                                ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                                : 'bg-[var(--status-err-bg)] text-[var(--status-err-ink)]'
                            }`}
                          >
                            {u.active ? '启用' : '停用'}
                          </span>
                        </td>
                        <td className="px-3.5 py-2.5 border-b border-[var(--border-hairline)] text-right whitespace-nowrap">
                          <div className="inline-grid grid-cols-3 gap-1">
                            <button
                              type="button"
                              aria-label={u.username + ' 项目用量'}
                              onClick={() => setProjectUser(u.username)}
                              className="px-2 py-1 rounded-md border border-[var(--border-strong)] hover:border-[var(--brand-primary)] text-[11px] cursor-pointer"
                            >
                              项目用量
                            </button>
                            <button
                              type="button"
                              onClick={() => openEditUser(u)}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-[var(--border-strong)] hover:border-[var(--brand-primary)] text-[11px] text-[var(--ink-primary)] cursor-pointer"
                            >
                              <Pencil className="w-3 h-3" aria-hidden="true" />
                              编辑
                            </button>
                            <button
                              type="button"
                              onClick={() => openQuotaModal(u)}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-emerald-500/40 bg-emerald-500/10 text-[11px] font-medium text-emerald-700 dark:text-emerald-300 cursor-pointer"
                            >
                              <Coins className="w-3 h-3" aria-hidden="true" />
                              配额
                            </button>
                            <button
                              type="button"
                              onClick={() => setPasswordTarget(u.username)}
                              className="px-2 py-1 rounded-md border border-[var(--border-strong)] hover:border-[var(--brand-primary)] text-[11px] cursor-pointer"
                            >
                              重置密码
                            </button>
                            {u.username !== 'admin' && (
                              <>
                                <button
                                  type="button"
                                  title={u.active ? '停用' : '启用'}
                                  onClick={() => void handleToggleActive(u)}
                                  className="inline-flex items-center justify-center gap-1 px-2 py-1 rounded-md text-[11px] border border-[var(--border-hairline)] hover:bg-[var(--surface-subtle)] cursor-pointer"
                                >
                                  {u.active ? (
                                    <UserX className="w-3.5 h-3.5 text-amber-500" aria-hidden="true" />
                                  ) : (
                                    <UserCheck className="w-3.5 h-3.5 text-emerald-500" aria-hidden="true" />
                                  )}
                                  {u.active ? '停用' : '启用'}
                                </button>
                                <button
                                  type="button"
                                  title="删除"
                                  onClick={() => void handleDeleteUser(u)}
                                  className="inline-flex items-center justify-center gap-1 px-2 py-1 rounded-md text-[11px] border border-[var(--border-hairline)] hover:bg-rose-500/10 text-rose-600 dark:text-rose-400 cursor-pointer"
                                >
                                  <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                                  删除
                                </button>
                              </>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </section>
      )}

      {/* Tab 3: Tianbo Prototyping Order Review */}
      {activeTab === 'fab_orders' && (
        <section className="space-y-4">
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5">
              <div className="text-[11px] text-[var(--ink-muted)]">全部打板单</div>
              <div className="text-lg font-bold font-mono-code text-[var(--ink-primary)] mt-0.5">{fabStats.total}</div>
            </div>
            <div className="rounded-xl border border-sky-500/30 bg-sky-500/5 p-3.5">
              <div className="text-[11px] text-sky-600 dark:text-sky-400">待审单</div>
              <div className="text-lg font-bold font-mono-code text-sky-600 dark:text-sky-400 mt-0.5">{fabStats.pending}</div>
            </div>
            <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5">
              <div className="text-[11px] text-[var(--ink-muted)]">生产中</div>
              <div className="text-lg font-bold font-mono-code text-amber-600 dark:text-amber-400 mt-0.5">{fabStats.producing}</div>
            </div>
            <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5">
              <div className="text-[11px] text-[var(--ink-muted)]">已发货 / 完成</div>
              <div className="text-lg font-bold font-mono-code text-emerald-600 dark:text-emerald-400 mt-0.5">{fabStats.shipped}</div>
            </div>
          </div>

          <div className="rounded-2xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
            <div className="px-4 py-3 border-b border-[var(--border-hairline)] flex flex-wrap items-center justify-between gap-2.5">
              <div className="flex flex-wrap items-center gap-1.5">
                {(
                  [
                    ['all', '全部'],
                    ['pending', `待审单 (${fabStats.pending})`],
                    ['in_production', '生产中'],
                    ['shipped', '已发货'],
                    ['closed', '已驳回/取消'],
                  ] as const
                ).map(([k, label]) => (
                  <button
                    key={k}
                    type="button"
                    onClick={() => setFabFilter(k)}
                    className={`px-2.5 h-7 rounded-lg text-[11px] font-semibold transition cursor-pointer ${
                      fabFilter === k
                        ? 'bg-[var(--brand-primary)] text-white'
                        : 'bg-[var(--surface-canvas)] border border-[var(--border-hairline)] text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              <div className="flex items-center gap-2">
                <div className="relative w-56 max-w-full">
                  <Search className="w-3.5 h-3.5 text-[var(--ink-muted)] absolute left-2.5 top-1/2 -translate-y-1/2" aria-hidden="true" />
                  <input
                    type="search"
                    value={fabQuery}
                    onChange={(e) => setFabQuery(e.target.value)}
                    placeholder="搜索单号、账号、工程或物流..."
                    className="w-full h-8 pl-8 pr-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs"
                  />
                </div>
                <button
                  type="button"
                  onClick={() => void loadFabOrders()}
                  className="inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[var(--ink-secondary)] cursor-pointer"
                  aria-label="刷新订单"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${loadingOrders ? 'animate-spin' : ''}`} />
                </button>
              </div>
            </div>

            <div
              tabIndex={0}
              role="region"
              aria-labelledby="admin-fab-orders-caption"
              className="overflow-auto max-h-[540px]"
            >
              <table className="w-full text-left text-xs border-separate border-spacing-0">
                <caption id="admin-fab-orders-caption" className="sr-only">
                  天博打板审单队列
                </caption>
                <thead className="sticky top-0 z-10 bg-[var(--surface-subtle)] text-[11px] text-[var(--ink-muted)]">
                  <tr>
                    <th scope="col" className="px-3.5 py-2.5 font-semibold border-b border-[var(--border-hairline)]">单号</th>
                    <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">账号</th>
                    <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">工程与规格</th>
                    <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">收货与备注</th>
                    <th scope="col" className="px-3 py-2.5 font-semibold border-b border-[var(--border-hairline)]">状态 / 物流</th>
                    <th scope="col" className="px-3.5 py-2.5 font-semibold border-b border-[var(--border-hairline)] text-right">审单操作</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredFabOrders.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="px-4 py-10 text-center text-[var(--ink-muted)]">
                        暂无打板订单
                      </td>
                    </tr>
                  ) : (
                    filteredFabOrders.map((ord) => (
                      <tr key={ord.order_id} className="hover:bg-[var(--surface-subtle)]/40 align-top">
                        <th scope="row" className="px-3.5 py-2.5 font-normal border-b border-[var(--border-hairline)] whitespace-nowrap">
                          <div className="font-mono-code font-semibold text-[var(--ink-primary)]">{ord.order_id}</div>
                          <div className="text-[10px] font-mono-code text-[var(--ink-muted)]">
                            {ord.created_at?.slice(0, 16).replace('T', ' ')}
                          </div>
                        </th>
                        <td className="px-3 py-2.5 border-b border-[var(--border-hairline)] font-mono-code text-[var(--ink-secondary)] whitespace-nowrap">
                          {ord.username}
                        </td>
                        <td className="px-3 py-2.5 border-b border-[var(--border-hairline)]">
                          <div className="font-semibold text-[var(--ink-primary)]">{ord.project_name}</div>
                          <div className="text-[11px] font-mono-code text-[var(--ink-muted)]">
                            {ord.layers}层 · {ord.width_mm}×{ord.height_mm}mm · {ord.thickness_mm}mm · {ord.copper_oz} · {ord.solder_mask} · {ord.surface_finish} × {ord.quantity}片
                          </div>
                          <div className="flex flex-wrap items-center gap-1.5 mt-1 text-[10px]">
                            <span
                              className={`px-1.5 py-0.5 rounded font-mono-code font-semibold ${
                                (ord.surcharge_cny ?? 0) > 0
                                  ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                                  : 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                              }`}
                            >
                              {(ord.surcharge_cny ?? 0) > 0 ? `超规差价 ¥${ord.surcharge_cny!.toFixed(2)}` : '免费 ¥0'}
                            </span>
                            {(ord.drc_violations > 0 || ord.drc_unconnected > 0) && (
                              <span className="px-1.5 py-0.5 rounded bg-rose-500/15 text-rose-600 dark:text-rose-400 font-mono-code">
                                DRC {ord.drc_violations}/{ord.drc_unconnected}
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="px-3 py-2.5 border-b border-[var(--border-hairline)] max-w-[240px]">
                          <div className="text-[var(--ink-primary)] font-medium">
                            {ord.shipping_contact} · <span className="font-mono-code">{ord.shipping_phone}</span>
                          </div>
                          <div className="text-[11px] text-[var(--ink-muted)] line-clamp-2">{ord.shipping_address}</div>
                          {ord.notes && (
                            <div className="text-[10px] text-[var(--brand-ink)] mt-0.5 truncate">备注: {ord.notes}</div>
                          )}
                        </td>
                        <td className="px-3 py-2.5 border-b border-[var(--border-hairline)] whitespace-nowrap space-y-1">
                          <div>
                            <span className={`px-2 py-0.5 rounded-full text-[11px] font-semibold ${FAB_STATUS_BADGE[ord.status] || ''}`}>
                              {ord.status_label}
                            </span>
                          </div>
                          {ord.tracking_number && (
                            <div className="text-[11px] font-mono-code text-[var(--ink-secondary)]">
                              物流: {ord.tracking_number}
                            </div>
                          )}
                          {ord.review_comment && (
                            <div className="text-[10px] text-[var(--ink-muted)] max-w-[160px] truncate" title={ord.review_comment}>
                              {ord.review_comment}
                            </div>
                          )}
                        </td>
                        <td className="px-3.5 py-2.5 border-b border-[var(--border-hairline)] text-right whitespace-nowrap">
                          <div className="inline-flex items-center gap-1">
                            {(ord.status === 'submitted' || ord.status === 'reviewing') && (
                              <>
                                <button
                                  type="button"
                                  onClick={() => void quickUpdateFabOrder(ord, 'in_production', '工程审单通过，已排产')}
                                  className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-sky-600 hover:bg-sky-700 text-white text-[11px] font-semibold cursor-pointer"
                                >
                                  <ClipboardCheck className="w-3 h-3" aria-hidden="true" />
                                  排产
                                </button>
                                <button
                                  type="button"
                                  onClick={() => openReviewModal(ord, 'rejected')}
                                  className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-rose-500/40 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10 text-[11px] cursor-pointer"
                                >
                                  <XCircle className="w-3 h-3" aria-hidden="true" />
                                  驳回
                                </button>
                              </>
                            )}
                            {ord.status === 'in_production' && (
                              <button
                                type="button"
                                onClick={() => openReviewModal(ord, 'shipped')}
                                className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-semibold cursor-pointer"
                              >
                                <Truck className="w-3 h-3" aria-hidden="true" />
                                发货
                              </button>
                            )}
                            {ord.status === 'shipped' && (
                              <button
                                type="button"
                                onClick={() => void quickUpdateFabOrder(ord, 'delivered', '客户已签收')}
                                className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 text-[11px] font-semibold cursor-pointer"
                              >
                                <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
                                签收
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => openReviewModal(ord)}
                              className="px-2 py-1 rounded-md border border-[var(--border-strong)] hover:border-[var(--brand-primary)] text-[11px] text-[var(--ink-secondary)] cursor-pointer"
                            >
                              编辑
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </section>
      )}

      {/* ==================================================================== */}
      {/* TAB 4: Daily Token Usage & Per-Request Prompt Logs                   */}
      {/* ==================================================================== */}
      {activeTab === 'usage_logs' && <AdminUsageLogsPanel onToast={onToast} />}
      {projectUser && <UserProjectUsageDialog key={projectUser} username={projectUser} onClose={() => setProjectUser('')} />}
      {passwordTarget && (
        <ResetUserPasswordDialog key={passwordTarget} username={passwordTarget} onClose={() => setPasswordTarget('')}
          onSaved={(username) => {
            setPasswordTarget((target) => target === username ? '' : target);
            onToast(`已重置「${username}」的密码`, 'success');
            onPasswordReset(username);
          }} />
      )}

      {/* Create User Modal */}
      <ModalDialog
        open={createOpen}
        onClose={() => { setCreateOpen(false); setCPassword(''); }}
        title="新建用户"
        maxWidthClass="w-[min(560px,calc(100vw-2rem))]"
        footer={
          <>
            <button
              type="button"
              onClick={() => setCreateOpen(false)}
              className="px-3.5 h-8 rounded-lg border border-[var(--border-strong)] text-xs font-medium text-[var(--ink-secondary)] cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              form="form-admin-create-user"
              disabled={creating}
              className="px-4 h-8 rounded-lg bg-[var(--brand-primary)] text-white text-xs font-semibold cursor-pointer disabled:opacity-60"
            >
              {creating ? '创建中...' : '创建'}
            </button>
          </>
        }
      >
        <form id="form-admin-create-user" onSubmit={handleCreateUser} className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
          <div className="space-y-1">
            <label htmlFor="au-c-user" className="block text-[11px] font-medium text-[var(--ink-muted)]">用户名 *</label>
            <input
              id="au-c-user"
              type="text"
              required
              autoComplete="username"
              value={cUsername}
              onChange={(e) => setCUsername(e.target.value)}
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="au-c-pw" className="block text-[11px] font-medium text-[var(--ink-muted)]">初始密码 *</label>
            <input
              id="au-c-pw"
              type="password"
              required
              minLength={6}
              autoComplete="new-password"
              value={cPassword}
              onChange={(e) => setCPassword(e.target.value)}
              placeholder="至少 6 位"
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="au-c-name" className="block text-[11px] font-medium text-[var(--ink-muted)]">昵称</label>
            <input
              id="au-c-name"
              type="text"
              value={cDisplayName}
              onChange={(e) => setCDisplayName(e.target.value)}
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="au-c-phone" className="block text-[11px] font-medium text-[var(--ink-muted)]">手机号</label>
            <input
              id="au-c-phone"
              type="tel"
              inputMode="tel"
              value={cPhone}
              onChange={(e) => setCPhone(e.target.value)}
              placeholder="可选"
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="au-c-plan" className="block text-[11px] font-medium text-[var(--ink-muted)]">订阅版本</label>
            <select
              id="au-c-plan"
              value={cPlan}
              onChange={(e) => setCPlan(e.target.value as PlanTier)}
              className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            >
              <option value="standard">标准版</option>
              <option value="pro">专业版</option>
            </select>
          </div>
          <div className="space-y-1">
            <label htmlFor="au-c-role" className="block text-[11px] font-medium text-[var(--ink-muted)]">角色</label>
            <select
              id="au-c-role"
              value={cRole}
              onChange={(e) => setCRole(e.target.value as 'user' | 'admin')}
              className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            >
              <option value="user">普通用户</option>
              <option value="admin">管理员</option>
            </select>
          </div>
          <div className="space-y-1">
            <label htmlFor="au-c-bonus" className="block text-[11px] font-medium text-[var(--ink-muted)]">额外配额（Token）</label>
            <input
              id="au-c-bonus"
              type="number"
              min="0"
              max={Number.MAX_SAFE_INTEGER - TOKEN_B}
              step="1"
              value={cBonus}
              onChange={(e) => setCBonus(e.target.value)}
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="au-c-wallet" className="block text-[11px] font-medium text-[var(--ink-muted)]">初始余额 (CNY)</label>
            <input
              id="au-c-wallet"
              type="number"
              min="0"
              step="10"
              value={cWallet}
              onChange={(e) => setCWallet(e.target.value)}
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
            />
          </div>
          {createError && <p role="alert" className="sm:col-span-2 text-[var(--status-err-ink)]">{createError}</p>}
        </form>
      </ModalDialog>

      {/* Edit User Modal */}
      <ModalDialog
        open={Boolean(editTarget)}
        onClose={() => setEditTarget(null)}
        title={`编辑用户 · ${editTarget?.username || ''}`}
        maxWidthClass="w-[min(580px,calc(100vw-2rem))]"
        footer={
          <>
            <button
              type="button"
              onClick={() => setEditTarget(null)}
              className="px-3.5 h-8 rounded-lg border border-[var(--border-strong)] text-xs font-medium text-[var(--ink-secondary)] cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              form="form-admin-edit-user"
              disabled={savingEdit}
              className="px-4 h-8 rounded-lg bg-[var(--brand-primary)] text-white text-xs font-semibold cursor-pointer disabled:opacity-60"
            >
              {savingEdit ? '保存中...' : '保存'}
            </button>
          </>
        }
      >
        <form id="form-admin-edit-user" onSubmit={handleSaveEditUser} className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
          <div className="space-y-1">
            <label htmlFor="au-e-name" className="block text-[11px] font-medium text-[var(--ink-muted)]">昵称</label>
            <input
              id="au-e-name"
              type="text"
              required
              value={eDisplayName}
              onChange={(e) => setEDisplayName(e.target.value)}
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="au-e-phone" className="block text-[11px] font-medium text-[var(--ink-muted)]">手机号</label>
            <input
              id="au-e-phone"
              type="tel"
              inputMode="tel"
              value={ePhone}
              onChange={(e) => setEPhone(e.target.value)}
              placeholder="留空清空绑定"
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="au-e-plan" className="block text-[11px] font-medium text-[var(--ink-muted)]">订阅版本</label>
            <select
              id="au-e-plan"
              value={ePlan}
              onChange={(e) => setEPlan(e.target.value as PlanTier)}
              className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            >
              <option value="standard">标准版</option>
              <option value="pro">专业版</option>
            </select>
          </div>
          <div className="space-y-1">
            <label htmlFor="au-e-role" className="block text-[11px] font-medium text-[var(--ink-muted)]">角色</label>
            <select
              id="au-e-role"
              disabled={editTarget?.username === 'admin'}
              value={eRole}
              onChange={(e) => setERole(e.target.value as 'user' | 'admin')}
              className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] disabled:opacity-60"
            >
              <option value="user">普通用户</option>
              <option value="admin">管理员</option>
            </select>
          </div>
          <div className="space-y-1">
            <label htmlFor="au-e-active" className="block text-[11px] font-medium text-[var(--ink-muted)]">状态</label>
            <select
              id="au-e-active"
              disabled={editTarget?.username === 'admin'}
              value={eActive ? '1' : '0'}
              onChange={(e) => setEActive(e.target.value === '1')}
              className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] disabled:opacity-60"
            >
              <option value="1">启用</option>
              <option value="0">停用</option>
            </select>
          </div>
          <div className="space-y-1">
            <label htmlFor="au-e-maxp" className="block text-[11px] font-medium text-[var(--ink-muted)]">最大工程数</label>
            <input
              id="au-e-maxp"
              type="number"
              min="1"
              max="9999"
              value={eMaxProjects}
              onChange={(e) => setEMaxProjects(e.target.value)}
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="au-e-bonus" className="block text-[11px] font-medium text-[var(--ink-muted)]">额外配额（Token）</label>
            <input
              id="au-e-bonus"
              type="number"
              min="0"
              max={Number.MAX_SAFE_INTEGER - (editTarget?.base_included_tokens ?? TOKEN_B)}
              step="1"
              value={eBonus}
              onChange={(e) => setEBonus(e.target.value)}
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="au-e-wallet" className="block text-[11px] font-medium text-[var(--ink-muted)]">追加余额 (CNY)</label>
            <input
              id="au-e-wallet"
              type="number"
              min="0"
              step="10"
              value={eWalletDelta}
              onChange={(e) => setEWalletDelta(e.target.value)}
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="au-e-note" className="block text-[11px] font-medium text-[var(--ink-muted)]">备注</label>
            <input
              id="au-e-note"
              type="text"
              value={eNote}
              onChange={(e) => setENote(e.target.value)}
              placeholder="可选"
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </div>
          {editError && <p role="alert" className="sm:col-span-2 text-[var(--status-err-ink)]">{editError}</p>}
        </form>
      </ModalDialog>

      {/* Token Quota Modal */}
      <ModalDialog
        open={Boolean(quotaTarget)}
        onClose={() => setQuotaTarget(null)}
        title={`Token 配额 · ${quotaTarget?.username || ''}`}
        maxWidthClass="w-[min(480px,calc(100vw-2rem))]"
        footer={
          <>
            <button
              type="button"
              onClick={() => setQuotaTarget(null)}
              className="px-3.5 h-8 rounded-lg border border-[var(--border-strong)] text-xs font-medium text-[var(--ink-secondary)] cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              form="form-admin-quota"
              disabled={savingQuota}
              className="px-4 h-8 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-semibold cursor-pointer disabled:opacity-60"
            >
              {savingQuota ? '提交中...' : '确认调整'}
            </button>
          </>
        }
      >
        <form id="form-admin-quota" onSubmit={handleSaveQuota} className="space-y-4 text-xs">
          <div className="grid grid-cols-3 gap-2 rounded-xl bg-[var(--surface-canvas)] border border-[var(--border-hairline)] p-3 font-mono-code">
            <div>
              <div className="text-[10px] text-[var(--ink-muted)] font-sans">当前总额</div>
              <div className="font-bold text-[var(--ink-primary)] mt-0.5">{quotaTarget?.included_tokens_display || '1.000B'}</div>
            </div>
            <div>
              <div className="text-[10px] text-[var(--ink-muted)] font-sans">额外配额</div>
              <div className="font-bold text-emerald-600 dark:text-emerald-400 mt-0.5">{quotaTarget?.bonus_tokens_display || '0'}</div>
            </div>
            <div>
              <div className="text-[10px] text-[var(--ink-muted)] font-sans">本周期已用</div>
              <div className="font-bold text-[var(--ink-secondary)] mt-0.5">{quotaTarget?.used_tokens_display || '0'}</div>
            </div>
          </div>

          <fieldset className="flex flex-wrap gap-x-4 gap-y-2">
            <legend className="mb-1.5 font-medium text-[var(--ink-muted)]">调整方式</legend>
            {([['total', '设定周期总额'], ['delta', '增减额外配额'], ['set', '设定额外配额']] as const).map(([mode, label]) => (
              <label key={mode} className="inline-flex items-center gap-1 cursor-pointer">
                <input type="radio" name="quota-mode" checked={qMode === mode} onChange={() => {
                  setQMode(mode);
                  setQUnit('Token');
                  const amounts = { total: quotaTarget?.included_tokens ?? TOKEN_B, set: quotaTarget?.bonus_tokens ?? 0, delta: 0 };
                  setQAmount(String(amounts[mode]));
                  setQuotaError('');
                }} />
                {label}
              </label>
            ))}
          </fieldset>

          <div className="flex flex-wrap gap-1.5">
            {[
              { label: '+100M', val: '100', unit: 'M' as const },
              { label: '+500M', val: '500', unit: 'M' as const },
              { label: '+1B', val: '1', unit: 'B' as const },
              { label: '+5B', val: '5', unit: 'B' as const },
              { label: '+10B', val: '10', unit: 'B' as const },
            ].map((p) => (
              <button
                key={p.label}
                type="button"
                onClick={() => {
                  setQAmount(p.val);
                  setQUnit(p.unit);
                }}
                className="px-2.5 py-1 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] hover:border-[var(--brand-primary)] font-mono-code text-[11px] cursor-pointer"
              >
                {qMode === 'delta' ? p.label : p.label.replace('+', '')}
              </button>
            ))}
          </div>

          <div className="grid grid-cols-3 gap-2">
            <div className="col-span-2 space-y-1">
              <label htmlFor="au-q-amt" className="block text-[11px] font-medium text-[var(--ink-muted)]">
                {qMode === 'delta' ? '增减数量（负数为扣减）' : qMode === 'total' ? '周期总额度' : '额外配额'}
              </label>
              <input
                id="au-q-amt"
                type="number"
                min={qMode === 'delta' ? undefined : 0}
                step={1 / quotaUnits[qUnit]}
                required
                value={qAmount}
                onChange={(e) => setQAmount(e.target.value)}
                className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="au-q-unit" className="block text-[11px] font-medium text-[var(--ink-muted)]">单位</label>
              <select
                id="au-q-unit"
                value={qUnit}
                onChange={(e) => {
                  const unit = e.target.value as typeof qUnit;
                  if (qAmount) setQAmount(String((Number(qAmount) * quotaUnits[qUnit]) / quotaUnits[unit]));
                  setQUnit(unit);
                }}
                className="w-full h-9 px-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
              >
                <option value="Token">Token（个）</option>
                <option value="M">M (百万)</option>
                <option value="B">B (十亿)</option>
              </select>
            </div>
          </div>

          <label className="flex items-center gap-2 text-[var(--ink-secondary)] cursor-pointer select-none">
            <input type="checkbox" checked={qResetUsage} onChange={(e) => setQResetUsage(e.target.checked)} />
            <span>同时重置本周期已用 Token</span>
          </label>
          <p className="text-[var(--ink-muted)]">额度用尽后，系统按该账号的超额计费设置处理。</p>

          <div className="space-y-1">
            <label htmlFor="au-q-note" className="block text-[11px] font-medium text-[var(--ink-muted)]">备注</label>
            <input
              id="au-q-note"
              type="text"
              value={qNote}
              onChange={(e) => setQNote(e.target.value)}
              placeholder="可选"
              className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </div>
          {quotaError && <p role="alert" className="text-[var(--status-err-ink)]">{quotaError}</p>}
        </form>
      </ModalDialog>

      {/* Tianbo Fab Order Review Modal */}
      <ModalDialog
        open={Boolean(reviewOrder)}
        onClose={() => setReviewOrder(null)}
        title={`打板审单 · ${reviewOrder?.order_id || ''}`}
        maxWidthClass="w-[min(520px,calc(100vw-2rem))]"
        footer={
          <>
            <button
              type="button"
              onClick={() => setReviewOrder(null)}
              className="px-3.5 h-8 rounded-lg border border-[var(--border-strong)] text-xs font-medium text-[var(--ink-secondary)] cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              form="form-admin-fab-review"
              disabled={savingOrder}
              className="px-4 h-8 rounded-lg bg-[var(--brand-primary)] text-white text-xs font-semibold cursor-pointer disabled:opacity-60"
            >
              {savingOrder ? '提交中...' : '保存状态'}
            </button>
          </>
        }
      >
        <form id="form-admin-fab-review" onSubmit={handleSubmitReviewOrder} className="space-y-3 text-xs">
          {reviewOrder && (
            <div className="rounded-xl bg-[var(--surface-canvas)] border border-[var(--border-hairline)] p-3 space-y-1">
              <div className="font-semibold text-[var(--ink-primary)]">
                {reviewOrder.project_name} · <span className="font-mono-code text-[var(--ink-muted)]">{reviewOrder.username}</span>
              </div>
              <div className="text-[11px] font-mono-code text-[var(--ink-secondary)]">
                {reviewOrder.layers}层 · {reviewOrder.width_mm}×{reviewOrder.height_mm}mm · {reviewOrder.thickness_mm}mm · {reviewOrder.surface_finish} × {reviewOrder.quantity}片
              </div>
              <div className="text-[11px] text-[var(--ink-muted)]">
                {reviewOrder.shipping_contact} ({reviewOrder.shipping_phone}) · {reviewOrder.shipping_address}
              </div>
            </div>
          )}

          <div className="space-y-1">
            <label htmlFor="af-status" className="block text-[11px] font-medium text-[var(--ink-muted)]">订单状态</label>
            <select
              id="af-status"
              value={rStatus}
              onChange={(e) => setRStatus(e.target.value)}
              className="w-full h-9 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            >
              <option value="submitted">已提交</option>
              <option value="reviewing">审单中</option>
              <option value="in_production">生产中</option>
              <option value="shipped">已发货</option>
              <option value="delivered">已签收</option>
              <option value="rejected">已驳回（自动退还额度）</option>
              <option value="cancelled">已取消</option>
            </select>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <label htmlFor="af-tracking" className="block text-[11px] font-medium text-[var(--ink-muted)]">物流单号</label>
              <input
                id="af-tracking"
                type="text"
                value={rTracking}
                onChange={(e) => setRTracking(e.target.value)}
                placeholder="如 SF168800001234"
                className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="af-erp" className="block text-[11px] font-medium text-[var(--ink-muted)]">板厂 ERP 单号</label>
              <input
                id="af-erp"
                type="text"
                value={rErpId}
                onChange={(e) => setRErpId(e.target.value)}
                placeholder="可选"
                className="w-full h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
              />
            </div>
          </div>

          <div className="space-y-1">
            <label htmlFor="af-comment" className="block text-[11px] font-medium text-[var(--ink-muted)]">审单备注 / 驳回原因</label>
            <textarea
              id="af-comment"
              rows={2}
              value={rComment}
              onChange={(e) => setRComment(e.target.value)}
              placeholder="可选"
              className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] resize-y"
            />
          </div>
        </form>
      </ModalDialog>
    </div>
  );
}
