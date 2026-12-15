import { useState } from 'react';
import {
  LayoutGrid,
  Cpu,
  CircuitBoard,
  Factory,
  Crown,
  ShieldCheck,
  Workflow,
  BookOpen,
  Settings,
  ExternalLink,
  Package,
  PanelLeftClose,
  PanelLeftOpen,
  X,
  ChevronDown,
  ChevronRight,
  Folder,
  FolderOpen,
  FileCode2,
  FileText,
  FilePlus2,
  FolderPlus,
  RefreshCw,
  HelpCircle,
  Save,
  Loader2,
  KeyRound,
  LogOut,
  Zap,
} from 'lucide-react';
import { NavTabId, useStudioStore } from '@/store/useStudioStore';
import { apiFetch, triggerFileDownload } from '@/lib/apiClient';
import { FileTreeNode } from '@/types/api';
import { ModalDialog } from '@/components/ui/ModalDialog';
import { SidebarPalettePicker } from '@/components/ui/SidebarPalettePicker';
import { SidebarUserFooter } from '@/components/ui/SidebarUserFooter';

interface NavItem {
  id: NavTabId;
  label: string;
  icon: React.ReactNode;
  badge?: string;
  badgeTone?: 'ok' | 'warn' | 'err';
}

type SectionKey = 'explorer' | 'design' | 'system' | 'tools' | 'help';

export function SidebarNav() {
  const user = useStudioStore((s) => s.user);
  const activeTab = useStudioStore((s) => s.activeTab);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const collapsed = useStudioStore((s) => s.sidebarCollapsed);
  const setCollapsed = useStudioStore((s) => s.setSidebarCollapsed);
  const mobileOpen = useStudioStore((s) => s.mobileNavOpen);
  const setMobileOpen = useStudioStore((s) => s.setMobileNavOpen);
  const latestAudit = useStudioStore((s) => s.latestAudit);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const activeDetail = useStudioStore((s) => s.activeDetail);
  const refreshActiveDetail = useStudioStore((s) => s.refreshActiveDetail);
  const pushToast = useStudioStore((s) => s.pushToast);
  const palette = useStudioStore((s) => s.palette);
  const setPalette = useStudioStore((s) => s.setPalette);
  const setChangePwModalOpen = useStudioStore((s) => s.setChangePwModalOpen);
  const logout = useStudioStore((s) => s.logout);

  // Collapsible sidebar section dropdowns (mirrors legacy VS Code accordion groups!)
  const [openSections, setOpenSections] = useState<Record<SectionKey, boolean>>({
    explorer: false,
    design: true,
    system: true,
    tools: true,
    help: false,
  });
  const [expandedDirs, setExpandedDirs] = useState<Record<string, boolean>>({
    hardware: true,
    firmware: true,
  });

  // Quick file preview / edit modal when clicking a file inside Explorer tree
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewPath, setPreviewPath] = useState('');
  const [previewRelPath, setPreviewRelPath] = useState('');
  const [previewContent, setPreviewContent] = useState('');
  const [previewEditable, setPreviewEditable] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewSaving, setPreviewSaving] = useState(false);
  const [exportingEasyEda, setExportingEasyEda] = useState(false);

  const toggleSection = (key: SectionKey) => {
    setOpenSections((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const toggleDir = (relPath: string) => {
    setExpandedDirs((prev) => ({ ...prev, [relPath]: !prev[relPath] }));
  };

  const score = latestAudit?.overall_score;
  const scoreTone: 'ok' | 'warn' | 'err' | undefined =
    score === undefined ? undefined : score >= 90 ? 'ok' : score >= 70 ? 'warn' : 'err';

  const tianboQuota = useStudioStore((s) => s.tianboQuota);
  const fabRem = tianboQuota?.remaining_count ?? user?.tianbo_free_fab_remaining ?? 5;
  const fabLim = tianboQuota?.monthly_limit ?? user?.tianbo_free_fab_limit ?? 5;
  const isPro = user?.plan_tier === 'pro';

  const hasFwElf = Boolean(activeDetail?.firmware?.binaries?.elf);
  const hwWf = activeDetail?.hardware?.workflow;
  const isAwaitingSchLock = Boolean(
    (hwWf?.schematic_generated || activeDetail?.hardware?.sch_2d_svg) &&
      !hwWf?.schematic_locked &&
      !hwWf?.pcb_routed &&
      !activeDetail?.hardware?.pcb_2d_svg,
  );
  const hasHwReady = Boolean(
    activeDetail?.hardware?.primary_pcb ||
      activeDetail?.hardware?.primary_eprj3 ||
      (activeDetail?.hardware?.pcb_files?.length ?? 0) > 0 ||
      (activeDetail?.hardware?.sch_files?.length ?? 0) > 0 ||
      (activeDetail?.pinout?.length ?? 0) > 0,
  );

  const designItems: NavItem[] = [
    { id: 'dashboard', label: '工作台', icon: <LayoutGrid className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'spec', label: '规格与引脚', icon: <Cpu className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    {
      id: 'pcb',
      label: '原理图与 PCB',
      icon: <CircuitBoard className="w-4 h-4 shrink-0" aria-hidden="true" />,
      badge: isAwaitingSchLock ? '待锁图' : undefined,
      badgeTone: isAwaitingSchLock ? 'warn' : undefined,
    },
    {
      id: 'firmware',
      label: '固件设计',
      icon: <FileCode2 className="w-4 h-4 shrink-0" aria-hidden="true" />,
      badge: hasFwElf ? 'ELF' : hasHwReady ? 'C99' : undefined,
      badgeTone: hasFwElf ? 'ok' : undefined,
    },
    {
      id: 'fab',
      label: '免费打板',
      icon: <Factory className="w-4 h-4 shrink-0 text-emerald-500" aria-hidden="true" />,
      badge: `${fabRem}/${fabLim}`,
      badgeTone: fabRem > 0 ? 'ok' : 'warn',
    },
    {
      id: 'verify',
      label: '质检签核',
      icon: <ShieldCheck className="w-4 h-4 shrink-0" aria-hidden="true" />,
      badge: score !== undefined ? `${score}分` : undefined,
      badgeTone: scoreTone,
    },
  ];

  const systemItems: NavItem[] = [
    {
      id: 'billing',
      label: '订阅与额度',
      icon: <Crown className="w-4 h-4 shrink-0 text-amber-500" aria-hidden="true" />,
      badge: isPro ? 'Pro' : 'Std',
      badgeTone: isPro ? 'warn' : 'ok',
    },
    { id: 'pipeline', label: '自动流水线', icon: <Workflow className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'skills', label: '设计规范', icon: <BookOpen className="w-4 h-4 shrink-0" aria-hidden="true" /> },
    { id: 'settings', label: '系统设置', icon: <Settings className="w-4 h-4 shrink-0" aria-hidden="true" /> },
  ];

  const handleOpenLocalTool = async (action: 'lceda' | 'vscode' | 'finder') => {
    if (!activeProjectDir) {
      pushToast('请先选择或创建一个工程', 'warn');
      return;
    }
    const labels: Record<string, string> = {
      lceda: '嘉立创 EDA 专业版',
      vscode: '桌面 VS Code',
      finder: '本地目录 (Finder)',
    };
    try {
      const res = await apiFetch<{ success?: boolean; cloud_only?: boolean; message?: string; error?: string }>(
        '/api/projects/open_local',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, action }),
        },
      );
      if (res.success) {
        pushToast(res.message || `已打开${labels[action]}`, 'success');
      } else if (res.cloud_only && action === 'lceda') {
        pushToast('当前为远端云端环境，正在导出嘉立创工程包供本机打开...', 'info');
        await handleExportBundle();
      } else {
        pushToast(res.error || `未能唤起${labels[action]}`, 'warn');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : `打开${labels[action]}失败`, 'error');
    }
  };

  const handleExportBundle = async () => {
    if (!activeProjectDir) {
      pushToast('请先选择工程', 'warn');
      return;
    }
    try {
      pushToast('正在打包全套软硬件交付包 (嘉立创 .eprj3 + Gerber + BOM/CPL + C 源码)...', 'info');
      const res = await apiFetch<{ success?: boolean; bundle?: { bundle_zip?: string; bundle_name?: string }; error?: string }>(
        '/api/projects/export_bundle',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir }),
        },
      );
      if (res.success && res.bundle?.bundle_zip) {
        triggerFileDownload(res.bundle.bundle_zip, res.bundle.bundle_name);
        pushToast(`交付包已生成：${res.bundle.bundle_name || 'Full_Release_Bundle.zip'}`, 'success');
      } else {
        pushToast(res.error || '打包失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '打包失败', 'error');
    }
  };

  const handleCreateFsItem = async (itemType: 'file' | 'dir') => {
    if (!activeProjectDir) {
      pushToast('请先选择一个工程', 'warn');
      return;
    }
    const promptMsg =
      itemType === 'file'
        ? '请输入新建文件相对路径（例如 firmware/App/sensor.c 或 docs/notes.md）：'
        : '请输入新建文件夹相对路径（例如 docs/datasheets 或 firmware/Drivers/oled）：';
    const rel = window.prompt(promptMsg, itemType === 'file' ? 'docs/notes.md' : 'docs/notes');
    if (!rel || !rel.trim()) return;
    try {
      const res = await apiFetch<{ success?: boolean; error?: string }>('/api/projects/fs/create', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          item_type: itemType,
          rel_path: rel.trim(),
          content: itemType === 'file' ? '' : undefined,
        }),
      });
      if (res.success) {
        await refreshActiveDetail();
        setOpenSections((prev) => ({ ...prev, explorer: true }));
        pushToast(`已创建${itemType === 'file' ? '文件' : '文件夹'}：${rel.trim()}`, 'success');
      } else {
        pushToast(res.error || '创建失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '创建失败', 'error');
    }
  };

  const handleClickTreeFile = async (node: FileTreeNode) => {
    const ext = (node.ext || '').toLowerCase();
    if (ext === '.eprj3' || ext === '.esch2' || ext === '.epcb2' || ext === '.kicad_pcb' || ext === '.kicad_sch' || ext === '.svg') {
      setActiveTab('pcb');
      return;
    }
    if (ext === '.zip' || ext === '.elf' || ext === '.bin' || ext === '.pdf') {
      triggerFileDownload(node.abs_path, node.name);
      return;
    }

    setPreviewRelPath(node.rel_path);
    setPreviewPath(node.abs_path);
    setPreviewOpen(true);
    setPreviewLoading(true);
    try {
      const res = await apiFetch<{
        success?: boolean;
        content?: string;
        editable?: boolean;
        error?: string;
      }>(`/api/projects/file-preview?path=${encodeURIComponent(node.abs_path)}&project_dir=${encodeURIComponent(activeProjectDir)}`);
      if (res.success !== false && typeof res.content === 'string') {
        setPreviewContent(res.content);
        setPreviewEditable(res.editable !== false);
      } else {
        setPreviewContent(res.error || '// 该文件为二进制文件或暂不支持文本预览');
        setPreviewEditable(false);
      }
    } catch (e) {
      setPreviewContent(e instanceof Error ? `// 读取失败: ${e.message}` : '// 无法预览该文件');
      setPreviewEditable(false);
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleSavePreviewFile = async () => {
    if (!previewPath || !activeProjectDir) return;
    setPreviewSaving(true);
    try {
      const res = await apiFetch<{ success?: boolean; error?: string }>('/api/projects/file-save', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          path: previewPath,
          content: previewContent,
        }),
      });
      if (res.success) {
        await refreshActiveDetail();
        pushToast(`已保存文件：${previewRelPath}`, 'success');
      } else {
        pushToast(res.error || '保存失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '保存失败', 'error');
    } finally {
      setPreviewSaving(false);
    }
  };

  const renderTreeNodes = (nodes: FileTreeNode[], depth = 0) =>
    nodes.map((node) => {
      const isDir = node.type === 'dir';
      const isExpanded = Boolean(expandedDirs[node.rel_path]);
      const padLeft = 8 + depth * 12;

      if (isDir) {
        return (
          <div key={node.rel_path}>
            <button
              type="button"
              onClick={() => toggleDir(node.rel_path)}
              style={{ paddingLeft: `${padLeft}px` }}
              className="w-full flex items-center gap-1.5 pr-2 py-1 rounded-md text-[11px] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer"
            >
              {isExpanded ? (
                <ChevronDown className="w-3 h-3 shrink-0 opacity-70" aria-hidden="true" />
              ) : (
                <ChevronRight className="w-3 h-3 shrink-0 opacity-70" aria-hidden="true" />
              )}
              {isExpanded ? (
                <FolderOpen className="w-3.5 h-3.5 shrink-0 text-amber-500" aria-hidden="true" />
              ) : (
                <Folder className="w-3.5 h-3.5 shrink-0 text-amber-500/80" aria-hidden="true" />
              )}
              <span className="truncate font-mono-code">{node.name}</span>
            </button>
            {isExpanded && node.children && node.children.length > 0 && (
              <div>{renderTreeNodes(node.children, depth + 1)}</div>
            )}
          </div>
        );
      }

      const isCode = ['.c', '.h', '.json', '.ini', '.mk', '.py', '.sh'].includes((node.ext || '').toLowerCase());
      return (
        <button
          key={node.rel_path}
          type="button"
          onClick={() => void handleClickTreeFile(node)}
          style={{ paddingLeft: `${padLeft + 14}px` }}
          title={node.rel_path}
          className="w-full flex items-center gap-1.5 pr-2 py-1 rounded-md text-[11px] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--brand-ink)] cursor-pointer"
        >
          {isCode ? (
            <FileCode2 className="w-3.5 h-3.5 shrink-0 text-sky-500/85" aria-hidden="true" />
          ) : (
            <FileText className="w-3.5 h-3.5 shrink-0 text-[var(--ink-muted)]" aria-hidden="true" />
          )}
          <span className="truncate font-mono-code">{node.name}</span>
        </button>
      );
    });

  const renderSectionHeader = (
    key: SectionKey,
    title: string,
    isCollapsed: boolean,
    extraActions?: React.ReactNode,
  ) => {
    if (isCollapsed) return null;
    const isOpen = openSections[key];
    return (
      <div className="flex items-center justify-between gap-1 px-2 pt-2.5 pb-1">
        <button
          type="button"
          aria-expanded={isOpen}
          onClick={() => toggleSection(key)}
          className="flex items-center gap-1.5 text-[11px] font-semibold text-[var(--ink-muted)] hover:text-[var(--ink-primary)] tracking-wide cursor-pointer select-none transition min-w-0"
        >
          {isOpen ? (
            <ChevronDown className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
          ) : (
            <ChevronRight className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
          )}
          <span className="truncate">{title}</span>
        </button>
        {extraActions && <div className="flex items-center gap-0.5 shrink-0">{extraActions}</div>}
      </div>
    );
  };

  const renderNavItems = (items: NavItem[], isCollapsed: boolean) =>
    items.map((item) => {
      const active = activeTab === item.id;
      return (
        <button
          key={item.id}
          type="button"
          onClick={() => setActiveTab(item.id)}
          title={isCollapsed ? item.label : undefined}
          aria-current={active ? 'page' : undefined}
          className={`w-full flex items-center ${isCollapsed ? 'justify-center px-0' : 'justify-between px-3'} gap-2 py-2 rounded-lg text-xs font-medium transition cursor-pointer ${
            active
              ? 'bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold'
              : 'text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]'
          }`}
        >
          <span className="flex items-center gap-2.5 min-w-0">
            {item.icon}
            {!isCollapsed && <span className="truncate">{item.label}</span>}
          </span>
          {!isCollapsed && item.badge && (
            <span
              className={`px-1.5 py-0.5 rounded-full text-[10px] font-mono-code font-semibold shrink-0 ${
                item.badgeTone === 'ok'
                  ? 'bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                  : item.badgeTone === 'warn'
                    ? 'bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)]'
                    : 'bg-[var(--status-err-bg)] text-[var(--status-err-ink)]'
              }`}
            >
              {item.badge}
            </span>
          )}
        </button>
      );
    });

  const treeChildren = activeDetail?.file_tree?.children || [];

  const renderNavBody = (isMobile = false) => {
    const isCollapsed = !isMobile && collapsed;
    return (
    <div className="h-full flex flex-col justify-between p-2">
      <nav aria-label="主工作区导航" className="space-y-0.5 overflow-y-auto flex-1 pr-0.5">
        {/* 1. 工程目录文件树 (Explorer Accordion) */}
        {!isCollapsed && (
          <div className="pb-1.5 border-b border-[var(--border-hairline)]">
            {renderSectionHeader(
              'explorer',
              `目录${activeDetail?.file_tree?.root_name ? ` · ${activeDetail.file_tree.root_name}` : ''}`,
              isCollapsed,
              <>
                <button
                  type="button"
                  title="新建文件"
                  onClick={() => void handleCreateFsItem('file')}
                  className="p-1 rounded hover:bg-[var(--surface-subtle)] text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer"
                >
                  <FilePlus2 className="w-3.5 h-3.5" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  title="新建文件夹"
                  onClick={() => void handleCreateFsItem('dir')}
                  className="p-1 rounded hover:bg-[var(--surface-subtle)] text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer"
                >
                  <FolderPlus className="w-3.5 h-3.5" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  title="刷新目录"
                  onClick={() => void refreshActiveDetail()}
                  className="p-1 rounded hover:bg-[var(--surface-subtle)] text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer"
                >
                  <RefreshCw className="w-3 h-3" aria-hidden="true" />
                </button>
              </>,
            )}
            {openSections.explorer && (
              <div className="max-h-56 overflow-y-auto py-1 space-y-0.5">
                {treeChildren.length === 0 ? (
                  <div className="px-4 py-2 text-[11px] text-[var(--ink-muted)]">
                    {activeProjectDir ? '目录为空' : '请先选择工程'}
                  </div>
                ) : (
                  renderTreeNodes(treeChildren)
                )}
              </div>
            )}
          </div>
        )}

        {/* 2. 设计工作流 (Collapsible Dropdown Group) */}
        <div className="space-y-0.5">
          {renderSectionHeader('design', '设计工作流', isCollapsed)}
          {(isCollapsed || openSections.design) && renderNavItems(designItems, isCollapsed)}
        </div>

        {/* 3. 构建与配置 (Collapsible Dropdown Group) */}
        <div className="space-y-0.5">
          {renderSectionHeader('system', '构建与配置', isCollapsed)}
          {(isCollapsed || openSections.system) && renderNavItems(systemItems, isCollapsed)}
        </div>

        <div className="space-y-0.5 pt-1 border-t border-[var(--border-hairline)]">
          {renderSectionHeader('tools', '工具', isCollapsed)}
          {(isCollapsed || openSections.tools) && (
            <>
              <button
                type="button"
                disabled={exportingEasyEda}
                onClick={async () => {
                  if (!activeProjectDir) {
                    pushToast('请先选择工程', 'warn');
                    return;
                  }
                  setExportingEasyEda(true);
                  pushToast('正在生成原生 .eprj3 工程并打包嘉立创工程包...', 'info');
                  try {
                    const res = await apiFetch<{
                      success?: boolean;
                      project_format?: string;
                      easyeda_zip?: string;
                      eprj3_file?: string;
                      eprj2_path?: string;
                      epro2_path?: string;
                      size_kb?: number;
                      error?: string;
                      easyeda?: { easyeda_zip?: string; eprj3_file?: string; eprj2_path?: string; epro2_path?: string; size_kb?: number; error?: string };
                    }>(
                      '/api/pcb/export_easyeda',
                      { method: 'POST', body: JSON.stringify({ project_dir: activeProjectDir, project_format: 'eprj3' }) },
                    );
                    const zipPath = res.easyeda_zip || res.easyeda?.easyeda_zip;
                    const errMsg = res.error || res.easyeda?.error;
                    if (res.success && zipPath) {
                      const fileName = zipPath.split('/').pop() || 'EasyEDA_Pro_Project.zip';
                      triggerFileDownload(zipPath, fileName);
                      const sizeKb = res.size_kb ?? res.easyeda?.size_kb;
                      const hasEprj3 = Boolean(res.eprj3_file || res.easyeda?.eprj3_file);
                      const hasNative = hasEprj3 || Boolean(res.eprj2_path || res.easyeda?.eprj2_path || res.epro2_path || res.easyeda?.epro2_path);
                      const fmtTag = hasEprj3 ? '（含原生 .eprj3/.epro2）' : hasNative ? '（含原生工程）' : '';
                      pushToast(
                        sizeKb ? `已导出嘉立创工程包${fmtTag}：${fileName} (${sizeKb} KB)` : `已导出嘉立创工程包${fmtTag}：${fileName}`,
                        'success',
                      );
                    } else {
                      pushToast(errMsg || '导出嘉立创工程包失败', 'error');
                    }
                  } catch (e) {
                    pushToast(e instanceof Error ? e.message : '导出失败', 'error');
                  } finally {
                    setExportingEasyEda(false);
                  }
                }}
                title={isCollapsed ? '导出嘉立创包' : undefined}
                className={`w-full flex items-center ${isCollapsed ? 'justify-center px-0' : 'gap-2.5 px-3'} py-2 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer disabled:opacity-50`}
              >
                <ExternalLink className="w-4 h-4 shrink-0 text-[var(--brand-ink)]" aria-hidden="true" />
                {!isCollapsed && <span className="truncate">{exportingEasyEda ? '正在导出...' : '导出嘉立创包'}</span>}
              </button>
              <button
                type="button"
                onClick={() => setActiveTab('fab')}
                title={isCollapsed ? '申请打板' : undefined}
                className={`w-full flex items-center ${isCollapsed ? 'justify-center px-0' : 'gap-2.5 px-3'} py-2 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer`}
              >
                <Factory className="w-4 h-4 shrink-0 text-[var(--status-ok-ink)]" aria-hidden="true" />
                {!isCollapsed && <span className="truncate">申请打板</span>}
              </button>
              <button
                type="button"
                onClick={() => void handleOpenLocalTool('finder')}
                title={isCollapsed ? '本地目录' : undefined}
                className={`w-full flex items-center ${isCollapsed ? 'justify-center px-0' : 'gap-2.5 px-3'} py-2 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer`}
              >
                <FolderOpen className="w-4 h-4 shrink-0 text-[var(--status-warn-ink)]" aria-hidden="true" />
                {!isCollapsed && <span className="truncate">本地目录</span>}
              </button>
              <button
                type="button"
                onClick={() => void handleExportBundle()}
                title={isCollapsed ? '交付包 ZIP' : undefined}
                className={`w-full flex items-center ${isCollapsed ? 'justify-center px-0' : 'gap-2.5 px-3'} py-2 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer`}
              >
                <Package className="w-4 h-4 shrink-0 text-[var(--brand-ink)]" aria-hidden="true" />
                {!isCollapsed && <span className="truncate">交付包 ZIP</span>}
              </button>
            </>
          )}
        </div>
      </nav>

      {/* 5. 侧边栏底部：帮助文档 + 5套界面配色选择器 + 收起侧栏 + 用户信息卡片 */}
      <div className="pt-1.5 mt-1.5 border-t border-[var(--border-hairline)] space-y-1.5 shrink-0">
        {!isCollapsed && (
          <div>
            {renderSectionHeader('help', '帮助文档', isCollapsed)}
            {openSections.help && (
              <div className="space-y-0.5 pb-1">
                <a
                  href="/static/user_guide.html"
                  target="_blank"
                  rel="noreferrer"
                  className="w-full flex items-center gap-2.5 px-3 py-1.5 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]"
                >
                  <HelpCircle className="w-3.5 h-3.5 shrink-0 text-[var(--ink-muted)]" aria-hidden="true" />
                  <span className="truncate">平台使用说明 ↗</span>
                </a>
                <a
                  href="/static/user_guide.html#pcb"
                  target="_blank"
                  rel="noreferrer"
                  className="w-full flex items-center gap-2.5 px-3 py-1.5 rounded-lg text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]"
                >
                  <CircuitBoard className="w-3.5 h-3.5 shrink-0 text-[var(--ink-muted)]" aria-hidden="true" />
                  <span className="truncate">设计指南 ↗</span>
                </a>
              </div>
            )}
          </div>
        )}

        <SidebarPalettePicker
          palette={palette}
          onSelect={setPalette}
          collapsed={isCollapsed}
        />

        {!isMobile && (
          <button
            type="button"
            onClick={() => setCollapsed(!collapsed)}
            aria-label={collapsed ? '展开侧边栏' : '折叠侧边栏'}
            title={collapsed ? '展开侧边栏' : '收起侧栏'}
            className="hidden lg:flex w-full items-center justify-center gap-1.5 py-1.5 rounded-lg text-[11px] text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)] cursor-pointer"
          >
            {collapsed ? <PanelLeftOpen className="w-4 h-4" aria-hidden="true" /> : <PanelLeftClose className="w-4 h-4" aria-hidden="true" />}
            {!collapsed && <span>收起侧栏</span>}
          </button>
        )}

        <SidebarUserFooter
          displayName={user?.display_name || user?.username || '账号'}
          username={user?.username}
          badgeText={isPro ? 'Pro' : '标准'}
          subtitle={user?.username ? `@${user.username}` : isPro ? '专业版' : '标准版'}
          collapsed={isCollapsed}
          actions={[
            {
              id: 'billing-shortcut',
              label: isPro ? '专业版订阅与额度' : '标准版订阅与额度',
              icon: isPro ? <Crown className="w-3.5 h-3.5 text-[var(--brand-ink)]" /> : <Zap className="w-3.5 h-3.5 text-[var(--brand-ink)]" />,
              onClick: () => setActiveTab('billing'),
            },
            {
              id: 'change-pw',
              label: '修改密码',
              icon: <KeyRound className="w-3.5 h-3.5" />,
              onClick: () => setChangePwModalOpen(true),
            },
            {
              id: 'logout',
              label: '退出登录',
              icon: <LogOut className="w-3.5 h-3.5" />,
              tone: 'danger',
              onClick: () => void logout(),
            },
          ]}
        />
      </div>
    </div>
    );
  };

  return (
    <>
      {/* Desktop persistent sidebar */}
      <aside
        className={`hidden lg:flex flex-col shrink-0 border-r border-[var(--border-hairline)] bg-[var(--surface-panel)] transition-all duration-150 ${
          collapsed ? 'w-14' : 'w-56'
        }`}
      >
        {renderNavBody(false)}
      </aside>

      {/* Mobile / tablet overlay drawer (<1024px) */}
      {mobileOpen && (
        <div className="lg:hidden fixed inset-0 z-40 flex">
          <div
            className="fixed inset-0 bg-black/55 backdrop-blur-xs"
            onClick={() => setMobileOpen(false)}
          />
          <aside className="relative z-10 w-64 max-w-[82vw] h-full bg-[var(--surface-panel)] border-r border-[var(--border-strong)] shadow-2xl flex flex-col">
            <div className="h-12 px-3 border-b border-[var(--border-hairline)] flex items-center justify-between">
              <span className="text-xs font-bold text-[var(--ink-primary)]">导航菜单</span>
              <button
                type="button"
                onClick={() => setMobileOpen(false)}
                aria-label="关闭菜单"
                className="w-7 h-7 rounded-lg flex items-center justify-center text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)]"
              >
                <X className="w-4 h-4" aria-hidden="true" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto">{renderNavBody(true)}</div>
          </aside>
        </div>
      )}

      {/* Explorer File Preview & Quick Edit Dialog */}
      <ModalDialog
        open={previewOpen}
        onClose={() => setPreviewOpen(false)}
        title={previewRelPath || '文件预览'}
        subtitle={previewEditable ? '支持直接修改并保存至当前工程目录' : '只读预览'}
        maxWidthClass="w-[min(780px,calc(100vw-2rem))]"
      >
        {previewLoading ? (
          <div className="py-12 flex items-center justify-center gap-2 text-xs text-[var(--ink-muted)]">
            <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
            正在读取文件...
          </div>
        ) : (
          <div className="space-y-3">
            <textarea
              value={previewContent}
              readOnly={!previewEditable}
              spellCheck={false}
              onChange={(e) => setPreviewContent(e.target.value)}
              rows={18}
              className="w-full code-surface-dark rounded-xl p-3 font-mono-code text-xs leading-relaxed resize-y focus:outline-none"
            />
            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setPreviewOpen(false)}
                className="px-3 h-8 rounded-lg border border-[var(--border-strong)] text-xs font-medium text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer"
              >
                关闭
              </button>
              {previewEditable && (
                <button
                  type="button"
                  disabled={previewSaving}
                  onClick={() => void handleSavePreviewFile()}
                  className="inline-flex items-center gap-1.5 px-3.5 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white text-xs font-semibold disabled:opacity-60 cursor-pointer"
                >
                  {previewSaving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                  保存修改
                </button>
              )}
            </div>
          </div>
        )}
      </ModalDialog>
    </>
  );
}
