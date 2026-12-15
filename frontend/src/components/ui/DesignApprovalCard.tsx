import { BoardRuleEvidence } from './BoardRuleEvidence';
import React, { useState } from 'react';
import { Check, MessageSquareText, X, AlertTriangle, CheckCircle2, Layers } from 'lucide-react';
import { CopilotApprovalProposal } from '@/types/api';

interface DesignApprovalCardProps {
  proposal: CopilotApprovalProposal;
  disabled?: boolean;
  onApprove: () => void;
  onFeedback: (feedback: string) => void;
  onCancel: () => void;
}

export function DesignApprovalCard({
  proposal,
  disabled = false,
  onApprove,
  onFeedback,
  onCancel,
}: DesignApprovalCardProps) {
  const [showFeedback, setShowFeedback] = useState(false);
  const [feedbackText, setFeedbackText] = useState('');

  const pinValid = proposal.pinout_check?.valid !== false;
  const pinErrors = proposal.pinout_check?.errors || [];
  const isSchematicStageOnly = proposal.run_place_and_route === false;

  const submitFeedback = () => {
    const clean = feedbackText.trim();
    if (!clean) return;
    onFeedback(clean);
    setFeedbackText('');
    setShowFeedback(false);
  };

  return (
    <div className="w-full max-w-[98%] rounded-xl border border-[var(--brand-primary)]/50 bg-[var(--surface-panel)] shadow-sm overflow-hidden text-xs">
      {/* Header */}
      <div className="px-3 py-2 bg-[var(--brand-soft)]/50 border-b border-[var(--border-hairline)] flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 min-w-0">
          <Layers className="w-3.5 h-3.5 text-[var(--brand-ink)] shrink-0" aria-hidden="true" />
          <span className="font-semibold text-[var(--ink-primary)] truncate">{proposal.title}</span>
        </div>
        <span className="shrink-0 px-1.5 py-0.5 rounded bg-[var(--surface-panel)] border border-[var(--border-hairline)] text-[10px] font-medium text-[var(--brand-ink)]">
          待确认
        </span>
      </div>

      {/* Body */}
      <div className="p-3 space-y-2.5">
        {proposal.summary && (
          <p className="text-[11px] text-[var(--ink-secondary)] leading-relaxed m-0 whitespace-pre-wrap break-words">{proposal.summary}</p>
        )}

        <div className="grid grid-cols-2 gap-1.5 text-[11px]">
          <div className="p-2 rounded-lg bg-[var(--surface-subtle)] border border-[var(--border-hairline)]">
            <div className="text-[10px] text-[var(--ink-muted)]">主控与封装</div>
            <div className="font-semibold text-[var(--ink-primary)] font-mono-code break-all mt-0.5">
              {proposal.mcu_model}
            </div>
            <div className="text-[10px] text-[var(--ink-secondary)]">{proposal.mcu_package}</div>
          </div>
          <div className="p-2 rounded-lg bg-[var(--surface-subtle)] border border-[var(--border-hairline)]">
            <div className="text-[10px] text-[var(--ink-muted)]">板框与叠层</div>
            <div className="font-semibold text-[var(--ink-primary)] mt-0.5">
              {proposal.width_mm}×{proposal.height_mm}mm · {proposal.layers} 层
            </div>
            <div className="text-[10px] text-[var(--ink-secondary)] font-mono-code truncate">
              {proposal.stackup_code || `${proposal.thickness_mm ?? 1.6}mm`}
            </div>
          </div>
        </div>

        {(proposal.input_power || proposal.pinout_count > 0) && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[var(--ink-secondary)]">
            {proposal.input_power && (
              <span>
                供电：<strong className="text-[var(--ink-primary)]">{proposal.input_power}</strong> → {proposal.operating_voltage || '3.3V'}
              </span>
            )}
            <span>
              引脚规划：<strong className="text-[var(--ink-primary)]">{proposal.pinout_count}</strong> 项
            </span>
          </div>
        )}

        {Boolean(proposal.book_findings?.length) && <BoardRuleEvidence findings={proposal.book_findings!} />}

        {/* Key Components */}
        {proposal.key_components && proposal.key_components.length > 0 && (
          <div className="space-y-1">
            <div className="text-[10px] font-semibold text-[var(--ink-muted)]">核心器件（立创商城）</div>
            <div className="flex flex-wrap gap-1">
              {proposal.key_components.slice(0, 8).map((c, idx) => (
                <span
                  key={`${c.ref}-${idx}`}
                  className="px-1.5 py-0.5 rounded bg-[var(--surface-subtle)] border border-[var(--border-hairline)] font-mono-code text-[10px] text-[var(--ink-primary)]"
                >
                  {c.ref}:{c.value}
                  {c.lcsc ? ` (${c.lcsc})` : ''}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Applied Skill Rules */}
        {proposal.skill_rules_applied && proposal.skill_rules_applied.length > 0 && (
          <div className="space-y-1">
            <div className="text-[10px] font-semibold text-[var(--ink-muted)]">已套用 PCB 技能规范</div>
            <ul className="pl-3.5 list-disc space-y-0.5 text-[10.5px] text-[var(--ink-secondary)] m-0">
              {proposal.skill_rules_applied.slice(0, 4).map((rule, i) => (
                <li key={i}>{rule}</li>
              ))}
            </ul>
          </div>
        )}

        {/* Pinout Precheck Status */}
        {!proposal.pro_review && <div
          className={`px-2.5 py-1.5 rounded-lg flex items-start gap-1.5 text-[11px] ${
            pinValid
              ? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
              : 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
          }`}
        >
          {pinValid ? (
            <CheckCircle2 className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
          ) : (
            <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
          )}
          <span className="leading-snug">
            {pinValid
              ? isSchematicStageOnly
                ? '引脚冲突与叠层预检通过，确认后将先生成原理图并完成 ERC / 企业原理图规范审计（您审阅锁图后再启动 PCB 布局布线）。'
                : '引脚冲突与叠层预检通过，确认后将执行嘉立创落图、布局布线与 DRC 核查。'
              : `预检提示：${pinErrors.join('；')}`}
          </span>
        </div>}

        {/* Feedback Input */}
        {showFeedback && (
          <div className="space-y-1.5 pt-1 border-t border-[var(--border-hairline)]">
            <textarea
              rows={2}
              value={feedbackText}
              onChange={(e) => setFeedbackText(e.target.value)}
              placeholder="输入修改意见，例如：板框改为 70x45mm，增加一个 Type-C 防静电保护..."
              className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[11px] text-[var(--ink-primary)] resize-none"
            />
            <div className="flex justify-end gap-1.5">
              <button
                type="button"
                onClick={() => setShowFeedback(false)}
                className="px-2.5 h-7 rounded-lg border border-[var(--border-hairline)] text-[11px] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer"
              >
                收起
              </button>
              <button
                type="button"
                disabled={disabled || !feedbackText.trim()}
                onClick={submitFeedback}
                className="px-2.5 h-7 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] disabled:opacity-45 text-white text-[11px] font-medium cursor-pointer"
              >
                提交修改意见
              </button>
            </div>
          </div>
        )}

        {/* Action Buttons */}
        <div className="flex items-center gap-1.5 pt-1">
          <button
            type="button"
            disabled={disabled}
            onClick={onApprove}
            className="flex-1 inline-flex items-center justify-center gap-1 h-8 px-2.5 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] disabled:opacity-50 text-white text-[11px] font-semibold cursor-pointer"
          >
            <Check className="w-3.5 h-3.5" aria-hidden="true" />
            <span>{proposal.approval_label || (isSchematicStageOnly ? '确认并先生成原理图' : '确认并生成 PCB')}</span>
          </button>
          <button
            type="button"
            disabled={disabled}
            onClick={() => setShowFeedback((v) => !v)}
            className="inline-flex items-center justify-center gap-1 h-8 px-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[var(--ink-primary)] text-[11px] font-medium cursor-pointer"
          >
            <MessageSquareText className="w-3.5 h-3.5" aria-hidden="true" />
            <span>修改</span>
          </button>
          <button
            type="button"
            disabled={disabled}
            onClick={onCancel}
            aria-label="取消本次方案"
            title="取消"
            className="inline-flex items-center justify-center w-8 h-8 rounded-lg border border-[var(--border-hairline)] text-[var(--ink-muted)] hover:bg-rose-500/10 hover:text-rose-500 cursor-pointer"
          >
            <X className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
        </div>
      </div>
    </div>
  );
}
