import { useEffect, useRef, useState } from 'react';
import { Play, Square, CheckCircle2, Clock, Loader2, Terminal, Cpu, Copy } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';

interface DetectedAgent {
  id: string;
  name: string;
  vendor?: string;
  installed?: boolean;
  version?: string;
  description?: string;
}

interface PipelineStage {
  id: string;
  title: string;
  desc: string;
  status?: string;
}

const DEFAULT_STAGES: PipelineStage[] = [
  { id: 's1', title: '1. 引脚与规格锁定', desc: '校验 spec.json / pinout.json 并同步 bsp_pinout.h' },
  { id: 's2', title: '2. 原理图与 PCB 合成', desc: '按真实符号与封装生成 .kicad_sch / .kicad_pcb / BOM' },
  { id: 's3', title: '3. DRC 自愈与投产文件', desc: '执行几何 DRC 自愈、2D/3D 渲染与 Gerber 导出' },
  { id: 's4', title: '4. C99 固件与多架构编译', desc: '生成外设驱动与状态机，编译链接统计 Flash/RAM' },
  { id: 's5', title: '5. 交付验收报告签署', desc: '汇总软硬件体检报告并打包交付压缩包' },
];

export function PipelineView() {
  const user = useStudioStore((s) => s.user);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const refreshActiveDetail = useStudioStore((s) => s.refreshActiveDetail);
  const runQuickAudit = useStudioStore((s) => s.runQuickAudit);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [pipelineId, setPipelineId] = useState('');
  const [status, setStatus] = useState<'idle' | 'running' | 'completed' | 'failed'>('idle');
  const [stages, setStages] = useState<PipelineStage[]>(DEFAULT_STAGES);
  const [logs, setLogs] = useState<string[]>([]);
  const pollRef = useRef<number | null>(null);

  // Admin-only local Coding CLI Agent orchestration
  const isAdmin = user?.role === 'admin';
  const [agents, setAgents] = useState<Record<string, DetectedAgent>>({});
  const [selectedAgentId, setSelectedAgentId] = useState('antigravity');
  const [agentTaskType, setAgentTaskType] = useState<'full' | 'pcb' | 'firmware'>('full');
  const [agentCmdPreview, setAgentCmdPreview] = useState('');
  const [agentTaskId, setAgentTaskId] = useState('');
  const [agentTaskStatus, setAgentTaskStatus] = useState('');
  const [agentTaskLog, setAgentTaskLog] = useState('');
  const agentPollRef = useRef<number | null>(null);

  useEffect(() => {
    if (!isAdmin) return;
    apiFetch<Record<string, DetectedAgent>>('/api/agents')
      .then((res) => {
        if (res && typeof res === 'object') setAgents(res);
      })
      .catch(() => {
        // Ignore
      });
  }, [isAdmin]);

  useEffect(() => {
    return () => {
      if (pollRef.current) window.clearInterval(pollRef.current);
      if (agentPollRef.current) window.clearInterval(agentPollRef.current);
    };
  }, []);

  const handlePreviewAgentCmd = async () => {
    if (!activeProjectDir) return;
    try {
      const res = await apiFetch<{ command?: string; cmd?: string; error?: string }>('/api/agents/command', {
        method: 'POST',
        body: JSON.stringify({
          agent_id: selectedAgentId,
          task_type: agentTaskType,
          project_dir: activeProjectDir,
        }),
      });
      setAgentCmdPreview(res.command || res.cmd || res.error || '');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '生成命令失败', 'error');
    }
  };

  const handleDispatchAgent = async () => {
    if (!activeProjectDir) {
      pushToast('请先选择工程', 'warn');
      return;
    }
    try {
      const res = await apiFetch<{ success?: boolean; task_id?: string; command?: string; error?: string }>(
        '/api/agents/dispatch',
        {
          method: 'POST',
          body: JSON.stringify({
            agent_id: selectedAgentId,
            task_type: agentTaskType,
            project_dir: activeProjectDir,
          }),
        },
      );
      if (!res.success || !res.task_id) {
        pushToast(res.error || 'Agent 派发失败', 'error');
        return;
      }
      setAgentTaskId(res.task_id);
      setAgentTaskStatus('running');
      if (res.command) setAgentCmdPreview(res.command);
      setAgentTaskLog(`已派发本机 ${selectedAgentId} 后台任务 (${res.task_id})...`);
      if (agentPollRef.current) window.clearInterval(agentPollRef.current);
      agentPollRef.current = window.setInterval(async () => {
        try {
          const st = await apiFetch<{ status?: string; output?: string; log?: string }>(
            `/api/agents/task/${encodeURIComponent(res.task_id!)}`,
          );
          if (st.output || st.log) setAgentTaskLog(st.output || st.log || '');
          if (st.status && st.status !== 'running') {
            if (agentPollRef.current) window.clearInterval(agentPollRef.current);
            setAgentTaskStatus(st.status);
            await refreshActiveDetail();
            pushToast(`Agent 后台任务已结束（状态：${st.status}）`, st.status === 'completed' || st.status === 'done' ? 'success' : 'info');
          }
        } catch {
          // Keep polling
        }
      }, 2000);
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '派发任务失败', 'error');
    }
  };

  const handleKillAgentTask = async () => {
    if (!agentTaskId) return;
    try {
      await apiFetch(`/api/agents/task/${encodeURIComponent(agentTaskId)}/kill`, { method: 'POST' });
      if (agentPollRef.current) window.clearInterval(agentPollRef.current);
      setAgentTaskStatus('killed');
      pushToast('已中止后台 Agent 任务', 'info');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '中止失败', 'error');
    }
  };

  const startPipeline = async () => {
    if (!activeProjectDir) {
      pushToast('请先选择或创建工程', 'warn');
      return;
    }
    setStatus('running');
    setLogs(['正在启动五阶段软硬件全自动协同流水线...']);
    try {
      const res = await apiFetch<{ success?: boolean; pipeline_id?: string; error?: string }>('/api/pipeline/start', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          mode: 'deterministic',
        }),
      });
      if (!res.success || !res.pipeline_id) {
        setStatus('failed');
        pushToast(res.error || '流水线启动失败', 'error');
        return;
      }
      const pid = res.pipeline_id;
      setPipelineId(pid);
      pollRef.current = window.setInterval(async () => {
        try {
          const st = await apiFetch<{
            status?: string;
            stages?: Array<{ name?: string; title?: string; status?: string; detail?: string }>;
            logs?: string[];
          }>(`/api/pipeline/status/${encodeURIComponent(pid)}`);
          if (st.logs) setLogs(st.logs);
          if (st.stages && st.stages.length > 0) {
            setStages(
              DEFAULT_STAGES.map((d, idx) => ({
                ...d,
                status: st.stages?.[idx]?.status || d.status,
              })),
            );
          }
          if (st.status === 'completed' || st.status === 'done' || st.status === 'success') {
            if (pollRef.current) window.clearInterval(pollRef.current);
            setStatus('completed');
            await refreshActiveDetail();
            void runQuickAudit();
            pushToast('全自动构建流水线已完成！', 'success');
          } else if (st.status === 'failed' || st.status === 'stopped' || st.status === 'error') {
            if (pollRef.current) window.clearInterval(pollRef.current);
            setStatus('failed');
          }
        } catch {
          // Keep polling
        }
      }, 1500);
    } catch (e) {
      setStatus('failed');
      pushToast(e instanceof Error ? e.message : '流水线请求失败', 'error');
    }
  };

  const stopPipeline = async () => {
    if (!pipelineId) return;
    try {
      await apiFetch(`/api/pipeline/stop/${encodeURIComponent(pipelineId)}`, { method: 'POST' });
      if (pollRef.current) window.clearInterval(pollRef.current);
      setStatus('idle');
      pushToast('已停止当前构建流水线', 'info');
    } catch {
      // Ignore
    }
  };

  return (
    <div className="max-w-6xl mx-auto p-4 sm:p-5 space-y-5 text-xs">
      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-base font-bold text-[var(--ink-primary)]">一键自动构建流水线</h1>
          <p className="text-[11px] text-[var(--ink-muted)] mt-0.5">
            按确定性工程标准顺序执行引脚锁定、原理图与 PCB 合成、DRC 自愈、C99 固件编译及交付签核
          </p>
        </div>
        <div className="flex items-center gap-2">
          {status === 'running' ? (
            <button
              type="button"
              onClick={() => void stopPipeline()}
              className="inline-flex items-center gap-1.5 px-4 h-8 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-semibold cursor-pointer"
            >
              <Square className="w-3 h-3 fill-current" aria-hidden="true" />
              停止构建
            </button>
          ) : (
            <button
              type="button"
              onClick={() => void startPipeline()}
              className="inline-flex items-center gap-1.5 px-4 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold cursor-pointer"
            >
              <Play className="w-3 h-3 fill-current" aria-hidden="true" />
              启动全自动构建
            </button>
          )}
        </div>
      </div>

      {/* 5 Stage Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
        {stages.map((st) => {
          const done = st.status === 'done' || st.status === 'completed' || st.status === 'pass';
          const active = st.status === 'running';
          return (
            <div
              key={st.id}
              className={`p-3.5 rounded-xl border bg-[var(--surface-panel)] space-y-2 ${
                done
                  ? 'border-emerald-300 dark:border-emerald-800'
                  : active
                    ? 'border-[var(--brand-primary)] ring-1 ring-[var(--brand-primary)]/40'
                    : 'border-[var(--border-hairline)]'
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="font-semibold text-[var(--ink-primary)]">{st.title}</span>
                {done ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0" aria-hidden="true" />
                ) : active ? (
                  <Loader2 className="w-4 h-4 text-[var(--brand-primary)] animate-spin shrink-0" aria-hidden="true" />
                ) : (
                  <Clock className="w-3.5 h-3.5 text-[var(--ink-muted)] shrink-0" aria-hidden="true" />
                )}
              </div>
              <p className="text-[11px] text-[var(--ink-muted)] leading-relaxed">{st.desc}</p>
            </div>
          );
        })}
      </div>

      {/* Live Output Console */}
      <div className="rounded-xl border border-[var(--border-hairline)] overflow-hidden bg-[var(--surface-panel)]">
        <div className="px-4 py-2 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 flex items-center gap-2 font-semibold text-[var(--ink-primary)]">
          <Terminal className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
          <span>流水线实时构建日志</span>
        </div>
        <pre className="code-surface-dark p-4 text-[11px] font-mono-code min-h-[220px] max-h-96 overflow-y-auto leading-relaxed">
          {logs.length > 0 ? logs.join('\n') : '等待启动构建流水线...'}
        </pre>
      </div>

      {/* Admin-only Local Coding CLI Agent Orchestration (Collapsible, zero clutter for normal users!) */}
      {isAdmin && (
        <details className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
          <summary className="px-4 py-2.5 cursor-pointer select-none flex items-center justify-between bg-[var(--surface-subtle)]/40 font-semibold text-[var(--ink-primary)]">
            <span className="inline-flex items-center gap-2">
              <Cpu className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
              本机多 Coding Agent 命令行调度（仅管理员）
            </span>
            <span className="text-[11px] font-normal text-[var(--ink-muted)]">
              已检测到 {Object.values(agents).filter((a) => a.installed).length}/{Object.keys(agents).length || 0} 个本机 CLI
            </span>
          </summary>
          <div className="p-4 space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2">
              {Object.entries(agents).map(([aid, ag]) => (
                <button
                  key={aid}
                  type="button"
                  onClick={() => setSelectedAgentId(aid)}
                  className={`text-left p-2.5 rounded-lg border transition cursor-pointer ${
                    selectedAgentId === aid
                      ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/40'
                      : 'border-[var(--border-hairline)] bg-[var(--surface-canvas)]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="font-semibold text-[var(--ink-primary)] truncate">{ag.name || aid}</span>
                    <span
                      className={`px-1.5 py-0.5 rounded-full text-[10px] font-semibold ${
                        ag.installed
                          ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                          : 'bg-[var(--surface-subtle)] text-[var(--ink-muted)]'
                      }`}
                    >
                      {ag.installed ? '就绪' : '未安装'}
                    </span>
                  </div>
                  <div className="text-[10px] text-[var(--ink-muted)] font-mono-code mt-0.5 truncate">
                    {ag.version || ag.vendor || aid}
                  </div>
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <select
                value={agentTaskType}
                onChange={(e) => setAgentTaskType(e.target.value as 'full' | 'pcb' | 'firmware')}
                className="h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs"
              >
                <option value="full">全链路协同任务 (PCB + 固件)</option>
                <option value="pcb">仅 PCB 硬件设计优化</option>
                <option value="firmware">仅 C99 固件驱动与编译</option>
              </select>
              <button
                type="button"
                onClick={() => void handlePreviewAgentCmd()}
                className="px-3 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] font-medium cursor-pointer"
              >
                预览 CLI 命令
              </button>
              {agentTaskStatus === 'running' ? (
                <button
                  type="button"
                  onClick={() => void handleKillAgentTask()}
                  className="inline-flex items-center gap-1 px-3 h-8 rounded-lg bg-rose-600 text-white font-semibold cursor-pointer"
                >
                  <Square className="w-3 h-3 fill-current" aria-hidden="true" />
                  中止后台 Agent
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => void handleDispatchAgent()}
                  className="inline-flex items-center gap-1 px-3 h-8 rounded-lg bg-[var(--brand-primary)] text-white font-semibold cursor-pointer"
                >
                  <Play className="w-3 h-3 fill-current" aria-hidden="true" />
                  后台派发执行
                </button>
              )}
            </div>

            {agentCmdPreview && (
              <div className="flex items-center gap-2 p-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] font-mono-code text-[11px]">
                <span className="flex-1 truncate text-[var(--ink-primary)]">{agentCmdPreview}</span>
                <button
                  type="button"
                  onClick={() => {
                    void navigator.clipboard.writeText(agentCmdPreview);
                    pushToast('已复制命令行', 'success');
                  }}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-[var(--border-hairline)] text-[var(--ink-secondary)] cursor-pointer shrink-0"
                >
                  <Copy className="w-3 h-3" aria-hidden="true" /> 复制
                </button>
              </div>
            )}

            {agentTaskLog && (
              <pre className="code-surface-dark p-3 rounded-lg text-[11px] font-mono-code max-h-52 overflow-y-auto whitespace-pre-wrap">
                {agentTaskLog}
              </pre>
            )}
          </div>
        </details>
      )}
    </div>
  );
}
