import { useEffect, useRef, useState } from 'react';
import { Play, Square, CheckCircle2, Clock, Loader2, Terminal } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';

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

  useEffect(() => {
    return () => {
      if (pollRef.current) window.clearInterval(pollRef.current);
    };
  }, []);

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

      {/* Admin-only note (no raw host shell command clutter for normal users!) */}
      {user?.role === 'admin' && (
        <div className="p-3 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 text-[11px] text-[var(--ink-muted)]">
          提示：管理员可在「智能助手（维吉尔）」右上角展开高级引擎选项切换本机命令行 Agent 调度；普通研发用户统一使用安全的标准确定性流水线与大模型直连。
        </div>
      )}
    </div>
  );
}
