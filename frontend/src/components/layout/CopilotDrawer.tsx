import React, { useEffect, useRef, useState } from 'react';
import {
  Sparkles,
  Send,
  Square,
  Trash2,
  X,
  RotateCcw,
  Loader2,
  SlidersHorizontal,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';
import { CopilotMessage, ProjectDetail } from '@/types/api';

const PHASE_LABELS = [
  '1/5 正在读取工程规格与引脚定义...',
  '2/5 正在分析电路拓扑与固件上下文...',
  '3/5 正在调用大模型推理修改方案...',
  '4/5 正在增量更新原理图 / PCB / 代码...',
  '5/5 正在同步规则检查与刷新视图...',
];

const QUICK_PROMPTS = [
  '检查当前板卡的供电与外设引脚是否存在风险',
  '优化当前 PCB 布局与 DRC 规则，并保留已锁定封装位置',
  '为所有尚未编写驱动的引脚补全 C99 外设驱动并验证编译',
];

export function CopilotDrawer() {
  const open = useStudioStore((s) => s.copilotOpen);
  const setOpen = useStudioStore((s) => s.setCopilotOpen);
  const user = useStudioStore((s) => s.user);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const activeTab = useStudioStore((s) => s.activeTab);
  const history = useStudioStore((s) => s.copilotHistory);
  const setHistory = useStudioStore((s) => s.setCopilotHistory);
  const draft = useStudioStore((s) => s.copilotDraft);
  const setDraft = useStudioStore((s) => s.setCopilotDraft);
  const setActiveDetail = useStudioStore((s) => s.setActiveDetail);
  const refreshActiveDetail = useStudioStore((s) => s.refreshActiveDetail);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [scope, setScope] = useState<'auto' | 'pcb' | 'firmware'>('auto');
  const [edaMode, setEdaMode] = useState<'kicad' | 'easyeda'>('kicad');
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [engineType, setEngineType] = useState<'llm' | 'agent'>('llm');
  const [sending, setSending] = useState(false);
  const [phaseIdx, setPhaseIdx] = useState(0);

  const abortRef = useRef<AbortController | null>(null);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [history, sending]);

  useEffect(() => {
    if (!sending) return;
    setPhaseIdx(0);
    const timer = window.setInterval(() => {
      setPhaseIdx((prev) => Math.min(prev + 1, PHASE_LABELS.length - 1));
    }, 2400);
    return () => window.clearInterval(timer);
  }, [sending]);

  if (!open) return null;

  const isAdmin = user?.role === 'admin';

  const safeHistory = Array.isArray(history) ? history : [];

  const sendMessage = async (textOverride?: string) => {
    const content = (textOverride ?? draft).trim();
    if (!content || sending) return;
    if (!activeProjectDir) {
      pushToast('请先选择或新建一个工程后再向智能助手提问', 'warn');
      return;
    }

    const optimisticUser: CopilotMessage = {
      role: 'user',
      content,
      timestamp: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
    };
    setHistory([...safeHistory, optimisticUser]);
    if (!textOverride) setDraft('');
    setSending(true);

    const ctrl = new AbortController();
    abortRef.current = ctrl;

    const moduleHint =
      scope !== 'auto'
        ? scope
        : activeTab === 'firmware'
          ? 'firmware'
          : 'pcb';

    try {
      const res = await apiFetch<{
        success?: boolean;
        reply?: string;
        history?: CopilotMessage[];
        detail?: ProjectDetail;
        actions_taken?: string[];
        changed_files?: string[];
        snapshot_id?: string;
        diff_text?: string;
        error?: string;
      }>('/api/copilot/chat', {
        method: 'POST',
        signal: ctrl.signal,
        body: JSON.stringify({
          project_dir: activeProjectDir,
          message: content,
          module: moduleHint,
          eda_mode: edaMode,
          engine_type: isAdmin ? engineType : 'llm',
        }),
      });

      if (Array.isArray(res.history) && res.history.length > 0) {
        const merged = res.history.map((m, idx) =>
          idx === res.history!.length - 1 && m.role === 'assistant'
            ? {
                ...m,
                actions_taken: m.actions_taken || res.actions_taken,
                changed_files: m.changed_files || res.changed_files,
                snapshot_id: m.snapshot_id || res.snapshot_id,
                diff_text: m.diff_text || res.diff_text,
              }
            : m,
        );
        setHistory(merged);
      } else {
        setHistory([
          ...safeHistory,
          optimisticUser,
          {
            role: 'assistant',
            content: res.reply || res.error || '已完成处理',
            actions_taken: res.actions_taken,
            changed_files: res.changed_files,
            snapshot_id: res.snapshot_id,
            diff_text: res.diff_text,
          },
        ]);
      }

      if (res.detail) {
        setActiveDetail(res.detail);
      } else if (res.changed_files && res.changed_files.length > 0) {
        await refreshActiveDetail();
      }
    } catch (e) {
      if ((e as Error).name === 'AbortError') {
        pushToast('已取消本次智能助手请求', 'info');
      } else {
        pushToast(e instanceof Error ? e.message : '请求失败', 'error');
      }
    } finally {
      abortRef.current = null;
      setSending(false);
    }
  };

  const handleCancel = () => {
    abortRef.current?.abort();
  };

  const handleClear = async () => {
    if (!activeProjectDir) return;
    try {
      await apiFetch('/api/copilot/clear', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir }),
      });
      setHistory([]);
      pushToast('已清空当前工程的对话历史', 'info');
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

  return (
    <aside
      aria-label="智能硬件助手"
      className="fixed xl:static top-12 bottom-7 right-0 z-30 w-[min(380px,92vw)] xl:w-[360px] shrink-0 border-l border-[var(--border-hairline)] bg-[var(--surface-panel)] flex flex-col shadow-2xl xl:shadow-none"
    >
      {/* Header */}
      <div className="px-3.5 py-2.5 border-b border-[var(--border-hairline)] flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <span className="w-7 h-7 rounded-lg bg-[var(--brand-soft)] text-[var(--brand-ink)] flex items-center justify-center shrink-0">
            <Sparkles className="w-4 h-4" aria-hidden="true" />
          </span>
          <div className="min-w-0">
            <div className="text-xs font-semibold text-[var(--ink-primary)] truncate">智能硬件助手 · 维吉尔</div>
            <div className="text-[11px] text-[var(--ink-muted)] truncate">支持原理图、PCB 与 C99 固件联动修改</div>
          </div>
        </div>
        <div className="flex items-center gap-1 shrink-0">
          {isAdmin && (
            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              title="高级引擎选项"
              aria-label="切换高级引擎选项"
              className="w-7 h-7 rounded-lg flex items-center justify-center text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] cursor-pointer"
            >
              <SlidersHorizontal className="w-3.5 h-3.5" aria-hidden="true" />
            </button>
          )}
          <button
            type="button"
            onClick={() => void handleClear()}
            title="清空对话"
            aria-label="清空对话"
            className="w-7 h-7 rounded-lg flex items-center justify-center text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] cursor-pointer"
          >
            <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
          <button
            type="button"
            onClick={() => setOpen(false)}
            title="收起面板"
            aria-label="收起智能助手"
            className="w-7 h-7 rounded-lg flex items-center justify-center text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] cursor-pointer"
          >
            <X className="w-4 h-4" aria-hidden="true" />
          </button>
        </div>
      </div>

      {/* Compact Scope Bar */}
      <div className="px-3.5 py-2 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 space-y-2">
        <div className="flex items-center gap-1 text-[11px]">
          <span className="text-[var(--ink-muted)] mr-1">作用范围:</span>
          {(
            [
              ['auto', '自动识别'],
              ['pcb', 'PCB 硬件'],
              ['firmware', 'C 固件'],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setScope(id)}
              className={`px-2 py-0.5 rounded-md font-medium cursor-pointer transition ${
                scope === id
                  ? 'bg-[var(--brand-primary)] text-white'
                  : 'text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)]'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="flex items-center justify-between gap-2 text-[11px] pt-1 border-t border-[var(--border-hairline)]">
          <div className="flex items-center gap-1">
            <span className="text-[var(--ink-muted)] mr-0.5">目标 EDA:</span>
            {(['kicad', 'easyeda'] as const).map((mode) => (
              <button
                key={mode}
                type="button"
                onClick={() => setEdaMode(mode)}
                className={`px-2 py-0.5 rounded-md font-medium cursor-pointer transition ${
                  edaMode === mode
                    ? 'bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold'
                    : 'text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)]'
                }`}
              >
                {mode === 'kicad' ? 'KiCad' : '嘉立创 EDA'}
              </button>
            ))}
          </div>
        </div>

        {isAdmin && showAdvanced && (
          <div className="flex items-center gap-2 text-[11px] pt-1 border-t border-[var(--border-hairline)]">
            <span className="text-[var(--ink-muted)]">执行引擎:</span>
            <select
              value={engineType}
              onChange={(e) => setEngineType(e.target.value as 'llm' | 'agent')}
              className="flex-1 px-2 py-1 rounded border border-[var(--border-strong)] bg-[var(--surface-panel)] text-xs"
            >
              <option value="llm">标准大模型直连（推荐）</option>
              <option value="agent">本机命令行 Agent 调度（仅管理员）</option>
            </select>
          </div>
        )}
      </div>

      {/* Messages */}
      <div className="flex-1 overflow-y-auto p-3.5 space-y-3 text-xs">
        {safeHistory.length === 0 ? (
          <div className="space-y-3 pt-2">
            <div className="p-3 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[var(--ink-secondary)] leading-relaxed">
              您好！直接用自然语言描述您想调整的板框尺寸、芯片替换、引脚变更或固件逻辑即可，每次修改都会自动保存可一键撤销的快照。
            </div>
            <div className="space-y-1.5">
              <div className="text-[11px] font-medium text-[var(--ink-muted)]">常用快捷指令：</div>
              {QUICK_PROMPTS.map((q) => (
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
          </div>
        ) : (
          safeHistory.map((m, idx) => (
            <div key={idx} className={`flex flex-col ${m.role === 'user' ? 'items-end' : 'items-start'}`}>
              <div
                className={`max-w-[92%] rounded-xl px-3 py-2 leading-relaxed whitespace-pre-wrap break-words ${
                  m.role === 'user'
                    ? 'bg-[var(--brand-primary)] text-white'
                    : 'bg-[var(--surface-subtle)] text-[var(--ink-primary)] border border-[var(--border-hairline)]'
                }`}
              >
                {typeof m.content === 'string' ? m.content : JSON.stringify(m.content)}
              </div>
              {m.role === 'assistant' && m.changed_files && m.changed_files.length > 0 && (
                <div className="mt-1.5 flex flex-wrap gap-1 max-w-[92%]">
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
                <details className="mt-1.5 w-full max-w-[95%] rounded-lg border border-[var(--border-hairline)] overflow-hidden bg-[var(--surface-canvas)]">
                  <summary className="px-2.5 py-1 text-[11px] font-medium text-[var(--brand-ink)] cursor-pointer select-none">
                    查看本次代码/版图变更 Diff ({m.changed_files?.length ?? 1} 处)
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
              {m.role === 'assistant' && m.snapshot_id && (
                <button
                  type="button"
                  onClick={() => void handleRollback(m.snapshot_id!)}
                  className="mt-1 inline-flex items-center gap-1 text-[11px] text-[var(--brand-ink)] hover:underline cursor-pointer"
                >
                  <RotateCcw className="w-3 h-3" aria-hidden="true" />
                  撤销此次改板/改码
                </button>
              )}
            </div>
          ))
        )}

        {sending && (
          <div className="p-3 rounded-xl border border-[var(--brand-primary)]/40 bg-[var(--brand-soft)]/40 text-[var(--brand-ink)] flex items-center gap-2">
            <Loader2 className="w-4 h-4 animate-spin shrink-0" aria-hidden="true" />
            <span className="text-[11px] font-medium">{PHASE_LABELS[phaseIdx]}</span>
          </div>
        )}
        <div ref={endRef} />
      </div>

      {/* Input Composer */}
      <div className="p-3 border-t border-[var(--border-hairline)] bg-[var(--surface-panel)] space-y-2">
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
          placeholder="输入设计需求或修改指令（Enter 发送，Shift+Enter 换行）..."
          className="w-full px-3 py-2 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)] resize-none"
        />
        <div className="flex items-center justify-between">
          <span className="text-[11px] text-[var(--ink-muted)]">
            {sending ? '正在执行协同任务...' : '自动联动当前工程'}
          </span>
          {sending ? (
            <button
              type="button"
              onClick={handleCancel}
              className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-xs font-semibold cursor-pointer"
            >
              <Square className="w-3 h-3 fill-current" aria-hidden="true" />
              <span>停止生成</span>
            </button>
          ) : (
            <button
              type="button"
              onClick={() => void sendMessage()}
              disabled={!draft.trim()}
              className="inline-flex items-center gap-1.5 px-3.5 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] disabled:opacity-45 text-white text-xs font-semibold cursor-pointer"
            >
              <Send className="w-3.5 h-3.5" aria-hidden="true" />
              <span>发送</span>
            </button>
          )}
        </div>
      </div>
    </aside>
  );
}
