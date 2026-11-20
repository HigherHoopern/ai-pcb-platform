import { useEffect, useMemo, useState } from 'react';
import {
  Save,
  Sparkles,
  CheckCircle2,
  AlertTriangle,
  Plus,
  Trash2,
  Copy,
  Upload,
  Crosshair,
  Loader2,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { McuPinoutDiagram } from '@/components/hardware/McuPinoutDiagram';
import { apiFetch } from '@/lib/apiClient';
import { PinoutItem, ProjectDetail, ProjectSpec } from '@/types/api';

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
  const [reqPrompt, setReqPrompt] = useState('');
  const [distilling, setDistilling] = useState(false);
  const [saving, setSaving] = useState(false);
  const [validResult, setValidResult] = useState<{ valid: boolean; errors?: string[]; warnings?: string[] } | null>(null);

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
            spec: specDraft,
            pinout: pinoutDraft,
          }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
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

  const handleDistillFromText = async () => {
    if (!reqPrompt.trim()) {
      pushToast('请先输入产品硬件需求描述', 'warn');
      return;
    }
    setDistilling(true);
    try {
      const res = await apiFetch<{ success?: boolean; spec?: ProjectSpec; pinout?: PinoutItem[]; error?: string }>(
        '/api/spec/generate',
        {
          method: 'POST',
          body: JSON.stringify({
            prompt: reqPrompt.trim(),
            project_dir: activeProjectDir,
          }),
        },
      );
      if (res.spec) setSpecDraft(res.spec);
      if (res.pinout) {
        setPinoutDraft(res.pinout);
        void handleValidatePinout(res.pinout);
      }
      pushToast('AI 已将需求解析填入下方规格表与可视化芯片引脚图，核对后点击保存即可生效', 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '需求解析失败', 'error');
    } finally {
      setDistilling(false);
    }
  };

  const handleUploadDoc = async (file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    if (activeProjectDir) fd.append('project_dir', activeProjectDir);
    setDistilling(true);
    try {
      const res = await apiFetch<{ success?: boolean; spec?: ProjectSpec; pinout?: PinoutItem[]; extracted_text?: string }>(
        '/api/requirements/upload',
        {
          method: 'POST',
          body: fd,
        },
      );
      if (res.spec) setSpecDraft(res.spec);
      if (res.pinout) setPinoutDraft(res.pinout);
      pushToast(`已解析需求文档「${file.name}」并自动填充规格与引脚`, 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '文档解析失败', 'error');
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

      {/* Collapsible Natural Language & Document Intake */}
      <details className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
        <summary className="px-4 py-2.5 cursor-pointer select-none flex items-center justify-between bg-[var(--surface-subtle)]/40 font-semibold text-[var(--ink-primary)]">
          <span className="inline-flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-[var(--brand-primary)]" aria-hidden="true" />
            AI 需求文档 / 自然语言自动解析填入（支持 PDF / Word / Excel / Markdown）
          </span>
          <span className="text-[11px] font-normal text-[var(--ink-muted)]">点击展开</span>
        </summary>
        <div className="p-4 grid grid-cols-1 lg:grid-cols-3 gap-3">
          <div className="lg:col-span-2 space-y-2">
            <textarea
              rows={3}
              value={reqPrompt}
              onChange={(e) => setReqPrompt(e.target.value)}
              placeholder="用自然语言描述板卡需求（如：主控 ESP32-C3，板框 50×35mm，Type-C 供电，接 SHT30 温湿度 I2C 传感器、0.96寸 OLED 和 2 个按键）..."
              className="w-full p-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-xs resize-none"
            />
            <button
              type="button"
              onClick={() => void handleDistillFromText()}
              disabled={distilling}
              className="inline-flex items-center gap-1.5 px-3.5 h-8 rounded-lg bg-[var(--brand-primary)] text-white font-semibold disabled:opacity-50 cursor-pointer"
            >
              {distilling ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
              {distilling ? '正在调用 AI 解析...' : 'AI 解析并填充下方规格与引脚'}
            </button>
          </div>
          <label className="border border-dashed border-[var(--border-strong)] rounded-xl p-4 flex flex-col items-center justify-center gap-2 text-center hover:border-[var(--brand-primary)] hover:bg-[var(--brand-soft)]/20 cursor-pointer transition">
            <Upload className="w-5 h-5 text-[var(--brand-primary)]" aria-hidden="true" />
            <span className="font-medium text-[var(--ink-primary)]">上传需求文档自动提取</span>
            <span className="text-[11px] text-[var(--ink-muted)]">.pdf / .docx / .xlsx / .md / .txt</span>
            <input
              type="file"
              className="sr-only"
              accept=".pdf,.doc,.docx,.xls,.xlsx,.md,.txt,.csv"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) void handleUploadDoc(f);
              }}
            />
          </label>
        </div>
      </details>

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
