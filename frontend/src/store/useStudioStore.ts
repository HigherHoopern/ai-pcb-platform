import { create } from 'zustand';
import {
  AuthUser,
  BillingOverview,
  CircuitBlock,
  CopilotMessage,
  EdaEngine,
  FullAuditResult,
  JlcEdaStatus,
  McuProfile,
  PlanTier,
  PreflightResponse,
  ProjectDetail,
  ProjectSummary,
  ProjectTemplate,
  StackupTemplate,
  TianboQuota,
  TieredModelItem,
} from '@/types/api';
import {
  apiFetch,
  clearStoredAuth,
  setOnUnauthorized,
  setStoredToken,
  startDesktopEdaBridge,
} from '@/lib/apiClient';
import {
  applyPaletteToDom,
  getInitialPalette,
  getPaletteMeta,
  PaletteId,
  subscribePaletteStorageSync,
} from '@/lib/themePalettes';

export type NavTabId =
  | 'dashboard'
  | 'spec'
  | 'pcb'
  | 'fab'
  | 'verify'
  | 'billing'
  | 'pipeline'
  | 'skills'
  | 'settings'
  | 'firmware';

export type ThemeMode = 'light' | 'dark';

export interface ToastMessage {
  id: string;
  text: string;
  tone: 'info' | 'success' | 'warn' | 'error';
}

export interface CrossProbeTarget {
  pin?: string;
  net?: string;
  ref?: string;
  macro?: string;
  source: 'pinout' | 'pcb' | 'firmware';
  ts: number;
}

interface StudioState {
  // Auth
  authStatus: 'checking' | 'authenticated' | 'unauthenticated';
  user: AuthUser | null;
  authError: string;

  // Theme & Layout
  palette: PaletteId;
  theme: ThemeMode;
  activeTab: NavTabId;
  sidebarCollapsed: boolean;
  mobileNavOpen: boolean;
  copilotOpen: boolean;
  commandPaletteOpen: boolean;
  newProjectModalOpen: boolean;
  changePwModalOpen: boolean;
  adminUsersModalOpen: boolean;

  // Cross-Probing (Pinout <-> PCB/Schematic)
  crossProbe: CrossProbeTarget | null;
  requestedPcbCanvasView: '2d_pcb' | '2d_sch' | '3d' | 'bom' | null;

  // Workspace Data
  projects: ProjectSummary[];
  activeProjectDir: string;
  activeDetail: ProjectDetail | null;
  loadingDetail: boolean;
  preflight: PreflightResponse | null;
  templates: ProjectTemplate[];
  mcus: McuProfile[];
  circuitBlocks: CircuitBlock[];
  activeBlocks: string[];
  latestAudit: FullAuditResult | null;
  copilotHistory: CopilotMessage[];
  copilotDraft: string;

  // TurboPCB Commercial, Model Tiering, 1~6L Stackup, JLCEDA/KiCad Dual Engine & Tianbo Fab State
  edaEngine: EdaEngine;
  switchingEdaEngine: boolean;
  billingOverview: BillingOverview | null;
  modelsCatalog: TieredModelItem[];
  selectedModelId: string;
  stackupTemplates: StackupTemplate[];
  jlcEdaStatus: JlcEdaStatus | null;
  tianboQuota: TianboQuota | null;

  // Toasts
  toasts: ToastMessage[];

  // Actions
  initAuth: () => Promise<void>;
  login: (username: string, password: string) => Promise<boolean>;
  register: (username: string, password: string, displayName: string, planTier: PlanTier) => Promise<boolean>;
  logout: () => Promise<void>;
  bootstrapWorkspace: () => Promise<void>;
  refreshTurboPcbStatus: () => Promise<void>;
  setEdaEngine: (engine: EdaEngine) => Promise<boolean>;
  selectActiveModel: (modelId: string) => Promise<boolean>;
  refreshProjects: () => Promise<void>;
  selectProject: (projectDir: string) => Promise<void>;
  refreshActiveDetail: () => Promise<void>;
  runQuickAudit: () => Promise<void>;
  loadCopilotHistory: () => Promise<void>;

  setPalette: (palette: PaletteId) => void;
  setTheme: (mode: ThemeMode) => void;
  toggleTheme: () => void;
  setActiveTab: (tab: NavTabId) => void;
  setSidebarCollapsed: (v: boolean) => void;
  setMobileNavOpen: (v: boolean) => void;
  setCopilotOpen: (v: boolean) => void;
  setCommandPaletteOpen: (v: boolean) => void;
  setNewProjectModalOpen: (v: boolean) => void;
  setChangePwModalOpen: (v: boolean) => void;
  setAdminUsersModalOpen: (v: boolean) => void;
  setCopilotDraft: (text: string) => void;
  setCopilotHistory: (msgs: CopilotMessage[]) => void;
  setActiveDetail: (detail: ProjectDetail | null) => void;
  setLatestAudit: (audit: FullAuditResult | null) => void;

  // Cross-Probe Navigation
  triggerCrossProbe: (target: Omit<CrossProbeTarget, 'ts'>, navigateTo?: NavTabId) => void;
  clearCrossProbe: () => void;
  requestPcbCanvasView: (view: '2d_pcb' | '2d_sch' | '3d' | 'bom' | null) => void;

  // Notifications
  pushToast: (text: string, tone?: ToastMessage['tone']) => void;
  dismissToast: (id: string) => void;
}

const initialPalette = getInitialPalette();
const initialTheme: ThemeMode = getPaletteMeta(initialPalette).polarity;

function normalizeCopilotHistory(raw: unknown, targetModule: 'pcb' | 'firmware' = 'pcb'): CopilotMessage[] {
  if (Array.isArray(raw)) {
    return raw.filter((item): item is CopilotMessage => Boolean(item && typeof item === 'object'));
  }
  if (raw && typeof raw === 'object') {
    const rec = raw as Record<string, unknown>;
    const bucket = rec[targetModule];
    if (Array.isArray(bucket)) {
      return bucket.filter((item): item is CopilotMessage => Boolean(item && typeof item === 'object'));
    }
  }
  return [];
}

export const useStudioStore = create<StudioState>((set, get) => {
  subscribePaletteStorageSync((syncedPalette) => {
    set({ palette: syncedPalette, theme: getPaletteMeta(syncedPalette).polarity });
  });

  setOnUnauthorized(() => {
    clearStoredAuth();
    set({
      authStatus: 'unauthenticated',
      user: null,
      authError: '登录会话已失效，请重新登录',
      projects: [],
      activeDetail: null,
      edaEngine: 'jlc',
    switchingEdaEngine: false,
    billingOverview: null,
      jlcEdaStatus: null,
      tianboQuota: null,
    });
  });

  return {
    authStatus: 'checking',
    user: null,
    authError: '',

    palette: initialPalette,
    theme: initialTheme,
    activeTab: 'dashboard',
    sidebarCollapsed: false,
    mobileNavOpen: false,
    copilotOpen: typeof window === 'undefined' ? true : window.innerWidth >= 1024,
    commandPaletteOpen: false,
    newProjectModalOpen: false,
    changePwModalOpen: false,
    adminUsersModalOpen: false,

    crossProbe: null,

    projects: [],
    activeProjectDir: '',
    activeDetail: null,
    loadingDetail: false,
    preflight: null,
    templates: [],
    mcus: [],
    circuitBlocks: [],
    activeBlocks: [],
    latestAudit: null,
    copilotHistory: [],
    copilotDraft: '',
    requestedPcbCanvasView: null,

    edaEngine: 'jlc',
    switchingEdaEngine: false,
    billingOverview: null,
    modelsCatalog: [],
    selectedModelId: 'deepseek-chat',
    stackupTemplates: [],
    jlcEdaStatus: null,
    tianboQuota: null,

    toasts: [],

    initAuth: async () => {
      try {
        const res = await apiFetch<{ authenticated: boolean; user?: AuthUser }>('/api/auth/me', {
          skipAuthRedirect: true,
        });
        if (res.authenticated && res.user) {
          set({ authStatus: 'authenticated', user: res.user, authError: '' });
          startDesktopEdaBridge(() => void get().refreshTurboPcbStatus());
          await get().bootstrapWorkspace();
          return;
        }
      } catch {
        // Not logged in
      }
      set({ authStatus: 'unauthenticated', user: null });
    },

    login: async (username: string, password: string) => {
      set({ authError: '' });
      try {
        const res = await apiFetch<{ success: boolean; token?: string; user?: AuthUser; error?: string }>(
          '/api/auth/login',
          {
            method: 'POST',
            skipAuthRedirect: true,
            body: JSON.stringify({ username, password }),
          },
        );
        if (res.success && res.token && res.user) {
          setStoredToken(res.token);
          set({ authStatus: 'authenticated', user: res.user, authError: '' });
          startDesktopEdaBridge(() => void get().refreshTurboPcbStatus());
          get().pushToast(`欢迎回到 Vulcan Studio，${res.user.display_name || res.user.username}`, 'success');
          await get().bootstrapWorkspace();
          return true;
        }
        set({ authError: res.error || '用户名或密码错误' });
        return false;
      } catch (e) {
        set({ authError: e instanceof Error ? e.message : '登录请求失败' });
        return false;
      }
    },

    register: async (username: string, password: string, displayName: string, planTier: PlanTier) => {
      set({ authError: '' });
      try {
        const res = await apiFetch<{
          success: boolean;
          token?: string;
          user?: AuthUser;
          message?: string;
          error?: string;
        }>('/api/auth/register', {
          method: 'POST',
          skipAuthRedirect: true,
          body: JSON.stringify({
            username,
            password,
            display_name: displayName || username,
            plan_tier: planTier,
          }),
        });
        if (res.success && res.token && res.user) {
          setStoredToken(res.token);
          set({ authStatus: 'authenticated', user: res.user, authError: '' });
          startDesktopEdaBridge(() => void get().refreshTurboPcbStatus());
          get().pushToast(res.message || '注册并开通 Vulcan Studio 订阅成功', 'success');
          await get().bootstrapWorkspace();
          return true;
        }
        set({ authError: res.error || '注册失败' });
        return false;
      } catch (e) {
        set({ authError: e instanceof Error ? e.message : '注册请求失败' });
        return false;
      }
    },

    logout: async () => {
      try {
        await apiFetch('/api/auth/logout', { method: 'POST', skipAuthRedirect: true });
      } catch {
        // Ignore
      }
      clearStoredAuth();
      set({
        authStatus: 'unauthenticated',
        user: null,
        projects: [],
        activeProjectDir: '',
        activeDetail: null,
        latestAudit: null,
        copilotHistory: [],
        edaEngine: 'jlc',
    switchingEdaEngine: false,
    billingOverview: null,
        jlcEdaStatus: null,
        tianboQuota: null,
      });
    },

    refreshTurboPcbStatus: async () => {
      const [billRes, stackRes, edaRes, fabRes] = await Promise.allSettled([
        apiFetch<BillingOverview>('/api/billing/overview?limit=25'),
        apiFetch<{ templates?: StackupTemplate[] }>('/api/stackup/templates'),
        apiFetch<JlcEdaStatus>('/api/eda/jlc/status'),
        apiFetch<{ quota?: TianboQuota }>('/api/tianbo/quota'),
      ]);

      if (billRes.status === 'fulfilled') {
        const sub = billRes.value.subscription;
        set((s) => ({
          billingOverview: billRes.value,
          tianboQuota: billRes.value.tianbo_quota || s.tianboQuota,
          user: s.user
            ? {
                ...s.user,
                plan_tier: sub.plan_tier,
                plan_name: sub.plan_name,
                used_tokens_cycle: sub.used_tokens_cycle,
                included_tokens: sub.included_tokens,
                bonus_tokens: sub.bonus_tokens,
                bonus_tokens_display: sub.bonus_tokens_display,
                wallet_balance_cny: sub.wallet_balance_cny,
              }
            : s.user,
        }));
      }
      if (stackRes.status === 'fulfilled') {
        set({ stackupTemplates: stackRes.value.templates || [] });
      }
      if (edaRes.status === 'fulfilled') {
        set({ jlcEdaStatus: edaRes.value });
      }
      if (fabRes.status === 'fulfilled' && fabRes.value.quota) {
        const q = fabRes.value.quota;
        set((s) => ({
          tianboQuota: q,
          user: s.user
            ? { ...s.user, tianbo_free_fab_remaining: q.remaining_count, tianbo_free_fab_limit: q.monthly_limit }
            : s.user,
        }));
      }
    },

    setEdaEngine: async (engine: EdaEngine) => {
      const pdir = get().activeProjectDir;
      const nextEngine: EdaEngine = engine === 'kicad' ? 'kicad' : 'jlc';
      if (!pdir) {
        set({ edaEngine: nextEngine });
        get().pushToast(
          nextEngine === 'kicad' ? '已切换默认引擎为 KiCad 10' : '已切换默认引擎为嘉立创 EDA 专业版',
          'info',
        );
        return true;
      }
      set({ switchingEdaEngine: true });
      try {
        const res = await apiFetch<{
          success?: boolean;
          eda_engine?: EdaEngine;
          detail?: ProjectDetail;
          message?: string;
          error?: string;
        }>('/api/eda/engine', {
          method: 'POST',
          body: JSON.stringify({ project_dir: pdir, eda_engine: nextEngine }),
        });
        if (res.success) {
          const eff: EdaEngine = res.eda_engine === 'kicad' ? 'kicad' : 'jlc';
          set({
            edaEngine: eff,
            switchingEdaEngine: false,
            ...(res.detail ? { activeDetail: res.detail } : {}),
          });
          get().pushToast(
            res.message || (eff === 'kicad' ? '已切换为 KiCad 10 引擎' : '已切换为嘉立创 EDA 专业版引擎'),
            'success',
          );
          if (!res.detail) void get().refreshActiveDetail();
          return true;
        }
        set({ switchingEdaEngine: false });
        get().pushToast(res.error || '切换 EDA 引擎失败', 'error');
        return false;
      } catch (e) {
        set({ switchingEdaEngine: false });
        get().pushToast(e instanceof Error ? e.message : '切换 EDA 引擎失败', 'error');
        return false;
      }
    },

    selectActiveModel: async (modelId: string) => {
      try {
        const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/models/select', {
          method: 'POST',
          body: JSON.stringify({ model_id: modelId }),
        });
        if (res.success) {
          set({ selectedModelId: modelId });
          get().pushToast(res.message || `已切换模型为 ${modelId}`, 'success');
          void get().refreshTurboPcbStatus();
          return true;
        }
        get().pushToast(res.error || '切换模型失败', 'error');
        return false;
      } catch (e) {
        get().pushToast(e instanceof Error ? e.message : '当前套餐无权切换该模型', 'warn');
        return false;
      }
    },

    bootstrapWorkspace: async () => {
      const [projRes, preRes, tplRes, blkRes] = await Promise.allSettled([
        apiFetch<{ active_project_dir?: string; projects?: ProjectSummary[] }>('/api/projects'),
        apiFetch<PreflightResponse>('/api/preflight'),
        apiFetch<{ templates?: ProjectTemplate[]; mcus?: McuProfile[] }>('/api/templates'),
        apiFetch<{ blocks?: CircuitBlock[]; active_blocks?: string[] }>('/api/hardware/circuit_blocks'),
      ]);

      if (preRes.status === 'fulfilled') set({ preflight: preRes.value });
      if (tplRes.status === 'fulfilled') {
        set({
          templates: tplRes.value.templates || [],
          mcus: tplRes.value.mcus || [],
        });
      }
      if (blkRes.status === 'fulfilled') {
        set({
          circuitBlocks: blkRes.value.blocks || [],
          activeBlocks: blkRes.value.active_blocks || [],
        });
      }

      void get().refreshTurboPcbStatus();

      if (projRes.status === 'fulfilled') {
        const list = projRes.value.projects || [];
        const act = projRes.value.active_project_dir || (list[0]?.project_dir ?? '');
        set({ projects: list, activeProjectDir: act });
        if (act) {
          await get().refreshActiveDetail();
          void get().loadCopilotHistory();
          void get().runQuickAudit();
        }
      }
    },

    refreshProjects: async () => {
      try {
        const res = await apiFetch<{ active_project_dir?: string; projects?: ProjectSummary[] }>('/api/projects');
        const list = res.projects || [];
        const act = res.active_project_dir || get().activeProjectDir || (list[0]?.project_dir ?? '');
        set({ projects: list, activeProjectDir: act });
      } catch (e) {
        get().pushToast(e instanceof Error ? e.message : '加载工程列表失败', 'error');
      }
    },

    selectProject: async (projectDir: string) => {
      if (!projectDir) return;
      set({ loadingDetail: true });
      try {
        const res = await apiFetch<{ success?: boolean; detail?: ProjectDetail }>('/api/projects/select', {
          method: 'POST',
          body: JSON.stringify({ project_dir: projectDir }),
        });
        const syncedEngine: EdaEngine =
          (res.detail?.hardware?.eda_engine || res.detail?.spec?.eda_engine) === 'kicad' ? 'kicad' : 'jlc';
        set({
          activeProjectDir: projectDir,
          activeDetail: res.detail || null,
          edaEngine: syncedEngine,
          latestAudit: null,
          copilotHistory: [],
          loadingDetail: false,
          crossProbe: null,
        });
        if (!res.detail) {
          await get().refreshActiveDetail();
        }
        await get().refreshProjects();
        void get().loadCopilotHistory();
        void get().runQuickAudit();
      } catch (e) {
        set({ loadingDetail: false });
        get().pushToast(e instanceof Error ? e.message : '切换工程失败', 'error');
      }
    },

    refreshActiveDetail: async () => {
      const pdir = get().activeProjectDir;
      if (!pdir) return;
      set({ loadingDetail: true });
      try {
        const res = await apiFetch<{ success?: boolean; detail?: ProjectDetail }>(
          `/api/projects/detail?project_dir=${encodeURIComponent(pdir)}`,
        );
        if (get().activeProjectDir !== pdir) return;
        if (res.detail) {
          const syncedEngine: EdaEngine =
            (res.detail.hardware?.eda_engine || res.detail.spec?.eda_engine) === 'kicad' ? 'kicad' : 'jlc';
          set({ activeDetail: res.detail, edaEngine: syncedEngine, loadingDetail: false });
        } else {
          set({ loadingDetail: false });
        }
      } catch (e) {
        if (get().activeProjectDir === pdir) set({ loadingDetail: false });
        get().pushToast(e instanceof Error ? e.message : '读取工程详情失败', 'error');
      }
    },

    runQuickAudit: async () => {
      const pdir = get().activeProjectDir;
      if (!pdir) return;
      try {
        const res = await apiFetch<{ success?: boolean; audit?: FullAuditResult }>('/api/verify/full_audit', {
          method: 'POST',
          body: JSON.stringify({ project_dir: pdir }),
        });
        if (res.audit && get().activeProjectDir === pdir) set({ latestAudit: res.audit });
      } catch {
        // Silent background refresh
      }
    },

    loadCopilotHistory: async () => {
      const pdir = get().activeProjectDir;
      if (!pdir) return;
      const targetMod: 'pcb' | 'firmware' = get().activeTab === 'firmware' ? 'firmware' : 'pcb';
      try {
        const res = await apiFetch<{ history?: unknown }>(
          `/api/copilot/history?project_dir=${encodeURIComponent(pdir)}&module=${targetMod}`,
        );
        if (get().activeProjectDir === pdir) {
          const curMod: 'pcb' | 'firmware' = get().activeTab === 'firmware' ? 'firmware' : 'pcb';
          set({ copilotHistory: normalizeCopilotHistory(res.history, curMod) });
        }
      } catch {
        if (get().activeProjectDir === pdir) set({ copilotHistory: [] });
      }
    },

    setPalette: (palette) => {
      const polarity = applyPaletteToDom(palette);
      set({ palette, theme: polarity });
    },

    setTheme: (mode) => {
      const nextPalette: PaletteId = mode === 'dark' ? 'dark-tech' : 'light-business';
      const polarity = applyPaletteToDom(nextPalette);
      set({ palette: nextPalette, theme: polarity });
    },

    toggleTheme: () => {
      const nextPalette: PaletteId = get().theme === 'dark' ? 'light-business' : 'dark-tech';
      const polarity = applyPaletteToDom(nextPalette);
      set({ palette: nextPalette, theme: polarity });
    },

    setActiveTab: (tab) => {
      const prevIsFw = get().activeTab === 'firmware';
      const nextIsFw = tab === 'firmware';
      set({ activeTab: tab, mobileNavOpen: false });
      if (prevIsFw !== nextIsFw) {
        void get().loadCopilotHistory();
      }
    },
    setSidebarCollapsed: (v) => set({ sidebarCollapsed: v }),
    setMobileNavOpen: (v) => set({ mobileNavOpen: v }),
    setCopilotOpen: (v) => set({ copilotOpen: v }),
    setCommandPaletteOpen: (v) => set({ commandPaletteOpen: v }),
    setNewProjectModalOpen: (v) => set({ newProjectModalOpen: v }),
    setChangePwModalOpen: (v) => set({ changePwModalOpen: v }),
    setAdminUsersModalOpen: (v) => set({ adminUsersModalOpen: v }),
    setCopilotDraft: (text) => set({ copilotDraft: text }),
    setCopilotHistory: (msgs) =>
      set({
        copilotHistory: normalizeCopilotHistory(msgs, get().activeTab === 'firmware' ? 'firmware' : 'pcb'),
      }),
    setActiveDetail: (detail) =>
      set((s) => ({
        activeDetail: detail,
        edaEngine: detail
          ? (detail.hardware?.eda_engine || detail.spec?.eda_engine) === 'kicad'
            ? 'kicad'
            : 'jlc'
          : s.edaEngine,
      })),
    setLatestAudit: (audit) => set({ latestAudit: audit }),

    triggerCrossProbe: (target, navigateTo) => {
      set({
        crossProbe: { ...target, ts: Date.now() },
        ...(navigateTo ? { activeTab: navigateTo } : {}),
      });
    },
    clearCrossProbe: () => set({ crossProbe: null }),
    requestPcbCanvasView: (view) => set({ requestedPcbCanvasView: view }),

    pushToast: (text, tone = 'info') => {
      const id = `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
      set((s) => ({ toasts: [...s.toasts.slice(-4), { id, text, tone }] }));
      window.setTimeout(() => {
        set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) }));
      }, 4200);
    },

    dismissToast: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
  };
});
