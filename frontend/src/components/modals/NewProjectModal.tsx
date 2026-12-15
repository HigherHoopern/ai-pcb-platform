import React, { useEffect, useRef, useState } from 'react';
import {
  Cpu,
  Layers,
  Plus,
  Sparkles,
  Check,
  Upload,
  FolderUp,
  FileText,
  Trash2,
  X,
  Loader2,
  CheckCircle2,
} from 'lucide-react';
import { ModalDialog } from '@/components/ui/ModalDialog';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';
import {
  QueuedDocFile,
  collectEntriesFromDataTransfer,
  filterPickedFileList,
  formatFileBytes,
  getFileTypeBadge,
} from '@/lib/reqDocFiles';
import { EdaEngine, McuProfile, PinoutItem, ProjectDetail, ProjectSpec, ProjectTemplate } from '@/types/api';

type StartMode = 'docs' | 'template';

export function NewProjectModal() {
  const open = useStudioStore((s) => s.newProjectModalOpen);
  const setOpen = useStudioStore((s) => s.setNewProjectModalOpen);
  const templates = useStudioStore((s) => s.templates);
  const mcus = useStudioStore((s) => s.mcus);
  const refreshProjects = useStudioStore((s) => s.refreshProjects);
  const setActiveDetail = useStudioStore((s) => s.setActiveDetail);
  const selectProject = useStudioStore((s) => s.selectProject);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const pushToast = useStudioStore((s) => s.pushToast);
  const storeEdaEngine = useStudioStore((s) => s.edaEngine);

  const [startMode, setStartMode] = useState<StartMode>('docs');
  const [newEdaEngine, setNewEdaEngine] = useState<EdaEngine>(storeEdaEngine);
  const [selectedTpl, setSelectedTpl] = useState<string>('');
  const [projectName, setProjectName] = useState('');
  const [summary, setSummary] = useState('');
  const [mcuModel, setMcuModel] = useState('STM32G030F6P6');
  const [mcuPackage, setMcuPackage] = useState('TSSOP-20');
  const [widthMm, setWidthMm] = useState('60');
  const [heightMm, setHeightMm] = useState('40');
  const [layers, setLayers] = useState('2');
  const [powerSource, setPowerSource] = useState('USB Type-C 5V');
  const [autoScaffold, setAutoScaffold] = useState(true);
  const [creating, setCreating] = useState(false);

  // Multi-file / folder upload & AI extraction state
  const [docQueue, setDocQueue] = useState<QueuedDocFile[]>([]);
  const [customNote, setCustomNote] = useState('');
  const [dragOver, setDragOver] = useState(false);
  const [extracting, setExtracting] = useState(false);
  const [extractedSpec, setExtractedSpec] = useState<ProjectSpec | null>(null);
  const [extractedPinout, setExtractedPinout] = useState<PinoutItem[]>([]);
  const [extractedSavedFiles, setExtractedSavedFiles] = useState<string[]>([]);
  const [extractMeta, setExtractMeta] = useState<{
    fileCount: number;
    mode: string;
    peripherals: string[];
  } | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);

  // Ensure templates & MCU profiles are always loaded when opening the modal
  useEffect(() => {
    if (!open || (templates.length > 0 && mcus.length > 0)) return;
    apiFetch<{ templates?: ProjectTemplate[]; mcus?: McuProfile[] }>('/api/templates')
      .then((res) => {
        useStudioStore.setState({
          templates: res.templates || templates,
          mcus: res.mcus || mcus,
        });
      })
      .catch(() => {
        // Ignore
      });
  }, [open, templates.length, mcus.length]);

  const appendQueuedFiles = (incoming: QueuedDocFile[], ignoredCount = 0) => {
    if (incoming.length === 0) {
      pushToast('未找到支持的需求文档（支持 PDF / Word / Excel / Markdown / TXT / CSV）', 'warn');
      return;
    }
    setDocQueue((prev) => {
      const seen = new Set(prev.map((x) => x.id));
      const merged = [...prev];
      for (const item of incoming) {
        if (!seen.has(item.id)) {
          seen.add(item.id);
          merged.push(item);
        }
      }
      return merged;
    });
    const extraHint = ignoredCount > 0 ? `（已自动过滤 ${ignoredCount} 个非文档或临时文件）` : '';
    pushToast(`已添加 ${incoming.length} 份需求文档${extraHint}`, 'info');
  };

  const handlePickedFileList = (fileList: FileList | null) => {
    const { valid, ignored } = filterPickedFileList(fileList);
    if (valid.length === 0 && ignored === 0) return;
    appendQueuedFiles(valid, ignored);
  };

  const removeQueuedFile = (id: string) => {
    setDocQueue((prev) => prev.filter((item) => item.id !== id));
  };

  const clearQueuedFiles = () => {
    setDocQueue([]);
    setExtractedSpec(null);
    setExtractedPinout([]);
    setExtractedSavedFiles([]);
    setExtractMeta(null);
  };

  const handleExtractFromDocs = async () => {
    if (docQueue.length === 0 && !customNote.trim()) {
      pushToast('请先上传需求文档/文件夹，或输入补充设计说明', 'warn');
      return;
    }
    setExtracting(true);
    try {
      const fd = new FormData();
      for (const item of docQueue) {
        fd.append('files', item.file, item.displayPath);
      }
      if (customNote.trim()) {
        fd.append('custom_text', customNote.trim());
      }

      const res = await apiFetch<{
        success?: boolean;
        data?: {
          spec?: ProjectSpec & { pinout_table?: PinoutItem[] };
          pinout_table?: PinoutItem[];
          extraction_mode?: string;
          parsed_files?: Array<{ filename: string; status: string }>;
        };
        saved_files?: string[];
        error?: string;
      }>('/api/requirements/upload', {
        method: 'POST',
        body: fd,
      });

      if (!res.success || !res.data?.spec) {
        pushToast(res.error || '文档参数提取失败', 'error');
        return;
      }

      const sp = res.data.spec;
      const pins = res.data.pinout_table || sp.pinout_table || [];
      setSelectedTpl('');
      setExtractedSpec(sp);
      setExtractedPinout(pins);
      setExtractedSavedFiles(res.saved_files || []);
      setExtractMeta({
        fileCount: res.data.parsed_files?.length || docQueue.length,
        mode: res.data.extraction_mode === 'local_parser_fallback' ? '本地规则提取' : 'AI 跨文档提炼',
        peripherals: sp.peripherals || [],
      });

      // Auto-populate core engineering & MCU form fields
      if (sp.project_name) setProjectName(sp.project_name);
      if (sp.project_summary) setSummary(sp.project_summary);
      if (sp.mcu?.model) setMcuModel(sp.mcu.model);
      if (sp.mcu?.package) setMcuPackage(sp.mcu.package);
      if (sp.mechanical?.width_mm) setWidthMm(String(sp.mechanical.width_mm));
      if (sp.mechanical?.height_mm) setHeightMm(String(sp.mechanical.height_mm));
      if (sp.mechanical?.layers) {
        const clamped = Math.min(6, Math.max(1, Number(sp.mechanical.layers) || 2));
        setLayers(String([1, 2, 4, 6].includes(clamped) ? clamped : clamped <= 2 ? 2 : clamped <= 4 ? 4 : 6));
      }
      if (sp.power?.input_source) setPowerSource(sp.power.input_source);

      pushToast(
        `参数提取完成！已自动填充核心工程与主控参数，并识别出 ${pins.length} 路引脚映射`,
        'success',
      );
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '解析请求失败', 'error');
    } finally {
      setExtracting(false);
    }
  };

  const applyTemplate = (tplId: string) => {
    setSelectedTpl(tplId);
    setExtractedSpec(null);
    setExtractedPinout([]);
    setExtractMeta(null);
    const t = templates.find((x) => x.id === tplId);
    if (!t) return;
    if (!projectName.trim()) setProjectName(t.default_name || '');
    setSummary(t.spec?.project_summary || t.description || '');
    if (t.spec?.mcu?.model) setMcuModel(t.spec.mcu.model);
    if (t.spec?.mcu?.package) setMcuPackage(t.spec.mcu.package);
    if (t.spec?.mechanical?.width_mm) setWidthMm(String(t.spec.mechanical.width_mm));
    if (t.spec?.mechanical?.height_mm) setHeightMm(String(t.spec.mechanical.height_mm));
    if (t.spec?.mechanical?.layers) setLayers(String(t.spec.mechanical.layers));
    if (t.spec?.power?.input_source) setPowerSource(t.spec.power.input_source);
  };

  const handleMcuChange = (val: string) => {
    setMcuModel(val);
    const prof = mcus.find((m) => m.id === val);
    if (prof?.package) setMcuPackage(prof.package);
  };

  // Reset modal form when opened, inheriting current active EDA engine
  useEffect(() => {
    if (open) {
      setNewEdaEngine(storeEdaEngine);
    }
  }, [open, storeEdaEngine]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = projectName.trim() || `Board-${Date.now().toString().slice(-4)}`;
    setCreating(true);
    try {
      const mergedSpec: ProjectSpec | undefined = extractedSpec
        ? {
            ...extractedSpec,
            project_name: cleanName,
            project_summary: summary.trim() || extractedSpec.project_summary || `${cleanName} 软硬件协同工程`,
            mechanical: {
              ...extractedSpec.mechanical,
              width_mm: parseFloat(widthMm) || extractedSpec.mechanical?.width_mm || 60,
              height_mm: parseFloat(heightMm) || extractedSpec.mechanical?.height_mm || 40,
              layers: parseInt(layers, 10) || extractedSpec.mechanical?.layers || 2,
            },
            power: {
              ...extractedSpec.power,
              input_source: powerSource.trim() || extractedSpec.power?.input_source || 'USB Type-C 5V',
            },
            mcu: {
              ...extractedSpec.mcu,
              model: mcuModel.trim() || extractedSpec.mcu?.model || 'STM32G030F6P6',
              package: mcuPackage.trim() || extractedSpec.mcu?.package || 'TSSOP-20',
            },
          }
        : undefined;

      const res = await apiFetch<{ success?: boolean; project_dir?: string; detail?: ProjectDetail; error?: string }>(
        '/api/projects/create',
        {
          method: 'POST',
          body: JSON.stringify({
            template_id: selectedTpl || undefined,
            project_name: cleanName,
            summary: summary.trim() || `${cleanName} 软硬件协同工程`,
            mcu_model: mcuModel.trim() || 'STM32G030F6P6',
            mcu_package: mcuPackage.trim() || 'TSSOP-20',
            width_mm: parseFloat(widthMm) || 60,
            height_mm: parseFloat(heightMm) || 40,
            layers: parseInt(layers, 10) || 2,
            power_source: powerSource.trim() || 'USB Type-C 5V',
            spec: mergedSpec,
            pinout_table: extractedPinout.length > 0 ? extractedPinout : undefined,
            source_files: extractedSavedFiles.length > 0 ? extractedSavedFiles : undefined,
            auto_scaffold: autoScaffold,
            eda_engine: newEdaEngine,
          }),
        },
      );
      if (res.success && res.project_dir) {
        if (res.detail) setActiveDetail(res.detail);
        await selectProject(res.project_dir);
        await refreshProjects();
        setOpen(false);
        setActiveTab('spec');
        pushToast(`工程「${cleanName}」已创建，已按 ${mcuModel} 架构自动生成引脚与软硬件骨架`, 'success');
      } else {
        pushToast(res.error || '创建工程失败', 'error');
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '创建工程失败', 'error');
    } finally {
      setCreating(false);
    }
  };

  return (
    <ModalDialog
      open={open}
      onClose={() => setOpen(false)}
      title="新建工程"
      maxWidthClass="w-[min(820px,calc(100vw-2rem))]"
      footer={
        <>
          <button
            type="button"
            onClick={() => setOpen(false)}
            className="px-3.5 h-8 rounded-lg border border-[var(--border-strong)] text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer"
          >
            取消
          </button>
          <button
            type="submit"
            form="form-new-project"
            disabled={creating || extracting}
            className="px-4 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-semibold flex items-center gap-1.5 disabled:opacity-60 cursor-pointer"
          >
            {creating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" aria-hidden="true" />}
            <span>{creating ? '创建中...' : '创建工程'}</span>
          </button>
        </>
      }
    >
      <form id="form-new-project" onSubmit={handleCreate} className="space-y-4 text-xs">
        {/* Step 1 Mode Switcher */}
        <div className="space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-[var(--ink-primary)] flex items-center gap-1.5">
              <Sparkles className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
              起步方式
            </span>
            <div
              role="toolbar"
              aria-label="起步方式"
              className="inline-flex p-0.5 rounded-lg bg-[var(--surface-subtle)] border border-[var(--border-hairline)] gap-0.5"
            >
              <button
                type="button"
                aria-pressed={startMode === 'docs'}
                onClick={() => setStartMode('docs')}
                className="inline-flex items-center gap-1.5 px-2.5 h-7 rounded-md text-[11px] font-semibold cursor-pointer transition"
              >
                <Upload className="w-3.5 h-3.5" aria-hidden="true" />
                上传文档
              </button>
              <button
                type="button"
                aria-pressed={startMode === 'template'}
                onClick={() => setStartMode('template')}
                className="inline-flex items-center gap-1.5 px-2.5 h-7 rounded-md text-[11px] font-semibold cursor-pointer transition"
              >
                <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
                选择模板 ({templates.length})
              </button>
            </div>
          </div>

          {/* Mode A: Multi-File / Folder Upload & Auto-Extract */}
          {startMode === 'docs' && (
            <div className="p-3.5 rounded-xl border border-[var(--brand-primary)]/35 bg-[var(--surface-canvas)] space-y-3">
              {/* Dropzone + Multi-file & Folder Pickers */}
              <div
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragOver(true);
                }}
                onDragLeave={() => setDragOver(false)}
                onDrop={async (e) => {
                  e.preventDefault();
                  setDragOver(false);
                  const collected = await collectEntriesFromDataTransfer(e.dataTransfer);
                  appendQueuedFiles(collected);
                }}
                className={`rounded-xl border-2 border-dashed p-3.5 transition flex flex-col sm:flex-row sm:items-center justify-between gap-3 ${
                  dragOver
                    ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/45'
                    : 'border-[var(--border-strong)] bg-[var(--surface-panel)]'
                }`}
              >
                <div className="flex items-center gap-2.5 min-w-0">
                  <span className="w-8 h-8 rounded-lg bg-[var(--brand-soft)] text-[var(--brand-ink)] flex items-center justify-center shrink-0">
                    <Upload className="w-4 h-4" aria-hidden="true" />
                  </span>
                  <div className="font-medium text-[var(--ink-primary)] truncate">
                    拖拽需求文档或文件夹（PDF / Word / Excel / MD）
                  </div>
                </div>

                <div className="flex items-center gap-1.5 shrink-0">
                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    accept=".pdf,.doc,.docx,.xls,.xlsx,.md,.markdown,.txt,.csv"
                    className="hidden"
                    onChange={(e) => {
                      handlePickedFileList(e.target.files);
                      e.target.value = '';
                    }}
                  />
                  <input
                    ref={folderInputRef}
                    type="file"
                    multiple
                    {...({ webkitdirectory: '', directory: '' } as Record<string, string>)}
                    className="hidden"
                    onChange={(e) => {
                      handlePickedFileList(e.target.files);
                      e.target.value = '';
                    }}
                  />
                  <button
                    type="button"
                    onClick={() => fileInputRef.current?.click()}
                    className="inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:border-[var(--brand-primary)] text-[var(--ink-primary)] font-medium whitespace-nowrap cursor-pointer"
                  >
                    <FileText className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
                    选文件
                  </button>
                  <button
                    type="button"
                    onClick={() => folderInputRef.current?.click()}
                    className="inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:border-[var(--brand-primary)] text-[var(--ink-primary)] font-medium whitespace-nowrap cursor-pointer"
                  >
                    <FolderUp className="w-3.5 h-3.5 text-amber-500" aria-hidden="true" />
                    选文件夹
                  </button>
                </div>
              </div>

              {/* Queued Files List (With Per-File Delete & Clear All!) */}
              {docQueue.length > 0 && (
                <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
                  <div className="px-3 py-1.5 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 flex items-center justify-between text-[11px]">
                    <span className="font-semibold text-[var(--ink-primary)]">
                      待解析需求材料（{docQueue.length} 份）
                    </span>
                    <button
                      type="button"
                      onClick={clearQueuedFiles}
                      className="inline-flex items-center gap-1 text-rose-500 hover:underline cursor-pointer"
                    >
                      <Trash2 className="w-3 h-3" aria-hidden="true" />
                      清空全部
                    </button>
                  </div>
                  <div className="max-h-32 overflow-y-auto divide-y divide-[var(--border-hairline)]">
                    {docQueue.map((item) => {
                      const badge = getFileTypeBadge(item.displayPath);
                      return (
                        <div
                          key={item.id}
                          className="px-3 py-1.5 flex items-center justify-between gap-2 text-[11px]"
                        >
                          <div className="flex items-center gap-2 min-w-0">
                            <span className={`px-1.5 py-0.5 rounded font-mono-code text-[10px] font-semibold shrink-0 ${badge.cls}`}>
                              {badge.label}
                            </span>
                            <span className="truncate font-mono-code text-[var(--ink-primary)]" title={item.displayPath}>
                              {item.displayPath}
                            </span>
                          </div>
                          <div className="flex items-center gap-2 shrink-0">
                            <span className="text-[10px] font-mono-code text-[var(--ink-muted)]">
                              {formatFileBytes(item.file.size)}
                            </span>
                            <button
                              type="button"
                              title="移除此文件"
                              aria-label={`移除 ${item.displayPath}`}
                              onClick={() => removeQueuedFile(item.id)}
                              className="p-0.5 rounded hover:bg-rose-500/15 text-[var(--ink-muted)] hover:text-rose-500 cursor-pointer"
                            >
                              <X className="w-3.5 h-3.5" aria-hidden="true" />
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* Multi-line Natural Language Requirement Description + Extract CTA */}
              <div className="space-y-2">
                <label htmlFor="np-req-desc" className="block text-[11px] font-medium text-[var(--ink-secondary)]">
                  需求描述
                </label>
                <textarea
                  id="np-req-desc"
                  rows={2}
                  value={customNote}
                  onChange={(e) => setCustomNote(e.target.value)}
                  placeholder="如：STM32F407VET6，85×55mm 4层板，24V 输入，带 RS485、CAN、OLED 与 SHT30..."
                  className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-xs text-[var(--ink-primary)] resize-y"
                />
                <div className="flex justify-end">
                  <button
                    type="button"
                    disabled={extracting || (docQueue.length === 0 && !customNote.trim())}
                    onClick={() => void handleExtractFromDocs()}
                    className="inline-flex items-center justify-center gap-1.5 px-3.5 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold disabled:opacity-50 whitespace-nowrap cursor-pointer"
                  >
                    {extracting ? (
                      <>
                        <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                        提取中...
                      </>
                    ) : (
                      <>
                        <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
                        提取参数
                      </>
                    )}
                  </button>
                </div>
              </div>

              {/* Extraction Result Summary */}
              {extractMeta && (
                <div className="p-2.5 rounded-lg border border-emerald-300 dark:border-emerald-800 bg-[var(--status-ok-bg)]/70 text-[var(--status-ok-ink)] space-y-1.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 font-medium">
                    <span className="inline-flex items-center gap-1.5">
                      <CheckCircle2 className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                      已通过「{extractMeta.mode}」解析 {extractMeta.fileCount} 份文档，自动回填下方核心参数（含 {extractedPinout.length} 路引脚），创建工程时将归档原件至 <code className="font-mono-code">docs/requirements/</code>
                    </span>
                  </div>
                  {extractMeta.peripherals.length > 0 && (
                    <div className="flex flex-wrap gap-1">
                      {extractMeta.peripherals.slice(0, 8).map((p) => (
                        <span
                          key={p}
                          className="px-1.5 py-0.5 rounded bg-[var(--surface-panel)]/80 text-[10px] font-medium"
                        >
                          {p}
                        </span>
                      ))}
                    </div>
                  )}
                  {extractedPinout.length > 0 && (
                    <details className="text-[11px] pt-0.5">
                      <summary className="cursor-pointer font-semibold select-none">
                        查看已自动提取的 {extractedPinout.length} 路引脚定义
                      </summary>
                      <div className="mt-1.5 grid grid-cols-1 sm:grid-cols-2 gap-1 max-h-28 overflow-y-auto font-mono-code text-[10px]">
                        {extractedPinout.map((pin, idx) => (
                          <div
                            key={`${pin.pin}-${idx}`}
                            className="px-2 py-1 rounded bg-[var(--surface-panel)]/85 text-[var(--ink-primary)] flex items-center justify-between gap-2"
                          >
                            <span className="font-semibold text-[var(--brand-ink)]">{pin.pin}</span>
                            <span className="truncate">{pin.net_name}</span>
                            <span className="text-[var(--ink-muted)] shrink-0">{pin.function}</span>
                          </div>
                        ))}
                      </div>
                    </details>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Mode B: Industry Starter Templates */}
          {startMode === 'template' && (
            <div className="space-y-2">
              {selectedTpl && (
                <div className="flex justify-end">
                  <button
                    type="button"
                    onClick={() => setSelectedTpl('')}
                    className="text-[11px] text-[var(--brand-ink)] hover:underline cursor-pointer"
                  >
                    切回空白自定义
                  </button>
                </div>
              )}
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
                {templates.map((t) => {
                  const active = selectedTpl === t.id;
                  return (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => applyTemplate(t.id)}
                      className={`text-left p-3 rounded-xl border transition cursor-pointer relative ${
                        active
                          ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/50 ring-1 ring-[var(--brand-primary)]'
                          : 'border-[var(--border-hairline)] bg-[var(--surface-canvas)] hover:border-[var(--border-strong)]'
                      }`}
                    >
                      {active && (
                        <span className="absolute top-2.5 right-2.5 w-4 h-4 rounded-full bg-[var(--brand-primary)] text-white flex items-center justify-center">
                          <Check className="w-2.5 h-2.5" aria-hidden="true" />
                        </span>
                      )}
                      <div className="font-semibold text-[var(--ink-primary)] pr-5 leading-snug">
                        {t.title.replace(/^[^\u4e00-\u9fa5A-Za-z0-9]+\s*/, '')}
                      </div>
                      <div className="text-[11px] text-[var(--ink-muted)] mt-1 line-clamp-2 leading-relaxed">
                        {t.spec?.project_summary || t.description || t.badge}
                      </div>
                      <div className="mt-2 flex items-center justify-between text-[10px] font-mono-code text-[var(--ink-muted)]">
                        <span className="text-[var(--brand-ink)] font-semibold">{t.spec?.mcu?.model || 'STM32'}</span>
                        <span>
                          {t.spec?.mechanical?.width_mm || 60}×{t.spec?.mechanical?.height_mm || 40}mm
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>

        {/* Step 2: Core Parameters */}
        <div className="p-4 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 space-y-3.5">
          <div className="flex items-center justify-between gap-2">
            <span className="font-semibold text-[var(--ink-primary)] flex items-center gap-1.5">
              <Cpu className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
              工程参数
            </span>
            {extractedSpec && (
              <span className="px-2 py-0.5 rounded-full bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)] text-[10px] font-semibold">
                已自动填充
              </span>
            )}
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div className="space-y-1">
              <label htmlFor="np-name" className="block text-[var(--ink-secondary)] font-medium">工程名称</label>
              <input
                id="np-name"
                type="text"
                required
                autoFocus
                value={projectName}
                onChange={(e) => setProjectName(e.target.value)}
                placeholder="如 esp32c3-sensor"
                className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)]"
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="np-mcu" className="block text-[var(--ink-secondary)] font-medium">主控芯片</label>
              <input
                id="np-mcu"
                list="vulcan-mcu-datalist"
                value={mcuModel}
                onChange={(e) => handleMcuChange(e.target.value)}
                placeholder="选择或输入型号"
                className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)] font-mono-code"
              />
              <datalist id="vulcan-mcu-datalist">
                {mcus.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name} ({m.package})
                  </option>
                ))}
              </datalist>
            </div>
            <div className="space-y-1">
              <label htmlFor="np-pkg" className="block text-[var(--ink-secondary)] font-medium">封装</label>
              <input
                id="np-pkg"
                type="text"
                value={mcuPackage}
                onChange={(e) => setMcuPackage(e.target.value)}
                placeholder="QFN-32 / LQFP-48"
                className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)] font-mono-code"
              />
            </div>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div className="space-y-1">
              <label htmlFor="np-w" className="block text-[var(--ink-secondary)] font-medium">板长 (mm)</label>
              <input
                id="np-w"
                type="number"
                min={10}
                max={500}
                value={widthMm}
                onChange={(e) => setWidthMm(e.target.value)}
                className="w-full px-3 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code"
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="np-h" className="block text-[var(--ink-secondary)] font-medium">板宽 (mm)</label>
              <input
                id="np-h"
                type="number"
                min={10}
                max={500}
                value={heightMm}
                onChange={(e) => setHeightMm(e.target.value)}
                className="w-full px-3 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code"
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="np-l" className="block text-[var(--ink-secondary)] font-medium">层数</label>
              <select
                id="np-l"
                value={layers}
                onChange={(e) => setLayers(e.target.value)}
                className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)]"
              >
                <option value="1">1 层</option>
                <option value="2">2 层</option>
                <option value="4">4 层</option>
                <option value="6">6 层</option>
              </select>
            </div>
            <div className="space-y-1">
              <label htmlFor="np-pwr" className="block text-[var(--ink-secondary)] font-medium">供电方式</label>
              <input
                id="np-pwr"
                type="text"
                value={powerSource}
                onChange={(e) => setPowerSource(e.target.value)}
                className="w-full px-3 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)]"
              />
            </div>
          </div>

          <div className="space-y-1">
            <label htmlFor="np-sum" className="block text-[var(--ink-secondary)] font-medium">备注</label>
            <input
              id="np-sum"
              type="text"
              value={summary}
              onChange={(e) => setSummary(e.target.value)}
              placeholder="可选"
              className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)]"
            />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            <div className="inline-flex items-center gap-2">
              <span className="text-[var(--ink-secondary)] font-medium">EDA 引擎</span>
              <div
                role="radiogroup"
                aria-label="新建工程 EDA 引擎"
                className="inline-flex items-center rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] p-0.5"
              >
                {(
                  [
                    { id: 'jlc' as const, label: '嘉立创' },
                    { id: 'kicad' as const, label: 'KiCad' },
                  ]
                ).map((opt) => {
                  const active = newEdaEngine === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      role="radio"
                      aria-checked={active}
                      onClick={() => setNewEdaEngine(opt.id)}
                      className={`px-2.5 py-1 rounded-md text-xs font-medium transition-colors ${
                        active
                          ? 'bg-[var(--brand-primary)] text-[var(--brand-on-primary,#0F0F0F)] font-semibold'
                          : 'text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]'
                      }`}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>
            </div>

            <label className="inline-flex items-center gap-2 text-[var(--ink-secondary)] cursor-pointer select-none">
              <input
                type="checkbox"
                checked={autoScaffold}
                onChange={(e) => setAutoScaffold(e.target.checked)}
                className="rounded"
              />
              <Layers className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
              <span>创建后自动生成原理图与 PCB</span>
            </label>
          </div>
        </div>
      </form>
    </ModalDialog>
  );
}
