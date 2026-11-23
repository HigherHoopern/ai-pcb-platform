import { useEffect, useMemo, useState } from 'react';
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
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { InteractiveSvgCanvas } from '@/components/hardware/InteractiveSvgCanvas';
import { DropdownMenu } from '@/components/ui/DropdownMenu';
import { apiFetch, buildFileUrl, triggerFileDownload } from '@/lib/apiClient';
import { friendlyFilename } from '@/lib/format';
import { BomRow, ProjectDetail } from '@/types/api';

type CanvasViewMode = '2d_pcb' | '2d_sch' | '3d' | 'bom';
type SideDrawerMode = 'none' | 'library' | 'blocks';

export function PcbWorkbenchView() {
  const detail = useStudioStore((s) => s.activeDetail);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const circuitBlocks = useStudioStore((s) => s.circuitBlocks);
  const activeBlocks = useStudioStore((s) => s.activeBlocks);
  const crossProbe = useStudioStore((s) => s.crossProbe);
  const triggerCrossProbe = useStudioStore((s) => s.triggerCrossProbe);
  const setActiveDetail = useStudioStore((s) => s.setActiveDetail);
  const refreshActiveDetail = useStudioStore((s) => s.refreshActiveDetail);
  const setCopilotOpen = useStudioStore((s) => s.setCopilotOpen);
  const setCopilotDraft = useStudioStore((s) => s.setCopilotDraft);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [viewMode, setViewMode] = useState<CanvasViewMode>('2d_pcb');
  const [selectedPcb, setSelectedPcb] = useState('');
  const [drawer, setDrawer] = useState<SideDrawerMode>('none');
  const [busyAction, setBusyAction] = useState('');
  const [svgRefreshNonce, setSvgRefreshNonce] = useState(0);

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
  }, [detail?.hardware?.primary_pcb]);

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

  const handleOpenKicad = () =>
    runAction('正在唤起 KiCad', async () => {
      const res = await apiFetch<{ success?: boolean; cloud_only?: boolean; message?: string; error?: string }>(
        '/api/projects/open_local',
        {
          method: 'POST',
          body: JSON.stringify({
            project_dir: activeProjectDir,
            action: viewMode === '2d_sch' ? 'kicad_sch' : 'kicad',
            target_path: selectedPcb || null,
          }),
        },
      );
      if (res.success) {
        pushToast(res.message || '已在桌面 KiCad 中自动打开', 'success');
      } else if (res.cloud_only) {
        pushToast('当前为远端云端环境，正在为您导出工程交付包供本机打开...', 'info');
        await handleExportAllBundle();
      } else {
        pushToast(res.error || '打开 KiCad 失败', 'warn');
      }
    });

  const handleSyncDesktopKicad = () =>
    runAction('正在回读桌面 KiCad 变更', async () => {
      const res = await apiFetch<{ success?: boolean; detail?: ProjectDetail; sync?: { footprints_count?: number }; error?: string }>(
        '/api/hardware/sync_kicad',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      setSvgRefreshNonce((n) => n + 1);
      pushToast(`无损同步完成（已保留 ${res.sync?.footprints_count ?? 0} 个封装物理坐标）`, 'success');
    });

  const handleCheckAndAutoroute = () =>
    runAction('正在执行 ERC + 自动布线 + DRC 校验', async () => {
      await apiFetch('/api/hardware/erc', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir }),
      });
      const rRoute = await apiFetch<{ success?: boolean; detail?: ProjectDetail; autoroute?: { message?: string; error?: string } }>(
        '/api/hardware/autoroute',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null }),
        },
      );
      await apiFetch('/api/verify/drc', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null }),
      });
      await apiFetch('/api/verify/render2d', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null }),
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
        body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null }),
      });
      if (viewMode === '3d') {
        await apiFetch('/api/verify/render3d', {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null }),
        });
      }
      await refreshActiveDetail();
      setSvgRefreshNonce((n) => n + 1);
      pushToast('硬件视图已刷新', 'success');
    });

  const handleExportJlc = () =>
    runAction('正在导出嘉立创 SMT + Gerber', async () => {
      const res = await apiFetch<{ success?: boolean; detail?: ProjectDetail; export?: { zip_path?: string } }>(
        '/api/pcb/export_jlc',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null }),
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
    runAction('挂载私有 KiCad 库目录', async () => {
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
        pushToast('已挂载私有 KiCad 符号/封装库目录并更新工程库表', 'success');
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
          body: JSON.stringify({ project_dir: activeProjectDir, overwrite: true }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      setSvgRefreshNonce((n) => n + 1);
      pushToast('已按当前规格与引脚重建原理图、PCB 版图与 BOM', 'success');
    });

  if (!detail) {
    return <div className="p-10 text-center text-xs text-[var(--ink-muted)]">请先选择或新建一个硬件工程</div>;
  }

  return (
    <div className="h-full flex flex-col p-4 gap-3 text-xs">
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

        {/* Right: 1 Primary CTA + 3 Clean Dropdown Menus */}
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="设计、协同与投产操作">
          <button
            type="button"
            disabled={Boolean(busyAction)}
            onClick={() => void handleCheckAndAutoroute()}
            className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] disabled:opacity-60 text-white font-semibold cursor-pointer whitespace-nowrap"
          >
            {busyAction ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Wand2 className="w-3.5 h-3.5" aria-hidden="true" />}
            <span>{busyAction || '一键自检与布线'}</span>
          </button>

          <DropdownMenu
            label="元件与积木"
            icon={<Blocks className="w-3.5 h-3.5" aria-hidden="true" />}
            items={[
              {
                id: 'lib',
                label: '元器件库（立创抓库 + KiCad 库）',
                desc: '输入立创 C 编号实时抓取真符号与真封装',
                icon: <Cpu className="w-3.5 h-3.5" />,
                onClick: () => setDrawer((d) => (d === 'library' ? 'none' : 'library')),
              },
              {
                id: 'blocks',
                label: '标准验证子电路积木',
                desc: '勾选电源、调试、总线积木增量合成版图',
                icon: <Blocks className="w-3.5 h-3.5" />,
                onClick: () => setDrawer((d) => (d === 'blocks' ? 'none' : 'blocks')),
              },
              {
                id: 'heal',
                label: 'DRC 自动自愈修复',
                desc: '自动优化孔环、间距与走线连通性',
                icon: <ShieldCheck className="w-3.5 h-3.5" />,
                onClick: () =>
                  void runAction('正在执行 DRC 自愈', async () => {
                    const res = await apiFetch<{ detail?: ProjectDetail }>('/api/verify/drc_heal', {
                      method: 'POST',
                      body: JSON.stringify({ project_dir: activeProjectDir, pcb_path: selectedPcb || null }),
                    });
                    if (res.detail) setActiveDetail(res.detail);
                    else await refreshActiveDetail();
                    setSvgRefreshNonce((n) => n + 1);
                    pushToast('DRC 自愈修复已完成', 'success');
                  }),
              },
              {
                id: 'hw-scaffold',
                label: '补全 / 重建原理图与 PCB 骨架',
                desc: '按当前规格与引脚表重新生成 .kicad_sch / .kicad_pcb',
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
                id: 'kicad',
                label: '在桌面 KiCad 中打开',
                desc: '直接拉起本机 KiCad PCB 编辑器精修摆位',
                icon: <ExternalLink className="w-3.5 h-3.5 text-emerald-600" />,
                tone: 'primary',
                onClick: () => void handleOpenKicad(),
              },
              {
                id: 'sync',
                label: '无损回读桌面 KiCad 变更',
                desc: '读取手动保存的器件坐标与走线并刷新视图',
                icon: <RefreshCw className="w-3.5 h-3.5" />,
                onClick: () => void handleSyncDesktopKicad(),
              },
              {
                id: 'easyeda',
                label: '导出并前往嘉立创 EDA 打开',
                desc: '生成 EasyEDA Pro 无损导入包',
                icon: <CircuitBoard className="w-3.5 h-3.5" />,
                onClick: () => void handleExportEasyEda(),
              },
            ]}
          />

          <DropdownMenu
            label="导出投产"
            icon={<Download className="w-3.5 h-3.5" aria-hidden="true" />}
            items={[
              {
                id: 'jlc',
                label: '导出嘉立创打样 + SMT 包',
                desc: 'Gerber + 钻孔 + JLC_BOM.csv + JLC_CPL.csv',
                icon: <Download className="w-3.5 h-3.5" />,
                onClick: () => void handleExportJlc(),
              },
              {
                id: 'bundle',
                label: '导出全套软硬件交付包 (ZIP)',
                desc: '含 KiCad 工程、Gerber、BOM、C 源码与报告',
                icon: <Download className="w-3.5 h-3.5" />,
                onClick: () => void runAction('打包交付包', handleExportAllBundle),
              },
              {
                id: 'bom-page',
                label: '新窗口打开独立 BOM 报表',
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
            <span className="font-semibold text-[var(--ink-primary)]">元器件库（立创商城实时抓库 + 本地 KiCad 官方/私有库）</span>
            <button type="button" onClick={() => setDrawer('none')} className="text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer">
              收起
            </button>
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            <div className="p-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] space-y-2">
              <div className="font-medium text-[var(--ink-primary)]">立创商城 LCSC 编号抓库（真符号 + 真封装）</div>
              <div className="flex gap-2">
                <input
                  value={lcscInput}
                  onChange={(e) => setLcscInput(e.target.value)}
                  placeholder="输入 C 编号，如 C82942 / C2040"
                  className="flex-1 px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code"
                />
                <button
                  type="button"
                  onClick={() => void handleFetchLcsc()}
                  className="px-3 py-1.5 rounded-lg bg-[var(--brand-primary)] text-white font-semibold cursor-pointer"
                >
                  抓库入库
                </button>
              </div>
              {lcscMsg && <div className="text-[11px] text-[var(--ink-secondary)] font-mono-code">{lcscMsg}</div>}
            </div>
            <div className="p-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] space-y-2">
              <div className="font-medium text-[var(--ink-primary)]">检索本地 KiCad 官方库 / 自定义库</div>
              <div className="flex gap-2">
                <input
                  value={libQuery}
                  onChange={(e) => setLibQuery(e.target.value)}
                  onKeyDown={(e) => e.key === 'Enter' && void handleSearchLib()}
                  placeholder="搜索型号或封装，如 ESP32 / LQFP-48 / SOT-23"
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

          {/* Custom Local KiCad Private Library Mount */}
          <div className="p-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-canvas)] space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-medium text-[var(--ink-primary)]">挂载企业 / 私有 KiCad 符号与封装库目录</span>
              {customLibDirs.length > 0 && (
                <span className="text-[11px] font-mono-code text-[var(--ink-muted)]">
                  已挂载 {customLibDirs.length} 个目录
                </span>
              )}
            </div>
            <div className="flex gap-2">
              <input
                value={customLibDir}
                onChange={(e) => setCustomLibDir(e.target.value)}
                placeholder="输入本机 .kicad_sym / .pretty 所在目录绝对路径..."
                className="flex-1 px-2.5 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] font-mono-code"
              />
              <button
                type="button"
                onClick={() => void handleAddCustomLibDir()}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] font-medium cursor-pointer"
              >
                <FolderPlus className="w-3.5 h-3.5" aria-hidden="true" />
                挂载目录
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
            <span className="font-semibold text-[var(--ink-primary)]">标准验证子电路积木拼接（自动保留手摆器件坐标）</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void handleApplyBlocks()}
                className="px-3 py-1.5 rounded-lg bg-[var(--brand-primary)] text-white font-semibold cursor-pointer"
              >
                合成原理图并增量更新 PCB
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

      {/* PRIMARY CANVAS WORKSPACE (Top Viewport Priority!) */}
      <div className="flex-1 min-h-[440px]">
        {viewMode === '2d_pcb' && (
          <InteractiveSvgCanvas
            mode="pcb"
            filePath={hw?.pcb_2d_svg}
            emptyText="尚未生成 2D PCB 矢量图，请点击右上角「一键自检与布线」或刷新视图。"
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
              pushToast(`已选中「${token}」，可通过顶部三端定位条一键跳转至引脚图或 C 固件代码`, 'info');
            }}
          />
        )}

        {viewMode === '2d_sch' && (
          <InteractiveSvgCanvas
            mode="schematic"
            filePath={hw?.sch_2d_svg}
            emptyText="尚未生成原理图矢量图，请点击「元件与积木」合成原理图或刷新视图。"
            highlightQuery={crossProbe?.pin || crossProbe?.net || crossProbe?.ref}
            refreshNonce={svgRefreshNonce}
            onRefresh={() => void handleRefreshRender()}
            onSelectToken={(token) => {
              triggerCrossProbe({ net: token, source: 'pcb' });
              pushToast(`已在原理图定位「${token}」，可点击上方定位条切换至 PCB 或固件`, 'info');
            }}
          />
        )}

        {viewMode === '3d' && (
          <div className="h-full rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] p-4 flex flex-col gap-3">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-[var(--ink-primary)]">PCB 顶层 / 底层 3D 渲染预览</span>
              <button
                type="button"
                onClick={() => void handleRefreshRender()}
                className="inline-flex items-center gap-1 px-2.5 h-7 rounded-lg border border-[var(--border-hairline)] hover:bg-[var(--surface-subtle)] cursor-pointer"
              >
                <RefreshCw className="w-3.5 h-3.5" aria-hidden="true" />
                重新渲染 3D
              </button>
            </div>
            {!hw?.top_3d_img && !hw?.bottom_3d_img ? (
              <div className="flex-1 flex items-center justify-center border border-dashed border-[var(--border-strong)] rounded-xl text-[var(--ink-muted)] p-8">
                暂无 3D 渲染图（无头云端服务器请使用「2D 版图」交互矢量预览，或本地点击「重新渲染 3D」）
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4 flex-1">
                {[
                  { label: '顶层视图 (Top · F.Cu)', src: hw?.top_3d_img },
                  { label: '底层视图 (Bottom · B.Cu)', src: hw?.bottom_3d_img },
                ].map((side) => (
                  <div
                    key={side.label}
                    className="rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-canvas)] p-3 flex flex-col gap-2"
                  >
                    <div className="text-[11px] font-semibold text-[var(--ink-secondary)]">{side.label}</div>
                    {side.src ? (
                      <img
                        src={buildFileUrl(side.src, true)}
                        alt={side.label}
                        className="w-full h-80 object-contain rounded-lg bg-slate-950/95"
                      />
                    ) : (
                      <div className="h-80 flex items-center justify-center text-[var(--ink-muted)]">未生成</div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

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
              DRC: {drcViolations} 违规 · {drcUnconnected} 未连飞线 | ERC: {ercErrors} 错误
            </span>
            {hw?.desktop_kicad_sync && (
              <span className="text-[11px] text-[var(--ink-muted)] font-mono-code">
                已锁定摆位 {hw.desktop_kicad_sync.locked_count ?? 0} / {hw.desktop_kicad_sync.total_footprints ?? 0} 封装
              </span>
            )}
          </div>
          <span className="text-[11px] text-[var(--ink-muted)]">展开规则明细</span>
        </summary>
        <div className="p-3.5 space-y-2 border-t border-[var(--border-hairline)] max-h-56 overflow-y-auto">
          {drcViolations + drcUnconnected === 0 ? (
            <div className="text-emerald-600 dark:text-emerald-400 font-medium">
              当前板图已通过几何间距、孔环宽度与网络连接校验，符合嘉立创投产标准。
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
                  交给智能助手一键修复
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
