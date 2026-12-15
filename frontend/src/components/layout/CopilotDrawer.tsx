import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Sparkles,
  Send,
  Square,
  Pause,
  Play,
  Trash2,
  X,
  RotateCcw,
  Loader2,
  Maximize2,
  Minimize2,
  Terminal,
  ChevronDown,
  ChevronRight,
  Zap,
  Clock,
  MessageSquarePlus,
  History,
  Check,
  Wand2,
  BookMarked,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch, apiStreamFetch } from '@/lib/apiClient';
import {
  CopilotApprovalProposal,
  CopilotMessage,
  CopilotSessionSummary,
  CopilotTokenUsage,
  CopilotToolTraceItem,
  ProjectDetail,
} from '@/types/api';
import { MarkdownMessage } from '@/components/ui/MarkdownMessage';
import { AgentTracePanel } from '@/components/ui/AgentTracePanel';
import { DesignApprovalCard } from '@/components/ui/DesignApprovalCard';
import { EdaEngineToggle } from '@/components/ui/EdaEngineToggle';
import { ModalDialog } from '@/components/ui/ModalDialog';

const QUICK_PROMPTS = [
  '读取目录参考资料，核对当前工程主控与封装',
  '参考目录资料并按企业设计规范规划 4 层板硬件方案',
  '当前有哪些未连接网络或 DRC 告警？给出排查建议',
];

const FIRMWARE_QUICK_PROMPTS = [
  '基于当前已确认硬件与 bsp_pinout.h，设计完整嵌入式 C99 外设驱动与主程序并编译验真',
  '检查并补齐所有硬件引脚的 C 语言驱动覆盖率至 100%，消解全部 GCC 编译告警',
  '检测本机 SWD 调试探针状态，准备 pyOCD 烧录与在线调试',
];

interface PendingLessonCandidate {
  candidate_id: string;
  action: 'create' | 'merge';
  target_lesson_id?: string;
  target_lesson_title?: string;
  domain?: string;
  severity?: string;
  title: string;
  scope_note?: string;
  rule_summary?: string;
  applies_to?: string[];
}

type RunState = 'running' | 'pausing' | 'paused' | 'resuming' | 'stopping';
interface RunInfo { run_id: string; state: RunState; module: 'pcb' | 'firmware' }

interface StreamEvent {
  run_id?: string;
  state?: RunState;
  module?: 'pcb' | 'firmware';
  type:
    | 'control_error'
    | 'run_state'
    | 'stopped'
    | 'phase'
    | 'actions'
    | 'tool_start'
    | 'tool_end'
    | 'cli_log'
    | 'approval_required'
    | 'eco_optimized'
    | 'delta'
    | 'done'
    | 'error';
  label?: string;
  content?: string;
  line?: string;
  call_id?: string;
  tool?: string;
  ok?: boolean;
  summary?: string;
  detail?: string | ProjectDetail;
  output?: string;
  thread_id?: string;
  proposal?: CopilotApprovalProposal;
  pending_lessons?: PendingLessonCandidate[];
  preamble?: string;
  actions_taken?: string[];
  tool_trace?: CopilotToolTraceItem[];
  cli_log?: string;
  token_usage?: CopilotTokenUsage;
  reply?: string;
  history?: CopilotMessage[];
  changed_files?: string[];
  snapshot_id?: string;
  diff_text?: string;
  error?: string;
  error_code?: string;
  status_code?: number;
}

function formatCompactTokens(tokens?: number): string {
  const t = Number(tokens || 0);
  if (!Number.isFinite(t) || t <= 0) return '0';
  if (t >= 1_000_000) return `${(t / 1_000_000).toFixed(2)}M`;
  if (t >= 1_000) return `${(t / 1_000).toFixed(1)}K`;
  return String(Math.round(t));
}

function getCliLogLineClass(line: string): string {
  const stripped = line.replace(/^\[\d{2}:\d{2}:\d{2}\]\s*/, '');
  if (stripped.startsWith('$ ')) return 'text-sky-300 font-medium';
  if (stripped.startsWith('✓ ') || stripped.startsWith('[完成]')) return 'text-emerald-400';
  if (stripped.startsWith('[超时暂存]')) return 'text-amber-400 font-medium';
  if (stripped.startsWith('✗ ') || stripped.startsWith('[stderr]')) return 'text-rose-400';
  if (stripped.startsWith('[思考]')) return 'text-amber-300';
  if (stripped.startsWith('[agy]') || stripped.startsWith('[codex]') || stripped.startsWith('[claude]')) {
    return 'text-indigo-300 font-medium';
  }
  if (stripped.startsWith('  │') || stripped.startsWith('│')) return 'text-slate-400';
  if (stripped.startsWith('[read]') || stripped.startsWith('[write]') || stripped.startsWith('[edit]')) {
    return 'text-cyan-300';
  }
  return 'text-slate-200';
}

interface PendingApprovalState {
  threadId: string;
  proposal: CopilotApprovalProposal;
  preamble?: string;
  toolTrace?: CopilotToolTraceItem[];
}

function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
}

const STORAGE_EXPANDED_KEY = 'virgil_drawer_expanded';
const STORAGE_WIDTH_KEY = 'virgil_drawer_width';
const DEFAULT_DRAWER_WIDTH = 420;
const MIN_DRAWER_WIDTH = 340;

function readInitialExpanded(): boolean {
  try {
    return localStorage.getItem(STORAGE_EXPANDED_KEY) === '1';
  } catch {
    return false;
  }
}

function readInitialWidth(): number {
  try {
    const raw = Number(localStorage.getItem(STORAGE_WIDTH_KEY));
    if (Number.isFinite(raw) && raw >= MIN_DRAWER_WIDTH && raw <= 1100) {
      return raw;
    }
  } catch {
    // ignore
  }
  return DEFAULT_DRAWER_WIDTH;
}

export function CopilotDrawer() {
  const open = useStudioStore((s) => s.copilotOpen);
  const setOpen = useStudioStore((s) => s.setCopilotOpen);
  const user = useStudioStore((s) => s.user);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const activeDetail = useStudioStore((s) => s.activeDetail);
  const activeTab = useStudioStore((s) => s.activeTab);
  const activeModule: 'pcb' | 'firmware' = activeTab === 'firmware' ? 'firmware' : 'pcb';
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const requestPcbCanvasView = useStudioStore((s) => s.requestPcbCanvasView);
  const history = useStudioStore((s) => s.copilotHistory);
  const setHistory = useStudioStore((s) => s.setCopilotHistory);
  const draft = useStudioStore((s) => s.copilotDraft);
  const setDraft = useStudioStore((s) => s.setCopilotDraft);
  const setActiveDetail = useStudioStore((s) => s.setActiveDetail);
  const refreshActiveDetail = useStudioStore((s) => s.refreshActiveDetail);
  const refreshTurboPcbStatus = useStudioStore((s) => s.refreshTurboPcbStatus);
  const edaEngine = useStudioStore((s) => s.edaEngine);
  const pushToast = useStudioStore((s) => s.pushToast);

  type Edition = 'standard' | 'pro' | 'custom';
  const planEdition = user?.plan_tier === 'pro' ? 'pro' : 'standard';
  const [preferredEdition, setPreferredEdition] = useState(() => {
    try { return localStorage.getItem('turbopcb-virgil-mode') || 'default'; }
    catch { return 'default'; }
  });
  const virgilMode: Edition = preferredEdition === 'custom' || preferredEdition === 'standard'
    ? preferredEdition : planEdition;
  const toggleVirgilMode = (next: Edition) => {
    setPreferredEdition(next);
    try { localStorage.setItem('turbopcb-virgil-mode', next); } catch { /* storage unavailable */ }
  };
  const [expanded, setExpanded] = useState<boolean>(readInitialExpanded);
  const [drawerWidth, setDrawerWidth] = useState<number>(readInitialWidth);
  const [resizing, setResizing] = useState(false);
  const [isDesktop, setIsDesktop] = useState<boolean>(() =>
    typeof window !== 'undefined' ? window.innerWidth >= 1024 : true,
  );
  const [sending, setSending] = useState(false);
  const [run, setRun] = useState<RunInfo | null>(null);
  const [controlBusy, setControlBusy] = useState(false);
  const scope = JSON.stringify([user?.username, activeProjectDir, activeModule]);
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  const reconnect = useRef<(info: RunInfo) => void>(() => {});
  const [phaseLabel, setPhaseLabel] = useState('维吉尔思考中...');
  const [streamingText, setStreamingText] = useState('');
  const [streamingActions, setStreamingActions] = useState<string[]>([]);
  const [liveTrace, setLiveTrace] = useState<CopilotToolTraceItem[]>([]);
  const [liveCliLogs, setLiveCliLogs] = useState<string[]>([]);
  const [cliConsoleOpen, setCliConsoleOpen] = useState(true);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [pendingApproval, setPendingApproval] = useState<PendingApprovalState | null>(null);
  const [sessions, setSessions] = useState<CopilotSessionSummary[]>([]);
  const [sessionsOpen, setSessionsOpen] = useState(false);
  const [loadingSessions, setLoadingSessions] = useState(false);
  const [switchingSessionId, setSwitchingSessionId] = useState('');
  const [confirmDeleteId, setConfirmDeleteId] = useState('');
  const [clearModalOpen, setClearModalOpen] = useState(false);
  const [pendingLessons, setPendingLessons] = useState<PendingLessonCandidate[]>([]);
  const [selectedLessonIds, setSelectedLessonIds] = useState<string[]>([]);
  const [optimizingEco, setOptimizingEco] = useState(false);
  const [committingLessons, setCommittingLessons] = useState(false);

  const applyPendingLessons = useCallback((items: PendingLessonCandidate[]) => {
    const clean = Array.isArray(items) ? items.filter((x) => x && x.candidate_id && x.title) : [];
    setPendingLessons(clean);
    setSelectedLessonIds(clean.map((x) => x.candidate_id));
  }, []);

  const loadPendingLessons = useCallback(async () => {
    if (!activeProjectDir) {
      applyPendingLessons([]);
      return;
    }
    try {
      const res = await apiFetch<{ pending_lessons?: PendingLessonCandidate[] }>(
        `/api/virgil/lessons/pending?project_dir=${encodeURIComponent(activeProjectDir)}`,
      );
      applyPendingLessons(res.pending_lessons || []);
    } catch {
      // ignore
    }
  }, [activeProjectDir, applyPendingLessons]);

  useEffect(() => {
    if (open && activeProjectDir) {
      void loadPendingLessons();
    }
  }, [open, activeProjectDir, loadPendingLessons]);

  const dragStartRef = useRef<{ x: number; startW: number } | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const scrollBoxRef = useRef<HTMLDivElement>(null);
  const cliConsoleRef = useRef<HTMLPreElement>(null);
  const stickyScrollRef = useRef(true);

  // Adaptive silky typewriter queue (Unicode code-point safe so emojis never split)
  const pendingCharsRef = useRef<string[]>([]);
  const displayedRef = useRef('');
  const pendingDoneRef = useRef<StreamEvent | null>(null);
  const rafRef = useRef<number | null>(null);
  const optimisticBaseRef = useRef<CopilotMessage[]>([]);
  const liveTraceRef = useRef<CopilotToolTraceItem[]>([]);
  const liveCliLogsRef = useRef<string[]>([]);

  const stopRaf = useCallback(() => {
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  const scrollToBottom = useCallback((instant = false) => {
    const el = scrollBoxRef.current;
    if (!el || !stickyScrollRef.current) return;
    if (instant) {
      el.scrollTop = el.scrollHeight;
    } else {
      el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
    }
  }, []);

  const handleScroll = () => {
    const el = scrollBoxRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    stickyScrollRef.current = distanceFromBottom < 64;
  };

  useEffect(() => {
    scrollToBottom(Boolean(streamingText) || liveCliLogs.length > 0);
  }, [history, streamingText, sending, liveTrace, liveCliLogs, pendingApproval, scrollToBottom]);

  useEffect(() => {
    const el = cliConsoleRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [liveCliLogs, cliConsoleOpen]);

  useEffect(() => {
    if (!sending) {
      setElapsedSec(0);
      return;
    }
    if (run?.state === 'paused') return;
    const timer = window.setInterval(() => setElapsedSec((sec) => sec + 1), 1000);
    return () => window.clearInterval(timer);
  }, [sending, run?.state]);

  const loadSessions = useCallback(async () => {
    if (!activeProjectDir) {
      setSessions([]);
      return;
    }
    setLoadingSessions(true);
    try {
      const res = await apiFetch<{ success?: boolean; sessions?: CopilotSessionSummary[] }>(
        `/api/copilot/sessions?project_dir=${encodeURIComponent(activeProjectDir)}`,
      );
      if (Array.isArray(res.sessions)) {
        setSessions(res.sessions);
      }
    } catch {
      // ignore transient error
    } finally {
      setLoadingSessions(false);
    }
  }, [activeProjectDir]);

  useEffect(() => {
    if (!open || !activeProjectDir) {
      setSessionsOpen(false);
      setConfirmDeleteId('');
      return;
    }
    void loadSessions();
  }, [open, activeProjectDir, loadSessions]);

  // Check if current project has a pending LangGraph HITL approval when switching projects / opening drawer
  useEffect(() => {
    if (!open || !activeProjectDir) {
      setPendingApproval(null);
      return;
    }
    let cancelled = false;
    apiFetch<{ success?: boolean; pending?: { thread_id: string; proposal: CopilotApprovalProposal } | null }>(
      `/api/copilot/pending?project_dir=${encodeURIComponent(activeProjectDir)}&module=${activeModule}&virgil_mode=${virgilMode}`,
    )
      .then((res) => {
        if (cancelled) return;
        if (res.pending?.proposal) {
          setPendingApproval({
            threadId: res.pending.thread_id,
            proposal: res.pending.proposal,
          });
        } else {
          setPendingApproval(null);
        }
      })
      .catch(() => {
        if (!cancelled) setPendingApproval(null);
      });
    return () => {
      cancelled = true;
    };
  }, [open, activeProjectDir, activeModule, virgilMode]);

  useEffect(() => {
    const mq = window.matchMedia?.('(min-width: 1024px)');
    if (!mq) return;
    const sync = () => setIsDesktop(mq.matches);
    sync();
    mq.addEventListener?.('change', sync);
    return () => mq.removeEventListener?.('change', sync);
  }, []);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      stopRaf();
    };
  }, [stopRaf]);

  const finalizeTurn = useCallback(
    (doneEvt: StreamEvent) => {
      stopRaf();
      pendingCharsRef.current = [];
      pendingDoneRef.current = null;
      const baseHistory = optimisticBaseRef.current;
      const finalTrace =
        Array.isArray(doneEvt.tool_trace) && doneEvt.tool_trace.length > 0
          ? doneEvt.tool_trace
          : liveTraceRef.current;
      const finalCliLog =
        (typeof doneEvt.cli_log === 'string' && doneEvt.cli_log.trim()
          ? doneEvt.cli_log
          : liveCliLogsRef.current.join('\n')) || undefined;

      if (Array.isArray(doneEvt.history) && doneEvt.history.length >= baseHistory.length) {
        const merged = doneEvt.history.map((m, idx) =>
          idx === doneEvt.history!.length - 1 && m.role === 'assistant'
            ? {
                ...m,
                actions_taken: m.actions_taken || doneEvt.actions_taken,
                tool_trace: (m.tool_trace && m.tool_trace.length > 0 ? m.tool_trace : finalTrace) || undefined,
                changed_files: m.changed_files || doneEvt.changed_files,
                snapshot_id: m.snapshot_id || doneEvt.snapshot_id,
                diff_text: m.diff_text || doneEvt.diff_text,
                cli_log: m.cli_log || finalCliLog,
                token_usage: m.token_usage || doneEvt.token_usage,
              }
            : m,
        );
        setHistory(merged);
      } else {
        setHistory([
          ...baseHistory,
          {
            role: 'assistant',
            content: doneEvt.reply || displayedRef.current || '已完成处理',
            actions_taken: doneEvt.actions_taken,
            tool_trace: finalTrace.length > 0 ? finalTrace : undefined,
            changed_files: doneEvt.changed_files,
            snapshot_id: doneEvt.snapshot_id,
            diff_text: doneEvt.diff_text,
            cli_log: finalCliLog,
            token_usage: doneEvt.token_usage,
            timestamp: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
          },
        ]);
      }

      displayedRef.current = '';
      liveTraceRef.current = [];
      liveCliLogsRef.current = [];
      setStreamingText('');
      setStreamingActions([]);
      setLiveTrace([]);
      setLiveCliLogs([]);
      setSending(false);
      setRun(null);
      abortRef.current = null;

      if (doneEvt.detail && typeof doneEvt.detail === 'object') {
        setActiveDetail(doneEvt.detail);
      } else if (doneEvt.changed_files && doneEvt.changed_files.length > 0) {
        void refreshActiveDetail();
      }
      if (Array.isArray(doneEvt.pending_lessons)) {
        applyPendingLessons(doneEvt.pending_lessons);
      } else {
        void loadPendingLessons();
      }
      void refreshTurboPcbStatus();
      void loadSessions();
    },
    [
      applyPendingLessons,
      loadPendingLessons,
      loadSessions,
      refreshActiveDetail,
      refreshTurboPcbStatus,
      setActiveDetail,
      setHistory,
      stopRaf,
    ],
  );

  const scheduleReveal = useCallback(() => {
    if (rafRef.current !== null) return;

    const tick = () => {
      rafRef.current = null;
      const queue = pendingCharsRef.current;

      if (queue.length > 0) {
        let take: number;
        if (prefersReducedMotion()) {
          take = queue.length;
        } else {
          const backlog = queue.length;
          if (backlog <= 8) take = 1;
          else if (backlog <= 24) take = 2;
          else if (backlog <= 64) take = 4;
          else if (backlog <= 140) take = 8;
          else take = Math.ceil(backlog / 12);
        }
        const chunk = queue.splice(0, take).join('');
        displayedRef.current += chunk;
        setStreamingText(displayedRef.current);
      }

      if (pendingCharsRef.current.length > 0) {
        rafRef.current = window.requestAnimationFrame(tick);
      } else if (pendingDoneRef.current) {
        finalizeTurn(pendingDoneRef.current);
      }
    };

    rafRef.current = window.requestAnimationFrame(tick);
  }, [finalizeTurn]);

  // 回到前台时立即显示已接收的文本。任务结束以服务端的最终事件为准。
  useEffect(() => {
    if (!open || !activeProjectDir) return;
    const syncOnWake = () => {
      if (document.visibilityState !== 'visible') return;
      if (pendingCharsRef.current.length > 0) {
        stopRaf();
        displayedRef.current += pendingCharsRef.current.splice(0).join('');
        setStreamingText(displayedRef.current);
      }
      if (pendingDoneRef.current) {
        finalizeTurn(pendingDoneRef.current);
        return;
      }
    };

    const onVis = () => {
      void syncOnWake();
    };
    document.addEventListener('visibilitychange', onVis);
    window.addEventListener('focus', onVis);
    return () => {
      document.removeEventListener('visibilitychange', onVis);
      window.removeEventListener('focus', onVis);
    };
  }, [open, activeProjectDir, activeModule, finalizeTurn, pushToast, refreshActiveDetail, stopRaf]);

  useEffect(() => {
    setRun(null);
    setSending(false);
    setControlBusy(false);
    setStreamingText('');
    setStreamingActions([]);
    setLiveTrace([]);
    setLiveCliLogs([]);
    pendingCharsRef.current = [];
    pendingDoneRef.current = null;
    stopRaf();
    return () => {
      const previous = abortRef.current;
      abortRef.current = null;
      previous?.abort();
    };
  }, [scope, stopRaf]);

  useEffect(() => {
    if (!open || !activeProjectDir) return;
    let disposed = false;
    let checking = false;
    const restore = async () => {
      if (checking || abortRef.current || document.visibilityState === 'hidden') return;
      checking = true;
      try {
        const result = await apiFetch<{ run: RunInfo | null }>(
          `/api/copilot/runs/active?project_dir=${encodeURIComponent(activeProjectDir)}`,
        );
        if (!disposed && !abortRef.current && result.run?.module === activeModule) reconnect.current(result.run);
      } catch { /* Retry on focus or the next check. */ }
      finally { checking = false; }
    };
    void restore();
    const timer = window.setInterval(restore, 5000);
    window.addEventListener('focus', restore);
    return () => {
      disposed = true;
      window.clearInterval(timer);
      window.removeEventListener('focus', restore);
    };
  }, [open, activeProjectDir, activeModule, scope]);

  const safeHistory = Array.isArray(history) ? history : [];

  const runAgentStream = async (
    endpoint: string,
    payload: Record<string, unknown>,
    nextBase: CopilotMessage[],
    attach = false,
  ) => {
    if (abortRef.current) return;
    if (!attach) setRun(null);
    stickyScrollRef.current = true;
    optimisticBaseRef.current = nextBase;

    stopRaf();
    pendingCharsRef.current = [];
    displayedRef.current = '';
    pendingDoneRef.current = null;
    liveTraceRef.current = [];
    liveCliLogsRef.current = [];
    setStreamingText('');
    setStreamingActions([]);
    setLiveTrace([]);
    setLiveCliLogs([]);
    setCliConsoleOpen(true);
    setElapsedSec(0);
    setPhaseLabel('维吉尔思考中...');
    setSending(true);

    const ctrl = new AbortController();
    abortRef.current = ctrl;
    let receivedDone = false;
    let receivedApproval = false;
    let streamErrorMsg = '';

    try {
      await apiStreamFetch<StreamEvent>(
        endpoint,
        {
          method: attach ? 'GET' : 'POST',
          signal: ctrl.signal,
          body: attach ? undefined : JSON.stringify({ ...payload, run_control: true }),
        },
        (evt) => {
          if (abortRef.current !== ctrl || scopeRef.current !== scope) return;
          if (evt.type === 'run_state' && evt.run_id && evt.state && evt.module) {
            setRun({ run_id: evt.run_id, state: evt.state, module: evt.module });
          } else if (evt.type === 'control_error') {
            pushToast(evt.error || '任务操作失败', 'error');
          } else if (evt.type === 'stopped') {
            receivedDone = true;
            setRun(null);
            finalizeTurn(evt);
            void refreshActiveDetail();
          } else if (evt.type === 'phase' && evt.label) {
            setPhaseLabel(evt.label);
          } else if (evt.type === 'cli_log' && evt.line) {
            const nextLogs = [...liveCliLogsRef.current, evt.line];
            liveCliLogsRef.current = nextLogs.length > 260 ? nextLogs.slice(-260) : nextLogs;
            setLiveCliLogs(liveCliLogsRef.current);
          } else if (evt.type === 'actions' && Array.isArray(evt.actions_taken)) {
            setStreamingActions(evt.actions_taken);
          } else if (evt.type === 'tool_start') {
            const item: CopilotToolTraceItem = {
              call_id: evt.call_id || `${Date.now()}_${Math.random()}`,
              tool: evt.tool || 'tool',
              label: evt.label || evt.tool || '调用工具',
              status: 'running',
              detail: typeof evt.detail === 'string' ? evt.detail : undefined,
            };
            liveTraceRef.current = [...liveTraceRef.current, item];
            setLiveTrace(liveTraceRef.current);
            setPhaseLabel(item.label);
          } else if (evt.type === 'tool_end') {
            const cid = evt.call_id || '';
            liveTraceRef.current = liveTraceRef.current.map((t) =>
              t.call_id === cid
                ? {
                    ...t,
                    status: evt.ok === false ? 'error' : 'done',
                    summary: evt.summary || t.summary,
                    output: evt.output || t.output,
                  }
                : t,
            );
            setLiveTrace(liveTraceRef.current);
          } else if (evt.type === 'approval_required' && evt.proposal) {
            receivedApproval = true;
            if (evt.proposal.pro_review) void refreshActiveDetail();
            stopRaf();
            const fullPreamble = (displayedRef.current + pendingCharsRef.current.join('')).trim() || evt.preamble || '';
            pendingCharsRef.current = [];
            displayedRef.current = '';
            const traceSnap =
              Array.isArray(evt.tool_trace) && evt.tool_trace.length > 0
                ? evt.tool_trace
                : liveTraceRef.current;
            setPendingApproval({
              threadId: evt.thread_id || '',
              proposal: evt.proposal,
              preamble: fullPreamble,
              toolTrace: traceSnap,
            });
            setStreamingText('');
            setLiveTrace([]);
            setSending(false);
            abortRef.current = null;
          } else if (evt.type === 'eco_optimized') {
            if (Array.isArray(evt.pending_lessons)) {
              applyPendingLessons(evt.pending_lessons);
            }
          } else if (evt.type === 'delta' && evt.content) {
            if (prefersReducedMotion()) {
              displayedRef.current += evt.content;
              setStreamingText(displayedRef.current);
            } else {
              pendingCharsRef.current.push(...Array.from(evt.content));
              scheduleReveal();
            }
          } else if (evt.type === 'done') {
            receivedDone = true;
            setPendingApproval(null);
            // 收到 done 立即同步冲刷缓冲并收尾，绝不依赖在后台/休眠时会被暂停的 requestAnimationFrame
            if (pendingCharsRef.current.length > 0) {
              displayedRef.current += pendingCharsRef.current.splice(0).join('');
            }
            finalizeTurn(evt);
          } else if (evt.type === 'error') {
            streamErrorMsg = evt.error || '请求失败';
          }
        },
      );

      if (scopeRef.current !== scope || (abortRef.current && abortRef.current !== ctrl)) return;
      if (streamErrorMsg) {
        stopRaf();
        pendingCharsRef.current = [];
        pendingDoneRef.current = null;
        setHistory([
          ...nextBase,
          {
            role: 'assistant',
            content: `> ⚠️ ${streamErrorMsg}`,
            tool_trace: liveTraceRef.current.length > 0 ? liveTraceRef.current : undefined,
            cli_log: liveCliLogsRef.current.length > 0 ? liveCliLogsRef.current.join('\n') : undefined,
            timestamp: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
          },
        ]);
        liveCliLogsRef.current = [];
        setStreamingText('');
        setStreamingActions([]);
        setLiveTrace([]);
        setLiveCliLogs([]);
        setSending(false);
        abortRef.current = null;
        pushToast(streamErrorMsg, 'error');
        return;
      }

      if (!receivedDone && !receivedApproval) {
        const partial = displayedRef.current + pendingCharsRef.current.join('');
        stopRaf();
        pendingCharsRef.current = [];
        if (partial.trim()) {
          setHistory([
            ...nextBase,
            {
              role: 'assistant',
              content: partial,
              actions_taken: streamingActions,
              tool_trace: liveTraceRef.current.length > 0 ? liveTraceRef.current : undefined,
              cli_log: liveCliLogsRef.current.length > 0 ? liveCliLogsRef.current.join('\n') : undefined,
              timestamp: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
            },
          ]);
        }
        displayedRef.current = '';
        liveTraceRef.current = [];
        liveCliLogsRef.current = [];
        setStreamingText('');
        setStreamingActions([]);
        setLiveTrace([]);
        setLiveCliLogs([]);
        setSending(false);
        abortRef.current = null;
      }
    } catch (e) {
      if (abortRef.current !== ctrl || scopeRef.current !== scope) return;
      stopRaf();
      const errWithStatus = e as Error & { status?: number };

      const partial = displayedRef.current + pendingCharsRef.current.join('');
      pendingCharsRef.current = [];
      pendingDoneRef.current = null;

      if (errWithStatus?.name === 'AbortError') {
        if (partial.trim()) {
          setHistory([
            ...nextBase,
            {
              role: 'assistant',
              content: partial,
              actions_taken: streamingActions,
              tool_trace: liveTraceRef.current.length > 0 ? liveTraceRef.current : undefined,
              timestamp: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
            },
          ]);
        }
        pushToast('已断开任务输出，可重新打开对话查看进度', 'info');
      } else {
        const msg = errWithStatus instanceof Error ? errWithStatus.message : '请求失败';
        setHistory([
          ...nextBase,
          {
            role: 'assistant',
            content: partial.trim() ? `${partial}\n\n> ⚠️ 连接中断：${msg}` : `> ⚠️ 请求失败：${msg}`,
            tool_trace: liveTraceRef.current.length > 0 ? liveTraceRef.current : undefined,
            timestamp: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
          },
        ]);
        pushToast(msg, 'error');
      }
      displayedRef.current = '';
      liveTraceRef.current = [];
      liveCliLogsRef.current = [];
      setStreamingText('');
      setStreamingActions([]);
      setLiveTrace([]);
      setLiveCliLogs([]);
      setSending(false);
      setRun(null);
      abortRef.current = null;
    }
  };

  const sendMessage = async (textOverride?: string) => {
    const content = (textOverride ?? draft).trim();
    if (!content || sending) return;
    if (!activeProjectDir) {
      pushToast('请先选择或新建一个工程后再向维吉尔提问', 'warn');
      return;
    }

    setPendingApproval(null);
    const optimisticUser: CopilotMessage = {
      role: 'user',
      content,
      timestamp: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
    };
    const nextBase = [...safeHistory, optimisticUser];
    setHistory(nextBase);
    if (!textOverride) setDraft('');


    await runAgentStream(
      '/api/copilot/chat/stream',
      {
        project_dir: activeProjectDir,
        message: content,
        module: activeModule,
        eda_mode: edaEngine,
        virgil_mode: virgilMode,
      },
      nextBase,
      false,
    );
  };

  const handleApprovalDecision = async (decision: { approved?: boolean; cancelled?: boolean; feedback?: string }) => {
    if (!activeProjectDir || sending) return;
    const savedApproval = pendingApproval;
    setPendingApproval(null);

    let nextBase = [...safeHistory];
    if (decision.feedback) {
      nextBase = [
        ...nextBase,
        {
          role: 'user',
          content: `修改意见：${decision.feedback}`,
          timestamp: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
        },
      ];
      setHistory(nextBase);
    }

    await runAgentStream(
      '/api/copilot/chat/resume',
      {
        project_dir: activeProjectDir,
        thread_id: savedApproval?.threadId || '',
        module: activeModule,
        approved: Boolean(decision.approved),
        cancelled: Boolean(decision.cancelled),
        feedback: decision.feedback || '',
        eda_mode: edaEngine,
        virgil_mode: virgilMode,
      },
      nextBase,
      false,
    );
  };

  reconnect.current = (info) => {
    setRun(info);
    void runAgentStream(`/api/copilot/runs/${info.run_id}/events`, {}, safeHistory, true);
  };

  const controlRun = async (action: 'pause' | 'continue' | 'stop') => {
    if (!run || controlBusy) return;
    setControlBusy(true);
    try {
      await apiFetch(`/api/copilot/runs/${run.run_id}/${action}`, { method: 'POST' });
    } catch (err) {
      if (scopeRef.current === scope) pushToast(err instanceof Error ? err.message : '任务操作失败，请重试', 'error');
    } finally {
      if (scopeRef.current === scope) setControlBusy(false);
    }
  };

  const handleNewSession = async () => {
    if (!activeProjectDir) {
      pushToast('请先选择或新建一个工程', 'warn');
      return;
    }
    if (sending) {
      pushToast('请先停止当前任务，再变更对话', 'info');
      return;
    }
    const hadMsgs = safeHistory.length > 0;
    try {
      const res = await apiFetch<{
        success?: boolean;
        history?: { pcb?: CopilotMessage[]; firmware?: CopilotMessage[] } | CopilotMessage[];
        sessions?: CopilotSessionSummary[];
      }>('/api/copilot/sessions/new', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir }),
      });
      const modKey: 'pcb' | 'firmware' = activeTab === 'firmware' ? 'firmware' : 'pcb';
      const nextMsgs = Array.isArray(res.history) ? res.history : res.history?.[modKey] || [];
      setHistory(nextMsgs);
      if (Array.isArray(res.sessions)) setSessions(res.sessions);
      setPendingApproval(null);
      setSessionsOpen(false);
      setConfirmDeleteId('');
      pushToast(hadMsgs ? '已保存原对话并开启新会话' : '当前已是全新的空白会话', 'info');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '新建对话失败', 'error');
    }
  };

  const handleSwitchSession = async (sessionId: string) => {
    if (!activeProjectDir || !sessionId) return;
    if (sending) {
      pushToast('请先停止当前任务，再变更对话', 'info');
      return;
    }
    setSwitchingSessionId(sessionId);
    try {
      const res = await apiFetch<{
        success?: boolean;
        title?: string;
        history?: { pcb?: CopilotMessage[]; firmware?: CopilotMessage[] } | CopilotMessage[];
        sessions?: CopilotSessionSummary[];
        error?: string;
      }>('/api/copilot/sessions/switch', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, session_id: sessionId }),
      });
      if (!res.success) {
        pushToast(res.error || '切换会话失败', 'error');
        return;
      }
      const modKey: 'pcb' | 'firmware' = activeTab === 'firmware' ? 'firmware' : 'pcb';
      const nextMsgs = Array.isArray(res.history) ? res.history : res.history?.[modKey] || [];
      setHistory(nextMsgs);
      if (Array.isArray(res.sessions)) setSessions(res.sessions);
      setPendingApproval(null);
      setSessionsOpen(false);
      setConfirmDeleteId('');
      pushToast(`已恢复对话「${res.title || '历史对话'}」`, 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '切换会话失败', 'error');
    } finally {
      setSwitchingSessionId('');
    }
  };

  const handleDeleteSession = async (sessionId: string) => {
    if (!activeProjectDir || !sessionId || sending) return;
    try {
      const res = await apiFetch<{
        success?: boolean;
        history?: { pcb?: CopilotMessage[]; firmware?: CopilotMessage[] } | CopilotMessage[];
        sessions?: CopilotSessionSummary[];
        error?: string;
      }>('/api/copilot/sessions/delete', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, session_id: sessionId }),
      });
      if (!res.success) {
        pushToast(res.error || '删除会话失败', 'error');
        return;
      }
      const modKey: 'pcb' | 'firmware' = activeTab === 'firmware' ? 'firmware' : 'pcb';
      const nextMsgs = Array.isArray(res.history) ? res.history : res.history?.[modKey] || [];
      setHistory(nextMsgs);
      if (Array.isArray(res.sessions)) setSessions(res.sessions);
      setConfirmDeleteId('');
      pushToast('已永久删除该历史会话', 'info');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '删除会话失败', 'error');
    }
  };

  const sendMessageRef = useRef(sendMessage);
  sendMessageRef.current = sendMessage;

  useEffect(() => {
    const onExternalSend = (ev: Event) => {
      const msg = (ev as CustomEvent<{ message?: string }>).detail?.message;
      if (msg && msg.trim()) {
        void sendMessageRef.current(msg.trim());
      }
    };
    window.addEventListener('vulcan:copilot-send', onExternalSend);
    return () => window.removeEventListener('vulcan:copilot-send', onExternalSend);
  }, []);

  const handleOptimizeDraft = async () => {
    const text = draft.trim();
    if (!text || !activeProjectDir || sending || optimizingEco) return;
    setOptimizingEco(true);
    try {
      const res = await apiFetch<{
        success?: boolean;
        optimized_prompt?: string;
        pending_lessons?: PendingLessonCandidate[];
        diagnosis?: string[];
        error?: string;
      }>('/api/virgil/eco/optimize', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          message: text,
          eda_mode: edaEngine,
          virgil_mode: virgilMode,
          use_llm: true,
        }),
      });
      if (res.success && res.optimized_prompt) {
        setDraft(res.optimized_prompt);
        if (Array.isArray(res.pending_lessons)) {
          applyPendingLessons(res.pending_lessons);
        }
        const candCount = Array.isArray(res.pending_lessons) ? res.pending_lessons.length : 0;
        pushToast(
          candCount > 0
            ? `已结合工程网表优化为 ECO 指令（并暂存 ${candCount} 条待确认经验），可直接发送或微调`
            : '已结合工程网表优化为精准 ECO 改板指令，可直接发送或微调',
          'success',
        );
      } else {
        pushToast(res.error || '指令优化失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '指令优化请求失败', 'error');
    } finally {
      setOptimizingEco(false);
    }
  };

  const handleConfirmPendingLessons = async () => {
    if (!activeProjectDir || committingLessons || selectedLessonIds.length === 0) return;
    setCommittingLessons(true);
    try {
      const res = await apiFetch<{
        success?: boolean;
        committed_count?: number;
        remaining?: PendingLessonCandidate[];
      }>('/api/virgil/lessons/confirm', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          candidate_ids: selectedLessonIds,
        }),
      });
      applyPendingLessons(res.remaining || []);
      pushToast(
        `已成功沉淀 ${res.committed_count ?? selectedLessonIds.length} 条硬件实战经验（标准版 / 专业版 / 定制版全版本生效）`,
        'success',
      );
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '经验沉淀失败', 'error');
    } finally {
      setCommittingLessons(false);
    }
  };

  const handleDismissPendingLessons = async () => {
    if (!activeProjectDir || committingLessons) return;
    setCommittingLessons(true);
    try {
      await apiFetch('/api/virgil/lessons/dismiss', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir }),
      });
      applyPendingLessons([]);
      pushToast('已忽略本次经验沉淀，未改动全局经验库', 'info');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '操作失败', 'error');
    } finally {
      setCommittingLessons(false);
    }
  };

  const handleRequestClear = () => {
    if (!activeProjectDir) return;
    if (safeHistory.length === 0 && !pendingApproval) {
      pushToast('当前对话已是空的', 'info');
      return;
    }
    setClearModalOpen(true);
  };

  const handleConfirmClear = async () => {
    if (!activeProjectDir) return;
    setClearModalOpen(false);
    if (sending) {
      pushToast('请先停止当前任务，再变更对话', 'info');
      return;
    }
    try {
      const res = await apiFetch<{
        success?: boolean;
        sessions?: CopilotSessionSummary[];
      }>('/api/copilot/clear', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          module: activeTab === 'firmware' ? 'firmware' : 'pcb',
        }),
      });
      setHistory([]);
      if (Array.isArray(res.sessions)) setSessions(res.sessions);
      else void loadSessions();
      setPendingApproval(null);
      pushToast('已清空当前对话，原对话已归档至「历史会话」可随时恢复', 'info');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '清空失败', 'error');
    }
  };

  const handleRollback = async (snapshotId: string) => {
    if (!activeProjectDir || !snapshotId) return;
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; detail?: ProjectDetail }>(
        '/api/copilot/rollback',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, snapshot_id: snapshotId }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      pushToast(res.message || '已回滚至修改前快照', 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '回滚失败', 'error');
    }
  };

  const toggleExpanded = () => {
    setExpanded((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(STORAGE_EXPANDED_KEY, next ? '1' : '0');
      } catch {
        // ignore
      }
      return next;
    });
  };

  const handleResizePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (window.innerWidth < 1024) return;
    e.preventDefault();
    const curW = expanded ? Math.min(880, Math.round(window.innerWidth * 0.66)) : drawerWidth;
    dragStartRef.current = { x: e.clientX, startW: curW };
    setResizing(true);
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const handleResizePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragStartRef.current) return;
    const delta = dragStartRef.current.x - e.clientX;
    const maxW = Math.min(1040, Math.round(window.innerWidth * 0.78));
    const nextW = Math.max(MIN_DRAWER_WIDTH, Math.min(maxW, Math.round(dragStartRef.current.startW + delta)));
    if (expanded) {
      setExpanded(false);
      try {
        localStorage.setItem(STORAGE_EXPANDED_KEY, '0');
      } catch {
        // ignore
      }
    }
    setDrawerWidth(nextW);
  };

  const handleResizePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragStartRef.current) return;
    dragStartRef.current = null;
    setResizing(false);
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
      localStorage.setItem(STORAGE_WIDTH_KEY, String(drawerWidth));
    } catch {
      // ignore
    }
  };

  if (!open) return null;
  const runLabel = run?.state === 'paused' ? '已暂停' : run?.state === 'pausing' ? '正在暂停，等待当前步骤结束'
    : run?.state === 'resuming' ? '正在继续…' : run?.state === 'stopping' ? '正在停止…' : '';
  const computedStyle: React.CSSProperties | undefined = isDesktop
    ? { width: expanded ? 'min(880px, 66vw)' : `${drawerWidth}px` }
    : undefined;

  return (
    <aside
      aria-label="维吉尔"
      style={computedStyle}
      className={`fixed lg:relative top-12 lg:top-0 bottom-7 lg:bottom-0 right-0 z-30 shrink-0 border-l border-[var(--border-hairline)] bg-[var(--surface-panel)] flex flex-col shadow-2xl lg:shadow-none ${
        expanded ? 'w-[min(96vw,760px)]' : 'w-[min(430px,94vw)]'
      } ${resizing ? 'select-none' : 'motion-safe:transition-[width] duration-150 ease-out'}`}
    >
      {/* Desktop Left-Edge Drag Resize Handle */}
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="拖拽调整维吉尔窗口宽度"
        title="拖拽调整宽度（双击还原默认）"
        onPointerDown={handleResizePointerDown}
        onPointerMove={handleResizePointerMove}
        onPointerUp={handleResizePointerUp}
        onPointerCancel={handleResizePointerUp}
        onDoubleClick={() => {
          setExpanded(false);
          setDrawerWidth(DEFAULT_DRAWER_WIDTH);
          try {
            localStorage.setItem(STORAGE_EXPANDED_KEY, '0');
            localStorage.setItem(STORAGE_WIDTH_KEY, String(DEFAULT_DRAWER_WIDTH));
          } catch {
            // ignore
          }
        }}
        className="hidden lg:block absolute top-0 bottom-0 -left-1 w-2 cursor-col-resize z-40 hover:bg-[var(--brand-primary)]/35 active:bg-[var(--brand-primary)]/50 transition-colors"
      />

      {/* Header */}
      <div className="px-3.5 py-2.5 border-b border-[var(--border-hairline)] flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <span className="w-7 h-7 rounded-lg bg-[var(--brand-soft)] text-[var(--brand-ink)] flex items-center justify-center shrink-0">
            <Sparkles className="w-4 h-4" aria-hidden="true" />
          </span>
          <div className="text-xs font-semibold text-[var(--ink-primary)] truncate">维吉尔</div>
          {activeTab === 'firmware' ? (
            <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-500 text-[10px] font-semibold shrink-0">
              C 固件设计
            </span>
          ) : (
            <span className="px-1.5 py-0.5 rounded bg-[var(--brand-soft)] text-[var(--brand-ink)] text-[10px] font-semibold shrink-0">
              硬件 / PCB
            </span>
          )}
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            onClick={() => void handleNewSession()}
            title="新建对话（自动保存当前对话）"
            aria-label="新建对话"
            className="w-7 h-7 rounded-lg flex items-center justify-center text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer"
          >
            <MessageSquarePlus className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
          <button
            type="button"
            onClick={() => {
              const next = !sessionsOpen;
              setSessionsOpen(next);
              setConfirmDeleteId('');
              if (next) void loadSessions();
            }}
            aria-expanded={sessionsOpen}
            title="历史会话列表（切换 / 恢复对话）"
            aria-label="历史会话列表"
            className={`relative h-7 px-1.5 rounded-lg inline-flex items-center gap-1 text-[11px] cursor-pointer ${
              sessionsOpen
                ? 'bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold'
                : 'text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]'
            }`}
          >
            <History className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
            {sessions.length > 0 && <span className="tabular-nums text-[10px]">{sessions.length}</span>}
          </button>
          <button
            type="button"
            onClick={toggleExpanded}
            aria-pressed={expanded}
            title={expanded ? '还原窗口宽度' : '展开大窗口'}
            aria-label={expanded ? '还原窗口宽度' : '展开大窗口'}
            className={`w-7 h-7 rounded-lg flex items-center justify-center cursor-pointer ${
              expanded
                ? 'bg-[var(--brand-soft)] text-[var(--brand-ink)]'
                : 'text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]'
            }`}
          >
            {expanded ? (
              <Minimize2 className="w-3.5 h-3.5" aria-hidden="true" />
            ) : (
              <Maximize2 className="w-3.5 h-3.5" aria-hidden="true" />
            )}
          </button>
          <button
            type="button"
            onClick={handleRequestClear}
            title="清空当前对话（原对话可在历史会话中恢复）"
            aria-label="清空对话"
            className="w-7 h-7 rounded-lg flex items-center justify-center text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] hover:text-rose-500 cursor-pointer"
          >
            <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
          <button
            type="button"
            onClick={() => setOpen(false)}
            title="收起"
            aria-label="收起维吉尔"
            className="w-7 h-7 rounded-lg flex items-center justify-center text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] cursor-pointer"
          >
            <X className="w-4 h-4" aria-hidden="true" />
          </button>
        </div>
      </div>

      {/* Compact EDA Mode Bar */}
      <div className="px-3.5 py-2 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 space-y-2">
        <div className="flex items-center justify-between gap-2 text-[11px]">
          <div className="flex items-center gap-1.5 min-w-0">
            <span className="text-[var(--ink-muted)] shrink-0">EDA</span>
            <EdaEngineToggle compact />
            {sessions.length > 0 && (
              <button
                type="button"
                onClick={() => {
                  const next = !sessionsOpen;
                  setSessionsOpen(next);
                  setConfirmDeleteId('');
                  if (next) void loadSessions();
                }}
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--brand-primary)] text-[10px] text-[var(--ink-secondary)] shrink-0 cursor-pointer"
                title={`当前会话：${sessions.find((s) => s.is_active)?.title || '新对话'}（点击查看或切换历史会话）`}
              >
                <History className="w-3 h-3 shrink-0 text-[var(--brand-ink)]" aria-hidden="true" />
                <span>会话 ({sessions.length})</span>
              </button>
            )}
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <div
              role="radiogroup"
              aria-label="维吉尔引擎版本"
              className="inline-flex items-center rounded-md border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-0.5 text-[10px]"
            >
              {(
                [
                  { id: 'standard' as const, label: '标准版' },
                  { id: 'pro' as const, label: '专业版' },
                  { id: 'custom' as const, label: '定制版' },
                ]
              ).map((opt) => {
                const active = virgilMode === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    onClick={() => toggleVirgilMode(opt.id)}
                    disabled={sending || Boolean(pendingApproval) || (opt.id === 'pro' && planEdition !== 'pro')}
                    title={opt.id === 'pro' && planEdition !== 'pro' ? '需要专业版订阅' : opt.label + '维吉尔'}
                    className={`px-1.5 py-0.5 rounded transition-colors cursor-pointer disabled:opacity-50 ${
                      active
                        ? 'bg-[var(--brand-primary)] text-[var(--brand-on-primary,#0F0F0F)] font-semibold'
                        : 'text-[var(--ink-muted)] hover:text-[var(--ink-primary)]'
                    }`}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          </div>
        </div>


      </div>

      {/* Collapsible Session History Switcher Panel */}
      {sessionsOpen && (
        <div className="border-b border-[var(--border-hairline)] bg-[var(--surface-canvas)] px-3 py-2.5 space-y-2">
          <div className="flex items-center justify-between gap-2">
            <div className="text-[11px] font-semibold text-[var(--ink-primary)] flex items-center gap-1.5">
              <History className="w-3.5 h-3.5 text-[var(--brand-ink)]" aria-hidden="true" />
              <span>历史会话 ({sessions.length})</span>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => void handleNewSession()}
                className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-[10px] font-semibold cursor-pointer"
              >
                <MessageSquarePlus className="w-3 h-3" aria-hidden="true" />
                新建对话
              </button>
              <button
                type="button"
                onClick={() => setSessionsOpen(false)}
                aria-label="收起历史会话"
                className="p-1 rounded text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] cursor-pointer"
              >
                <X className="w-3.5 h-3.5" aria-hidden="true" />
              </button>
            </div>
          </div>

          {loadingSessions && sessions.length === 0 ? (
            <div className="py-4 text-center text-[11px] text-[var(--ink-muted)]">
              <Loader2 className="w-3.5 h-3.5 animate-spin inline mr-1.5" />
              加载历史会话中...
            </div>
          ) : sessions.length === 0 ? (
            <div className="py-3 text-center text-[11px] text-[var(--ink-muted)]">
              当前工程暂无历史会话，开始对话后会自动归档
            </div>
          ) : (
            <div className="max-h-60 overflow-y-auto space-y-1.5 pr-0.5">
              {sessions.map((s) => {
                const isSwitching = switchingSessionId === s.id;
                const isConfirmingDel = confirmDeleteId === s.id;
                const shortTime = (s.updated_at || s.created_at || '').slice(5, 16);
                return (
                  <div
                    key={s.id}
                    className={`rounded-lg border px-2.5 py-2 transition ${
                      s.is_active
                        ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/30'
                        : 'border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--border-strong)]'
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <button
                        type="button"
                        disabled={Boolean(switchingSessionId)}
                        onClick={() => {
                          if (s.is_active) {
                            setSessionsOpen(false);
                          } else {
                            void handleSwitchSession(s.id);
                          }
                        }}
                        className="flex-1 min-w-0 text-left cursor-pointer disabled:opacity-60"
                      >
                        <div className="flex items-center gap-1.5">
                          {s.is_active && (
                            <span className="inline-flex items-center gap-0.5 px-1.5 py-0.2 rounded bg-[var(--brand-primary)] text-white text-[9px] font-semibold shrink-0">
                              <Check className="w-2.5 h-2.5" aria-hidden="true" />
                              当前
                            </span>
                          )}
                          {isSwitching && <Loader2 className="w-3 h-3 animate-spin text-[var(--brand-primary)] shrink-0" />}
                          <span className="text-[11px] font-medium text-[var(--ink-primary)] truncate">
                            {s.title || '新对话'}
                          </span>
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] text-[var(--ink-muted)] tabular-nums">
                          {shortTime && <span>{shortTime}</span>}
                          <span>{s.message_count} 条消息</span>
                          {Boolean(s.total_tokens && s.total_tokens > 0) && (
                            <span>⚡ {formatCompactTokens(s.total_tokens)}</span>
                          )}
                          {s.has_cli_session && (
                            <span className="text-emerald-600 dark:text-emerald-400">可续聊上下文</span>
                          )}
                        </div>
                      </button>

                      {isConfirmingDel ? (
                        <div className="flex items-center gap-1 shrink-0 pt-0.5">
                          <button
                            type="button"
                            onClick={() => void handleDeleteSession(s.id)}
                            className="px-1.5 py-0.5 rounded bg-rose-500 hover:bg-rose-600 text-white text-[10px] font-medium cursor-pointer"
                          >
                            删除
                          </button>
                          <button
                            type="button"
                            onClick={() => setConfirmDeleteId('')}
                            className="px-1.5 py-0.5 rounded border border-[var(--border-strong)] text-[10px] text-[var(--ink-secondary)] cursor-pointer"
                          >
                            取消
                          </button>
                        </div>
                      ) : (
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(s.id)}
                          title="永久删除此会话"
                          aria-label={`删除会话 ${s.title}`}
                          className="p-1 rounded text-[var(--ink-muted)] hover:bg-rose-500/10 hover:text-rose-500 shrink-0 cursor-pointer"
                        >
                          <Trash2 className="w-3 h-3" aria-hidden="true" />
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Messages */}
      <div
        ref={scrollBoxRef}
        onScroll={handleScroll}
        className="flex-1 overflow-y-auto p-3.5 space-y-3 text-xs"
      >
        {safeHistory.length === 0 && !sending && !pendingApproval ? (
          <div className="space-y-1.5 pt-1">
            {(activeTab === 'firmware' ? FIRMWARE_QUICK_PROMPTS : QUICK_PROMPTS).map((q) => (
              <button
                key={q}
                type="button"
                onClick={() => void sendMessage(q)}
                className="w-full text-left px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--brand-primary)] hover:bg-[var(--brand-soft)]/30 text-[var(--ink-secondary)] transition cursor-pointer"
              >
                {q}
              </button>
            ))}
          </div>
        ) : (
          safeHistory.map((m, idx) => (
            <div key={idx} className={`flex flex-col ${m.role === 'user' ? 'items-end' : 'items-start'}`}>
              {m.role === 'assistant' && m.tool_trace && m.tool_trace.length > 0 && (
                <AgentTracePanel items={m.tool_trace} />
              )}

              {m.role === 'user' ? (
                <div className="max-w-[90%] rounded-xl px-3 py-2 leading-relaxed whitespace-pre-wrap break-words bg-[var(--brand-primary)] text-white">
                  {typeof m.content === 'string' ? m.content : JSON.stringify(m.content)}
                </div>
              ) : (
                <div className="max-w-[96%] w-fit rounded-xl px-3 py-2.5 bg-[var(--surface-subtle)] text-[var(--ink-primary)] border border-[var(--border-hairline)]">
                  <MarkdownMessage
                    content={typeof m.content === 'string' ? m.content : JSON.stringify(m.content)}
                  />
                </div>
              )}

              {m.role === 'assistant' && m.changed_files && m.changed_files.length > 0 && (
                <div className="mt-1.5 flex flex-wrap gap-1 max-w-[94%]">
                  {m.changed_files.slice(0, 6).map((cf) => (
                    <span
                      key={cf}
                      className="px-1.5 py-0.5 rounded bg-[var(--surface-canvas)] border border-[var(--border-hairline)] font-mono-code text-[10px] text-[var(--ink-secondary)]"
                    >
                      {cf}
                    </span>
                  ))}
                </div>
              )}
              {m.role === 'assistant' && m.diff_text && m.diff_text.trim().length > 0 && (
                <details className="mt-1.5 w-full max-w-[96%] rounded-lg border border-[var(--border-hairline)] overflow-hidden bg-[var(--surface-canvas)]">
                  <summary className="px-2.5 py-1 text-[11px] font-medium text-[var(--brand-ink)] cursor-pointer select-none">
                    变更 Diff ({m.changed_files?.length ?? 1})
                  </summary>
                  <pre className="code-surface-dark p-2.5 text-[10px] font-mono-code max-h-48 overflow-auto leading-relaxed">
                    {m.diff_text.split('\n').slice(0, 120).map((line, li) => (
                      <div
                        key={li}
                        className={
                          line.startsWith('+') && !line.startsWith('+++')
                            ? 'text-emerald-400'
                            : line.startsWith('-') && !line.startsWith('---')
                              ? 'text-rose-400'
                              : line.startsWith('@@')
                                ? 'text-sky-400'
                                : 'text-slate-300'
                        }
                      >
                        {line}
                      </div>
                    ))}
                  </pre>
                </details>
              )}
              {m.role === 'assistant' && m.cli_log && m.cli_log.trim().length > 0 && (
                <details className="mt-1.5 w-full max-w-[96%] rounded-lg border border-[var(--border-hairline)] overflow-hidden bg-[var(--surface-canvas)]">
                  <summary className="px-2.5 py-1 text-[11px] font-medium text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] cursor-pointer select-none flex items-center gap-1.5">
                    <Terminal className="w-3 h-3 text-emerald-500 shrink-0" aria-hidden="true" />
                    <span>CLI 实时执行日志 ({m.cli_log.split('\n').filter(Boolean).length} 行)</span>
                  </summary>
                  <pre className="code-surface-dark p-2.5 text-[10px] font-mono-code max-h-56 overflow-auto leading-relaxed whitespace-pre-wrap break-all">
                    {m.cli_log.split('\n').map((line, li) => (
                      <div key={li} className={getCliLogLineClass(line)}>
                        {line}
                      </div>
                    ))}
                  </pre>
                </details>
              )}
              {m.role === 'assistant' && m.token_usage && m.token_usage.total_tokens > 0 && (
                <div
                  title={`原始合计 ${m.token_usage.total_tokens.toLocaleString()} tokens（输入 ${m.token_usage.prompt_tokens.toLocaleString()} · 输出 ${m.token_usage.completion_tokens.toLocaleString()}${
                    m.token_usage.thinking_tokens ? ` · 思考 ${m.token_usage.thinking_tokens.toLocaleString()}` : ''
                  }${
                    m.token_usage.cached_tokens ? ` · 缓存命中 ${m.token_usage.cached_tokens.toLocaleString()}` : ''
                  }）${
                    m.token_usage.weighted_tokens ? ` · 计费等效 ${m.token_usage.weighted_tokens.toLocaleString()} tokens` : ''
                  }`}
                  className="mt-1.5 max-w-[96%] inline-flex flex-wrap items-center gap-x-2 gap-y-0.5 px-2 py-1 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[10px] text-[var(--ink-muted)] tabular-nums"
                >
                  <span className="inline-flex items-center gap-1 font-medium text-[var(--ink-secondary)]">
                    <Zap className="w-3 h-3 text-amber-500 shrink-0" aria-hidden="true" />
                    本次消耗 {m.token_usage.total_tokens_display || formatCompactTokens(m.token_usage.total_tokens)} tokens
                  </span>
                  <span>
                    输入 {formatCompactTokens(m.token_usage.prompt_tokens)} · 输出{' '}
                    {formatCompactTokens(m.token_usage.completion_tokens)}
                  </span>
                  {Boolean(m.token_usage.thinking_tokens && m.token_usage.thinking_tokens > 0) && (
                    <span>思考 {formatCompactTokens(m.token_usage.thinking_tokens)}</span>
                  )}
                  {Boolean(m.token_usage.cached_tokens && m.token_usage.cached_tokens > 0) && (
                    <span className="text-emerald-600 dark:text-emerald-400">
                      缓存 {formatCompactTokens(m.token_usage.cached_tokens)}
                    </span>
                  )}
                  {Boolean(
                    m.token_usage.weighted_tokens &&
                      m.token_usage.weighted_tokens !== m.token_usage.total_tokens,
                  ) && (
                    <span className="text-[var(--brand-ink)]">
                      等效 {m.token_usage.weighted_tokens_display || formatCompactTokens(m.token_usage.weighted_tokens)}
                    </span>
                  )}
                  {Boolean(m.token_usage.latency_ms && m.token_usage.latency_ms > 0) && (
                    <span className="inline-flex items-center gap-0.5">
                      <Clock className="w-2.5 h-2.5 shrink-0" aria-hidden="true" />
                      {(m.token_usage.latency_ms! / 1000).toFixed(1)}s
                    </span>
                  )}
                  {typeof m.token_usage.session_reused === 'boolean' && (
                    <span className="px-1 py-0.5 rounded bg-[var(--surface-subtle)] text-[9px] text-[var(--ink-muted)]">
                      {m.token_usage.session_reused ? '同会话续聊' : '新会话'}
                    </span>
                  )}
                </div>
              )}
              {m.role === 'assistant' && m.snapshot_id && (
                <button
                  type="button"
                  onClick={() => void handleRollback(m.snapshot_id!)}
                  className="mt-1 inline-flex items-center gap-1 text-[11px] text-[var(--brand-ink)] hover:underline cursor-pointer"
                >
                  <RotateCcw className="w-3 h-3" aria-hidden="true" />
                  撤销此次修改
                </button>
              )}
              {m.role === 'assistant' &&
                idx === safeHistory.length - 1 &&
                !sending &&
                !pendingApproval &&
                (m.content || '').includes('硬件规格确认单') &&
                ((m.content || '').includes('❓') || (m.content || '').includes('待确认')) &&
                !(m.content || '').includes('已冻结生效') && (
                  <div className="mt-2 flex flex-wrap items-center gap-2 max-w-[96%]">
                    <button
                      type="button"
                      onClick={() =>
                        void sendMessage(
                          '确认，所有 ❓ 待确认项均按推荐默认值冻结，请立即冻结五段式规格书 (01~05) 并开始设计！',
                        )
                      }
                      className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-[var(--brand-accent)] text-white text-[11px] font-medium hover:opacity-90 transition-opacity cursor-pointer"
                    >
                      <Check className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                      确认，按推荐开画
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setDraft('请修改以下待确认项后再冻结开画：\n- Q01 改为：\n- Q04 改为：\n- Q05 改为：\n其余按推荐确认。');
                      }}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[11px] text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] cursor-pointer"
                    >
                      修改其中几项
                    </button>
                  </div>
                )}
            </div>
          ))
        )}

        {/* Pending HITL Design Approval Card */}
        {pendingApproval && !sending && (
          <div className="flex flex-col items-start space-y-2">
            {pendingApproval.toolTrace && pendingApproval.toolTrace.length > 0 && (
              <AgentTracePanel items={pendingApproval.toolTrace} />
            )}
            {pendingApproval.preamble && (
              <div className="max-w-[96%] w-fit rounded-xl px-3 py-2.5 bg-[var(--surface-subtle)] text-[var(--ink-primary)] border border-[var(--border-hairline)]">
                <MarkdownMessage content={pendingApproval.preamble} />
              </div>
            )}
            <DesignApprovalCard
              proposal={pendingApproval.proposal}
              disabled={sending}
              onApprove={() => void handleApprovalDecision({ approved: true })}
              onFeedback={(fb) => void handleApprovalDecision({ approved: false, feedback: fb })}
              onCancel={() => void handleApprovalDecision({ cancelled: true })}
            />
          </div>
        )}

        {/* Post-Execution Hardware Experience Distillation Confirmation Card */}
        {!sending && !pendingApproval && pendingLessons.length > 0 && (
          <div className="rounded-xl border border-amber-500/40 bg-amber-500/8 p-3 space-y-2.5">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-[var(--ink-primary)]">
                <BookMarked className="w-3.5 h-3.5 text-amber-500 shrink-0" aria-hidden="true" />
                <span>发现 {pendingLessons.length} 条可沉淀的硬件实战经验（事后确认入库）</span>
              </div>
              <button
                type="button"
                disabled={committingLessons}
                onClick={() => void handleDismissPendingLessons()}
                title="关闭并暂不沉淀"
                className="text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer"
              >
                <X className="w-3.5 h-3.5" aria-hidden="true" />
              </button>
            </div>
            <div className="space-y-1.5">
              {pendingLessons.map((item) => {
                const checked = selectedLessonIds.includes(item.candidate_id);
                const isMerge = item.action === 'merge' && Boolean(item.target_lesson_id);
                return (
                  <label
                    key={item.candidate_id}
                    className={`flex items-start gap-2 p-2 rounded-lg border text-[11px] cursor-pointer transition ${
                      checked
                        ? 'border-amber-500/45 bg-[var(--surface-panel)]'
                        : 'border-[var(--border-hairline)] bg-[var(--surface-canvas)] opacity-70'
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() =>
                        setSelectedLessonIds((prev) =>
                          prev.includes(item.candidate_id)
                            ? prev.filter((id) => id !== item.candidate_id)
                            : [...prev, item.candidate_id],
                        )
                      }
                      className="mt-0.5 shrink-0"
                    />
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span
                          className={`px-1.5 py-0.2 rounded text-[10px] font-mono-code font-semibold ${
                            isMerge
                              ? 'bg-sky-500/15 text-sky-600 dark:text-sky-400'
                              : 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                          }`}
                        >
                          {isMerge ? `合并升级 ${item.target_lesson_id}` : '新增规则'}
                        </span>
                        <span className="px-1 py-0.2 rounded bg-slate-500/15 text-[10px] font-mono-code text-[var(--ink-secondary)]">
                          {item.severity || 'P1'}
                        </span>
                        <span className="font-medium text-[var(--ink-primary)] leading-snug">
                          {item.title}
                        </span>
                      </div>
                      {item.scope_note && (
                        <div className="text-[10px] text-[var(--ink-muted)] leading-snug">
                          适用边界：{item.scope_note}
                        </div>
                      )}
                    </div>
                  </label>
                );
              })}
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
              <span className="text-[10px] text-[var(--ink-muted)]">
                确认后写入全局经验库，标准版 / 专业版 / 定制版自动共享生效
              </span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={committingLessons}
                  onClick={() => void handleDismissPendingLessons()}
                  className="px-2.5 h-7 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[11px] text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] cursor-pointer disabled:opacity-50"
                >
                  暂不沉淀
                </button>
                <button
                  type="button"
                  disabled={committingLessons || selectedLessonIds.length === 0}
                  onClick={() => void handleConfirmPendingLessons()}
                  className="inline-flex items-center gap-1 px-3 h-7 rounded-lg bg-amber-600 hover:bg-amber-700 text-white text-[11px] font-semibold cursor-pointer disabled:opacity-50"
                >
                  {committingLessons ? (
                    <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" />
                  ) : (
                    <Check className="w-3 h-3" aria-hidden="true" />
                  )}
                  确认沉淀 ({selectedLessonIds.length})
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Live Streaming Assistant Bubble + Live CLI Console + Tool Trace */}
        {sending && (
          <div className="flex flex-col items-start">
            {liveCliLogs.length > 0 && (
              <div className="mb-1.5 w-full max-w-[96%] rounded-lg border border-slate-700/70 overflow-hidden bg-slate-950 shadow-sm">
                <button
                  type="button"
                  onClick={() => setCliConsoleOpen((v) => !v)}
                  className="w-full px-2.5 py-1.5 bg-slate-900/95 border-b border-slate-800 flex items-center justify-between gap-2 text-left cursor-pointer"
                >
                  <span className="inline-flex items-center gap-1.5 min-w-0 text-[11px] font-medium text-slate-200">
                    <span className="w-2 h-2 rounded-full bg-emerald-400 animate-pulse shrink-0" />
                    <Terminal className="w-3.5 h-3.5 text-emerald-400 shrink-0" aria-hidden="true" />
                    <span className="truncate">实时 CLI 终端输出</span>
                    <span className="text-[10px] text-slate-400 font-mono-code shrink-0">
                      ({liveCliLogs.length} 行{elapsedSec > 0 ? ` · ${elapsedSec}s` : ''})
                    </span>
                  </span>
                  <span className="text-slate-400 shrink-0">
                    {cliConsoleOpen ? (
                      <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5" aria-hidden="true" />
                    )}
                  </span>
                </button>
                {cliConsoleOpen && (
                  <pre
                    ref={cliConsoleRef}
                    className="p-2.5 text-[10px] font-mono-code max-h-52 overflow-auto leading-relaxed whitespace-pre-wrap break-all"
                  >
                    {liveCliLogs.map((line, li) => (
                      <div key={li} className={getCliLogLineClass(line)}>
                        {line}
                      </div>
                    ))}
                  </pre>
                )}
              </div>
            )}

            {liveTrace.length > 0 && <AgentTracePanel items={liveTrace} live={run?.state !== 'paused'} />}

            {streamingActions.length > 0 && (
              <div className="mb-1.5 max-w-[96%] rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] px-2.5 py-1.5 space-y-0.5 text-[11px] text-[var(--ink-secondary)]">
                {streamingActions.map((act, i) => (
                  <div key={i} className="leading-snug">
                    {act}
                  </div>
                ))}
              </div>
            )}

            {streamingText ? (
              <div className="max-w-[96%] w-fit rounded-xl px-3 py-2.5 bg-[var(--surface-subtle)] text-[var(--ink-primary)] border border-[var(--border-hairline)]">
                <MarkdownMessage content={streamingText} streaming />
              </div>
            ) : (
              <div className="px-3 py-2 rounded-xl border border-[var(--brand-primary)]/35 bg-[var(--brand-soft)]/35 text-[var(--brand-ink)] flex items-center gap-2">
                {run?.state === 'paused' ? <Pause className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                  : <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" aria-hidden="true" />}
                <span className="text-[11px] font-medium">{runLabel || phaseLabel}</span>
                {elapsedSec > 0 && (
                  <span className="text-[10px] opacity-75 font-mono-code tabular-nums">{elapsedSec}s</span>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Input Composer */}
      <div className="p-3 border-t border-[var(--border-hairline)] bg-[var(--surface-panel)] space-y-2">
        {!sending &&
          activeTab !== 'firmware' &&
          Boolean(
            (activeDetail?.hardware?.workflow?.schematic_generated || activeDetail?.hardware?.sch_2d_svg) &&
              !activeDetail?.hardware?.workflow?.schematic_locked &&
              !activeDetail?.hardware?.workflow?.pcb_routed &&
              !activeDetail?.hardware?.pcb_2d_svg,
          ) && (
            <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 px-2.5 py-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <div className="min-w-0">
                <div className="font-semibold text-amber-800 dark:text-amber-300">
                  Stage A 原理图已就绪 · 待您审阅确认
                </div>
                <div className="text-[10px] text-[var(--ink-secondary)]">
                  遵循「先确认原理图、再画 PCB」流程，请审阅图纸无误后锁图启动版图布线
                </div>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                <button
                  type="button"
                  onClick={() => {
                    setActiveTab('pcb');
                    requestPcbCanvasView('2d_sch');
                  }}
                  className="px-2 h-6 rounded-md border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[10.5px] font-medium text-[var(--ink-primary)] cursor-pointer"
                >
                  查看原理图
                </button>
                <button
                  type="button"
                  onClick={() =>
                    void sendMessage(
                      '原理图已审阅确认无误，请锁定原理图并按企业 PCB 设计规范执行 Stage B PCB 布局布线、DRC 校验与 3D/生产包导出。',
                    )
                  }
                  className="inline-flex items-center gap-1 px-2.5 h-6 rounded-md bg-emerald-600 hover:bg-emerald-700 text-white text-[10.5px] font-semibold cursor-pointer"
                >
                  <Check className="w-3 h-3" aria-hidden="true" />
                  确认锁图并画 PCB
                </button>
              </div>
            </div>
          )}
        <textarea
          rows={3}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              void sendMessage();
            }
          }}
          placeholder={
            activeTab === 'firmware'
              ? '输入嵌入式 C 语言驱动、业务逻辑或 pyOCD 调试需求（只改 firmware/，不动 PCB）...'
              : '输入硬件原理图与 PCB 设计需求（确认硬件后再切至「固件设计」写 C 程序）...'
          }
          className="w-full px-3 py-2 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)] resize-none"
        />
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 min-w-0">
            {!sending && activeTab !== 'firmware' ? (
              <button
                type="button"
                disabled={!draft.trim() || optimizingEco}
                onClick={() => void handleOptimizeDraft()}
                title="结合当前工程网表/封装/板框，把口语改板反馈一键优化为精准 ECO 工程执行单"
                className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] disabled:opacity-45 text-[11px] font-medium text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] cursor-pointer shrink-0 transition"
              >
                {optimizingEco ? (
                  <Loader2 className="w-3 h-3 animate-spin text-[var(--brand-primary)]" aria-hidden="true" />
                ) : (
                  <Wand2 className="w-3 h-3 text-[var(--brand-primary)]" aria-hidden="true" />
                )}
                <span>{optimizingEco ? '优化中...' : '优化改板指令'}</span>
              </button>
            ) : (
              <span role="status" className="text-[11px] text-[var(--ink-muted)] truncate pr-2">
                {runLabel || (streamingText ? '正在输出...' : phaseLabel)}
              </span>
            )}
          </div>
          {sending ? (
            <div className="inline-flex shrink-0 items-center gap-1.5">
              <button type="button"
                disabled={controlBusy || !run || !['running', 'paused'].includes(run.state)}
                onClick={() => void controlRun(run?.state === 'paused' ? 'continue' : 'pause')}
                className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[var(--border-strong)] px-3 text-xs font-semibold hover:bg-[var(--surface-subtle)] disabled:opacity-45">
                {run?.state === 'paused' ? <Play size={13} aria-hidden="true" /> : <Pause size={13} aria-hidden="true" />}
                {run?.state === 'paused' ? '继续' : '暂停'}
              </button>
              <button type="button" disabled={!run || run.state === 'stopping' || controlBusy}
                onClick={() => void controlRun('stop')}
                className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-rose-600 px-3 text-xs font-semibold text-white hover:bg-rose-700 disabled:opacity-45">
                <Square className="w-3 h-3 fill-current" aria-hidden="true" />停止
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => void sendMessage()}
              disabled={!draft.trim()}
              className="inline-flex items-center gap-1.5 px-3.5 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] disabled:opacity-45 text-white text-xs font-semibold cursor-pointer shrink-0"
            >
              <Send className="w-3.5 h-3.5" aria-hidden="true" />
              <span>发送</span>
            </button>
          )}
        </div>
      </div>

      {/* Clear Conversation Confirmation Modal */}
      <ModalDialog
        open={clearModalOpen}
        onClose={() => setClearModalOpen(false)}
        title="清空当前对话"
        maxWidthClass="w-[min(420px,calc(100vw-2rem))]"
        footer={
          <>
            <button
              type="button"
              onClick={() => setClearModalOpen(false)}
              className="px-3.5 h-8 rounded-lg border border-[var(--border-strong)] text-xs font-medium text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] cursor-pointer"
            >
              取消
            </button>
            <button
              type="button"
              onClick={() => void handleConfirmClear()}
              className="px-4 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-semibold cursor-pointer"
            >
              确认清空
            </button>
          </>
        }
      >
        <div className="space-y-2 text-xs text-[var(--ink-secondary)] leading-relaxed">
          <p>清空后会为您开启一个新的空白对话界面，并重置当前上下文。</p>
          <p className="text-[11px] text-[var(--ink-muted)]">
            原有聊天记录与会话上下文（含专业版续聊 ID）已自动归档，您随时可以点击顶部「历史会话」图标一键恢复；如需永久删除某条记录，可在历史会话列表中单独删除。
          </p>
        </div>
      </ModalDialog>
    </aside>
  );
}
