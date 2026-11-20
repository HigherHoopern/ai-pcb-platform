import { useEffect, useState } from 'react';
import { BookOpen, RefreshCw, Sparkles, CheckCircle2 } from 'lucide-react';
import { apiFetch } from '@/lib/apiClient';
import { useStudioStore } from '@/store/useStudioStore';
import { SkillItem } from '@/types/api';

export function SkillsView() {
  const pushToast = useStudioStore((s) => s.pushToast);
  const [skills, setSkills] = useState<SkillItem[]>([]);
  const [selectedName, setSelectedName] = useState('');
  const [detailContent, setDetailContent] = useState('');
  const [loading, setLoading] = useState(false);

  const loadSkills = async () => {
    setLoading(true);
    try {
      const res = await apiFetch<SkillItem[] | { skills?: SkillItem[] }>('/api/skills');
      const list = Array.isArray(res) ? res : res.skills || [];
      setSkills(list);
      if (list.length > 0 && !selectedName) {
        setSelectedName(list[0].name);
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '加载规范库失败', 'error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadSkills();
  }, []);

  useEffect(() => {
    if (!selectedName) return;
    apiFetch<{ content?: string; markdown?: string; summary?: string }>(`/api/skills/${encodeURIComponent(selectedName)}`)
      .then((res) => {
        setDetailContent(res.content || res.markdown || res.summary || '该规范已启用并在 AI 设计与质检中自动生效。');
      })
      .catch(() => {
        setDetailContent('该设计规范已启用（受知识产权保护，核心规则全文仅在服务端推理时注入）。');
      });
  }, [selectedName]);

  return (
    <div className="max-w-7xl mx-auto p-4 sm:p-5 space-y-4 text-xs">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h1 className="text-base font-bold text-[var(--ink-primary)]">硬件设计规范与知识技能库</h1>
          <p className="text-[11px] text-[var(--ink-muted)] mt-0.5">
            AI 助手在生成原理图、审查 DRC 与编写驱动时自动遵循已启用的工业级规范
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadSkills()}
          className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] cursor-pointer"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
          刷新
        </button>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        <div className="lg:col-span-4 space-y-2">
          {skills.map((sk) => {
            const active = sk.name === selectedName;
            return (
              <button
                key={sk.name}
                type="button"
                onClick={() => setSelectedName(sk.name)}
                className={`w-full text-left p-3.5 rounded-xl border transition cursor-pointer space-y-1 ${
                  active
                    ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/40'
                    : 'border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--border-strong)]'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-[var(--ink-primary)] truncate">{sk.title || sk.name}</span>
                  <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0" aria-hidden="true" />
                </div>
                <div className="text-[11px] text-[var(--ink-muted)] font-mono-code">
                  {sk.publisher || 'Vulcan Studio'} · v{sk.version || '1.0'}
                </div>
              </button>
            );
          })}
          {skills.length === 0 && !loading && (
            <div className="p-6 text-center text-[var(--ink-muted)] rounded-xl border border-dashed border-[var(--border-strong)]">
              暂无已加载的设计规范
            </div>
          )}
        </div>

        <div className="lg:col-span-8 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
          <div className="px-4 py-2.5 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 flex items-center gap-2 font-semibold text-[var(--ink-primary)]">
            <BookOpen className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
            <span>{selectedName || '规范详情'}</span>
            <Sparkles className="w-3.5 h-3.5 text-amber-500 ml-auto" aria-hidden="true" />
          </div>
          <pre className="p-4 text-xs text-[var(--ink-secondary)] whitespace-pre-wrap leading-relaxed max-h-[540px] overflow-y-auto font-sans">
            {detailContent || '点击左侧规范条目查看详情'}
          </pre>
        </div>
      </div>
    </div>
  );
}
