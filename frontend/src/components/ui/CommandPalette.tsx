import React, { useEffect, useMemo, useState } from 'react';
import {
  Cpu,
  LayoutGrid,
  CircuitBoard,
  Factory,
  Crown,
  ShieldCheck,
  Workflow,
  BookOpen,
  FileCode2,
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
      group: '导航',
      icon,
      run: () => {
        setActiveTab(tab);
        setOpen(false);
      },
    });

    const base: CommandItem[] = [
      nav('dashboard', '工作台', <LayoutGrid className="w-4 h-4" />),
      nav('spec', '规格与引脚', <Cpu className="w-4 h-4" />),
      nav('pcb', '原理图与 PCB', <CircuitBoard className="w-4 h-4" />),
      nav('firmware', '固件设计', <FileCode2 className="w-4 h-4" />),
      nav('fab', '免费打板', <Factory className="w-4 h-4" />),
      nav('billing', '订阅与额度', <Crown className="w-4 h-4" />),
      nav('verify', '质检签核', <ShieldCheck className="w-4 h-4" />),
      nav('pipeline', '自动流水线', <Workflow className="w-4 h-4" />),
      nav('skills', '设计规范', <BookOpen className="w-4 h-4" />),
      nav('settings', '系统设置', <Settings className="w-4 h-4" />),
      {
        id: 'act-guide',
        label: '设计指南',
        group: '导航',
        icon: <BookOpen className="w-4 h-4" />,
        run: () => {
          setOpen(false);
          window.open('/static/user_guide.html', '_blank', 'noopener');
        },
      },
      {
        id: 'act-new',
        label: '新建工程',
        group: '操作',
        icon: <Plus className="w-4 h-4" />,
        run: () => {
          setOpen(false);
          setNewProjectModalOpen(true);
        },
      },
      {
        id: 'act-copilot',
        label: '切换维吉尔',
        group: '操作',
        icon: <Sparkles className="w-4 h-4" />,
        run: () => {
          setOpen(false);
          setCopilotOpen(!copilotOpen);
        },
      },
      {
        id: 'act-lceda',
        label: '在嘉立创 EDA 专业版中打开',
        group: '操作',
        icon: <ExternalLink className="w-4 h-4" />,
        run: async () => {
          setOpen(false);
          try {
            const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/projects/open_local', {
              method: 'POST',
              body: JSON.stringify({ project_dir: activeProjectDir, action: 'lceda' }),
            });
            pushToast(res.message || res.error || '已在嘉立创 EDA 专业版中打开', res.success ? 'success' : 'warn');
          } catch (e) {
            pushToast(e instanceof Error ? e.message : '打开失败', 'error');
          }
        },
      },
    ];

    projects.forEach((p) => {
      base.push({
        id: `proj-${p.project_dir}`,
        label: `${p.project_name} (${p.mcu})`,
        group: '工程',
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
      title="快捷命令"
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
            placeholder="搜索页面、命令或工程..."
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
