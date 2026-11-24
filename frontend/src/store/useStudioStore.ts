import { create } from 'zustand';
import {
  AuthUser,
  CircuitBlock,
  CopilotMessage,
  FullAuditResult,
  McuProfile,
  PreflightResponse,
  ProjectDetail,
  ProjectSummary,
  ProjectTemplate,
} from '@/types/api';
import { apiFetch, clearStoredAuth, setOnUnauthorized, setStoredToken } from '@/lib/apiClient';

export type NavTabId =
  | 'dashboard'
  | 'spec'
  | 'pcb'
  | 'firmware'
  | 'verify'
  | 'pipeline'
  | 'skills'
  | 'settings';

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
  theme: ThemeMode;
  activeTab: NavTabId;
  sidebarCollapsed: boolean;
  mobileNavOpen: boolean;
  copilotOpen: boolean;
  commandPaletteOpen: boolean;
  newProjectModalOpen: boolean;
  changePwModalOpen: boolean;
  adminUsersModalOpen: boolean;

  // Cross-Probing (Pinout <-> PCB/Schematic <-> C99 Firmware)
  crossProbe: CrossProbeTarget | null;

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

  // Toasts
  toasts: ToastMessage[];

  // Actions
  initAuth: () => Promise<void>;
  login: (username: string, password: string) => Promise<boolean>;
  logout: () => Promise<void>;
  bootstrapWorkspace: () => Promise<void>;
  refreshProjects: () => Promise<void>;
  selectProject: (projectDir: string) => Promise<void>;
  refreshActiveDetail: () => Promise<void>;
  runQuickAudit: () => Promise<void>;
  loadCopilotHistory: () => Promise<void>;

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

  // Notifications
  pushToast: (text: string, tone?: ToastMessage['tone']) => void;
  dismissToast: (id: string) => void;
}

function applyThemeToDom(mode: ThemeMode) {
  localStorage.setItem('vulcan_theme', mode);
  document.documentElement.setAttribute('data-theme', mode);
  document.documentElement.style.colorScheme = mode;
  if (mode === 'dark') document.documentElement.classList.add('dark');
  else document.documentElement.classList.remove('dark');
}

function normalizeCopilotHistory(raw: unknown): CopilotMessage[] {
  if (Array.isArray(raw)) {
    return raw.filter((item): item is CopilotMessage => Boolean(item && typeof item === 'object'));
  }
  if (raw && typeof raw === 'object') {
    const out: CopilotMessage[] = [];
    for (const val of Object.values(raw as Record<string, unknown>)) {
      if (Array.isArray(val)) {
        val.forEach((item) => {
          if (item && typeof item === 'object') out.push(item as CopilotMessage);
        });
      }
    }
    return out;
  }
  return [];
}

function getInitialTheme(): ThemeMode {
  const saved = localStorage.getItem('vulcan_theme');
  if (saved === 'dark' || saved === 'light') return saved;
  return 'light';
}

export const useStudioStore = create<StudioState>((set, get) => {
  setOnUnauthorized(() => {
    clearStoredAuth();
    set({
      authStatus: 'unauthenticated',
      user: null,
      authError: '登录会话已失效，请重新登录',
      projects: [],
      activeDetail: null,
    });
  });

  return {
    authStatus: 'checking',
    user: null,
    authError: '',

    theme: getInitialTheme(),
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

    toasts: [],

    initAuth: async () => {
      try {
        const res = await apiFetch<{ authenticated: boolean; user?: AuthUser }>('/api/auth/me', {
          skipAuthRedirect: true,
        });
        if (res.authenticated && res.user) {
          set({ authStatus: 'authenticated', user: res.user, authError: '' });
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
          get().pushToast(`欢迎回来，${res.user.display_name || res.user.username}`, 'success');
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
      });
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
        set({
          activeProjectDir: projectDir,
          activeDetail: res.detail || null,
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
          set({ activeDetail: res.detail, loadingDetail: false });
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
      try {
        const res = await apiFetch<{ history?: unknown }>(
          `/api/copilot/history?project_dir=${encodeURIComponent(pdir)}`,
        );
        if (get().activeProjectDir === pdir) {
          set({ copilotHistory: normalizeCopilotHistory(res.history) });
        }
      } catch {
        if (get().activeProjectDir === pdir) set({ copilotHistory: [] });
      }
    },

    setTheme: (mode) => {
      applyThemeToDom(mode);
      set({ theme: mode });
    },

    toggleTheme: () => {
      const next: ThemeMode = get().theme === 'dark' ? 'light' : 'dark';
      applyThemeToDom(next);
      set({ theme: next });
    },

    setActiveTab: (tab) => set({ activeTab: tab, mobileNavOpen: false }),
    setSidebarCollapsed: (v) => set({ sidebarCollapsed: v }),
    setMobileNavOpen: (v) => set({ mobileNavOpen: v }),
    setCopilotOpen: (v) => set({ copilotOpen: v }),
    setCommandPaletteOpen: (v) => set({ commandPaletteOpen: v }),
    setNewProjectModalOpen: (v) => set({ newProjectModalOpen: v }),
    setChangePwModalOpen: (v) => set({ changePwModalOpen: v }),
    setAdminUsersModalOpen: (v) => set({ adminUsersModalOpen: v }),
    setCopilotDraft: (text) => set({ copilotDraft: text }),
    setCopilotHistory: (msgs) => set({ copilotHistory: normalizeCopilotHistory(msgs) }),
    setActiveDetail: (detail) => set({ activeDetail: detail }),
    setLatestAudit: (audit) => set({ latestAudit: audit }),

    triggerCrossProbe: (target, navigateTo) => {
      set({
        crossProbe: { ...target, ts: Date.now() },
        ...(navigateTo ? { activeTab: navigateTo } : {}),
      });
    },
    clearCrossProbe: () => set({ crossProbe: null }),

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
