import { Suspense, lazy, useEffect, useMemo, useState } from 'react';
import {
  CircuitBoard,
  Cpu,
  Blocks,
  ExternalLink,
  Download,
  RefreshCw,
  ShieldCheck,
  Wand2,
  Search,
  CheckCircle2,
  AlertTriangle,
  Sparkles,
  Loader2,
  Box,
  Table2,
  GitBranch,
  Pencil,
  Check,
  X,
  FolderPlus,
  RotateCcw,
  Lock,
  Unlock,
  Layers,
  Factory,
  Cable,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { InteractiveSvgCanvas } from '@/components/hardware/InteractiveSvgCanvas';
import { DropdownMenu } from '@/components/ui/DropdownMenu';

const Interactive3dViewer = lazy(() =>
  import('@/components/hardware/Interactive3dViewer').then((m) => ({ default: m.Interactive3dViewer })),
);
import { EdaEngineToggle } from '@/components/ui/EdaEngineToggle';
import { apiFetch, buildFileUrl, triggerFileDownload } from '@/lib/apiClient';
import { friendlyFilename } from '@/lib/format';
import { BomRow, JlcWorkflowState, ProjectDetail } from '@/types/api';

type CanvasViewMode = '2d_pcb' | '2d_sch' | '3d' | 'bom';
type SideDrawerMode = 'none' | 'library' | 'blocks';

export function PcbWorkbenchView() {
  const detail = useStudioStore((s) => s.activeDetail);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const circuitBlocks = useStudioStore((s) => s.circuitBlocks);
  const activeBlocks = useStudioStore((s) => s.activeBlocks);
  const crossProbe = useStudioStore((s) => s.crossProbe);
  const triggerCrossProbe = useStudioStore((s) => s.triggerCrossProbe);
  const requestedPcbCanvasView = useStudioStore((s) => s.requestedPcbCanvasView);
  const requestPcbCanvasView = useStudioStore((s) => s.requestPcbCanvasView);
  const setActiveDetail = useStudioStore((s) => s.setActiveDetail);
  const refreshActiveDetail = useStudioStore((s) => s.refreshActiveDetail);
  const setCopilotOpen = useStudioStore((s) => s.setCopilotOpen);
  const setCopilotDraft = useStudioStore((s) => s.setCopilotDraft);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const stackupTemplates = useStudioStore((s) => s.stackupTemplates);
  const jlcEdaStatus = useStudioStore((s) => s.jlcEdaStatus);
  const edaEngine = useStudioStore((s) => s.edaEngine);
  const tianboQuota = useStudioStore((s) => s.tianboQuota);
  const pushToast = useStudioStore((s) => s.pushToast);
  const isKicadMode = edaEngine === 'kicad';

  const [viewMode, setViewMode] = useState<CanvasViewMode>('2d_pcb');
  const [preview3dTab, setPreview3dTab] = useState<'interactive' | 'static'>('interactive');
  const [activeSchPageIdx, setActiveSchPageIdx] = useState<number>(0);
  const [selectedPcb, setSelectedPcb] = useState('');
  const [drawer, setDrawer] = useState<SideDrawerMode>('none');
  const [busyAction, setBusyAction] = useState('');
  const [svgRefreshNonce, setSvgRefreshNonce] = useState(0);
  const [jlcWorkflow, setJlcWorkflow] = useState<JlcWorkflowState | null>(null);
  const [chosenStackupCode, setChosenStackupCode] = useState('2L-FR4-1.6');
  const [showBridgeWizard, setShowBridgeWizard] = useState(false);
  const [irSummary, setIrSummary] = useState<{
    components: number;
    nets: number;
    valid: boolean;
    warnings: string[];
  } | null>(null);

  // Library drawer state
  const [lcscInput, setLcscInput] = useState('');
  const [lcscMsg, setLcscMsg] = useState('');
  const [libQuery, setLibQuery] = useState('');
  const [libResults, setLibResults] = useState<Array<{ name: string; lib?: string; kind?: string }>>([]);
  const [customLibDir, setCustomLibDir] = useState('');
  const [customLibDirs, setCustomLibDirs] = useState<string[]>([]);

  // Circuit blocks drawer state
  const [chosenBlocks, setChosenBlocks] = useState<string[]>([]);

  // BOM search & inline editing state
  const [bomQuery, setBomQuery] = useState('');
  const [editingBomRef, setEditingBomRef] = useState<string | null>(null);
  const [editBomVal, setEditBomVal] = useState('');
  const [editBomLcsc, setEditBomLcsc] = useState('');
  const [editBomLibType, setEditBomLibType] = useState('Basic');

  useEffect(() => {
    if (drawer !== 'library') return;
    apiFetch<{ custom_lib_dirs?: string[] }>('/api/library/status')
      .then((res) => {
        if (Array.isArray(res.custom_lib_dirs)) setCustomLibDirs(res.custom_lib_dirs);
      })
      .catch(() => {
        // Ignore
      });
  }, [drawer]);

  useEffect(() => {
    if (detail?.hardware?.primary_pcb) {
      setSelectedPcb(detail.hardware.primary_pcb);
    }
    if (detail?.spec?.mechanical?.stackup_code) {
      setChosenStackupCode(detail.spec.mechanical.stackup_code);
    } else if (detail?.spec?.mechanical?.layers) {
      const l = detail.spec.mechanical.layers;
      setChosenStackupCode(l === 6 ? '6L-JLC06161H-3313' : l === 4 ? '4L-JLC7628' : l === 1 ? '1L-FR4-1.6' : '2L-FR4-1.6');
    }
  }, [detail?.hardware?.primary_pcb, detail?.spec?.mechanical?.layers, detail?.spec?.mechanical?.stackup_code]);

  useEffect(() => {
    setActiveSchPageIdx(0);
    if (!activeProjectDir) return;
    apiFetch<{ workflow?: JlcWorkflowState }>(
      `/api/eda/jlc/workflow?project_dir=${encodeURIComponent(activeProjectDir)}`,
    )
      .then((res) => {
        if (res.workflow) setJlcWorkflow(res.workflow);
      })
      .catch(() => {
        // ignore
      });
    apiFetch<{
      exists?: boolean;
      schematic_ir?: { components?: unknown[]; nets?: unknown[]; erc_self_check?: { valid?: boolean; warnings?: string[] } };
    }>(`/api/eda/jlc/ir?project_dir=${encodeURIComponent(activeProjectDir)}`)
      .then((res) => {
        if (res.exists && res.schematic_ir) {
          setIrSummary({
            components: res.schematic_ir.components?.length ?? 0,
            nets: res.schematic_ir.nets?.length ?? 0,
            valid: res.schematic_ir.erc_self_check?.valid !== false,
            warnings: res.schematic_ir.erc_self_check?.warnings || [],
          });
        } else {
          setIrSummary(null);
        }
      })
      .catch(() => {
        // ignore
      });
  }, [activeProjectDir, svgRefreshNonce, detail?.hardware?.workflow?.stage, detail?.hardware?.workflow?.schematic_locked]);

  useEffect(() => {
    if (requestedPcbCanvasView) {
      setViewMode(requestedPcbCanvasView);
      requestPcbCanvasView(null);
    }
  }, [requestedPcbCanvasView, requestPcbCanvasView]);

  const effWorkflow = detail?.hardware?.workflow || jlcWorkflow;
  const isAwaitingSchConfirm = Boolean(
    (effWorkflow?.schematic_generated || detail?.hardware?.sch_2d_svg) &&
      !effWorkflow?.schematic_locked &&
      !effWorkflow?.pcb_routed &&
      !detail?.hardware?.pcb_2d_svg,
  );

  useEffect(() => {
    if (isAwaitingSchConfirm) {
      setViewMode('2d_sch');
    }
  }, [isAwaitingSchConfirm, activeProjectDir]);

  useEffect(() => {
    if (activeBlocks.length > 0 && chosenBlocks.length === 0) {
      setChosenBlocks(activeBlocks);
    }
  }, [activeBlocks, chosenBlocks.length]);

  const hw = detail?.hardware;
  const bomRows: BomRow[] = hw?.bom_rows || [];
  const filteredBom = useMemo(() => {
    const q = bomQuery.trim().toLowerCase();
    if (!q) return bomRows;
    return bomRows.filter((r) => JSON.stringify(r).toLowerCase().includes(q));
  }, [bomRows, bomQuery]);

  const drcViolations = hw?.drc?.violations_count ?? 0;
  const drcUnconnected = hw?.drc?.unconnected_count ?? 0;
  const ercErrors = hw?.erc?.error_count ?? 0;

  const runAction = async (label: string, fn: () => Promise<void>) => {
    setBusyAction(label);
    try {
      await fn();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : `${label}失败`, 'error');
    } finally {
      setBusyAction('');
    }
  };

  const handleOpenDesktopEda = () =>
    runAction(isKicadMode ? '正在打开桌面 KiCad' : '正在打开嘉立创 EDA 专业版', async () => {
      const res = await apiFetch<{ success?: boolean; cloud_only?: boolean; message?: string; error?: string }>(
        '/api/projects/open_local',
        {
          method: 'POST',
          body: JSON.stringify({
            project_dir: activeProjectDir,
            action: isKicadMode ? 'kicad' : 'lceda',
            target_path: selectedPcb || null,
          }),
        },
      );
      if (res.success) {
        pushToast(res.message || (isKicadMode ? '已在桌面 KiCad 中打开工程' : '已在嘉立创 EDA 专业版中打开工程'), 'success');
      } else if (res.cloud_only) {
        pushToast('当前为远端云端环境，正在为您导出工程包供本机打开...', 'info');
        await handleExportAllBundle();
      } else {
        pushToast(res.error || (isKicadMode ? '打开桌面 KiCad 失败' : '打开嘉立创 EDA 专业版失败'), 'warn');
      }
    });

  const handleSyncDesktopEda = () =>
    runAction(isKicadMode ? '正在同步桌面 KiCad 变更' : '正在同步桌面嘉立创变更', async () => {
      const res = await apiFetch<{
        success?: boolean;
        detail?: ProjectDetail;
        sync?: { footprints_count?: number; message?: string };
        error?: string;
      }>(
        '/api/hardware/sync_kicad',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, eda_mode: edaEngine }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      setSvgRefreshNonce((n) => n + 1);
      pushToast(
        res.sync?.message || `无损同步完成（已保留 ${res.sync?.footprints_count ?? 0} 个封装物理坐标）`,
        'success',
      );
    });

  const handleCheckAndAutoroute = () =>
    runAction(isKicadMode ? '正在执行 KiCad ERC + Freerouting + DRC' : '正在执行 ERC + 自动布线 + DRC 校验', async () => {
      await apiFetch('/api/hardware/erc', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, eda_mode: edaEngine }),
      });
      const rRoute = await apiFetch<{ success?: boolean; detail?: ProjectDetail; autoroute?: { message?: string; error?: string } }>(
        '/api/hardware/autoroute',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null, eda_mode: edaEngine }),
        },
      );
      await apiFetch('/api/verify/drc', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null, eda_mode: edaEngine }),
      });
      await apiFetch('/api/verify/render2d', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null, eda_mode: edaEngine }),
      });
      if (rRoute.detail) setActiveDetail(rRoute.detail);
      await refreshActiveDetail();
      setSvgRefreshNonce((n) => n + 1);
      pushToast(rRoute.autoroute?.message || '已完成 ERC、自动布线、DRC 检查并刷新矢量图', 'success');
    });

  const handleRefreshRender = () =>
    runAction('正在刷新 2D/3D 视图', async () => {
      await apiFetch('/api/verify/render2d', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null, eda_mode: edaEngine }),
      });
      if (viewMode === '3d') {
        await apiFetch('/api/verify/render3d', {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null, eda_mode: edaEngine }),
        });
      }
      await refreshActiveDetail();
      setSvgRefreshNonce((n) => n + 1);
      pushToast('硬件视图已刷新', 'success');
    });

  const handleRefresh3dRender = () =>
    runAction('正在渲染正反面 3D 与交互模型', async () => {
      const res = await apiFetch<{ success?: boolean; error?: string; model_3d_glb?: string }>(
        '/api/verify/render3d',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null, eda_mode: edaEngine }),
        },
      );
      if (res && res.success === false) {
        throw new Error(res.error || '3D 渲染失败');
      }
      await refreshActiveDetail();
      setSvgRefreshNonce((n) => n + 1);
      if (res?.model_3d_glb) setPreview3dTab('interactive');
      pushToast('3D 交互模型与顶/底双面渲染图已更新', 'success');
    });

  const handleExportStep3d = () => {
    if (hw?.model_3d_step) {
      triggerFileDownload(hw.model_3d_step);
      pushToast('正在下载结构装配用 STEP 3D 模型', 'success');
      return;
    }
    void runAction('正在导出 STEP 3D 模型', async () => {
      const res = await apiFetch<{ success?: boolean; step_file?: string; detail?: ProjectDetail; error?: string }>(
        '/api/export/step3d',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null, eda_mode: edaEngine }),
        },
      );
      if (!res?.success || !res.step_file) {
        throw new Error(res?.error || 'STEP 模型导出失败');
      }
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      triggerFileDownload(res.step_file);
      pushToast('STEP 3D 装配模型已导出并开始下载', 'success');
    });
  };

  const handleExportJlc = () =>
    runAction('正在导出嘉立创 SMT + Gerber', async () => {
      const res = await apiFetch<{ success?: boolean; detail?: ProjectDetail; export?: { zip_path?: string } }>(
        '/api/pcb/export_jlc',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null, eda_mode: edaEngine }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      if (res.export?.zip_path) triggerFileDownload(res.export.zip_path);
      pushToast('已生成嘉立创打样 Gerber、SMT BOM 与贴片坐标 CPL', 'success');
    });

  const handleExportEasyEda = () =>
    runAction('正在导出嘉立创 EDA 工程包', async () => {
      const res = await apiFetch<{ success?: boolean; easyeda_zip?: string; editor_url?: string; message?: string }>(
        '/api/projects/open_local',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, action: 'easyeda' }),
        },
      );
      if (res.easyeda_zip) triggerFileDownload(res.easyeda_zip);
      if (res.editor_url) window.open(res.editor_url, '_blank', 'noopener');
      pushToast(res.message || '已生成嘉立创 EDA 专业版导入包', 'success');
    });

  const handleExportAllBundle = async () => {
    const res = await apiFetch<{ success?: boolean; bundle?: { bundle_zip?: string; bundle_name?: string }; error?: string }>(
      '/api/projects/export_bundle',
      {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir }),
      },
    );
    if (res.success && res.bundle?.bundle_zip) {
      triggerFileDownload(res.bundle.bundle_zip, res.bundle.bundle_name);
      pushToast(`已导出全套交付包：${res.bundle.bundle_name}`, 'success');
    } else {
      pushToast(res.error || '导出交付包失败', 'error');
    }
  };

  const handleFetchLcsc = () =>
    runAction(`抓取立创器件 ${lcscInput}`, async () => {
      const id = lcscInput.trim().toUpperCase();
      if (!id) return;
      const res = await apiFetch<{ success?: boolean; message?: string; symbol_name?: string; error?: string }>(
        '/api/library/fetch_lcsc',
        {
          method: 'POST',
          body: JSON.stringify({ lcsc_id: id, project_dir: activeProjectDir }),
        },
      );
      if (res.success) {
        setLcscMsg(`已入库：${id} (${res.symbol_name || '真符号 + 真封装'})`);
        pushToast(`立创物料 ${id} 已抓库并挂载至工程库表`, 'success');
      } else {
        setLcscMsg(res.error || '抓库失败');
        pushToast(res.error || '抓库失败', 'warn');
      }
    });

  const handleSearchLib = async () => {
    if (!libQuery.trim()) return;
    try {
      const res = await apiFetch<{ symbols?: Array<{ name: string; lib?: string }>; footprints?: Array<{ name: string; lib?: string }> }>(
        '/api/library/search',
        {
          method: 'POST',
          body: JSON.stringify({ query: libQuery.trim(), limit: 20 }),
        },
      );
      const merged = [
        ...(res.symbols || []).map((s) => ({ ...s, kind: '符号' })),
        ...(res.footprints || []).map((f) => ({ ...f, kind: '封装' })),
      ];
      setLibResults(merged);
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '检索失败', 'error');
    }
  };

  const handleApplyBlocks = () =>
    runAction('合成子电路积木并增量更新版图', async () => {
      const res = await apiFetch<{ success?: boolean; detail?: ProjectDetail; error?: string }>(
        '/api/hardware/apply_blocks',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, block_ids: chosenBlocks }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      setSvgRefreshNonce((n) => n + 1);
      setDrawer('none');
      pushToast('已按所选子电路积木增量更新原理图与 PCB（保留手动摆位）', 'success');
    });

  const handleOptimizeBom = () =>
    runAction('优选立创 SMT 基础库', async () => {
      const res = await apiFetch<{ success?: boolean; detail?: ProjectDetail; replaced_count?: number }>(
        '/api/pcb/bom/optimize_jlc',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      pushToast(`立创基础库优选完成（替换 ${res.replaced_count ?? 0} 项物料）`, 'success');
    });

  const handleSaveBomRow = () =>
    runAction(`保存 BOM 物料 ${editingBomRef}`, async () => {
      if (!editingBomRef) return;
      const res = await apiFetch<{ success?: boolean; detail?: ProjectDetail; update?: { error?: string } }>(
        '/api/pcb/bom/update',
        {
          method: 'POST',
          body: JSON.stringify({
            project_dir: activeProjectDir,
            reference: editingBomRef,
            value: editBomVal.trim(),
            lcsc: editBomLcsc.trim().toUpperCase(),
            lib_type: editBomLibType,
          }),
        },
      );
      if (res.success) {
        if (res.detail) setActiveDetail(res.detail);
        else await refreshActiveDetail();
        setEditingBomRef(null);
        pushToast(`已更新位号 ${editingBomRef} 的立创编号与库别`, 'success');
      } else {
        pushToast(res.update?.error || '更新 BOM 失败', 'error');
      }
    });

  const handleAddCustomLibDir = () =>
    runAction('挂载私有器件库目录', async () => {
      const dir = customLibDir.trim();
      if (!dir) return;
      const res = await apiFetch<{ success?: boolean; custom_lib_dirs?: string[]; error?: string }>(
        '/api/library/custom_dirs',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, dirs: [dir] }),
        },
      );
      if (res.success) {
        if (Array.isArray(res.custom_lib_dirs)) setCustomLibDirs(res.custom_lib_dirs);
        setCustomLibDir('');
        pushToast('已挂载私有符号/封装库目录并更新工程库表', 'success');
      } else {
        pushToast(res.error || '挂载失败，请确认目录路径存在', 'warn');
      }
    });

  const handleResetHardwareScaffold = () =>
    runAction('重建原理图与 PCB 工程骨架', async () => {
      const res = await apiFetch<{ success?: boolean; detail?: ProjectDetail; error?: string }>(
        '/api/scaffold/hardware',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, overwrite: true, eda_mode: edaEngine }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      setSvgRefreshNonce((n) => n + 1);
      pushToast('已按当前规格与引脚重建原理图、PCB 版图与 BOM', 'success');
    });

  const handleJlcGenerateSchematic = () =>
    runAction(isKicadMode ? '正在调用 KiCad 10 生成原理图与 ERC' : '正在调用嘉立创 EDA CLI 生成原理图与 ERC', async () => {
      const res = await apiFetch<{
        success?: boolean;
        message?: string;
        workflow?: JlcWorkflowState;
        detail?: ProjectDetail;
        error?: string;
      }>('/api/eda/jlc/schematic', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, eda_mode: edaEngine }),
      });
      if (!res.success) {
        pushToast(res.error || '原理图生成失败', 'error');
        return;
      }
      if (res.workflow) setJlcWorkflow(res.workflow);
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      setViewMode('2d_sch');
      setSvgRefreshNonce((n) => n + 1);
      pushToast(
        res.message || (isKicadMode ? 'KiCad 10 原理图与 ERC 校验已生成，请审阅并锁定原理图' : '嘉立创原理图与 ERC 校验已生成，请审阅并锁定原理图'),
        'success',
      );
    });

  const handleToggleSchematicLock = () =>
    runAction(jlcWorkflow?.schematic_locked ? '解锁原理图' : '锁定原理图 (Gate 2)', async () => {
      const nextLock = !Boolean(jlcWorkflow?.schematic_locked);
      const res = await apiFetch<{ success?: boolean; workflow?: JlcWorkflowState; message?: string }>(
        '/api/eda/jlc/schematic/lock',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, locked: nextLock }),
        },
      );
      if (res.workflow) setJlcWorkflow(res.workflow);
      pushToast(res.message || (nextLock ? '原理图已锁定，可执行 AI 自动布局布线' : '原理图已解锁'), 'success');
    });

  const handleJlcAutoPlaceRoute = () =>
    runAction(
      isKicadMode ? '正在执行 KiCad 10 布局 + Freerouting 自动布线与 DRC' : '正在执行 1~6 层 AI 自动布局布线与 DRC 自愈',
      async () => {
      const tpl = stackupTemplates.find((t) => t.code === chosenStackupCode);
      const targetLayers = tpl?.layers || (chosenStackupCode.startsWith('6L') ? 6 : chosenStackupCode.startsWith('4L') ? 4 : chosenStackupCode.startsWith('1L') ? 1 : 2);
      const res = await apiFetch<{
        success?: boolean;
        message?: string;
        workflow?: JlcWorkflowState;
        detail?: ProjectDetail;
        error?: string;
      }>('/api/eda/jlc/place_route', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          layers: targetLayers,
          stackup_code: chosenStackupCode,
          preserve_existing_placement: true,
          auto_lock_schematic_if_ready: true,
          eda_mode: edaEngine,
        }),
      });
      if (!res.success) {
        pushToast(res.error || 'AI 自动布局布线失败', 'error');
        return;
      }
      if (res.workflow) setJlcWorkflow(res.workflow);
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      setViewMode('2d_pcb');
      setSvgRefreshNonce((n) => n + 1);
      pushToast(res.message || '1~6 层 AI 自动布局布线与生产包导出完成！', 'success');
    });

  if (!detail) {
    return <div className="p-10 text-center text-xs text-[var(--ink-muted)]">请先选择或新建一个硬件工程</div>;
  }

  return (
    <div className="h-full flex flex-col p-4 gap-3 text-xs">
      {/* Dual EDA Engine (JLCEDA Pro / KiCad 10) Control Strip */}
      <div className="shrink-0 rounded-xl border border-sky-500/30 bg-gradient-to-r from-[var(--surface-panel)] via-[var(--surface-panel)] to-sky-500/5 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <EdaEngineToggle />
          <button
            type="button"
            onClick={() => setShowBridgeWizard((v) => !v)}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-sky-500/15 hover:bg-sky-500/25 text-sky-600 dark:text-sky-400 font-semibold text-[11px] cursor-pointer"
          >
            <Cable className="w-3.5 h-3.5" aria-hidden="true" />
            <span>
              {isKicadMode
                ? jlcEdaStatus?.kicad?.cli_ready
                  ? `KiCad ${jlcEdaStatus.kicad.version || '10'}`
                  : 'KiCad 未安装'
                : jlcEdaStatus?.active_mode === 'desktop_wss_bridge' || jlcEdaStatus?.active_mode === 'local_lceda_cli'
                  ? '嘉立创 CLI'
                  : jlcEdaStatus?.active_mode === 'desktop_api_gateway' || jlcEdaStatus?.active_mode === 'local_api_gateway'
                    ? 'API Gateway'
                    : '云端引擎'}
            </span>
          </button>
          {irSummary && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[10px] font-mono-code text-[var(--ink-secondary)]">
              {irSummary.components} 器件 · {irSummary.nets} 网络
            </span>
          )}

          <div className="inline-flex items-center gap-1">
            <Layers className="w-3.5 h-3.5 text-[var(--ink-muted)]" aria-hidden="true" />
            <label htmlFor="pcb-stackup-select" className="sr-only">选择层数与叠层</label>
            <select
              id="pcb-stackup-select"
              value={chosenStackupCode}
              onChange={(e) => setChosenStackupCode(e.target.value)}
              className="h-7 px-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[11px] font-mono-code text-[var(--ink-primary)]"
            >
              {(stackupTemplates.length > 0
                ? stackupTemplates
                : [
                    { code: '1L-FR4-1.6', layers: 1, name: '1层' },
                    { code: '2L-FR4-1.6', layers: 2, name: '2层' },
                    { code: '4L-JLC7628', layers: 4, name: '4层' },
                    { code: '4L-JLC3313', layers: 4, name: '4层' },
                    { code: '6L-JLC06161H-3313', layers: 6, name: '6层' },
                  ]
              ).map((t) => (
                <option key={t.code} value={t.code}>
                  {t.layers}层 · {t.code}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={Boolean(busyAction)}
            onClick={() => void handleJlcGenerateSchematic()}
            className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:border-sky-500 text-[11px] font-semibold text-[var(--ink-primary)] cursor-pointer disabled:opacity-60"
          >
            <GitBranch className="w-3 h-3 text-sky-500" aria-hidden="true" />
            画原理图
          </button>

          <button
            type="button"
            disabled={Boolean(busyAction)}
            onClick={() => void handleToggleSchematicLock()}
            className={`inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border text-[11px] font-semibold cursor-pointer disabled:opacity-60 ${
              jlcWorkflow?.schematic_locked
                ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                : 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300'
            }`}
          >
            {jlcWorkflow?.schematic_locked ? (
              <Lock className="w-3 h-3" aria-hidden="true" />
            ) : (
              <Unlock className="w-3 h-3" aria-hidden="true" />
            )}
            {jlcWorkflow?.schematic_locked ? '已锁定' : '锁定原理图'}
          </button>

          <button
            type="button"
            disabled={Boolean(busyAction)}
            onClick={() => void handleJlcAutoPlaceRoute()}
            className="inline-flex items-center gap-1 px-3 h-7 rounded-lg bg-sky-600 hover:bg-sky-700 text-white text-[11px] font-semibold cursor-pointer disabled:opacity-60"
          >
            <Wand2 className="w-3 h-3" aria-hidden="true" />
            自动布局布线
          </button>

          <button
            type="button"
            onClick={() => setActiveTab('fab')}
            className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-semibold cursor-pointer"
          >
            <Factory className="w-3 h-3" aria-hidden="true" />
            打板 ({tianboQuota?.remaining_count ?? 5}/5)
          </button>
        </div>

        {showBridgeWizard && (
          <div className="w-full mt-1 pt-2.5 border-t border-[var(--border-hairline)] text-[11px] text-[var(--ink-secondary)] space-y-1.5">
            {isKicadMode ? (
              <>
                <div className="font-semibold text-[var(--ink-primary)]">
                  通道：{jlcEdaStatus?.kicad?.hint || '本机 KiCad CLI + pcbnew + Freerouting v2.6'}
                </div>
                <div className="text-[11px] text-[var(--ink-muted)] font-mono-code">
                  kicad-cli: {jlcEdaStatus?.kicad?.cli_bin || '未检测到'} · pcbnew: {jlcEdaStatus?.kicad?.pcbnew_ready ? '就绪' : '未就绪'} · Freerouting: {jlcEdaStatus?.kicad?.freerouting_ready ? 'v2.6 就绪' : '未就绪'}
                </div>
              </>
            ) : (
              <>
                <div className="font-semibold text-[var(--ink-primary)]">
                  通道：{jlcEdaStatus?.mode_label || '云端引擎'}
                  {jlcEdaStatus?.host_probe?.detected_version ? ` · v${jlcEdaStatus.host_probe.detected_version}` : ''}
                </div>
                {(jlcEdaStatus?.host_probe?.action_guide || []).length > 0 && (
                  <ul className="space-y-0.5 text-[11px] text-[var(--ink-muted)]">
                    {jlcEdaStatus!.host_probe.action_guide!.map((g) => (
                      <li key={g}>• {g}</li>
                    ))}
                  </ul>
                )}
              </>
            )}
          </div>
        )}
      </div>
      {/* SINGLE-ROW PROFESSIONAL EDA TOOLBAR (replaces legacy 4-row 56-button stack!) */}
      <div
        role="toolbar"
        aria-label="PCB 硬件设计主工具栏"
        className="shrink-0 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] px-3 py-2 flex flex-wrap items-center justify-between gap-2"
      >
        {/* Left: Segmented View Tabs + Board Selector */}
        <div className="flex flex-wrap items-center gap-2" role="group" aria-label="画布视图切换">
          <div className="inline-flex p-0.5 rounded-lg bg-[var(--surface-subtle)] border border-[var(--border-hairline)]">
            {(
              [
                ['2d_pcb', '2D 版图', <CircuitBoard key="i1" className="w-3.5 h-3.5" />],
                ['2d_sch', '原理图', <GitBranch key="i2" className="w-3.5 h-3.5" />],
                ['3d', '3D 视图', <Box key="i3" className="w-3.5 h-3.5" />],
                ['bom', `BOM (${bomRows.length})`, <Table2 key="i4" className="w-3.5 h-3.5" />],
              ] as const
            ).map(([id, label, icon]) => (
              <button
                key={id}
                type="button"
                aria-pressed={viewMode === id}
                onClick={() => setViewMode(id)}
                className={`inline-flex items-center gap-1.5 px-2.5 h-7 rounded-md text-xs font-medium transition cursor-pointer ${
                  viewMode === id
                    ? 'bg-[var(--surface-panel)] text-[var(--brand-ink)] shadow-xs font-semibold'
                    : 'text-[var(--ink-secondary)] hover:text-[var(--ink-primary)]'
                }`}
              >
                {icon}
                <span>{label}</span>
              </button>
            ))}
          </div>

          {hw && hw.pcb_files.length > 0 && (
            <select
              aria-label="选择 PCB 文件"
              value={selectedPcb}
              onChange={(e) => setSelectedPcb(e.target.value)}
              className="h-8 px-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] font-mono-code text-xs max-w-[190px] truncate"
            >
              {hw.pcb_files.map((p) => (
                <option key={p} value={p}>
                  {friendlyFilename(p)}
                </option>
              ))}
            </select>
          )}
        </div>

        {/* Right: Primary CTA + Dropdown Menus */}
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="操作">
          <button
            type="button"
            disabled={Boolean(busyAction)}
            onClick={() => void handleCheckAndAutoroute()}
            className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] disabled:opacity-60 text-white font-semibold cursor-pointer whitespace-nowrap"
          >
            {busyAction ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Wand2 className="w-3.5 h-3.5" aria-hidden="true" />}
            <span>{busyAction || '自检与布线'}</span>
          </button>

          <DropdownMenu
            label="元件与积木"
            icon={<Blocks className="w-3.5 h-3.5" aria-hidden="true" />}
            items={[
              {
                id: 'lib',
                label: '元器件库',
                icon: <Cpu className="w-3.5 h-3.5" />,
                onClick: () => setDrawer((d) => (d === 'library' ? 'none' : 'library')),
              },
              {
                id: 'blocks',
                label: '子电路积木',
                icon: <Blocks className="w-3.5 h-3.5" />,
                onClick: () => setDrawer((d) => (d === 'blocks' ? 'none' : 'blocks')),
              },
              {
                id: 'heal',
                label: 'DRC 自动修复',
                icon: <ShieldCheck className="w-3.5 h-3.5" />,
                onClick: () =>
                  void runAction('DRC 修复中', async () => {
                    const res = await apiFetch<{ detail?: ProjectDetail }>('/api/verify/drc_heal', {
                      method: 'POST',
                      body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null, eda_mode: edaEngine }),
                    });
                    if (res.detail) setActiveDetail(res.detail);
                    else await refreshActiveDetail();
                    setSvgRefreshNonce((n) => n + 1);
                    pushToast('DRC 修复完成', 'success');
                  }),
              },
              {
                id: 'hw-scaffold',
                label: '重建工程骨架',
                icon: <RotateCcw className="w-3.5 h-3.5" />,
                onClick: () => void handleResetHardwareScaffold(),
              },
            ]}
          />

          <DropdownMenu
            label="桌面协同"
            icon={<ExternalLink className="w-3.5 h-3.5" aria-hidden="true" />}
            items={[
              {
                id: 'desktop-open',
                label: isKicadMode ? '在桌面 KiCad 中打开' : '在嘉立创专业版中打开',
                icon: <ExternalLink className="w-3.5 h-3.5 text-emerald-600" />,
                tone: 'primary',
                onClick: () => void handleOpenDesktopEda(),
              },
              {
                id: 'sync',
                label: isKicadMode ? '同步桌面 KiCad 变更' : '同步桌面嘉立创变更',
                icon: <RefreshCw className="w-3.5 h-3.5" />,
                onClick: () => void handleSyncDesktopEda(),
              },
              {
                id: 'easyeda',
                label: '导出嘉立创工程 (.eprj3)',
                icon: <CircuitBoard className="w-3.5 h-3.5" />,
                onClick: () => void handleExportEasyEda(),
              },
            ]}
          />

          <DropdownMenu
            label="导出"
            icon={<Download className="w-3.5 h-3.5" aria-hidden="true" />}
            items={[
              {
                id: 'jlc',
                label: '导出 Gerber + SMT',
                icon: <Download className="w-3.5 h-3.5" />,
                onClick: () => void handleExportJlc(),
              },
              {
                id: 'bundle',
                label: '导出交付包 (ZIP)',
                icon: <Download className="w-3.5 h-3.5" />,
                onClick: () => void runAction('打包中', handleExportAllBundle),
              },
              {
                id: 'bom-page',
                label: '独立 BOM 报表',
                icon: <Table2 className="w-3.5 h-3.5" />,
                onClick: () => window.open(`/bom?project_dir=${encodeURIComponent(activeProjectDir)}`, '_blank', 'noopener'),
              },
            ]}
          />
        </div>
      </div>

      {/* Optional On-Demand Inline Drawer: Dual-Track Component Library OR Sub-Circuit Blocks */}
      {drawer === 'library' && (
        <div className="shrink-0 rounded-xl border border-[var(--brand-primary)]/40 bg-[var(--surface-panel)] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-[var(--ink-primary)]">元器件库</span>
            <button type="button" onClick={() => setDrawer('none')} className="text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer">
              收起
            </button>
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            <div className="p-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] space-y-2">
              <div className="font-medium text-[var(--ink-primary)]">立创 LCSC 抓库</div>
              <div className="flex gap-2">
                <input
                  value={lcscInput}
                  onChange={(e) => setLcscInput(e.target.value)}
                  placeholder="C82942 / C2040"
                  className="flex-1 px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code"
                />
                <button
                  type="button"
                  onClick={() => void handleFetchLcsc()}
                  className="px-3 py-1.5 rounded-lg bg-[var(--brand-primary)] text-white font-semibold cursor-pointer"
                >
                  抓取
                </button>
              </div>
              {lcscMsg && <div className="text-[11px] text-[var(--ink-secondary)] font-mono-code">{lcscMsg}</div>}
            </div>
            <div className="p-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] space-y-2">
              <div className="font-medium text-[var(--ink-primary)]">本地标准封装库检索</div>
              <div className="flex gap-2">
                <input
                  value={libQuery}
                  onChange={(e) => setLibQuery(e.target.value)}
                  onKeyDown={(e) => e.key === 'Enter' && void handleSearchLib()}
                  placeholder="ESP32 / LQFP-48 / SOT-23"
                  className="flex-1 px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code"
                />
                <button
                  type="button"
                  onClick={() => void handleSearchLib()}
                  className="px-3 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-medium cursor-pointer"
                >
                  检索
                </button>
              </div>
              {libResults.length > 0 && (
                <div className="max-h-24 overflow-y-auto divide-y divide-[var(--border-hairline)] text-[11px] font-mono-code">
                  {libResults.map((r, i) => (
                    <div key={i} className="py-1 flex justify-between gap-2">
                      <span className="truncate text-[var(--ink-primary)]">{r.name}</span>
                      <span className="text-[var(--ink-muted)] shrink-0">{r.kind} · {r.lib}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="p-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-medium text-[var(--ink-primary)]">私有器件库目录</span>
              {customLibDirs.length > 0 && (
                <span className="text-[11px] font-mono-code text-[var(--ink-muted)]">
                  已挂载 {customLibDirs.length}
                </span>
              )}
            </div>
            <div className="flex gap-2">
              <input
                value={customLibDir}
                onChange={(e) => setCustomLibDir(e.target.value)}
                placeholder="输入库目录绝对路径"
                className="flex-1 px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code"
              />
              <button
                type="button"
                onClick={() => void handleAddCustomLibDir()}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] font-medium cursor-pointer"
              >
                <FolderPlus className="w-3.5 h-3.5" aria-hidden="true" />
                挂载
              </button>
            </div>
            {customLibDirs.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {customLibDirs.map((d) => (
                  <span key={d} className="px-2 py-0.5 rounded bg-[var(--surface-panel)] border border-[var(--border-hairline)] font-mono-code text-[10px] text-[var(--ink-secondary)]">
                    {d}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {drawer === 'blocks' && (
        <div className="shrink-0 rounded-xl border border-[var(--brand-primary)]/40 bg-[var(--surface-panel)] p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-[var(--ink-primary)]">子电路积木</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void handleApplyBlocks()}
                className="px-3 py-1.5 rounded-lg bg-[var(--brand-primary)] text-white font-semibold cursor-pointer"
              >
                应用积木
              </button>
              <button type="button" onClick={() => setDrawer('none')} className="text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer">
                收起
              </button>
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2">
            {circuitBlocks.map((b) => {
              const checked = chosenBlocks.includes(b.id);
              return (
                <label
                  key={b.id}
                  className={`p-2.5 rounded-lg border cursor-pointer flex items-start gap-2 transition ${
                    checked
                      ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)]/40'
                      : 'border-[var(--border-hairline)] bg-[var(--surface-canvas)]'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() =>
                      setChosenBlocks((prev) =>
                        prev.includes(b.id) ? prev.filter((x) => x !== b.id) : [...prev, b.id],
                      )
                    }
                    className="mt-0.5"
                  />
                  <span className="min-w-0">
                    <span className="block font-medium text-[var(--ink-primary)] leading-snug">{b.title}</span>
                    <span className="block text-[10px] text-[var(--ink-muted)] mt-0.5 line-clamp-2">{b.summary}</span>
                  </span>
                </label>
              );
            })}
          </div>
        </div>
      )}

      {/* Gate 2: Stage A Schematic Review & Lock Banner ("先确认原理图，再画 PCB") */}
      {isAwaitingSchConfirm && (
        <div className="shrink-0 rounded-xl border border-amber-500/45 bg-gradient-to-r from-amber-500/10 via-[var(--surface-panel)] to-emerald-500/10 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-800 dark:text-amber-300 font-semibold text-[11px]">
              <Lock className="w-3 h-3" aria-hidden="true" />
              Stage A 原理图待审阅确认 (Gate 2)
            </span>
            <span className="text-[11px] text-[var(--ink-secondary)]">
              已按企业原理图规范生成原理图
              {hw?.sch_2d_pages && hw.sch_2d_pages.length > 0 ? `（共 ${hw.sch_2d_pages.length} 页）` : ''}
              {irSummary ? ` · ${irSummary.components} 器件 / ${irSummary.nets} 网络` : ''}
              {` · 原生 ERC ${ercErrors} 错误`}
              {hw?.schematic_spec_audit
                ? ` · 规范审计 P0=${hw.schematic_spec_audit.p0_count ?? 0}/P1=${hw.schematic_spec_audit.p1_count ?? 0}`
                : ''}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {viewMode !== '2d_sch' && (
              <button
                type="button"
                onClick={() => setViewMode('2d_sch')}
                className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[11px] font-medium text-[var(--ink-primary)] cursor-pointer"
              >
                <GitBranch className="w-3 h-3 text-sky-500" aria-hidden="true" />
                切至原理图审阅
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                setCopilotDraft('请对当前原理图做以下修改（修改完成后重新校验 ERC 与原理图规范，暂不进入 PCB 布线）：');
                setCopilotOpen(true);
              }}
              className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[11px] font-medium text-[var(--ink-primary)] cursor-pointer"
            >
              <Pencil className="w-3 h-3" aria-hidden="true" />
              修改原理图
            </button>
            <button
              type="button"
              disabled={Boolean(busyAction)}
              onClick={() => {
                setCopilotOpen(true);
                window.setTimeout(() => {
                  window.dispatchEvent(
                    new CustomEvent('vulcan:copilot-send', {
                      detail: {
                        message:
                          '原理图已审阅确认无误，请锁定原理图并按企业 PCB 设计规范执行 Stage B PCB 布局布线、DRC 校验与 3D/生产包导出。',
                      },
                    }),
                  );
                }, 60);
              }}
              className="inline-flex items-center gap-1 px-3 h-7 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-semibold cursor-pointer disabled:opacity-60"
            >
              <Sparkles className="w-3 h-3" aria-hidden="true" />
              确认原理图，让维吉尔开始画 PCB
            </button>
          </div>
        </div>
      )}

      {/* PRIMARY CANVAS WORKSPACE */}
      <div className="flex-1 min-h-[540px] flex flex-col">
        {viewMode === '2d_pcb' && (
          <InteractiveSvgCanvas
            mode="pcb"
            filePath={hw?.pcb_2d_svg}
            emptyText="暂无 2D 版图"
            highlightQuery={crossProbe?.pin || crossProbe?.net || crossProbe?.ref}
            refreshNonce={svgRefreshNonce}
            onRefresh={() => void handleRefreshRender()}
            onSelectToken={(token) => {
              const matchedPin = detail.pinout.find(
                (p) => p.pin.toUpperCase() === token.toUpperCase() || p.net_name.toUpperCase() === token.toUpperCase(),
              );
              triggerCrossProbe({
                ref: matchedPin ? undefined : token,
                pin: matchedPin?.pin,
                net: matchedPin?.net_name || token,
                source: 'pcb',
              });
              pushToast(`已定位 ${token}`, 'info');
            }}
          />
        )}

        {viewMode === '2d_sch' && (() => {
          const schPages = hw?.sch_2d_pages || [];
          const hasMultiPages = schPages.length > 1;
          const safeIdx = activeSchPageIdx >= schPages.length ? 0 : activeSchPageIdx;
          const activeSchPath = hasMultiPages
            ? (safeIdx === -1 ? hw?.sch_2d_svg : (schPages[safeIdx]?.abs_path || hw?.sch_2d_svg))
            : (hw?.sch_2d_svg || schPages[0]?.abs_path);
          return (
            <div className="h-full flex flex-col gap-2 min-h-0">
              {hasMultiPages && (
                <div className="flex items-center gap-1.5 flex-wrap px-2.5 py-1.5 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[11px]">
                  <span className="font-semibold text-[var(--ink-secondary)] mr-1">
                    原理图分页 ({schPages.length} 页)
                  </span>
                  {schPages.map((pg, idx) => (
                    <button
                      key={pg.rel_path}
                      type="button"
                      onClick={() => setActiveSchPageIdx(idx)}
                      className={`px-2 h-6 rounded-md border transition cursor-pointer ${
                        safeIdx === idx
                          ? 'bg-[var(--brand-primary)] text-white border-[var(--brand-primary)] font-semibold'
                          : 'border-[var(--border-hairline)] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)]'
                      }`}
                    >
                      {pg.name}
                    </button>
                  ))}
                  {hw?.sch_2d_svg && (
                    <button
                      type="button"
                      onClick={() => setActiveSchPageIdx(-1)}
                      className={`ml-auto px-2.5 h-6 rounded-md border transition cursor-pointer ${
                        safeIdx === -1
                          ? 'bg-[var(--brand-primary)] text-white border-[var(--brand-primary)] font-semibold'
                          : 'border-[var(--border-hairline)] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)]'
                      }`}
                    >
                      全部总览
                    </button>
                  )}
                </div>
              )}
              <div className="flex-1 min-h-0">
                <InteractiveSvgCanvas
                  mode="schematic"
                  filePath={activeSchPath}
                  emptyText="暂无原理图"
                  highlightQuery={crossProbe?.pin || crossProbe?.net || crossProbe?.ref}
                  refreshNonce={svgRefreshNonce}
                  onRefresh={() => void handleRefreshRender()}
                  onSelectToken={(token) => {
                    triggerCrossProbe({ net: token, source: 'pcb' });
                    pushToast(`已定位 ${token}`, 'info');
                  }}
                />
              </div>
            </div>
          );
        })()}

        {viewMode === '3d' && (() => {
          const hasInteractiveModel = Boolean(hw?.model_3d_glb);
          const effective3dTab: 'interactive' | 'static' =
            preview3dTab === 'interactive' && hasInteractiveModel ? 'interactive' : 'static';
          return (
            <div className="h-full rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-[var(--ink-primary)]">3D 预览</span>
                  <div className="inline-flex items-center p-0.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] text-[11px]">
                    <button
                      type="button"
                      disabled={!hasInteractiveModel}
                      title={hasInteractiveModel ? '鼠标拖拽 360° 自由旋转查看顶/底/侧面' : '请先点击右侧「生成/刷新 3D」导出交互模型'}
                      onClick={() => setPreview3dTab('interactive')}
                      className={`px-2.5 h-6 rounded-md transition ${
                        effective3dTab === 'interactive'
                          ? 'bg-[var(--brand-primary)] text-white font-semibold cursor-pointer'
                          : hasInteractiveModel
                            ? 'text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer'
                            : 'text-[var(--ink-muted)] opacity-50 cursor-not-allowed'
                      }`}
                    >
                      交互 3D (360°)
                    </button>
                    <button
                      type="button"
                      onClick={() => setPreview3dTab('static')}
                      className={`px-2.5 h-6 rounded-md transition cursor-pointer ${
                        effective3dTab === 'static'
                          ? 'bg-[var(--brand-primary)] text-white font-semibold'
                          : 'text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)]'
                      }`}
                    >
                      顶/底双面图
                    </button>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    disabled={Boolean(busyAction)}
                    onClick={() => handleExportStep3d()}
                    className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-[var(--border-hairline)] hover:bg-[var(--surface-subtle)] text-[11px] font-medium cursor-pointer disabled:opacity-50"
                  >
                    <Download className="w-3.5 h-3.5" aria-hidden="true" />
                    导出 STEP
                  </button>
                  <button
                    type="button"
                    disabled={Boolean(busyAction)}
                    onClick={() => void handleRefresh3dRender()}
                    className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg bg-[var(--brand-primary)] text-white hover:opacity-95 text-[11px] font-semibold cursor-pointer disabled:opacity-50"
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${busyAction ? 'animate-spin' : ''}`} aria-hidden="true" />
                    {hasInteractiveModel ? '重新渲染 3D' : '生成可旋转 3D'}
                  </button>
                </div>
              </div>

              {effective3dTab === 'interactive' && hw?.model_3d_glb ? (
                <Suspense
                  fallback={
                    <div className="flex-1 min-h-[480px] rounded-xl border border-[var(--border-hairline)] bg-slate-950 flex flex-col items-center justify-center gap-2 text-slate-300 text-xs">
                      <Loader2 className="w-5 h-5 animate-spin text-sky-400" aria-hidden="true" />
                      <span>正在初始化 3D 交互引擎...</span>
                    </div>
                  }
                >
                  <Interactive3dViewer
                    glbPath={hw.model_3d_glb}
                    refreshNonce={svgRefreshNonce}
                    onFallbackStatic={() => setPreview3dTab('static')}
                  />
                </Suspense>
              ) : (
                <div className="flex-1 flex flex-col gap-3">
                  {!hasInteractiveModel && (
                    <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-lg border border-[var(--brand-primary)]/30 bg-[var(--brand-soft)]/35 text-[11px] text-[var(--ink-secondary)]">
                      <span>当前工程尚未导出可旋转 3D 模型（`.glb`）或底层渲染图，点击右侧按钮即可一键生成 360° 交互模型与正反面高清图。</span>
                      <button
                        type="button"
                        disabled={Boolean(busyAction)}
                        onClick={() => void handleRefresh3dRender()}
                        className="px-2.5 h-6 rounded-md bg-[var(--brand-primary)] text-white font-semibold cursor-pointer shrink-0 disabled:opacity-50"
                      >
                        立即生成 360° 模型
                      </button>
                    </div>
                  )}

                  {!hw?.top_3d_img && !hw?.bottom_3d_img ? (
                    <div className="flex-1 min-h-[360px] flex items-center justify-center border border-dashed border-[var(--border-strong)] rounded-xl text-[var(--ink-muted)] p-8">
                      暂无 3D 预览图，请点击右上角「生成可旋转 3D」
                    </div>
                  ) : (
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4 flex-1">
                      {[
                        { label: '顶层 (Top)', src: hw?.top_3d_img },
                        { label: '底层 (Bottom)', src: hw?.bottom_3d_img },
                      ].map((side) => (
                        <div
                          key={side.label}
                          className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)] p-3 flex flex-col gap-2"
                        >
                          <div className="flex items-center justify-between text-[11px] font-semibold text-[var(--ink-secondary)]">
                            <span>{side.label}</span>
                            {side.src && (
                              <a
                                href={buildFileUrl(side.src, true)}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="text-[10px] font-normal text-[var(--brand-ink)] hover:underline"
                              >
                                新窗口查看原图
                              </a>
                            )}
                          </div>
                          {side.src ? (
                            <img
                              src={buildFileUrl(side.src, true)}
                              alt={side.label}
                              className="w-full h-[380px] object-contain rounded-lg bg-slate-950/95"
                            />
                          ) : (
                            <div className="h-[380px] flex flex-col items-center justify-center gap-2 text-[var(--ink-muted)] text-xs rounded-lg bg-slate-950/40">
                              <span>未生成</span>
                              <button
                                type="button"
                                disabled={Boolean(busyAction)}
                                onClick={() => void handleRefresh3dRender()}
                                className="px-2.5 h-6 rounded-md border border-[var(--border-strong)] text-[11px] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer"
                              >
                                点击补全底层 3D 图
                              </button>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          );
        })()}

        {viewMode === 'bom' && (
          <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden flex flex-col">
            <div className="px-4 py-2.5 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 flex flex-wrap items-center justify-between gap-2">
              <div className="relative w-64 max-w-full">
                <Search className="w-3.5 h-3.5 text-[var(--ink-muted)] absolute left-2.5 top-1/2 -translate-y-1/2" aria-hidden="true" />
                <input
                  type="search"
                  value={bomQuery}
                  onChange={(e) => setBomQuery(e.target.value)}
                  placeholder="搜索位号、器件值、封装或立创料号..."
                  className="w-full pl-8 pr-3 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] text-xs"
                />
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => void handleOptimizeBom()}
                  className="px-3 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] font-medium cursor-pointer"
                >
                  优选立创基础库
                </button>
                <button
                  type="button"
                  onClick={() => void handleExportJlc()}
                  className="px-3 h-7 rounded-lg bg-[var(--brand-primary)] text-white font-semibold cursor-pointer"
                >
                  导出嘉立创 BOM / CPL
                </button>
              </div>
            </div>
            <div className="table-wrapper max-h-[460px]" tabIndex={0} role="region" aria-label="BOM 物料清单">
              <table className="vulcan-table stack-mobile">
                <thead>
                  <tr>
                    <th>位号</th>
                    <th>型号 / 参数</th>
                    <th>封装</th>
                    <th>立创编号 (LCSC)</th>
                    <th>库别</th>
                    <th>数量</th>
                    <th className="text-right">编辑</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredBom.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="text-center py-8 text-[var(--ink-muted)]">
                        暂无物料记录
                      </td>
                    </tr>
                  ) : (
                    filteredBom.map((row, idx) => {
                      const ref = String(row.Reference || row.Designator || `#${idx + 1}`);
                      const val = String(row.Value || row.Comment || '-');
                      const pkg = String(row.Footprint || row.Package || '-');
                      const lcsc = String(row.LCSC || row['LCSC Part #'] || '-');
                      const libType = String(row.LibraryType || 'Basic');
                      const isEditing = editingBomRef === ref;
                      return (
                        <tr
                          key={`${ref}-${idx}`}
                          onClick={() => !isEditing && triggerCrossProbe({ ref: ref.split(',')[0], source: 'pcb' })}
                          className="hover:bg-[var(--surface-subtle)]/50 cursor-pointer"
                        >
                          <th className="font-mono-code text-[var(--brand-ink)]">{ref}</th>
                          <td data-label="型号" className="font-medium">
                            {isEditing ? (
                              <input
                                value={editBomVal}
                                onChange={(e) => setEditBomVal(e.target.value)}
                                onClick={(e) => e.stopPropagation()}
                                className="w-28 px-2 py-0.5 rounded border border-[var(--brand-primary)] bg-[var(--surface-canvas)] text-xs"
                              />
                            ) : (
                              val
                            )}
                          </td>
                          <td data-label="封装" className="font-mono-code text-[var(--ink-muted)]">{pkg}</td>
                          <td data-label="立创编号" className="font-mono-code">
                            {isEditing ? (
                              <input
                                value={editBomLcsc}
                                onChange={(e) => setEditBomLcsc(e.target.value)}
                                onClick={(e) => e.stopPropagation()}
                                placeholder="如 C14663"
                                className="w-24 px-2 py-0.5 rounded border border-[var(--brand-primary)] bg-[var(--surface-canvas)] font-mono-code text-xs"
                              />
                            ) : (
                              lcsc
                            )}
                          </td>
                          <td data-label="库别">
                            {isEditing ? (
                              <select
                                value={editBomLibType}
                                onChange={(e) => setEditBomLibType(e.target.value)}
                                onClick={(e) => e.stopPropagation()}
                                className="px-2 py-0.5 rounded border border-[var(--brand-primary)] bg-[var(--surface-canvas)] text-xs"
                              >
                                <option value="Basic">Basic (基础库)</option>
                                <option value="Extended">Extended (扩展库)</option>
                              </select>
                            ) : (
                              <span
                                className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                                  libType.toLowerCase().includes('basic')
                                    ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                                    : 'bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)]'
                                }`}
                              >
                                {libType}
                              </span>
                            )}
                          </td>
                          <td data-label="数量" className="font-mono-code">{row.Qty ?? 1}</td>
                          <td data-label="编辑" className="text-right" onClick={(e) => e.stopPropagation()}>
                            {isEditing ? (
                              <div className="inline-flex items-center gap-1">
                                <button
                                  type="button"
                                  title="保存此行 BOM"
                                  onClick={() => void handleSaveBomRow()}
                                  className="p-1 rounded bg-emerald-600 text-white cursor-pointer"
                                >
                                  <Check className="w-3.5 h-3.5" aria-hidden="true" />
                                </button>
                                <button
                                  type="button"
                                  title="取消"
                                  onClick={() => setEditingBomRef(null)}
                                  className="p-1 rounded border border-[var(--border-hairline)] text-[var(--ink-muted)] cursor-pointer"
                                >
                                  <X className="w-3.5 h-3.5" aria-hidden="true" />
                                </button>
                              </div>
                            ) : (
                              <button
                                type="button"
                                title="修改器件值或立创编号"
                                onClick={() => {
                                  setEditingBomRef(ref);
                                  setEditBomVal(val === '-' ? '' : val);
                                  setEditBomLcsc(lcsc === '-' ? '' : lcsc);
                                  setEditBomLibType(libType.toLowerCase().includes('ext') ? 'Extended' : 'Basic');
                                }}
                                className="p-1 rounded hover:bg-[var(--surface-subtle)] text-[var(--ink-muted)] hover:text-[var(--brand-ink)] cursor-pointer"
                              >
                                <Pencil className="w-3.5 h-3.5" aria-hidden="true" />
                              </button>
                            )}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      {/* Collapsible Compact DRC / ERC Diagnostics Bar at Bottom */}
      <details className="shrink-0 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden">
        <summary className="px-4 py-2 cursor-pointer select-none flex flex-wrap items-center justify-between gap-2 bg-[var(--surface-subtle)]/40">
          <div className="flex flex-wrap items-center gap-3">
            <span
              className={`inline-flex items-center gap-1.5 font-semibold ${
                drcViolations + drcUnconnected + ercErrors === 0
                  ? 'text-emerald-600 dark:text-emerald-400'
                  : 'text-amber-600 dark:text-amber-400'
              }`}
            >
              {drcViolations + drcUnconnected + ercErrors === 0 ? (
                <CheckCircle2 className="w-4 h-4" aria-hidden="true" />
              ) : (
                <AlertTriangle className="w-4 h-4" aria-hidden="true" />
              )}
              DRC: {drcViolations} 违规 · {drcUnconnected} 未连 | ERC: {ercErrors}
            </span>
            {hw?.desktop_kicad_sync && (
              <span className="text-[11px] text-[var(--ink-muted)] font-mono-code">
                锁定 {hw.desktop_kicad_sync.locked_count ?? 0}/{hw.desktop_kicad_sync.total_footprints ?? 0}
              </span>
            )}
          </div>
          <span className="text-[11px] text-[var(--ink-muted)]">明细</span>
        </summary>
        <div className="p-3.5 space-y-2 border-t border-[var(--border-hairline)] max-h-56 overflow-y-auto">
          {drcViolations + drcUnconnected === 0 ? (
            <div className="text-emerald-600 dark:text-emerald-400 font-medium">
              已通过 DRC 校验
            </div>
          ) : (
            <>
              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={() => {
                    setCopilotDraft(
                      `当前 PCB 存在 ${drcViolations} 项 DRC 违规和 ${drcUnconnected} 项未连接飞线，请帮我分析原因并自动修复（保留已锁定器件位置）。`,
                    );
                    setCopilotOpen(true);
                  }}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold cursor-pointer"
                >
                  <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
                  维吉尔修复
                </button>
              </div>
              {(hw?.drc?.violations || []).slice(0, 15).map((v, idx) => (
                <div key={idx} className="p-2 rounded-lg bg-[var(--status-err-bg)]/50 text-[var(--status-err-ink)] font-mono-code text-[11px]">
                  [{v.type || 'DRC'}] {v.description}
                </div>
              ))}
            </>
          )}
        </div>
      </details>
    </div>
  );
}
