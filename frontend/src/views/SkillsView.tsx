import { useEffect, useMemo, useRef, useState } from 'react';
import {
  BookOpen,
  RefreshCw,
  Sparkles,
  CheckCircle2,
  Upload,
  FileText,
  Download,
  ExternalLink,
  Search,
  Power,
  Trash2,
  Loader2,
  ChevronDown,
  ChevronUp,
  Link2,
  Terminal,
  Layers,
} from 'lucide-react';
import { apiFetch } from '@/lib/apiClient';
import { useStudioStore } from '@/store/useStudioStore';
import {
  ExternalSkillSite,
  SkillDetail,
  SkillItem,
  SkillsMarketplaceResponse,
} from '@/types/api';

type FilterMode = 'all' | 'installed' | 'marketplace' | 'pcb' | 'firmware' | 'jlc';
type DocTab = 'skill_md' | 'cheatsheet_md' | 'patterns_md' | 'distill_log';

function suggestSkillSlug(filename: string): string {
  const stem = filename.replace(/\.[^.]+$/, '');
  const ascii = stem
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 36);
  return ascii ? `${ascii}-skill` : 'custom-hardware-skill';
}

export function SkillsView() {
  const pushToast = useStudioStore((s) => s.pushToast);

  const [installed, setInstalled] = useState<SkillItem[]>([]);
  const [marketplace, setMarketplace] = useState<SkillItem[]>([]);
  const [externalSites, setExternalSites] = useState<ExternalSkillSite[]>([]);
  const [loading, setLoading] = useState(false);

  const [selectedName, setSelectedName] = useState('');
  const [selectedDetail, setSelectedDetail] = useState<SkillDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [docTab, setDocTab] = useState<DocTab>('skill_md');

  // Search & category filter
  const [query, setQuery] = useState('');
  const [filterMode, setFilterMode] = useState<FilterMode>('all');

  // Knowledge Distiller (PDF/Word/Excel/MD -> Skill)
  const [distillPanelOpen, setDistillPanelOpen] = useState(true);
  const [distillFile, setDistillFile] = useState<File | null>(null);
  const [skillSlug, setSkillSlug] = useState('pcb-design-skill');
  const [distilling, setDistilling] = useState(false);
  const [distillElapsed, setDistillElapsed] = useState(0);
  const [distillStatusText, setDistillStatusText] = useState('');
  const [distillLog, setDistillLog] = useState('');
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  // External GitHub / URL import
  const [importPanelOpen, setImportPanelOpen] = useState(false);
  const [extUrl, setExtUrl] = useState('');
  const [extCustomName, setExtCustomName] = useState('');
  const [installingId, setInstallingId] = useState('');
  const [togglingName, setTogglingName] = useState('');

  const loadSkills = async (selectTarget?: string) => {
    setLoading(true);
    try {
      const res = await apiFetch<SkillsMarketplaceResponse>('/api/skills/marketplace');
      const inst = Array.isArray(res.installed) ? res.installed : [];
      const mkt = Array.isArray(res.marketplace) ? res.marketplace : [];
      const sites = Array.isArray(res.external_sites) ? res.external_sites : [];
      setInstalled(inst);
      setMarketplace(mkt);
      setExternalSites(sites);

      if (selectTarget) {
        setSelectedName(selectTarget);
      } else if (!selectedName && inst.length > 0) {
        setSelectedName(inst[0].name || inst[0].id || '');
      }
    } catch {
      try {
        const fallback = await apiFetch<SkillItem[] | { skills?: SkillItem[] }>('/api/skills');
        const list = Array.isArray(fallback) ? fallback : fallback.skills || [];
        setInstalled(list);
        if (!selectedName && list.length > 0) {
          setSelectedName(list[0].name || list[0].id || '');
        }
      } catch (e) {
        pushToast(e instanceof Error ? e.message : '加载规范库失败', 'error');
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadSkills();
  }, []);

  const loadSkillDetail = async (name: string) => {
    if (!name) return;
    setLoadingDetail(true);
    try {
      const res = await apiFetch<SkillDetail>(`/api/skills/${encodeURIComponent(name)}`);
      setSelectedDetail(res);
    } catch {
      const fallbackMeta =
        installed.find((s) => (s.name || s.id) === name) ||
        marketplace.find((s) => (s.id || s.name) === name) ||
        null;
      setSelectedDetail(
        fallbackMeta
          ? {
              ...fallbackMeta,
              skill_md: '该设计规范已启用（受知识产权保护，核心规则全文仅在服务端推理时注入）。',
            }
          : null,
      );
    } finally {
      setLoadingDetail(false);
    }
  };

  useEffect(() => {
    if (selectedName) {
      void loadSkillDetail(selectedName);
    }
  }, [selectedName]);

  // Live timer while distilling
  useEffect(() => {
    if (!distilling) return;
    const id = window.setInterval(() => {
      setDistillElapsed((s) => s + 1);
    }, 1000);
    return () => window.clearInterval(id);
  }, [distilling]);

  const distillStageHint = useMemo(() => {
    if (distillElapsed <= 4) return '阶段 1/4：解析文档目录结构与章节正文...';
    if (distillElapsed <= 60) return '阶段 2/4：大模型跨章节萃取核心工艺参数与速查表 (cheatsheet.md)...';
    if (distillElapsed <= 120) return '阶段 3/4：萃取工程设计模式与典型制造反模式 (patterns.md)...';
    return '阶段 4/4：生成全书章节导读与 SKILL.md 技能路由索引...';
  }, [distillElapsed]);

  const handleSelectDistillFile = (file: File | null) => {
    if (!file) return;
    setDistillFile(file);
    setSkillSlug(suggestSkillSlug(file.name));
    const sizeMB = (file.size / (1024 * 1024)).toFixed(2);
    setDistillStatusText(`已选文件：${file.name} (${sizeMB} MB) — 点击右侧「开始 AI 蒸馏」生成标准 Skill`);
  };

  const handleStartDistill = async () => {
    if (!distillFile) {
      pushToast('请先选择需要蒸馏的规范手册、芯片 Datasheet 或文档文件', 'warn');
      return;
    }
    const cleanName = skillSlug.trim() || suggestSkillSlug(distillFile.name);
    setSkillSlug(cleanName);
    setDistilling(true);
    setDistillElapsed(0);
    setDistillStatusText('');
    setDistillLog(
      `[Knowledge-to-Skill Distiller]\n源文件: ${distillFile.name} (${(distillFile.size / (1024 * 1024)).toFixed(2)} MB)\n目标技能: skills/${cleanName}/\n正在解析文档并调用模型跨章节萃取 SKILL.md / cheatsheet.md / patterns.md，请稍候...`,
    );
    setDocTab('distill_log');

    const fd = new FormData();
    fd.append('file', distillFile);
    fd.append('skill_name', cleanName);

    try {
      const res = await apiFetch<{ success?: boolean; log?: string; skill_name?: string; error?: string }>(
        '/api/distill',
        {
          method: 'POST',
          body: fd,
        },
      );
      const finalName = res.skill_name || cleanName;
      setDistillLog(res.log || (res.success ? '蒸馏完成' : res.error || '蒸馏未成功'));
      if (res.success) {
        setDistillStatusText(
          `蒸馏完成！已生成 skills/${finalName}/（含 SKILL.md、cheatsheet.md、patterns.md）并自动注册到规范库`,
        );
        pushToast(`资料已成功蒸馏并安装为 Skill「${finalName}」`, 'success');
        await loadSkills(finalName);
        await loadSkillDetail(finalName);
        setDocTab('skill_md');
      } else {
        setDistillStatusText('蒸馏执行遇到异常，请查看右侧「蒸馏日志」排查原因');
        pushToast('知识蒸馏未通过，请查看蒸馏日志', 'warn');
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : '蒸馏请求失败';
      setDistillLog(`蒸馏请求异常：${msg}`);
      setDistillStatusText(`蒸馏失败：${msg}`);
      pushToast(msg, 'error');
    } finally {
      setDistilling(false);
    }
  };

  const handleInstallMarketplace = async (skillId: string) => {
    setInstallingId(skillId);
    try {
      const res = await apiFetch<{ success?: boolean; skill_name?: string; message?: string; error?: string }>(
        '/api/skills/install',
        {
          method: 'POST',
          body: JSON.stringify({ skill_id: skillId }),
        },
      );
      if (res.success) {
        const target = res.skill_name || skillId;
        pushToast(res.message || `已安装规范插件 ${target}`, 'success');
        await loadSkills(target);
        await loadSkillDetail(target);
      } else {
        pushToast(res.error || '安装失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '安装失败', 'error');
    } finally {
      setInstallingId('');
    }
  };

  const handleInstallFromUrl = async () => {
    const url = extUrl.trim();
    if (!url) {
      pushToast('请输入 GitHub 仓库地址、owner/repo 或 SKILL.md 链接', 'warn');
      return;
    }
    setInstallingId('__ext_url__');
    try {
      const res = await apiFetch<{ success?: boolean; skill_name?: string; message?: string; error?: string }>(
        '/api/skills/install',
        {
          method: 'POST',
          body: JSON.stringify({
            repo_or_url: url,
            custom_name: extCustomName.trim(),
          }),
        },
      );
      if (res.success) {
        const target = res.skill_name || extCustomName.trim();
        pushToast(res.message || `已从外部源导入 Skill ${target}`, 'success');
        setExtUrl('');
        setExtCustomName('');
        await loadSkills(target || undefined);
        if (target) await loadSkillDetail(target);
      } else {
        pushToast(res.error || '外部导入失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '外部导入失败', 'error');
    } finally {
      setInstallingId('');
    }
  };

  const handleToggleEnabled = async (name: string, nextEnabled: boolean) => {
    setTogglingName(name);
    try {
      const res = await apiFetch<{ success?: boolean; error?: string }>('/api/skills/toggle', {
        method: 'POST',
        body: JSON.stringify({ skill_name: name, enabled: nextEnabled }),
      });
      if (res.success) {
        pushToast(nextEnabled ? `已启用规范「${name}」` : `已停用规范「${name}」`, 'success');
        await loadSkills(selectedName);
        if (selectedName === name) await loadSkillDetail(name);
      } else {
        pushToast(res.error || '切换状态失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '切换状态失败', 'error');
    } finally {
      setTogglingName('');
    }
  };

  const handleUninstall = async (name: string) => {
    if (!window.confirm(`确认卸载规范插件「${name}」吗？卸载后 AI 助手将不再注入该规范。`)) return;
    setTogglingName(name);
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/skills/uninstall', {
        method: 'POST',
        body: JSON.stringify({ skill_name: name }),
      });
      if (res.success) {
        pushToast(res.message || `已卸载规范「${name}」`, 'success');
        setSelectedName('');
        setSelectedDetail(null);
        await loadSkills();
      } else {
        pushToast(res.error || '卸载失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '卸载失败', 'error');
    } finally {
      setTogglingName('');
    }
  };

  const matchesFilter = (item: SkillItem, isInstalledList: boolean) => {
    const q = query.trim().toLowerCase();
    if (q) {
      const hay = `${item.name || ''} ${item.id || ''} ${item.title || ''} ${item.summary || ''} ${item.publisher || ''} ${(item.tags || []).join(' ')}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    if (filterMode === 'installed') return isInstalledList;
    if (filterMode === 'marketplace') return !isInstalledList;
    if (filterMode === 'pcb') return item.category === 'pcb' || item.category === 'emc' || item.category === 'kicad';
    if (filterMode === 'firmware') return item.category === 'firmware' || item.category === 'mcu';
    if (filterMode === 'jlc') return item.category === 'jlc';
    return true;
  };

  const filteredInstalled = useMemo(
    () => installed.filter((it) => matchesFilter(it, true)),
    [installed, query, filterMode],
  );
  const filteredMarketplace = useMemo(
    () => marketplace.filter((it) => !it.installed && matchesFilter(it, false)),
    [marketplace, query, filterMode],
  );

  const activeDocText = useMemo(() => {
    if (docTab === 'distill_log') {
      return distillLog || '上传资料并启动知识蒸馏后，这里会实时展示跨章节解析与提取日志。';
    }
    if (!selectedDetail) return '点击左侧规范条目查看完整内容。';
    if (docTab === 'skill_md') {
      return (
        selectedDetail.skill_md ||
        selectedDetail.content ||
        selectedDetail.markdown ||
        selectedDetail.summary ||
        '该规范已启用并在 AI 设计与质检中自动生效。'
      );
    }
    if (docTab === 'cheatsheet_md') {
      return selectedDetail.cheatsheet_md || '当前规范暂未附带独立参数速查表 (cheatsheet.md)。';
    }
    return selectedDetail.patterns_md || '当前规范暂未附带独立工程模式集 (patterns.md)。';
  }, [docTab, distillLog, selectedDetail]);

  const filterChips: Array<{ id: FilterMode; label: string }> = [
    { id: 'all', label: '全部' },
    { id: 'installed', label: `已安装 (${installed.length})` },
    { id: 'marketplace', label: `推荐库 (${marketplace.filter((m) => !m.installed).length})` },
    { id: 'pcb', label: 'PCB' },
    { id: 'jlc', label: '嘉立创' },
    { id: 'firmware', label: 'C99 固件' },
  ];

  return (
    <div className="max-w-7xl mx-auto p-4 sm:p-5 space-y-4 text-xs">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-base font-bold text-[var(--ink-primary)]">规范库与知识蒸馏（Skill 中心）</h1>
            <span className="px-2 py-0.5 rounded-full bg-[var(--brand-soft)] text-[var(--brand-ink)] font-mono-code text-[11px] font-semibold">
              已启用 {installed.filter((s) => s.enabled !== false).length}/{installed.length}
            </span>
          </div>
          <p className="text-[11px] text-[var(--ink-muted)] mt-0.5">
            把 PDF 手册、芯片 Datasheet、Word/Excel/Markdown 资料一键蒸馏成结构化 Skill，自动注入 AI 原理图、PCB 与固件协同设计
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            aria-pressed={distillPanelOpen}
            onClick={() => setDistillPanelOpen((v) => !v)}
            className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold cursor-pointer"
          >
            <Upload className="w-3.5 h-3.5" aria-hidden="true" />
            <span>资料蒸馏成 Skill</span>
            {distillPanelOpen ? <ChevronUp className="w-3.5 h-3.5" aria-hidden="true" /> : <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />}
          </button>

          <button
            type="button"
            aria-pressed={importPanelOpen}
            onClick={() => setImportPanelOpen((v) => !v)}
            className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[var(--ink-primary)] font-medium cursor-pointer"
          >
            <Link2 className="w-3.5 h-3.5" aria-hidden="true" />
            <span>从 GitHub / URL 导入</span>
          </button>

          <button
            type="button"
            onClick={() => void loadSkills()}
            className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[var(--ink-secondary)] cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            刷新
          </button>
        </div>
      </div>

      {/* Knowledge-to-Skill Distiller Card (Directly Visible!) */}
      {distillPanelOpen && (
        <div className="rounded-xl border border-[var(--brand-primary)]/35 bg-[var(--surface-panel)] p-4 space-y-3 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="w-7 h-7 rounded-lg bg-[var(--brand-soft)] text-[var(--brand-ink)] flex items-center justify-center">
                <Sparkles className="w-4 h-4" aria-hidden="true" />
              </span>
              <div>
                <div className="font-semibold text-[var(--ink-primary)]">
                  资料蒸馏引擎（Knowledge-to-Skill Distiller）
                </div>
                <div className="text-[11px] text-[var(--ink-muted)]">
                  上传 PDF（支持带书签目录全书）/ Word / Excel / Markdown / TXT，自动萃取 <code className="font-mono-code">SKILL.md</code> + <code className="font-mono-code">cheatsheet.md</code> + <code className="font-mono-code">patterns.md</code>
                </div>
              </div>
            </div>
            {distilling && (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-[var(--brand-soft)] text-[var(--brand-ink)] font-mono-code text-[11px] font-semibold">
                <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                蒸馏中 · {distillElapsed}s
              </span>
            )}
          </div>

          <div className="grid grid-cols-1 md:grid-cols-12 gap-3 items-stretch">
            {/* Dropzone */}
            <div
              onDragOver={(e) => {
                e.preventDefault();
                setDragOver(true);
              }}
              onDragLeave={() => setDragOver(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragOver(false);
                const f = e.dataTransfer.files?.[0] || null;
                handleSelectDistillFile(f);
              }}
              onClick={() => fileInputRef.current?.click()}
              className={`md:col-span-5 rounded-xl border-2 border-dashed px-3.5 py-3 flex items-center gap-3 cursor-pointer transition ${
                dragOver
                  ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/50'
                  : 'border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:border-[var(--brand-primary)]'
              }`}
            >
              <input
                ref={fileInputRef}
                type="file"
                accept=".pdf,.doc,.docx,.xls,.xlsx,.md,.markdown,.txt"
                onChange={(e) => handleSelectDistillFile(e.target.files?.[0] || null)}
                className="hidden"
              />
              <FileText className="w-5 h-5 text-[var(--brand-primary)] shrink-0" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <div className="font-semibold text-[var(--ink-primary)] truncate">
                  {distillFile ? distillFile.name : '点击选择或拖拽技术资料到这里'}
                </div>
                <div className="text-[11px] text-[var(--ink-muted)] mt-0.5 truncate">
                  {distillFile
                    ? `${(distillFile.size / (1024 * 1024)).toFixed(2)} MB · 点击可更换文件`
                    : '支持 PDF / Word / Excel / Markdown / TXT'}
                </div>
              </div>
            </div>

            {/* Skill Slug */}
            <label className="md:col-span-4 flex flex-col justify-center gap-1">
              <span className="text-[11px] font-medium text-[var(--ink-secondary)]">
                目标 Skill 标识（英文与短横线，如 <code className="font-mono-code">stm32-hal-skill</code>）
              </span>
              <input
                type="text"
                value={skillSlug}
                onChange={(e) => setSkillSlug(e.target.value)}
                placeholder="pcb-design-skill"
                className="h-9 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-xs text-[var(--ink-primary)]"
              />
            </label>

            {/* Start Button */}
            <div className="md:col-span-3 flex items-end">
              <button
                type="button"
                disabled={distilling || !distillFile}
                onClick={() => void handleStartDistill()}
                className="w-full h-9 inline-flex items-center justify-center gap-1.5 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold disabled:opacity-50 cursor-pointer transition"
              >
                {distilling ? (
                  <>
                    <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                    <span>AI 跨章节蒸馏中...</span>
                  </>
                ) : (
                  <>
                    <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>开始 AI 蒸馏并安装</span>
                  </>
                )}
              </button>
            </div>
          </div>

          {(distilling || distillStatusText) && (
            <div className="px-3 py-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[11px] font-mono-code text-[var(--brand-ink)] flex flex-wrap items-center justify-between gap-2">
              <span>{distilling ? `[${distillElapsed}s] ${distillStageHint}` : distillStatusText}</span>
              {distillLog && (
                <button
                  type="button"
                  onClick={() => setDocTab('distill_log')}
                  className="underline font-sans font-semibold cursor-pointer"
                >
                  查看蒸馏日志
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {/* Optional External GitHub / URL Import Card */}
      {importPanelOpen && (
        <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 space-y-3">
          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            <span className="text-[var(--ink-muted)] font-medium">常用开源 Skill 社区：</span>
            {(externalSites.length > 0
              ? externalSites
              : [
                  { id: 'skills_sh', name: 'Skills.sh', url: 'https://skills.sh' },
                  { id: 'anthropic', name: 'Anthropic Skills', url: 'https://github.com/anthropics/skills' },
                  { id: 'clawhub', name: 'GitHub Agent Skills', url: 'https://github.com/topics/agent-skills' },
                  { id: 'smithery', name: 'Smithery', url: 'https://smithery.ai' },
                ]
            ).map((site) => (
              <a
                key={site.id}
                href={site.url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-canvas)] hover:border-[var(--brand-primary)] text-[var(--ink-secondary)] font-mono-code"
              >
                <span>{site.name}</span>
                <ExternalLink className="w-3 h-3 opacity-70" aria-hidden="true" />
              </a>
            ))}
          </div>

          <div className="flex flex-wrap md:flex-nowrap items-center gap-2">
            <input
              type="text"
              value={extUrl}
              onChange={(e) => setExtUrl(e.target.value)}
              placeholder="输入 GitHub 仓库链接、owner/repo 或 Raw SKILL.md 链接..."
              className="flex-1 min-w-[220px] h-8 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-xs text-[var(--ink-primary)]"
            />
            <input
              type="text"
              value={extCustomName}
              onChange={(e) => setExtCustomName(e.target.value)}
              placeholder="可选别名"
              className="w-full md:w-40 h-8 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-xs text-[var(--ink-primary)]"
            />
            <button
              type="button"
              disabled={installingId === '__ext_url__'}
              onClick={() => void handleInstallFromUrl()}
              className="inline-flex items-center gap-1.5 px-3.5 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold disabled:opacity-60 whitespace-nowrap cursor-pointer"
            >
              {installingId === '__ext_url__' ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
              ) : (
                <Download className="w-3.5 h-3.5" aria-hidden="true" />
              )}
              下载安装
            </button>
          </div>
        </div>
      )}

      {/* Main Split: Left Registry & Marketplace + Right Multi-Doc Viewer */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        {/* Left List */}
        <div className="lg:col-span-5 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-3.5 space-y-3">
          {/* Search + Filter */}
          <div className="space-y-2">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-[var(--ink-muted)] absolute left-3 top-1/2 -translate-y-1/2" aria-hidden="true" />
              <input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索已安装或推荐规范（如 嘉立创 / STM32 / EMC）..."
                className="w-full h-8 pl-8 pr-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs text-[var(--ink-primary)]"
              />
            </div>

            <div role="toolbar" aria-label="规范库分类筛选" className="flex flex-wrap items-center gap-1.5">
              {filterChips.map((chip) => (
                <button
                  key={chip.id}
                  type="button"
                  aria-pressed={filterMode === chip.id}
                  onClick={() => setFilterMode(chip.id)}
                  className="px-2.5 py-1 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[11px] font-medium text-[var(--ink-secondary)] hover:text-[var(--ink-primary)] cursor-pointer transition"
                >
                  {chip.label}
                </button>
              ))}
            </div>
          </div>

          {/* Installed Skills */}
          {filteredInstalled.length > 0 && (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between px-1 text-[11px] font-semibold text-[var(--ink-muted)]">
                <span>已安装规范</span>
                <span className="font-mono-code text-emerald-600 dark:text-emerald-400">{filteredInstalled.length}</span>
              </div>
              <div className="space-y-1.5 max-h-[280px] overflow-y-auto pr-0.5">
                {filteredInstalled.map((sk) => {
                  const key = sk.name || sk.id || '';
                  const active = key === selectedName;
                  const isEnabled = sk.enabled !== false;
                  return (
                    <button
                      key={key}
                      type="button"
                      onClick={() => {
                        setSelectedName(key);
                        if (docTab === 'distill_log') setDocTab('skill_md');
                      }}
                      className={`w-full text-left p-3 rounded-xl border transition cursor-pointer space-y-1 ${
                        active
                          ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/50'
                          : 'border-[var(--border-hairline)] bg-[var(--surface-canvas)] hover:border-[var(--border-strong)]'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-[var(--ink-primary)] truncate">{sk.title || key}</span>
                        <span
                          className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[10px] font-semibold shrink-0 ${
                            isEnabled
                              ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                              : 'bg-[var(--surface-subtle)] text-[var(--ink-muted)]'
                          }`}
                        >
                          <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
                          {isEnabled ? '已启用' : '已停用'}
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-2 text-[11px] text-[var(--ink-muted)] font-mono-code">
                        <span className="truncate">{sk.source_site || sk.publisher || '本地蒸馏'} · v{sk.version || '1.0'}</span>
                        {typeof sk.chapters_count === 'number' && sk.chapters_count > 0 && (
                          <span className="shrink-0">{sk.chapters_count} 章节</span>
                        )}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* Marketplace Catalog */}
          {filteredMarketplace.length > 0 && (
            <div className="space-y-1.5 pt-2 border-t border-[var(--border-hairline)]">
              <div className="flex items-center justify-between px-1 text-[11px] font-semibold text-[var(--ink-muted)]">
                <span>行业精选推荐规范库</span>
                <span className="font-mono-code">{filteredMarketplace.length}</span>
              </div>
              <div className="space-y-1.5 max-h-[340px] overflow-y-auto pr-0.5">
                {filteredMarketplace.map((mk) => {
                  const key = mk.id || mk.name;
                  const active = key === selectedName;
                  return (
                    <div
                      key={key}
                      onClick={() => {
                        setSelectedName(key);
                        if (docTab === 'distill_log') setDocTab('skill_md');
                      }}
                      className={`p-3 rounded-xl border transition cursor-pointer space-y-1.5 ${
                        active
                          ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/45'
                          : 'border-[var(--border-hairline)] bg-[var(--surface-canvas)] hover:border-[var(--border-strong)]'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="font-semibold text-[var(--ink-primary)] truncate">{mk.title || key}</div>
                          <div className="text-[11px] text-[var(--ink-muted)] font-mono-code mt-0.5 truncate">
                            {mk.publisher || mk.source_site} · v{mk.version || '1.0'}
                          </div>
                        </div>
                        <button
                          type="button"
                          disabled={installingId === key}
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleInstallMarketplace(key);
                          }}
                          className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-[11px] font-semibold shrink-0 disabled:opacity-60 cursor-pointer"
                        >
                          {installingId === key ? (
                            <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" />
                          ) : (
                            <Download className="w-3 h-3" aria-hidden="true" />
                          )}
                          安装
                        </button>
                      </div>
                      {mk.summary && (
                        <p className="text-[11px] text-[var(--ink-secondary)] line-clamp-2 leading-relaxed">
                          {mk.summary}
                        </p>
                      )}
                      {mk.tags && mk.tags.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {mk.tags.slice(0, 4).map((t) => (
                            <span
                              key={t}
                              className="px-1.5 py-0.5 rounded bg-[var(--surface-panel)] border border-[var(--border-hairline)] text-[10px] text-[var(--ink-muted)]"
                            >
                              {t}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {filteredInstalled.length === 0 && filteredMarketplace.length === 0 && !loading && (
            <div className="p-6 text-center text-[var(--ink-muted)] rounded-xl border border-dashed border-[var(--border-strong)]">
              未找到匹配的规范条目，可上传 PDF/手册立即蒸馏生成专属 Skill
            </div>
          )}
        </div>

        {/* Right Detail & Multi-Doc Reader */}
        <div className="lg:col-span-7 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden flex flex-col">
          {/* Selected Skill Metadata Header */}
          <div className="p-4 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/30 flex flex-wrap items-start justify-between gap-3">
            <div className="flex items-start gap-3 min-w-0">
              <div className="w-9 h-9 rounded-xl bg-[var(--brand-soft)] text-[var(--brand-ink)] flex items-center justify-center shrink-0">
                <BookOpen className="w-4 h-4" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-sm font-bold text-[var(--ink-primary)] truncate">
                    {selectedDetail?.title || selectedName || '选择左侧规范查看详情'}
                  </h2>
                  {selectedDetail?.version && (
                    <span className="px-1.5 py-0.5 rounded bg-[var(--surface-canvas)] border border-[var(--border-hairline)] font-mono-code text-[10px] text-[var(--ink-muted)]">
                      v{selectedDetail.version}
                    </span>
                  )}
                  {selectedDetail && (
                    <span
                      className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                        selectedDetail.installed === false
                          ? 'bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)]'
                          : selectedDetail.enabled === false
                            ? 'bg-[var(--surface-subtle)] text-[var(--ink-muted)]'
                            : 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                      }`}
                    >
                      {selectedDetail.installed === false
                        ? '待安装（可预览）'
                        : selectedDetail.enabled === false
                          ? '已停用'
                          : '已启用'}
                    </span>
                  )}
                </div>
                <div className="text-[11px] text-[var(--ink-muted)] font-mono-code mt-0.5">
                  {selectedDetail?.name || '-'} · {selectedDetail?.source_site || selectedDetail?.publisher || 'Local Distiller'}
                </div>
                {selectedDetail?.summary && selectedDetail.summary !== '>-' && (
                  <p className="text-[11px] text-[var(--ink-secondary)] mt-1 leading-relaxed">{selectedDetail.summary}</p>
                )}
              </div>
            </div>

            {selectedDetail && (
              <div className="flex items-center gap-1.5 shrink-0">
                {selectedDetail.installed === false ? (
                  <button
                    type="button"
                    disabled={installingId === selectedDetail.name}
                    onClick={() => void handleInstallMarketplace(selectedDetail.name)}
                    className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold cursor-pointer"
                  >
                    <Download className="w-3.5 h-3.5" aria-hidden="true" />
                    一键安装
                  </button>
                ) : (
                  <>
                    <button
                      type="button"
                      disabled={togglingName === selectedDetail.name}
                      onClick={() => void handleToggleEnabled(selectedDetail.name, selectedDetail.enabled === false)}
                      className="inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[var(--ink-primary)] font-medium cursor-pointer"
                    >
                      <Power className="w-3.5 h-3.5" aria-hidden="true" />
                      {selectedDetail.enabled === false ? '启用' : '停用'}
                    </button>
                    <button
                      type="button"
                      disabled={togglingName === selectedDetail.name}
                      onClick={() => void handleUninstall(selectedDetail.name)}
                      className="inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-rose-300 dark:border-rose-800 text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40 font-medium cursor-pointer"
                    >
                      <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                      卸载
                    </button>
                  </>
                )}
              </div>
            )}
          </div>

          {/* Document Tabs */}
          <div
            role="toolbar"
            aria-label="规范文档视图切换"
            className="px-4 py-2 border-b border-[var(--border-hairline)] flex flex-wrap items-center gap-1.5 bg-[var(--surface-panel)]"
          >
            <button
              type="button"
              aria-pressed={docTab === 'skill_md'}
              onClick={() => setDocTab('skill_md')}
              className="inline-flex items-center gap-1.5 px-2.5 h-7 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[11px] font-semibold cursor-pointer"
            >
              <BookOpen className="w-3.5 h-3.5" aria-hidden="true" />
              规范正文 (SKILL.md)
            </button>
            <button
              type="button"
              aria-pressed={docTab === 'cheatsheet_md'}
              onClick={() => setDocTab('cheatsheet_md')}
              className="inline-flex items-center gap-1.5 px-2.5 h-7 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[11px] font-semibold cursor-pointer"
            >
              <Layers className="w-3.5 h-3.5" aria-hidden="true" />
              参数速查 (cheatsheet.md)
            </button>
            <button
              type="button"
              aria-pressed={docTab === 'patterns_md'}
              onClick={() => setDocTab('patterns_md')}
              className="inline-flex items-center gap-1.5 px-2.5 h-7 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[11px] font-semibold cursor-pointer"
            >
              <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
              工程模式 (patterns.md)
            </button>
            <button
              type="button"
              aria-pressed={docTab === 'distill_log'}
              onClick={() => setDocTab('distill_log')}
              className="inline-flex items-center gap-1.5 px-2.5 h-7 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[11px] font-semibold cursor-pointer ml-auto"
            >
              <Terminal className="w-3.5 h-3.5" aria-hidden="true" />
              蒸馏日志
            </button>
          </div>

          {/* Document Body */}
          <div className="p-4 flex-1 min-h-[420px] max-h-[580px] overflow-y-auto bg-[var(--surface-canvas)]">
            {loadingDetail && docTab !== 'distill_log' ? (
              <div className="py-12 flex items-center justify-center gap-2 text-[var(--ink-muted)]">
                <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                正在加载规范内容...
              </div>
            ) : (
              <pre
                className={`text-xs whitespace-pre-wrap leading-relaxed ${
                  docTab === 'distill_log'
                    ? 'code-surface-dark rounded-xl p-4 font-mono-code'
                    : 'text-[var(--ink-secondary)] font-mono-code'
                }`}
              >
                {activeDocText}
              </pre>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
