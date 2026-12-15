import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import {
  BarChart3,
  Calendar,
  Clock,
  Copy,
  Filter,
  FolderKanban,
  Layers,
  Loader2,
  MessageSquareText,
  RefreshCw,
  Search,
  X,
  Zap,
} from 'lucide-react';
import { apiFetch } from '@/lib/apiClient';
import {
  AdminDailyUsageResponse,
  AdminRequestUsageLog,
  AdminRequestUsageResponse,
} from '@/types/api';
import { ModalDialog } from '@/components/ui/ModalDialog';

interface AdminUsageLogsPanelProps {
  onToast: (text: string, tone?: 'info' | 'success' | 'warn' | 'error') => void;
}

const ENGINE_LABELS: Record<string, string> = {
  antigravity_cli: 'Antigravity CLI',
  virgil_custom_agy: '定制版 agy',
  codex_cli: 'Codex CLI',
  claude_cli: 'Claude CLI',
  langgraph: 'LangGraph',
  direct_api: '直连 API',
};

function formatCompact(n?: number): string {
  const v = Number(n || 0);
  if (!Number.isFinite(v) || v <= 0) return '0';
  if (v >= 1_000_000_000) return `${(v / 1_000_000_000).toFixed(2)}B`;
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
  return String(Math.round(v));
}

function formatEngineBadge(engine: string): string {
  const key = (engine || '').trim().toLowerCase();
  return ENGINE_LABELS[key] || engine || 'LLM';
}

export function AdminUsageLogsPanel({ onToast }: AdminUsageLogsPanelProps) {
  const [days, setDays] = useState<7 | 30 | 90>(30);
  const [userFilter, setUserFilter] = useState('');
  const [projectFilter, setProjectFilter] = useState('');
  const [dateFilter, setDateFilter] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const [summaryMode, setSummaryMode] = useState<'by_project' | 'project_daily' | 'daily' | 'by_user'>('by_project');

  const [dailyData, setDailyData] = useState<AdminDailyUsageResponse | null>(null);
  const [reqData, setReqData] = useState<AdminRequestUsageResponse | null>(null);
  const [loadingDaily, setLoadingDaily] = useState(false);
  const [loadingReqs, setLoadingReqs] = useState(false);
  const [pageOffset, setPageOffset] = useState(0);
  const PAGE_LIMIT = 50;

  const [detailLog, setDetailLog] = useState<AdminRequestUsageLog | null>(null);
  const reqSectionRef = useRef<HTMLDivElement>(null);
  const summaryHeadingId = useId();

  const loadDaily = useCallback(async () => {
    setLoadingDaily(true);
    try {
      const qs = new URLSearchParams({ days: String(days) });
      if (userFilter) qs.set('username', userFilter);
      if (projectFilter) qs.set('project', projectFilter);
      const res = await apiFetch<AdminDailyUsageResponse>(`/api/admin/usage/daily?${qs.toString()}`);
      setDailyData(res);
    } catch (e) {
      onToast(e instanceof Error ? e.message : '加载每日 Token 统计失败', 'error');
    } finally {
      setLoadingDaily(false);
    }
  }, [days, userFilter, projectFilter, onToast]);

  const loadRequests = useCallback(async () => {
    setLoadingReqs(true);
    try {
      const qs = new URLSearchParams({
        limit: String(PAGE_LIMIT),
        offset: String(pageOffset),
      });
      if (userFilter) qs.set('username', userFilter);
      if (projectFilter) qs.set('project', projectFilter);
      if (dateFilter) qs.set('date', dateFilter);
      if (searchQuery) qs.set('q', searchQuery);
      const res = await apiFetch<AdminRequestUsageResponse>(`/api/admin/usage/requests?${qs.toString()}`);
      setReqData(res);
    } catch (e) {
      onToast(e instanceof Error ? e.message : '加载单次请求日志失败', 'error');
    } finally {
      setLoadingReqs(false);
    }
  }, [pageOffset, userFilter, projectFilter, dateFilter, searchQuery, onToast]);

  useEffect(() => {
    void loadDaily();
  }, [loadDaily]);

  useEffect(() => {
    void loadRequests();
  }, [loadRequests]);

  const handleRefreshAll = () => {
    void loadDaily();
    void loadRequests();
  };

  const handleApplySearch = (e: React.FormEvent) => {
    e.preventDefault();
    setPageOffset(0);
    setSearchQuery(searchInput.trim());
  };

  const handleDrillDown = (uname: string, day?: string, proj?: string) => {
    setUserFilter(uname);
    if (proj !== undefined) {
      setProjectFilter(proj);
    }
    if (day !== undefined) {
      setDateFilter(day);
    }
    setPageOffset(0);
    window.setTimeout(() => {
      reqSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 60);
  };

  const handleDrillDownProjectDaily = (projName: string) => {
    setProjectFilter(projName);
    setSummaryMode('project_daily');
    setPageOffset(0);
  };

  const handleCopyPrompt = async (txt: string) => {
    try {
      await navigator.clipboard.writeText(txt);
      onToast('已复制提问原文', 'success');
    } catch {
      onToast('复制失败，请手动选中复制', 'warn');
    }
  };

  const summary = dailyData?.summary;
  const dailyRows = dailyData?.daily_rows || [];
  const userTotals = dailyData?.user_totals || [];
  const projectDailyRows = dailyData?.project_daily_rows || [];
  const projectTotals = dailyData?.project_totals || [];
  const allUsers = dailyData?.users || [];
  const allProjects = dailyData?.projects || [];
  const reqItems = reqData?.items || [];
  const totalCount = reqData?.total_count || 0;
  const hasPrev = pageOffset > 0;
  const hasNext = pageOffset + PAGE_LIMIT < totalCount;

  return (
    <section className="space-y-4">
      {/* Header & Controls */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-bold text-[var(--ink-primary)]">Token 消耗统计与工程账本审计</h2>
          <p className="text-[11px] text-[var(--ink-muted)] mt-0.5">
            按 UTC+8 自然日汇总每个工程及每个用户的每日 Token 消耗与历史累计消耗，并完整审计每一次提问明细
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] p-0.5 text-xs">
            {([7, 30, 90] as const).map((d) => (
              <button
                key={d}
                type="button"
                onClick={() => setDays(d)}
                className={`px-2.5 h-7 rounded-md font-medium cursor-pointer transition ${
                  days === d
                    ? 'bg-[var(--brand-primary)] text-white'
                    : 'text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]'
                }`}
              >
                近 {d} 天
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={handleRefreshAll}
            disabled={loadingDaily || loadingReqs}
            className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-xs font-medium text-[var(--ink-secondary)] cursor-pointer disabled:opacity-60"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loadingDaily || loadingReqs ? 'animate-spin' : ''}`} />
            刷新
          </button>
        </div>
      </div>

      {/* Top KPI Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5 space-y-1">
          <div className="flex items-center justify-between text-[11px] text-[var(--ink-muted)]">
            <span>今日消耗 ({summary?.today_date || '今天'})</span>
            <Zap className="w-3.5 h-3.5 text-amber-500" aria-hidden="true" />
          </div>
          <div className="text-lg font-bold text-[var(--ink-primary)] tabular-nums">
            {summary?.today_raw_tokens_display || '0'}
          </div>
          <div className="text-[11px] text-[var(--ink-muted)] tabular-nums">
            等效 {summary?.today_weighted_tokens_display || '0'} · {summary?.today_requests || 0} 次请求
          </div>
        </div>

        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5 space-y-1">
          <div className="flex items-center justify-between text-[11px] text-[var(--ink-muted)]">
            <span>近 {days} 天原始 Token</span>
            <BarChart3 className="w-3.5 h-3.5 text-sky-500" aria-hidden="true" />
          </div>
          <div className="text-lg font-bold text-[var(--ink-primary)] tabular-nums">
            {summary?.period_raw_tokens_display || '0'}
          </div>
          <div className="text-[11px] text-[var(--ink-muted)] tabular-nums">
            加权等效 {summary?.period_weighted_tokens_display || '0'}
          </div>
        </div>

        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5 space-y-1">
          <div className="flex items-center justify-between text-[11px] text-[var(--ink-muted)]">
            <span>历史累计总消耗</span>
            <Layers className="w-3.5 h-3.5 text-purple-500" aria-hidden="true" />
          </div>
          <div className="text-lg font-bold text-[var(--ink-primary)] tabular-nums">
            {summary?.all_time_raw_tokens_display || summary?.period_raw_tokens_display || '0'}
          </div>
          <div className="text-[11px] text-[var(--ink-muted)] tabular-nums">
            等效 {summary?.all_time_weighted_tokens_display || '0'} · {(summary?.all_time_requests || 0).toLocaleString()} 次
          </div>
        </div>

        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5 space-y-1">
          <div className="flex items-center justify-between text-[11px] text-[var(--ink-muted)]">
            <span>近 {days} 天请求与超额</span>
            <MessageSquareText className="w-3.5 h-3.5 text-emerald-500" aria-hidden="true" />
          </div>
          <div className="text-lg font-bold text-[var(--ink-primary)] tabular-nums">
            {(summary?.period_requests || 0).toLocaleString()}
          </div>
          <div className="text-[11px] text-[var(--ink-muted)] tabular-nums">
            超额计费 ¥{(summary?.period_overage_cny || 0).toFixed(2)}
          </div>
        </div>

        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5 space-y-1">
          <div className="flex items-center justify-between text-[11px] text-[var(--ink-muted)]">
            <span>活跃工程 / 用户</span>
            <FolderKanban className="w-3.5 h-3.5 text-indigo-500" aria-hidden="true" />
          </div>
          <div className="text-lg font-bold text-[var(--ink-primary)] tabular-nums">
            {summary?.total_projects ?? projectTotals.length} 工程
          </div>
          <div className="text-[11px] text-[var(--ink-muted)] tabular-nums">
            近 {days} 天活跃 {summary?.active_projects ?? 0} 工程 · {summary?.active_users || 0} 用户
          </div>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3 flex flex-wrap items-center gap-2.5 text-xs">
        <div className="inline-flex items-center gap-1.5 text-[var(--ink-muted)]">
          <Filter className="w-3.5 h-3.5" aria-hidden="true" />
          <span>筛选</span>
        </div>

        <select
          aria-label="按工程筛选"
          value={projectFilter}
          onChange={(e) => {
            setProjectFilter(e.target.value);
            setPageOffset(0);
          }}
          className="h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs font-mono-code text-[var(--ink-primary)] max-w-[210px]"
        >
          <option value="">全部工程 ({allProjects.length})</option>
          {allProjects.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>

        <select
          aria-label="按用户筛选"
          value={userFilter}
          onChange={(e) => {
            setUserFilter(e.target.value);
            setPageOffset(0);
          }}
          className="h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
        >
          <option value="">全部用户</option>
          {allUsers.map((u) => (
            <option key={u} value={u}>
              {u}
            </option>
          ))}
        </select>

        <div className="inline-flex items-center gap-1.5">
          <Calendar className="w-3.5 h-3.5 text-[var(--ink-muted)]" aria-hidden="true" />
          <input
            type="date"
            aria-label="按日期筛选"
            value={dateFilter}
            onChange={(e) => {
              setDateFilter(e.target.value);
              setPageOffset(0);
            }}
            className="h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs font-mono-code text-[var(--ink-primary)]"
          />
        </div>

        <form onSubmit={handleApplySearch} className="flex-1 min-w-[200px] flex items-center gap-1.5">
          <div className="relative flex-1">
            <Search
              className="w-3.5 h-3.5 text-[var(--ink-muted)] absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none"
              aria-hidden="true"
            />
            <input
              type="text"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="搜索提问内容 / 用户名 / 模型 / 工程..."
              className="w-full h-8 pl-8 pr-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
            />
          </div>
          <button
            type="submit"
            className="px-3 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-medium cursor-pointer"
          >
            检索
          </button>
        </form>

        {(projectFilter || userFilter || dateFilter || searchQuery) && (
          <button
            type="button"
            onClick={() => {
              setProjectFilter('');
              setUserFilter('');
              setDateFilter('');
              setSearchInput('');
              setSearchQuery('');
              setPageOffset(0);
            }}
            className="inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] text-[11px] text-[var(--ink-secondary)] cursor-pointer"
          >
            <X className="w-3 h-3" aria-hidden="true" />
            清除筛选
          </button>
        )}
      </div>

      {/* Section 1: Project & User Token Consumption Tables */}
      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
        <div className="px-4 py-3 border-b border-[var(--border-hairline)] flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h3 id={summaryHeadingId} className="text-xs font-bold text-[var(--ink-primary)]">
              {summaryMode === 'by_project'
                ? '各工程累计 Token 消耗排行（今日 / 近周期 / 历史累计）'
                : summaryMode === 'project_daily'
                  ? `近 ${days} 天各工程每日 Token 消耗与截至当日累计`
                  : summaryMode === 'daily'
                    ? '每日每用户 Token 消耗明细'
                    : `近 ${days} 天各用户累计消耗排行`}
            </h3>
            <span className="text-[11px] text-[var(--ink-muted)]">
              (
              {summaryMode === 'by_project'
                ? `${projectTotals.length} 个工程`
                : summaryMode === 'project_daily'
                  ? `${projectDailyRows.length} 条工程日记录`
                  : summaryMode === 'daily'
                    ? `${dailyRows.length} 条日记录`
                    : `${userTotals.length} 位用户`}
              )
            </span>
          </div>

          <div className="inline-flex flex-wrap rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] p-0.5 text-[11px]">
            {(
              [
                ['by_project', '按工程累计'],
                ['project_daily', '按工程每日'],
                ['daily', '按用户每日'],
                ['by_user', '按用户汇总'],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setSummaryMode(key)}
                className={`px-2.5 py-1 rounded-md font-medium cursor-pointer ${
                  summaryMode === key
                    ? 'bg-[var(--surface-panel)] text-[var(--ink-primary)] shadow-xs'
                    : 'text-[var(--ink-muted)] hover:text-[var(--ink-primary)]'
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div
          tabIndex={0}
          role="region"
          aria-labelledby={summaryHeadingId}
          className="overflow-auto max-h-[480px] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--brand-primary)]"
        >
          {summaryMode === 'by_project' ? (
            <table className="w-full text-left text-xs border-separate border-spacing-0">
              <thead className="sticky top-0 z-10 bg-[var(--surface-subtle)] text-[11px] text-[var(--ink-muted)]">
                <tr>
                  <th scope="col" className="sticky left-0 z-20 bg-[var(--surface-subtle)] px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] whitespace-nowrap">工程名称</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] whitespace-nowrap">用户</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">活跃天数</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">今日消耗</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">近 {days} 天消耗</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">历史累计原始</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">历史累计等效</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] whitespace-nowrap">最近活跃</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-hairline)] tabular-nums">
                {loadingDaily && projectTotals.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="px-4 py-8 text-center text-[var(--ink-muted)]">
                      <Loader2 className="w-4 h-4 animate-spin inline mr-2" />
                      加载工程统计中...
                    </td>
                  </tr>
                ) : projectTotals.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="px-4 py-8 text-center text-[var(--ink-muted)]">
                      暂无工程 Token 消耗数据
                    </td>
                  </tr>
                ) : (
                  projectTotals.map((p) => (
                    <tr key={p.project_name} className="hover:bg-[var(--surface-subtle)]/50 transition-colors">
                      <th
                        scope="row"
                        className="sticky left-0 z-[1] bg-[var(--surface-panel)] px-3.5 py-2.5 font-mono-code font-semibold text-[var(--ink-primary)] whitespace-nowrap border-b border-[var(--border-hairline)]"
                        title={p.project_dir || p.project_name}
                      >
                        {p.project_name}
                      </th>
                      <td className="px-3.5 py-2.5 text-[var(--ink-secondary)] whitespace-nowrap border-b border-[var(--border-hairline)]">
                        {p.users.slice(0, 3).join(', ') || '-'}
                        {p.users.length > 3 && <span className="text-[var(--ink-muted)]"> +{p.users.length - 3}</span>}
                      </td>
                      <td className="px-3.5 py-2.5 text-right text-[var(--ink-secondary)] border-b border-[var(--border-hairline)]">
                        {p.active_days} 天
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right border-b border-[var(--border-hairline)] whitespace-nowrap"
                        title={`今日原始 ${p.today_total_tokens.toLocaleString()} / 等效 ${p.today_weighted_tokens.toLocaleString()}`}
                      >
                        <div className={p.today_total_tokens > 0 ? 'font-semibold text-amber-500' : 'text-[var(--ink-muted)]'}>
                          {p.today_total_tokens > 0 ? p.today_total_tokens_display : '0'}
                        </div>
                        {p.today_requests > 0 && (
                          <div className="text-[10px] text-[var(--ink-muted)]">
                            等效 {p.today_weighted_tokens_display} · {p.today_requests}次
                          </div>
                        )}
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right border-b border-[var(--border-hairline)] whitespace-nowrap"
                        title={`近 ${days} 天原始 ${p.period_total_tokens.toLocaleString()} / 等效 ${p.period_weighted_tokens.toLocaleString()}`}
                      >
                        <div className="font-medium text-[var(--ink-primary)]">{p.period_total_tokens_display}</div>
                        <div className="text-[10px] text-[var(--ink-muted)]">
                          等效 {p.period_weighted_tokens_display} · {p.period_requests}次
                        </div>
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right font-semibold text-[var(--ink-primary)] border-b border-[var(--border-hairline)] whitespace-nowrap"
                        title={`历史累计原始 ${p.cumulative_total_tokens.toLocaleString()}（入 ${p.cumulative_prompt_tokens.toLocaleString()} / 出 ${p.cumulative_completion_tokens.toLocaleString()} / 思 ${p.cumulative_thinking_tokens.toLocaleString()} / 缓 ${p.cumulative_cached_tokens.toLocaleString()}）`}
                      >
                        <div>{p.cumulative_total_tokens_display}</div>
                        <div className="text-[10px] font-normal text-[var(--ink-muted)]">
                          共 {p.cumulative_requests.toLocaleString()} 次请求
                        </div>
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right font-semibold text-[var(--brand-ink)] border-b border-[var(--border-hairline)] whitespace-nowrap"
                        title={p.cumulative_weighted_tokens.toLocaleString()}
                      >
                        {p.cumulative_weighted_tokens_display}
                      </td>
                      <td className="px-3.5 py-2.5 font-mono-code text-[11px] text-[var(--ink-muted)] whitespace-nowrap border-b border-[var(--border-hairline)]">
                        {p.last_active_at || '-'}
                      </td>
                      <td className="px-3.5 py-2.5 text-right whitespace-nowrap border-b border-[var(--border-hairline)] space-x-2">
                        <button
                          type="button"
                          onClick={() => handleDrillDownProjectDaily(p.project_name)}
                          className="text-[11px] font-medium text-sky-500 hover:underline cursor-pointer"
                        >
                          每日明细
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDrillDown('', '', p.project_name)}
                          className="text-[11px] font-medium text-[var(--brand-ink)] hover:underline cursor-pointer"
                        >
                          查日志
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          ) : summaryMode === 'project_daily' ? (
            <table className="w-full text-left text-xs border-separate border-spacing-0">
              <thead className="sticky top-0 z-10 bg-[var(--surface-subtle)] text-[11px] text-[var(--ink-muted)]">
                <tr>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] whitespace-nowrap">日期</th>
                  <th scope="col" className="sticky left-0 z-20 bg-[var(--surface-subtle)] px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] whitespace-nowrap">工程名称</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] whitespace-nowrap">用户</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">请求数</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">当日输入</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">当日输出 / 思考</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">当日原始 Token</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">当日等效</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">截至当日累计</th>
                  <th scope="col" className="px-3.5 py-2.5 font-medium border-b border-[var(--border-hairline)] text-right whitespace-nowrap">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-hairline)] tabular-nums">
                {loadingDaily && projectDailyRows.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="px-4 py-8 text-center text-[var(--ink-muted)]">
                      <Loader2 className="w-4 h-4 animate-spin inline mr-2" />
                      加载工程日统计中...
                    </td>
                  </tr>
                ) : projectDailyRows.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="px-4 py-8 text-center text-[var(--ink-muted)]">
                      暂无该周期内的工程每日 Token 消耗记录
                    </td>
                  </tr>
                ) : (
                  projectDailyRows.map((row) => (
                    <tr
                      key={`${row.date}_${row.project_name}`}
                      className="hover:bg-[var(--surface-subtle)]/50 transition-colors"
                    >
                      <td className="px-3.5 py-2.5 font-mono-code text-[var(--ink-secondary)] whitespace-nowrap border-b border-[var(--border-hairline)]">
                        {row.date}
                      </td>
                      <th
                        scope="row"
                        className="sticky left-0 z-[1] bg-[var(--surface-panel)] px-3.5 py-2.5 font-mono-code font-semibold text-[var(--ink-primary)] whitespace-nowrap border-b border-[var(--border-hairline)]"
                        title={row.project_dir || row.project_name}
                      >
                        {row.project_name}
                      </th>
                      <td className="px-3.5 py-2.5 text-[var(--ink-secondary)] whitespace-nowrap border-b border-[var(--border-hairline)]">
                        {row.users.join(', ') || '-'}
                      </td>
                      <td className="px-3.5 py-2.5 text-right text-[var(--ink-secondary)] border-b border-[var(--border-hairline)]">
                        {row.requests.toLocaleString()}
                      </td>
                      <td className="px-3.5 py-2.5 text-right text-[var(--ink-secondary)] border-b border-[var(--border-hairline)]" title={row.prompt_tokens.toLocaleString()}>
                        {formatCompact(row.prompt_tokens)}
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right text-[var(--ink-secondary)] border-b border-[var(--border-hairline)]"
                        title={`输出 ${row.completion_tokens.toLocaleString()} / 思考 ${row.thinking_tokens.toLocaleString()}`}
                      >
                        {formatCompact(row.completion_tokens)}
                        {row.thinking_tokens > 0 && (
                          <span className="text-[10px] text-[var(--ink-muted)] ml-1">
                            (思 {formatCompact(row.thinking_tokens)})
                          </span>
                        )}
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right font-semibold text-[var(--ink-primary)] border-b border-[var(--border-hairline)]"
                        title={row.total_tokens.toLocaleString()}
                      >
                        {row.total_tokens_display}
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right font-semibold text-[var(--brand-ink)] border-b border-[var(--border-hairline)]"
                        title={row.weighted_tokens.toLocaleString()}
                      >
                        {row.weighted_tokens_display}
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right border-b border-[var(--border-hairline)] whitespace-nowrap"
                        title={`截至 ${row.date} 该工程累计原始 ${row.running_total_tokens.toLocaleString()} / 等效 ${row.running_weighted_tokens.toLocaleString()}（总累计 ${row.project_cumulative_total_tokens.toLocaleString()}）`}
                      >
                        <div className="font-semibold text-purple-400">{row.running_total_tokens_display}</div>
                        <div className="text-[10px] text-[var(--ink-muted)]">等效 {row.running_weighted_tokens_display}</div>
                      </td>
                      <td className="px-3.5 py-2.5 text-right whitespace-nowrap border-b border-[var(--border-hairline)]">
                        <button
                          type="button"
                          onClick={() => handleDrillDown('', row.date, row.project_name)}
                          className="text-[11px] font-medium text-[var(--brand-ink)] hover:underline cursor-pointer"
                        >
                          查当天提问
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          ) : summaryMode === 'daily' ? (
            <table className="w-full text-left text-xs">
              <thead className="bg-[var(--surface-subtle)]/70 text-[11px] text-[var(--ink-muted)] border-b border-[var(--border-hairline)]">
                <tr>
                  <th className="px-3.5 py-2.5 font-medium">日期</th>
                  <th className="px-3.5 py-2.5 font-medium">用户</th>
                  <th className="px-3.5 py-2.5 font-medium">版本</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">请求数</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">输入</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">输出 / 思考</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">缓存命中</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">原始总 Token</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">等效计费</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-hairline)] tabular-nums">
                {loadingDaily && dailyRows.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="px-4 py-8 text-center text-[var(--ink-muted)]">
                      <Loader2 className="w-4 h-4 animate-spin inline mr-2" />
                      加载统计中...
                    </td>
                  </tr>
                ) : dailyRows.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="px-4 py-8 text-center text-[var(--ink-muted)]">
                      暂无该周期内的 Token 消耗记录
                    </td>
                  </tr>
                ) : (
                  dailyRows.map((row) => (
                    <tr
                      key={`${row.date}_${row.username}`}
                      className="hover:bg-[var(--surface-subtle)]/50 transition-colors"
                    >
                      <td className="px-3.5 py-2.5 font-mono-code text-[var(--ink-secondary)] whitespace-nowrap">
                        {row.date}
                      </td>
                      <td className="px-3.5 py-2.5 font-semibold text-[var(--ink-primary)] whitespace-nowrap">
                        {row.username}
                      </td>
                      <td className="px-3.5 py-2.5 whitespace-nowrap">
                        <span
                          className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                            row.plan_tier === 'pro'
                              ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                              : 'bg-sky-500/15 text-sky-600 dark:text-sky-400'
                          }`}
                        >
                          {row.plan_tier === 'pro' ? '专业版' : '标准版'}
                        </span>
                      </td>
                      <td className="px-3.5 py-2.5 text-right text-[var(--ink-secondary)]">
                        {row.requests.toLocaleString()}
                      </td>
                      <td className="px-3.5 py-2.5 text-right text-[var(--ink-secondary)]" title={row.prompt_tokens.toLocaleString()}>
                        {formatCompact(row.prompt_tokens)}
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right text-[var(--ink-secondary)]"
                        title={`输出 ${row.completion_tokens.toLocaleString()} / 思考 ${row.thinking_tokens.toLocaleString()}`}
                      >
                        {formatCompact(row.completion_tokens)}
                        {row.thinking_tokens > 0 && (
                          <span className="text-[10px] text-[var(--ink-muted)] ml-1">
                            (思 {formatCompact(row.thinking_tokens)})
                          </span>
                        )}
                      </td>
                      <td className="px-3.5 py-2.5 text-right text-emerald-600 dark:text-emerald-400">
                        {row.cached_tokens > 0 ? formatCompact(row.cached_tokens) : '-'}
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right font-semibold text-[var(--ink-primary)]"
                        title={row.total_tokens.toLocaleString()}
                      >
                        {row.total_tokens_display}
                      </td>
                      <td
                        className="px-3.5 py-2.5 text-right font-semibold text-[var(--brand-ink)]"
                        title={row.weighted_tokens.toLocaleString()}
                      >
                        {row.weighted_tokens_display}
                      </td>
                      <td className="px-3.5 py-2.5 text-right whitespace-nowrap">
                        <button
                          type="button"
                          onClick={() => handleDrillDown(row.username, row.date)}
                          className="text-[11px] font-medium text-[var(--brand-ink)] hover:underline cursor-pointer"
                        >
                          查当天提问
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          ) : (
            <table className="w-full text-left text-xs">
              <thead className="bg-[var(--surface-subtle)]/70 text-[11px] text-[var(--ink-muted)] border-b border-[var(--border-hairline)]">
                <tr>
                  <th className="px-3.5 py-2.5 font-medium">用户</th>
                  <th className="px-3.5 py-2.5 font-medium">版本</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">总请求数</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">输入</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">输出 / 思考</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">原始总 Token</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">等效计费</th>
                  <th className="px-3.5 py-2.5 font-medium">最近活跃</th>
                  <th className="px-3.5 py-2.5 font-medium text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-hairline)] tabular-nums">
                {userTotals.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="px-4 py-8 text-center text-[var(--ink-muted)]">
                      暂无用户消耗数据
                    </td>
                  </tr>
                ) : (
                  userTotals.map((u) => (
                    <tr key={u.username} className="hover:bg-[var(--surface-subtle)]/50">
                      <td className="px-3.5 py-2.5 font-semibold text-[var(--ink-primary)]">{u.username}</td>
                      <td className="px-3.5 py-2.5">
                        <span
                          className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                            u.plan_tier === 'pro'
                              ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                              : 'bg-sky-500/15 text-sky-600 dark:text-sky-400'
                          }`}
                        >
                          {u.plan_tier === 'pro' ? '专业版' : '标准版'}
                        </span>
                      </td>
                      <td className="px-3.5 py-2.5 text-right">{u.requests.toLocaleString()}</td>
                      <td className="px-3.5 py-2.5 text-right">{formatCompact(u.prompt_tokens)}</td>
                      <td className="px-3.5 py-2.5 text-right">
                        {formatCompact(u.completion_tokens)}
                        {u.thinking_tokens > 0 && (
                          <span className="text-[10px] text-[var(--ink-muted)] ml-1">
                            (思 {formatCompact(u.thinking_tokens)})
                          </span>
                        )}
                      </td>
                      <td className="px-3.5 py-2.5 text-right font-semibold text-[var(--ink-primary)]">
                        {u.total_tokens_display}
                      </td>
                      <td className="px-3.5 py-2.5 text-right font-semibold text-[var(--brand-ink)]">
                        {u.weighted_tokens_display}
                      </td>
                      <td className="px-3.5 py-2.5 font-mono-code text-[11px] text-[var(--ink-muted)]">
                        {u.last_active_at || '-'}
                      </td>
                      <td className="px-3.5 py-2.5 text-right">
                        <button
                          type="button"
                          onClick={() => handleDrillDown(u.username, '')}
                          className="text-[11px] font-medium text-[var(--brand-ink)] hover:underline cursor-pointer"
                        >
                          查看记录
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {/* Section 2: Per-Request Token & Prompt Audit Table */}
      <div
        ref={reqSectionRef}
        className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden"
      >
        <div className="px-4 py-3 border-b border-[var(--border-hairline)] flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-xs font-bold text-[var(--ink-primary)]">每次请求 Token 消耗与用户提问明细</h3>
            <span className="text-[11px] text-[var(--ink-muted)]">
              共 {totalCount.toLocaleString()} 条
              {projectFilter ? ` · 工程: ${projectFilter}` : ''}
              {userFilter ? ` · 用户: ${userFilter}` : ''}
              {dateFilter ? ` · 日期: ${dateFilter}` : ''}
              {searchQuery ? ` · 关键词: "${searchQuery}"` : ''}
            </span>
          </div>

          <div className="flex items-center gap-1.5 text-[11px]">
            <button
              type="button"
              disabled={!hasPrev || loadingReqs}
              onClick={() => setPageOffset((o) => Math.max(0, o - PAGE_LIMIT))}
              className="px-2.5 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] disabled:opacity-40 cursor-pointer"
            >
              上一页
            </button>
            <span className="px-1.5 text-[var(--ink-muted)] tabular-nums">
              {totalCount === 0
                ? '0 / 0'
                : `${pageOffset + 1}-${Math.min(pageOffset + PAGE_LIMIT, totalCount)} / ${totalCount}`}
            </span>
            <button
              type="button"
              disabled={!hasNext || loadingReqs}
              onClick={() => setPageOffset((o) => o + PAGE_LIMIT)}
              className="px-2.5 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-canvas)] disabled:opacity-40 cursor-pointer"
            >
              下一页
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[var(--surface-subtle)]/70 text-[11px] text-[var(--ink-muted)] border-b border-[var(--border-hairline)]">
              <tr>
                <th className="px-3.5 py-2.5 font-medium whitespace-nowrap">时间 (UTC+8)</th>
                <th className="px-3.5 py-2.5 font-medium whitespace-nowrap">用户 / 工程</th>
                <th className="px-3.5 py-2.5 font-medium whitespace-nowrap">引擎与模型</th>
                <th className="px-3.5 py-2.5 font-medium min-w-[260px]">用户提问内容</th>
                <th className="px-3.5 py-2.5 font-medium text-right whitespace-nowrap">原始 Token</th>
                <th className="px-3.5 py-2.5 font-medium text-right whitespace-nowrap">等效 Token</th>
                <th className="px-3.5 py-2.5 font-medium text-right whitespace-nowrap">耗时</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-hairline)]">
              {loadingReqs && reqItems.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-8 text-center text-[var(--ink-muted)]">
                    <Loader2 className="w-4 h-4 animate-spin inline mr-2" />
                    加载请求日志中...
                  </td>
                </tr>
              ) : reqItems.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-8 text-center text-[var(--ink-muted)]">
                    没有符合条件的请求日志
                  </td>
                </tr>
              ) : (
                reqItems.map((item) => (
                  <tr
                    key={item.id}
                    className="hover:bg-[var(--surface-subtle)]/50 transition-colors align-top"
                  >
                    <td className="px-3.5 py-2.5 font-mono-code text-[11px] text-[var(--ink-secondary)] whitespace-nowrap">
                      <div>{item.time_cn || item.created_at}</div>
                      <div className="text-[10px] text-[var(--ink-muted)]">#{item.id}</div>
                    </td>
                    <td className="px-3.5 py-2.5 whitespace-nowrap">
                      <div className="flex items-center gap-1.5">
                        <span className="font-semibold text-[var(--ink-primary)]">{item.username}</span>
                        <span
                          className={`px-1 py-0.5 rounded text-[9px] font-semibold ${
                            item.plan_tier === 'pro'
                              ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                              : 'bg-sky-500/15 text-sky-600 dark:text-sky-400'
                          }`}
                        >
                          {item.plan_tier === 'pro' ? 'Pro' : 'Std'}
                        </span>
                      </div>
                      {item.project_name && (
                        <button
                          type="button"
                          onClick={() => {
                            setProjectFilter(item.project_name);
                            setPageOffset(0);
                          }}
                          title="按此工程筛选"
                          className="text-[10px] text-[var(--ink-muted)] hover:text-[var(--brand-ink)] hover:underline font-mono-code truncate max-w-[140px] block cursor-pointer"
                        >
                          {item.project_name}
                        </button>
                      )}
                    </td>
                    <td className="px-3.5 py-2.5 whitespace-nowrap">
                      <span className="inline-block px-1.5 py-0.5 rounded bg-[var(--surface-canvas)] border border-[var(--border-hairline)] text-[10px] font-medium text-[var(--ink-secondary)]">
                        {formatEngineBadge(item.engine_type)}
                      </span>
                      <div className="text-[10px] font-mono-code text-[var(--ink-muted)] mt-0.5 truncate max-w-[170px]" title={item.model_name}>
                        {item.model_name || '-'}
                      </div>
                    </td>
                    <td className="px-3.5 py-2.5 max-w-[420px]">
                      {item.user_prompt ? (
                        <button
                          type="button"
                          onClick={() => setDetailLog(item)}
                          className="text-left group cursor-pointer w-full"
                        >
                          <div className="text-xs text-[var(--ink-primary)] line-clamp-2 break-words group-hover:text-[var(--brand-ink)]">
                            {item.user_prompt}
                          </div>
                          {item.user_prompt.length > 80 && (
                            <span className="text-[10px] text-[var(--brand-ink)] group-hover:underline">
                              查看完整提问
                            </span>
                          )}
                        </button>
                      ) : (
                        <span className="text-[11px] italic text-[var(--ink-muted)]">
                          （系统任务 / 历史无提问字段 · {item.task_type}）
                        </span>
                      )}
                    </td>
                    <td className="px-3.5 py-2.5 text-right whitespace-nowrap tabular-nums">
                      <div className="font-semibold text-[var(--ink-primary)]" title={item.total_tokens.toLocaleString()}>
                        {item.total_tokens_display}
                      </div>
                      <div className="text-[10px] text-[var(--ink-muted)]">
                        入 {formatCompact(item.prompt_tokens)} · 出 {formatCompact(item.completion_tokens)}
                        {item.thinking_tokens > 0 ? ` · 思 ${formatCompact(item.thinking_tokens)}` : ''}
                        {item.cached_tokens > 0 ? ` · 缓 ${formatCompact(item.cached_tokens)}` : ''}
                      </div>
                    </td>
                    <td className="px-3.5 py-2.5 text-right whitespace-nowrap tabular-nums">
                      <div className="font-semibold text-[var(--brand-ink)]" title={item.weighted_tokens.toLocaleString()}>
                        {item.weighted_tokens_display}
                      </div>
                      <div className="text-[10px] text-[var(--ink-muted)]">×{item.weight_multiplier}</div>
                    </td>
                    <td className="px-3.5 py-2.5 text-right whitespace-nowrap tabular-nums text-[var(--ink-secondary)]">
                      {item.latency_ms > 0 ? (
                        <span className="inline-flex items-center gap-1">
                          <Clock className="w-3 h-3 text-[var(--ink-muted)]" aria-hidden="true" />
                          {(item.latency_ms / 1000).toFixed(1)}s
                        </span>
                      ) : (
                        '-'
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Full Prompt & Request Detail Modal */}
      <ModalDialog
        open={Boolean(detailLog)}
        onClose={() => setDetailLog(null)}
        title={`请求明细 #${detailLog?.id || ''} · ${detailLog?.username || ''}`}
        maxWidthClass="w-[min(680px,calc(100vw-2rem))]"
        footer={
          <>
            {detailLog?.user_prompt && (
              <button
                type="button"
                onClick={() => void handleCopyPrompt(detailLog.user_prompt)}
                className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg border border-[var(--border-strong)] text-xs font-medium text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] cursor-pointer"
              >
                <Copy className="w-3.5 h-3.5" aria-hidden="true" />
                复制提问
              </button>
            )}
            <button
              type="button"
              onClick={() => setDetailLog(null)}
              className="px-4 h-8 rounded-lg bg-[var(--brand-primary)] text-white text-xs font-semibold cursor-pointer"
            >
              关闭
            </button>
          </>
        }
      >
        {detailLog && (
          <div className="space-y-3 text-xs">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] p-3 tabular-nums">
              <div>
                <div className="text-[10px] text-[var(--ink-muted)]">时间 (UTC+8)</div>
                <div className="font-mono-code text-[11px] font-medium mt-0.5">{detailLog.time_cn}</div>
              </div>
              <div>
                <div className="text-[10px] text-[var(--ink-muted)]">引擎 / 模型</div>
                <div className="font-mono-code text-[11px] font-medium mt-0.5 truncate" title={detailLog.model_name}>
                  {formatEngineBadge(detailLog.engine_type)} · {detailLog.model_name}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-[var(--ink-muted)]">原始 Token</div>
                <div className="font-semibold text-[var(--ink-primary)] mt-0.5">
                  {detailLog.total_tokens.toLocaleString()}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-[var(--ink-muted)]">等效计费 Token</div>
                <div className="font-semibold text-[var(--brand-ink)] mt-0.5">
                  {detailLog.weighted_tokens.toLocaleString()} (×{detailLog.weight_multiplier})
                </div>
              </div>
              <div>
                <div className="text-[10px] text-[var(--ink-muted)]">输入 / 输出</div>
                <div className="font-mono-code text-[11px] mt-0.5">
                  {detailLog.prompt_tokens.toLocaleString()} / {detailLog.completion_tokens.toLocaleString()}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-[var(--ink-muted)]">思考 / 缓存</div>
                <div className="font-mono-code text-[11px] mt-0.5">
                  {detailLog.thinking_tokens.toLocaleString()} / {detailLog.cached_tokens.toLocaleString()}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-[var(--ink-muted)]">耗时</div>
                <div className="font-mono-code text-[11px] mt-0.5">
                  {detailLog.latency_ms > 0 ? `${(detailLog.latency_ms / 1000).toFixed(2)}s` : '-'}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-[var(--ink-muted)]">会话 ID</div>
                <div className="font-mono-code text-[11px] mt-0.5 truncate" title={detailLog.session_id}>
                  {detailLog.session_id || '-'}
                </div>
              </div>
            </div>

            {detailLog.project_dir && (
              <div className="text-[11px] text-[var(--ink-muted)] font-mono-code break-all">
                工程目录：{detailLog.project_dir}
              </div>
            )}

            <div className="space-y-1">
              <div className="text-[11px] font-semibold text-[var(--ink-secondary)]">用户提问原文</div>
              <pre className="p-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)] whitespace-pre-wrap break-words max-h-72 overflow-auto font-sans leading-relaxed">
                {detailLog.user_prompt || '（无提问正文）'}
              </pre>
            </div>
          </div>
        )}
      </ModalDialog>
    </section>
  );
}
