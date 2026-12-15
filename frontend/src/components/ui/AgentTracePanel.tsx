import React, { useState } from 'react';
import {
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  FileSearch,
  Loader2,
  Wrench,
  XCircle,
} from 'lucide-react';
import { CopilotToolTraceItem } from '@/types/api';

interface AgentTracePanelProps {
  items: CopilotToolTraceItem[];
  live?: boolean;
}

function getToolIcon(tool: string) {
  if (tool.includes('doc')) return <FileSearch className="w-3 h-3 shrink-0 text-sky-500" aria-hidden="true" />;
  if (tool.includes('skill')) return <BookOpen className="w-3 h-3 shrink-0 text-indigo-500" aria-hidden="true" />;
  if (tool.includes('drc') || tool.includes('jlc') || tool.includes('ssot')) {
    return <Cpu className="w-3 h-3 shrink-0 text-emerald-500" aria-hidden="true" />;
  }
  return <Wrench className="w-3 h-3 shrink-0 text-[var(--ink-muted)]" aria-hidden="true" />;
}

export const AgentTracePanel = React.memo(function AgentTracePanel({ items, live = false }: AgentTracePanelProps) {
  const [expanded, setExpanded] = useState(live);
  if (!items || items.length === 0) return null;

  const runningItem = live ? items.find((x) => x.status === 'running') : undefined;
  const isOpen = live ? true : expanded;

  const docCount = items.filter((x) => x.tool.includes('doc')).length;
  const skillCount = items.filter((x) => x.tool.includes('skill')).length;
  const doneCount = items.filter((x) => x.status === 'done').length;

  const summaryBits: string[] = [];
  if (docCount > 0) summaryBits.push(`读资料 ${docCount}`);
  if (skillCount > 0) summaryBits.push(`查技能 ${skillCount}`);
  const summaryMeta = summaryBits.length > 0 ? `（${summaryBits.join(' · ')}）` : '';

  return (
    <div className="mb-1.5 w-full max-w-[96%] rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] overflow-hidden text-[11px]">
      <button
        type="button"
        onClick={() => !live && setExpanded((v) => !v)}
        aria-expanded={isOpen}
        className={`w-full px-2.5 py-1.5 flex items-center justify-between gap-2 text-left ${
          live ? 'cursor-default' : 'hover:bg-[var(--surface-subtle)] cursor-pointer'
        }`}
      >
        <div className="flex items-center gap-1.5 min-w-0">
          {runningItem ? (
            <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--brand-primary)] shrink-0" aria-hidden="true" />
          ) : (
            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0" aria-hidden="true" />
          )}
          <span className="font-medium text-[var(--ink-secondary)] truncate">
            {runningItem
              ? runningItem.label
              : `已执行 ${doneCount}/${items.length} 个工程步骤${summaryMeta}`}
          </span>
        </div>
        {!live && (
          <span className="text-[var(--ink-muted)] shrink-0">
            {isOpen ? <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" /> : <ChevronRight className="w-3.5 h-3.5" aria-hidden="true" />}
          </span>
        )}
      </button>

      {isOpen && (
        <div className="px-2.5 pb-2 pt-1 border-t border-[var(--border-hairline)] space-y-1.5">
          {items.map((item, idx) => {
            const effStatus = !live && item.status === 'running' ? 'error' : item.status;
            return (
              <div key={item.call_id || idx} className="flex items-start gap-2">
                <span className="mt-0.5 shrink-0">
                  {effStatus === 'running' ? (
                    <Loader2 className="w-3 h-3 animate-spin text-[var(--brand-primary)]" aria-hidden="true" />
                  ) : effStatus === 'error' ? (
                    <XCircle className="w-3 h-3 text-rose-500" aria-hidden="true" />
                  ) : (
                    getToolIcon(item.tool)
                  )}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="text-[11px] font-medium text-[var(--ink-primary)] leading-snug break-words">
                    {item.label}
                  </div>
                  {(item.summary || (!live && item.status === 'running')) && (
                    <div className="text-[10px] text-[var(--ink-muted)] leading-snug break-words mt-0.5">
                      {item.summary || '已中止（未收到完成回调）'}
                    </div>
                  )}
                  {(item.detail || item.output) && (
                    <details className="mt-1">
                      <summary className="text-[10px] text-[var(--brand-ink)] hover:underline cursor-pointer select-none">
                        查看命令与输出
                      </summary>
                      <pre className="code-surface-dark mt-1 p-2 rounded text-[10px] font-mono-code max-h-36 overflow-auto leading-relaxed whitespace-pre-wrap break-all">
                        {item.detail ? `$ ${item.detail}\n` : ''}
                        {item.output || ''}
                      </pre>
                    </details>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
});
