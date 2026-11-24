import React, { useEffect, useState } from 'react';
import { Cpu, Layers, Plus, Sparkles, Check } from 'lucide-react';
import { ModalDialog } from '@/components/ui/ModalDialog';
import { useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';
import { McuProfile, ProjectDetail, ProjectTemplate } from '@/types/api';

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

  const applyTemplate = (tplId: string) => {
    setSelectedTpl(tplId);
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

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = projectName.trim() || `Board-${Date.now().toString().slice(-4)}`;
    setCreating(true);
    try {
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
            auto_scaffold: autoScaffold,
          }),
        },
      );
      if (res.success && res.project_dir) {
        if (res.detail) setActiveDetail(res.detail);
        await selectProject(res.project_dir);
        await refreshProjects();
        setOpen(false);
        setActiveTab('spec');
        pushToast(`工程「${cleanName}」已创建，已按 ${mcuModel} 架构自动生成合法引脚与软硬件骨架`, 'success');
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
      title="新建通用 PCB 与固件工程"
      subtitle="选择行业模板快速起步，或自由输入任意主控型号（STM32 / ESP32 / RP2040 / CH32V / GD32）定制设计"
      maxWidthClass="w-[min(780px,calc(100vw-2rem))]"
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
            disabled={creating}
            className="px-4 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-semibold flex items-center gap-1.5 disabled:opacity-60 cursor-pointer"
          >
            <Plus className="w-3.5 h-3.5" aria-hidden="true" />
            <span>{creating ? '正在初始化软硬件工程...' : '立即创建工程'}</span>
          </button>
        </>
      }
    >
      <form id="form-new-project" onSubmit={handleCreate} className="space-y-5 text-xs">
        {/* Step 1: Templates */}
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-[var(--ink-primary)] flex items-center gap-1.5">
              <Sparkles className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
              1. 选择起步方式（可选参考模板或完全空白自定义）
            </span>
            {selectedTpl && (
              <button
                type="button"
                onClick={() => setSelectedTpl('')}
                className="text-[11px] text-[var(--brand-ink)] hover:underline cursor-pointer"
              >
                切回空白自定义
              </button>
            )}
          </div>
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

        {/* Step 2: Core Parameters */}
        <div className="p-4 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 space-y-3.5">
          <div className="font-semibold text-[var(--ink-primary)] flex items-center gap-1.5">
            <Cpu className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
            2. 核心工程与主控参数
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
                placeholder="例如: esp32c3-sensor 或 猎鹰V2"
                className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-[var(--ink-primary)]"
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="np-mcu" className="block text-[var(--ink-secondary)] font-medium">主控芯片（支持自定义）</label>
              <input
                id="np-mcu"
                list="vulcan-mcu-datalist"
                value={mcuModel}
                onChange={(e) => handleMcuChange(e.target.value)}
                placeholder="选择或输入任意型号"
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
              <label htmlFor="np-pkg" className="block text-[var(--ink-secondary)] font-medium">主控封装</label>
              <input
                id="np-pkg"
                type="text"
                value={mcuPackage}
                onChange={(e) => setMcuPackage(e.target.value)}
                placeholder="如 QFN-32 / LQFP-48 / TSSOP-20"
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
                max={400}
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
                max={400}
                value={heightMm}
                onChange={(e) => setHeightMm(e.target.value)}
                className="w-full px-3 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code"
              />
            </div>
            <div className="space-y-1">
              <label htmlFor="np-l" className="block text-[var(--ink-secondary)] font-medium">铜箔层数</label>
              <select
                id="np-l"
                value={layers}
                onChange={(e) => setLayers(e.target.value)}
                className="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)]"
              >
                <option value="2">2 层板 (嘉立创免费打样友好)</option>
                <option value="4">4 层板 (高速/完整地平面)</option>
                <option value="6">6 层板 (高密 BGA)</option>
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
            <label htmlFor="np-sum" className="block text-[var(--ink-secondary)] font-medium">需求摘要（可选，用于辅助生成原理图与固件）</label>
            <input
              id="np-sum"
              type="text"
              value={summary}
              onChange={(e) => setSummary(e.target.value)}
              placeholder="例如：集成 SHT30 温湿度、OLED 显示屏、Type-C 供电与低功耗按键唤醒"
              className="w-full px-3 py-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)]"
            />
          </div>

          <label className="inline-flex items-center gap-2 text-[var(--ink-secondary)] cursor-pointer select-none">
            <input
              type="checkbox"
              checked={autoScaffold}
              onChange={(e) => setAutoScaffold(e.target.checked)}
              className="rounded"
            />
            <Layers className="w-3.5 h-3.5 text-[var(--brand-primary)]" aria-hidden="true" />
            <span>创建后自动生成 0-ERC 原理图、PCB 版图、2D/3D 预览及可编译 C99 固件工程</span>
          </label>
        </div>
      </form>
    </ModalDialog>
  );
}
