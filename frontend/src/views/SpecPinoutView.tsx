import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Save,
  Sparkles,
  CheckCircle2,
  AlertTriangle,
  Plus,
  Trash2,
  Copy,
  Upload,
  FolderUp,
  FileText,
  Crosshair,
  Loader2,
  X,
  ChevronDown,
  ChevronUp,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { McuPinoutDiagram } from '@/components/hardware/McuPinoutDiagram';
import { apiFetch } from '@/lib/apiClient';
import {
  QueuedDocFile,
  collectEntriesFromDataTransfer,
  filterPickedFileList,
  formatFileBytes,
  getFileTypeBadge,
} from '@/lib/reqDocFiles';
import { PinoutItem, ProjectDetail, ProjectSpec } from '@/types/api';

const QUICK_REQ_EXAMPLES = [
  '主控 ESP32-S3，板框 65×45mm 2层板，Type-C 5V 供电，带 0.96寸 OLED、SHT30 温湿度 I2C 传感器、RS485 接口与 2 个按键',
  '主控 STM32F407VET6 (LQFP-100)，板框 85×55mm 4层板，DC 24V 输入，带 CAN 总线、RS485、4 路继电器与 SWD 调试接口',
];

export function SpecPinoutView() {
  const detail = useStudioStore((s) => s.activeDetail);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const mcus = useStudioStore((s) => s.mcus);
  const crossProbe = useStudioStore((s) => s.crossProbe);
  const triggerCrossProbe = useStudioStore((s) => s.triggerCrossProbe);
  const setActiveDetail = useStudioStore((s) => s.setActiveDetail);
  const refreshActiveDetail = useStudioStore((s) => s.refreshActiveDetail);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [specDraft, setSpecDraft] = useState<ProjectSpec>({ project_name: '' });
  const [pinoutDraft, setPinoutDraft] = useState<PinoutItem[]>([]);
  const [intakeOpen, setIntakeOpen] = useState(true);
  const [reqPrompt, setReqPrompt] = useState('');
  const [queuedDocs, setQueuedDocs] = useState<QueuedDocFile[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const [uploadedSourceFiles, setUploadedSourceFiles] = useState<string[]>([]);
  const [extractSummary, setExtractSummary] = useState('');
  const [distilling, setDistilling] = useState(false);
  const [saving, setSaving] = useState(false);
  const [validResult, setValidResult] = useState<{ valid: boolean; errors?: string[]; warnings?: string[] } | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!detail) return;
    setSpecDraft(JSON.parse(JSON.stringify(detail.spec || { project_name: detail.project_name })));
    setPinoutDraft(JSON.parse(JSON.stringify(detail.pinout || [])));
    setValidResult(detail.pinout_validation || null);
  }, [detail]);

  const matchedMcuProfile = useMemo(() => {
    const model = (specDraft.mcu?.model || '').toUpperCase();
    return mcus.find((m) => m.id.toUpperCase() === model || model.includes(m.id.toUpperCase().slice(0, 7)));
  }, [mcus, specDraft.mcu?.model]);

  const applyDistilledPayload = (payload: Record<string, unknown>) => {
    const data = (payload.data && typeof payload.data === 'object' ? payload.data : payload) as Record<string, unknown>;
    const rawSpec = (data.spec && typeof data.spec === 'object' ? data.spec : data) as Record<string, unknown>;
    const nextSpec: ProjectSpec = {
      ...specDraft,
      project_name: String(rawSpec.project_name || specDraft.project_name || detail?.project_name || ''),
      project_summary: String(rawSpec.project_summary || specDraft.project_summary || ''),
      mechanical: {
        ...specDraft.mechanical,
        ...((rawSpec.mechanical as ProjectSpec['mechanical']) || {}),
      },
      power: {
        ...specDraft.power,
        ...((rawSpec.power as ProjectSpec['power']) || {}),
      },
      mcu: {
        ...specDraft.mcu,
        ...((rawSpec.mcu as ProjectSpec['mcu']) || {}),
      },
      peripherals: Array.isArray(rawSpec.peripherals)
        ? (rawSpec.peripherals as string[])
        : specDraft.peripherals,
      manufacturing: {
        ...specDraft.manufacturing,
        ...((rawSpec.manufacturing as ProjectSpec['manufacturing']) || {}),
      },
    };
    setSpecDraft(nextSpec);

    const extractedPins = (
      Array.isArray(data.pinout_table)
        ? data.pinout_table
        : Array.isArray(rawSpec.pinout_table)
          ? rawSpec.pinout_table
          : Array.isArray(data.pinout)
            ? data.pinout
            : null
    ) as PinoutItem[] | null;

    if (extractedPins && extractedPins.length > 0) {
      setPinoutDraft(extractedPins);
      void handleValidatePinout(extractedPins);
    }
  };

  const handleSaveSpec = async () => {
    if (!activeProjectDir) return;
    setSaving(true);
    try {
      const res = await apiFetch<{ success?: boolean; detail?: ProjectDetail; error?: string }>(
        '/api/requirements/confirm',
        {
          method: 'POST',
          body: JSON.stringify({
            project_dir: activeProjectDir,
            project_name: specDraft.project_name || detail?.project_name || 'Hardware-Project',
            spec: specDraft,
            pinout_table: pinoutDraft,
            source_files: uploadedSourceFiles.length > 0 ? uploadedSourceFiles : undefined,
          }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      setUploadedSourceFiles([]);
      pushToast('规格定义与引脚映射已保存，并自动重新生成 bsp_pinout.h', 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '保存规格失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleValidatePinout = async (pins: PinoutItem[]) => {
    try {
      const res = await apiFetch<{ valid?: boolean; errors?: string[]; warnings?: string[] }>('/api/pinout/validate', {
        method: 'POST',
        body: JSON.stringify({
          mcu_model: specDraft.mcu?.model || 'STM32G030F6P6',
          pinout: pins,
        }),
      });
      setValidResult({ valid: Boolean(res.valid), errors: res.errors, warnings: res.warnings });
    } catch {
      // Ignore
    }
  };

  const appendQueuedDocs = (incoming: QueuedDocFile[], ignored = 0) => {
    if (incoming.length === 0) {
      pushToast('未找到支持的需求文档（支持 PDF / Word / Excel / Markdown / TXT / CSV）', 'warn');
      return;
    }
    setQueuedDocs((prev) => {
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
    const extra = ignored > 0 ? `（已过滤 ${ignored} 个非文档/临时文件）` : '';
    pushToast(`已添加 ${incoming.length} 份需求文档${extra}`, 'info');
  };

  const handleDistillRequirements = async () => {
    const textToSend = reqPrompt.trim();
    if (!textToSend && queuedDocs.length === 0) {
      pushToast('请输入文字需求描述，或上传至少一份需求文档/文件夹', 'warn');
      return;
    }
    const fd = new FormData();
    queuedDocs.forEach((item) => fd.append('files', item.file, item.displayPath));
    fd.append('custom_text', textToSend);
    setDistilling(true);
    try {
      const res = await apiFetch<{
        success?: boolean;
        data?: {
          spec?: ProjectSpec & { pinout_table?: PinoutItem[] };
          pinout_table?: PinoutItem[];
          extraction_mode?: string;
        };
        saved_files?: string[];
        error?: string;
      }>(
        '/api/requirements/upload',
        {
          method: 'POST',
          body: fd,
        },
      );
      if (res.success === false) {
        pushToast(res.error || '需求解析失败', 'error');
        return;
      }
      applyDistilledPayload(res as unknown as Record<string, unknown>);
      if (res.saved_files && res.saved_files.length > 0) {
        setUploadedSourceFiles(res.saved_files);
      }
      const modeLabel = res.data?.extraction_mode === 'local_parser_fallback' ? '本地规则提取' : 'AI 智能解析';
      const pinCnt = (res.data?.pinout_table || res.data?.spec?.pinout_table || []).length;
      setExtractSummary(
        `已通过「${modeLabel}」完成解析（${queuedDocs.length > 0 ? `${queuedDocs.length} 份文件` : ''}${queuedDocs.length > 0 && textToSend ? ' + ' : ''}${textToSend ? '文字描述' : ''}），已回填下方规格与 ${pinCnt} 路芯片引脚，核对后点击右上角「保存规格并同步头文件」生效。`,
      );
      pushToast('需求解析完成，已自动填充下方规格表与可视化芯片引脚图', 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '需求解析失败', 'error');
    } finally {
      setDistilling(false);
    }
  };

  const updatePinRow = (idx: number, field: keyof PinoutItem, val: string) => {
    const next = pinoutDraft.map((p, i) => (i === idx ? { ...p, [field]: val } : p));
    setPinoutDraft(next);
  };

  const copyBspHeader = async () => {
    try {
      await navigator.clipboard.writeText(detail?.bsp_header_code || '');
      pushToast('已复制 bsp_pinout.h 代码', 'success');
    } catch {
      pushToast('复制失败，请手动选中复制', 'warn');
    }
  };

  if (!detail) {
    return (
      <div className="p-10 text-center text-xs text-[var(--ink-muted)]">
        请先在顶部选择或新建一个工程
      </div>
    );
  }

  return (
    <div className="max-w-7xl mx-auto p-4 sm:p-5 space-y-5 text-xs">
      {/* Top Action Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-base font-bold text-[var(--ink-primary)]">规格定义与可视化芯片引脚图</h1>
          <p className="text-[11px] text-[var(--ink-muted)] mt-0.5">
            软硬件单一事实源（修改引脚后自动同步原理图网表、PCB 飞线与 <code className="font-mono-code">bsp_pinout.h</code>）
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void handleValidatePinout(pinoutDraft)}
            className="px-3 h-8 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] font-medium text-[var(--ink-primary)] cursor-pointer"
          >
            检查引脚冲突
          </button>
          <button
            type="button"
            onClick={() => void handleSaveSpec()}
            disabled={saving}
            className="inline-flex items-center gap-1.5 px-4 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold disabled:opacity-60 cursor-pointer"
          >
            {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" aria-hidden="true" />}
            保存规格并同步头文件
          </button>
        </div>
      </div>

      {/* Always-Ready Requirement Intake Card (Supports Text Description + Multi-file / Folder Upload!) */}
      <div className="rounded-xl border border-[var(--brand-primary)]/35 bg-[var(--surface-panel)] overflow-hidden shadow-xs">
        <div className="px-4 py-2.5 flex items-center justify-between gap-2 bg-[var(--surface-subtle)]/40 border-b border-[var(--border-hairline)]">
          <div className="flex items-center gap-2 font-semibold text-[var(--ink-primary)]">
            <Sparkles className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
            <span>需求描述与文档 / 文件夹智能解析</span>
            <span className="hidden sm:inline text-[11px] font-normal text-[var(--ink-muted)]">
              支持纯文字描述、多文件或整个文件夹（PDF / Word / Excel / Markdown）联合提取规格与引脚
            </span>
          </div>
          <button
            type="button"
            aria-expanded={intakeOpen}
            onClick={() => setIntakeOpen((v) => !v)}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg hover:bg-[var(--surface-subtle)] text-[11px] text-[var(--ink-muted)] cursor-pointer shrink-0"
          >
            <span>{intakeOpen ? '收起' : '展开'}</span>
            {intakeOpen ? <ChevronUp className="w-3.5 h-3.5" aria-hidden="true" /> : <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />}
          </button>
        </div>

        {intakeOpen && (
          <div className="p-4 space-y-3">
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-3.5 items-stretch">
              {/* Left: Natural Language Description */}
              <div className="lg:col-span-6 flex flex-col gap-2">
                <label htmlFor="spec-req-textarea" className="font-medium text-[var(--ink-secondary)]">
                  1. 文字需求描述（可单独输入文字提取，也可与右侧文件/文件夹联合解析）
                </label>
                <textarea
                  id="spec-req-textarea"
                  rows={4}
                  value={reqPrompt}
                  onChange={(e) => setReqPrompt(e.target.value)}
                  placeholder="直接描述您的硬件与固件需求（例如：主控 STM32F407VET6 LQFP-100，板框 85×55mm 4层板，DC 24V 供电，带 RS485、CAN、OLED 显示屏、SHT30 温湿度采集、按键与状态灯）..."
                  className="flex-1 w-full p-3 rounded-xl border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs leading-relaxed resize-y"
                />
                <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                  <span className="text-[var(--ink-muted)]">示例：</span>
                  {QUICK_REQ_EXAMPLES.map((ex, i) => (
                    <button
                      key={i}
                      type="button"
                      onClick={() => setReqPrompt(ex)}
                      className="px-2 py-0.5 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-canvas)] hover:border-[var(--brand-primary)] text-[var(--ink-secondary)] truncate max-w-[230px] cursor-pointer"
                      title={ex}
                    >
                      填入示例 {i + 1}：{ex.slice(0, 18)}...
                    </button>
                  ))}
                </div>
              </div>

              {/* Right: Multi-File & Folder Dropzone + File Queue */}
              <div className="lg:col-span-6 flex flex-col gap-2">
                <span className="font-medium text-[var(--ink-secondary)]">
                  2. 上传需求文档 / 整个文件夹（可选，支持增删待解析文件）
                </span>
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
                    appendQueuedDocs(collected);
                  }}
                  className={`rounded-xl border-2 border-dashed p-3 transition flex flex-col sm:flex-row sm:items-center justify-between gap-2.5 ${
                    dragOver
                      ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/40'
                      : 'border-[var(--border-strong)] bg-[var(--surface-canvas)]'
                  }`}
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <Upload className="w-4 h-4 text-[var(--brand-primary)] shrink-0" aria-hidden="true" />
                    <div className="min-w-0">
                      <div className="font-medium text-[var(--ink-primary)] truncate">拖拽多份文件或整个文件夹到这里</div>
                      <div className="text-[11px] text-[var(--ink-muted)] truncate">PDF / Excel / Word / Markdown / TXT</div>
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
                        const { valid, ignored } = filterPickedFileList(e.target.files);
                        if (valid.length > 0 || ignored > 0) appendQueuedDocs(valid, ignored);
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
                        const { valid, ignored } = filterPickedFileList(e.target.files);
                        if (valid.length > 0 || ignored > 0) appendQueuedDocs(valid, ignored);
                        e.target.value = '';
                      }}
                    />
                    <button
                      type="button"
                      onClick={() => fileInputRef.current?.click()}
                      className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:border-[var(--brand-primary)] text-[11px] font-medium cursor-pointer whitespace-nowrap"
                    >
                      <FileText className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
                      选文件
                    </button>
                    <button
                      type="button"
                      onClick={() => folderInputRef.current?.click()}
                      className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:border-[var(--brand-primary)] text-[11px] font-medium cursor-pointer whitespace-nowrap"
                    >
                      <FolderUp className="w-3.5 h-3.5 text-amber-500" aria-hidden="true" />
                      选文件夹
                    </button>
                  </div>
                </div>

                {queuedDocs.length > 0 && (
                  <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] overflow-hidden">
                    <div className="px-2.5 py-1 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 flex items-center justify-between text-[11px]">
                      <span className="font-semibold text-[var(--ink-primary)]">待解析文档（{queuedDocs.length} 份）</span>
                      <button
                        type="button"
                        onClick={() => setQueuedDocs([])}
                        className="text-rose-500 hover:underline cursor-pointer"
                      >
                        清空全部
                      </button>
                    </div>
                    <div className="max-h-24 overflow-y-auto divide-y divide-[var(--border-hairline)]">
                      {queuedDocs.map((item) => {
                        const badge = getFileTypeBadge(item.displayPath);
                        return (
                          <div key={item.id} className="px-2.5 py-1 flex items-center justify-between gap-2 text-[11px]">
                            <span className="flex items-center gap-1.5 min-w-0">
                              <span className={`px-1.5 py-0.5 rounded font-mono-code text-[10px] font-semibold shrink-0 ${badge.cls}`}>
                                {badge.label}
                              </span>
                              <span className="truncate font-mono-code text-[var(--ink-primary)]">{item.displayPath}</span>
                            </span>
                            <span className="flex items-center gap-1.5 shrink-0">
                              <span className="text-[10px] font-mono-code text-[var(--ink-muted)]">
                                {formatFileBytes(item.file.size)}
                              </span>
                              <button
                                type="button"
                                title="移除此文件"
                                onClick={() => setQueuedDocs((prev) => prev.filter((x) => x.id !== item.id))}
                                className="p-0.5 rounded hover:bg-rose-500/15 text-[var(--ink-muted)] hover:text-rose-500 cursor-pointer"
                              >
                                <X className="w-3 h-3" aria-hidden="true" />
                              </button>
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            </div>

            {/* Unified Action Bar */}
            <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-[var(--border-hairline)]">
              <span className="text-[11px] text-[var(--ink-muted)]">
                支持「纯文字描述」「纯文件/文件夹」或「文字 + 文件/文件夹联合解析」，提取结果将自动填入下方芯片引脚图与规格表单
              </span>
              <button
                type="button"
                onClick={() => void handleDistillRequirements()}
                disabled={distilling || (!reqPrompt.trim() && queuedDocs.length === 0)}
                className="inline-flex items-center gap-1.5 px-4 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold disabled:opacity-50 cursor-pointer"
              >
                {distilling ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                {distilling
                  ? '正在解析提取...'
                  : queuedDocs.length > 0 && reqPrompt.trim()
                    ? `联合解析（${queuedDocs.length} 份文件 + 文字描述）`
                    : queuedDocs.length > 0
                      ? `解析 ${queuedDocs.length} 份需求文档并填充`
                      : '根据文字描述自动提取规格与引脚'}
              </button>
            </div>

            {extractSummary && (
              <div className="p-2.5 rounded-lg border border-emerald-300 dark:border-emerald-800 bg-[var(--status-ok-bg)]/70 text-[var(--status-ok-ink)] flex items-center gap-2 text-[11px] font-medium">
                <CheckCircle2 className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                <span>{extractSummary}</span>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Flagship CubeMX-Style Visual IC Pinout Diagram */}
      <McuPinoutDiagram
        mcuModel={specDraft.mcu?.model || ''}
        mcuPackage={specDraft.mcu?.package || ''}
        mcuProfile={matchedMcuProfile}
        pinout={pinoutDraft}
        highlightedPin={crossProbe?.pin}
        onUpdatePinout={(next) => {
          setPinoutDraft(next);
          void handleValidatePinout(next);
        }}
        onCrossProbe={(p) =>
          triggerCrossProbe({ pin: p.pin, net: p.net_name, source: 'pinout' }, 'pcb')
        }
      />

      {/* Compact 3-Column Spec Cards */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-3.5">
        <div className="p-4 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] space-y-2.5">
          <div className="font-semibold text-[var(--ink-primary)]">1. 机械结构参数</div>
          <div className="grid grid-cols-2 gap-2.5">
            <label className="space-y-1 col-span-2">
              <span className="text-[11px] text-[var(--ink-muted)]">工程名称</span>
              <input
                value={specDraft.project_name || ''}
                onChange={(e) => setSpecDraft({ ...specDraft, project_name: e.target.value })}
                className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-[var(--ink-muted)]">板长 (mm)</span>
              <input
                type="number"
                value={specDraft.mechanical?.width_mm ?? 60}
                onChange={(e) =>
                  setSpecDraft({
                    ...specDraft,
                    mechanical: { ...specDraft.mechanical, width_mm: parseFloat(e.target.value) || 0 },
                  })
                }
                className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-[var(--ink-muted)]">板宽 (mm)</span>
              <input
                type="number"
                value={specDraft.mechanical?.height_mm ?? 40}
                onChange={(e) =>
                  setSpecDraft({
                    ...specDraft,
                    mechanical: { ...specDraft.mechanical, height_mm: parseFloat(e.target.value) || 0 },
                  })
                }
                className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-[var(--ink-muted)]">板厚 (mm)</span>
              <input
                type="number"
                step={0.2}
                value={specDraft.mechanical?.thickness_mm ?? 1.6}
                onChange={(e) =>
                  setSpecDraft({
                    ...specDraft,
                    mechanical: { ...specDraft.mechanical, thickness_mm: parseFloat(e.target.value) || 1.6 },
                  })
                }
                className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-[var(--ink-muted)]">层数</span>
              <input
                type="number"
                value={specDraft.mechanical?.layers ?? 2}
                onChange={(e) =>
                  setSpecDraft({
                    ...specDraft,
                    mechanical: { ...specDraft.mechanical, layers: parseInt(e.target.value, 10) || 2 },
                  })
                }
                className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
              />
            </label>
          </div>
        </div>

        <div className="p-4 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] space-y-2.5">
          <div className="font-semibold text-[var(--ink-primary)]">2. 电源架构</div>
          <label className="space-y-1 block">
            <span className="text-[11px] text-[var(--ink-muted)]">输入供电</span>
            <input
              value={specDraft.power?.input_source || ''}
              onChange={(e) =>
                setSpecDraft({ ...specDraft, power: { ...specDraft.power, input_source: e.target.value } })
              }
              className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </label>
          <label className="space-y-1 block">
            <span className="text-[11px] text-[var(--ink-muted)]">工作电压与稳压方案</span>
            <input
              value={specDraft.power?.boost_or_buck || specDraft.power?.operating_voltage || ''}
              onChange={(e) =>
                setSpecDraft({ ...specDraft, power: { ...specDraft.power, boost_or_buck: e.target.value } })
              }
              className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </label>
          <label className="space-y-1 block">
            <span className="text-[11px] text-[var(--ink-muted)]">最大电流 / 低功耗指标</span>
            <input
              value={specDraft.power?.max_current || ''}
              onChange={(e) =>
                setSpecDraft({ ...specDraft, power: { ...specDraft.power, max_current: e.target.value } })
              }
              className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </label>
        </div>

        <div className="p-4 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] space-y-2.5">
          <div className="font-semibold text-[var(--ink-primary)]">3. 主控芯片与外设</div>
          <div className="grid grid-cols-2 gap-2.5">
            <label className="space-y-1">
              <span className="text-[11px] text-[var(--ink-muted)]">MCU 型号</span>
              <input
                list="spec-mcu-list"
                value={specDraft.mcu?.model || ''}
                onChange={(e) => {
                  const val = e.target.value;
                  const prof = mcus.find((m) => m.id === val);
                  setSpecDraft({
                    ...specDraft,
                    mcu: {
                      ...specDraft.mcu,
                      model: val,
                      package: prof?.package || specDraft.mcu?.package,
                    },
                  });
                }}
                className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
              />
              <datalist id="spec-mcu-list">
                {mcus.map((m) => (
                  <option key={m.id} value={m.id} />
                ))}
              </datalist>
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-[var(--ink-muted)]">封装</span>
              <input
                value={specDraft.mcu?.package || ''}
                onChange={(e) =>
                  setSpecDraft({ ...specDraft, mcu: { ...specDraft.mcu, package: e.target.value } })
                }
                className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
              />
            </label>
          </div>
          <label className="space-y-1 block">
            <span className="text-[11px] text-[var(--ink-muted)]">调试接口</span>
            <input
              value={specDraft.mcu?.debug_interface || 'SWD'}
              onChange={(e) =>
                setSpecDraft({ ...specDraft, mcu: { ...specDraft.mcu, debug_interface: e.target.value } })
              }
              className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code"
            />
          </label>
          <label className="space-y-1 block">
            <span className="text-[11px] text-[var(--ink-muted)]">外设清单（逗号分隔）</span>
            <input
              value={(specDraft.peripherals || []).join(', ')}
              onChange={(e) =>
                setSpecDraft({
                  ...specDraft,
                  peripherals: e.target.value
                    .split(/[,，]/)
                    .map((s) => s.trim())
                    .filter(Boolean),
                })
              }
              className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)]"
            />
          </label>
        </div>
      </div>

      {/* Pinout Table + Live bsp_pinout.h Preview */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4 items-start">
        <div className="xl:col-span-7 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
          <div className="px-4 py-2.5 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="font-semibold text-[var(--ink-primary)]">引脚分配明细表 ({pinoutDraft.length})</span>
              {validResult && (
                <span
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium ${
                    validResult.valid
                      ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                      : 'bg-[var(--status-err-bg)] text-[var(--status-err-ink)]'
                  }`}
                >
                  {validResult.valid ? (
                    <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
                  ) : (
                    <AlertTriangle className="w-3 h-3" aria-hidden="true" />
                  )}
                  {validResult.valid ? '0 冲突' : `${validResult.errors?.length || 1} 项冲突`}
                </span>
              )}
            </div>
            <button
              type="button"
              onClick={() =>
                setPinoutDraft([
                  ...pinoutDraft,
                  { pin: 'PA2', net_name: `GPIO_NEW_${pinoutDraft.length + 1}`, function: 'GPIO_Output', description: '' },
                ])
              }
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] font-medium cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" aria-hidden="true" /> 添加引脚
            </button>
          </div>
          <div className="table-wrapper max-h-80" tabIndex={0} role="region" aria-label="引脚分配表">
            <table className="vulcan-table">
              <thead>
                <tr>
                  <th>管脚</th>
                  <th>网络名 (Net)</th>
                  <th>复用功能</th>
                  <th>备注</th>
                  <th className="text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {pinoutDraft.map((p, idx) => (
                  <tr key={idx}>
                    <th>
                      <input
                        value={p.pin}
                        onChange={(e) => updatePinRow(idx, 'pin', e.target.value)}
                        className="w-16 px-2 py-1 rounded border border-[var(--border-hairline)] bg-[var(--surface-canvas)] font-mono-code font-semibold"
                      />
                    </th>
                    <td>
                      <input
                        value={p.net_name}
                        onChange={(e) => updatePinRow(idx, 'net_name', e.target.value)}
                        className="w-28 px-2 py-1 rounded border border-[var(--border-hairline)] bg-[var(--surface-canvas)] font-mono-code"
                      />
                    </td>
                    <td>
                      <input
                        value={p.function}
                        onChange={(e) => updatePinRow(idx, 'function', e.target.value)}
                        className="w-28 px-2 py-1 rounded border border-[var(--border-hairline)] bg-[var(--surface-canvas)] font-mono-code"
                      />
                    </td>
                    <td>
                      <input
                        value={p.description || ''}
                        onChange={(e) => updatePinRow(idx, 'description', e.target.value)}
                        className="w-40 px-2 py-1 rounded border border-[var(--border-hairline)] bg-[var(--surface-canvas)]"
                      />
                    </td>
                    <td className="text-right">
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          title="在 PCB 与固件中高亮定位此引脚"
                          onClick={() => triggerCrossProbe({ pin: p.pin, net: p.net_name, source: 'pinout' }, 'firmware')}
                          className="p-1 rounded hover:bg-[var(--brand-soft)] text-[var(--brand-ink)] cursor-pointer"
                        >
                          <Crosshair className="w-3.5 h-3.5" aria-hidden="true" />
                        </button>
                        <button
                          type="button"
                          title="删除此引脚"
                          onClick={() => setPinoutDraft(pinoutDraft.filter((_, i) => i !== idx))}
                          className="p-1 rounded hover:bg-rose-50 dark:hover:bg-rose-950/30 text-rose-500 cursor-pointer"
                        >
                          <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="xl:col-span-5 rounded-xl border border-[var(--border-hairline)] overflow-hidden bg-[var(--surface-panel)]">
          <div className="px-4 py-2.5 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 flex items-center justify-between">
            <span className="font-mono-code font-semibold text-[var(--ink-primary)]">firmware/Drivers/bsp_pinout.h</span>
            <button
              type="button"
              onClick={() => void copyBspHeader()}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] cursor-pointer"
            >
              <Copy className="w-3.5 h-3.5" aria-hidden="true" /> 复制
            </button>
          </div>
          <pre className="code-surface-dark p-3.5 text-[11px] font-mono-code max-h-80 overflow-auto leading-relaxed">
            {detail.bsp_header_code || '// 保存引脚定义后自动生成 bsp_pinout.h'}
          </pre>
        </div>
      </div>
    </div>
  );
}
