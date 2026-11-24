import React, { useEffect, useMemo, useState } from 'react';
import {
  Cpu,
  LayoutGrid,
  CircuitBoard,
  Code2,
  ShieldCheck,
  Workflow,
  BookOpen,
  Settings,
  Plus,
  Sparkles,
  ExternalLink,
  Search,
} from 'lucide-react';
import { ModalDialog } from './ModalDialog';
import { NavTabId, useStudioStore } from '@/store/useStudioStore';
import { apiFetch } from '@/lib/apiClient';

interface CommandItem {
  id: string;
  label: string;
  group: string;
  icon: React.ReactNode;
  run: () => void;
}

export function CommandPalette() {
  const open = useStudioStore((s) => s.commandPaletteOpen);
  const setOpen = useStudioStore((s) => s.setCommandPaletteOpen);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const setNewProjectModalOpen = useStudioStore((s) => s.setNewProjectModalOpen);
  const copilotOpen = useStudioStore((s) => s.copilotOpen);
  const setCopilotOpen = useStudioStore((s) => s.setCopilotOpen);
  const projects = useStudioStore((s) => s.projects);
  const selectProject = useStudioStore((s) => s.selectProject);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [query, setQuery] = useState('');

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && (e.key.toLowerCase() === 'k' || e.key.toLowerCase() === 'p')) {
        e.preventDefault();
        setOpen(!open);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, setOpen]);

  const commands = useMemo<CommandItem[]>(() => {
    const nav = (tab: NavTabId, label: string, icon: React.ReactNode): CommandItem => ({
      id: `nav-${tab}`,
      label,
      group: '工作区导航',
      icon,
      run: () => {
        setActiveTab(tab);
        setOpen(false);
      },
    });

    const base: CommandItem[] = [
      nav('dashboard', '项目工作台', <LayoutGrid className="w-4 h-4" />),
      nav('spec', '规格与可视化芯片引脚图', <Cpu className="w-4 h-4" />),
      nav('pcb', 'PCB 硬件设计（2D / 原理图 / 3D / BOM）', <CircuitBoard className="w-4 h-4" />),
      nav('firmware', 'C 语言固件与波形仿真', <Code2 className="w-4 h-4" />),
      nav('verify', '6 步质检与签核中心', <ShieldCheck className="w-4 h-4" />),
      nav('pipeline', '自动构建流水线', <Workflow className="w-4 h-4" />),
      nav('skills', '规范库与资料蒸馏成 Skill（PDF / 手册 / 市场）', <BookOpen className="w-4 h-4" />),
      nav('settings', '系统与模型设置', <Settings className="w-4 h-4" />),
      {
        id: 'act-guide',
        label: '打开新手分步教程与协同流程图 (HTML)',
        group: '工作区导航',
        icon: <BookOpen className="w-4 h-4" />,
        run: () => {
          setOpen(false);
          window.open('/static/user_guide.html', '_blank', 'noopener');
        },
      },
      {
        id: 'act-new',
        label: '新建软硬件工程',
        group: '快捷操作',
        icon: <Plus className="w-4 h-4" />,
        run: () => {
          setOpen(false);
          setNewProjectModalOpen(true);
        },
      },
      {
        id: 'act-copilot',
        label: '打开 / 收起维吉尔',
        group: '快捷操作',
        icon: <Sparkles className="w-4 h-4" />,
        run: () => {
          setOpen(false);
          setCopilotOpen(!copilotOpen);
        },
      },
      {
        id: 'act-kicad',
        label: '在桌面 KiCad 中打开当前 PCB',
        group: '快捷操作',
        icon: <ExternalLink className="w-4 h-4" />,
        run: async () => {
          setOpen(false);
          try {
            const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/projects/open_local', {
              method: 'POST',
              body: JSON.stringify({ project_dir: activeProjectDir, action: 'kicad' }),
            });
            pushToast(res.message || res.error || '已触发 KiCad 打开', res.success ? 'success' : 'warn');
          } catch (e) {
            pushToast(e instanceof Error ? e.message : '打开失败', 'error');
          }
        },
      },
    ];

    projects.forEach((p) => {
      base.push({
        id: `proj-${p.project_dir}`,
        label: `切换工程：${p.project_name} (${p.mcu})`,
        group: '切换工程',
        icon: <CircuitBoard className="w-4 h-4" />,
        run: () => {
          setOpen(false);
          void selectProject(p.project_dir);
        },
      });
    });

    return base;
  }, [projects, activeProjectDir, pushToast, selectProject, setActiveTab, copilotOpen, setCopilotOpen, setNewProjectModalOpen, setOpen]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return commands;
    return commands.filter((c) => c.label.toLowerCase().includes(q) || c.group.toLowerCase().includes(q));
  }, [commands, query]);

  return (
    <ModalDialog
      open={open}
      onClose={() => {
        setQuery('');
        setOpen(false);
      }}
      title="快捷命令与工程跳转"
      subtitle="按 ⌘K / Ctrl+K 随时呼出"
      maxWidthClass="w-[min(560px,calc(100vw-2rem))]"
    >
      <div className="space-y-3">
        <div className="relative">
          <Search className="w-4 h-4 text-[var(--ink-muted)] absolute left-3 top-1/2 -translate-y-1/2" aria-hidden="true" />
          <input
            type="search"
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索页面、操作命令或工程名..."
            className="w-full pl-9 pr-3 py-2 text-sm rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)]"
          />
        </div>
        <div className="max-h-72 overflow-y-auto divide-y divide-[var(--border-hairline)]">
          {filtered.length === 0 ? (
            <div className="py-8 text-center text-xs text-[var(--ink-muted)]">未找到匹配项</div>
          ) : (
            filtered.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={item.run}
                className="w-full flex items-center justify-between gap-3 px-3 py-2.5 text-left hover:bg-[var(--surface-subtle)] transition cursor-pointer"
              >
                <span className="flex items-center gap-2.5 text-xs font-medium text-[var(--ink-primary)]">
                  <span className="text-[var(--ink-muted)]">{item.icon}</span>
                  <span>{item.label}</span>
                </span>
                <span className="text-[11px] text-[var(--ink-muted)] shrink-0">{item.group}</span>
              </button>
            ))
          )}
        </div>
      </div>
    </ModalDialog>
  );
}
