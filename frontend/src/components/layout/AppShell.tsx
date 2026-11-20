import React from 'react';
import { Crosshair, X, ArrowRight } from 'lucide-react';
import { TopHeader } from './TopHeader';
import { SidebarNav } from './SidebarNav';
import { StatusBar } from './StatusBar';
import { CopilotDrawer } from './CopilotDrawer';
import { ToastContainer } from '@/components/ui/ToastContainer';
import { CommandPalette } from '@/components/ui/CommandPalette';
import { NewProjectModal } from '@/components/modals/NewProjectModal';
import { ChangePasswordModal } from '@/components/auth/ChangePasswordModal';
import { AdminUsersModal } from '@/components/auth/AdminUsersModal';
import { useStudioStore } from '@/store/useStudioStore';

export function AppShell({ children }: { children: React.ReactNode }) {
  const crossProbe = useStudioStore((s) => s.crossProbe);
  const clearCrossProbe = useStudioStore((s) => s.clearCrossProbe);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);

  return (
    <div className="h-dvh w-screen overflow-hidden flex flex-col bg-[var(--surface-canvas)] text-[var(--ink-primary)]">
      {/* Full-width 48px Header — never clipped by sidebars or Copilot */}
      <TopHeader />

      {/* Three-column workspace body */}
      <div className="flex-1 min-h-0 flex overflow-hidden relative">
        <SidebarNav />

        <main className="flex-1 min-w-0 min-h-0 flex flex-col overflow-hidden">
          {/* Active Cross-Probing Context Ribbon (Pinout <-> PCB <-> Firmware) */}
          {crossProbe && (
            <div className="shrink-0 px-4 py-1.5 border-b border-[var(--brand-primary)]/30 bg-[var(--brand-soft)]/70 flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-2 text-[var(--brand-ink)] font-medium">
                <Crosshair className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                <span>
                  三端交叉高亮：
                  <strong className="font-mono-code mx-1">
                    {crossProbe.pin || crossProbe.ref || crossProbe.net}
                  </strong>
                  {crossProbe.net && crossProbe.pin && (
                    <span className="font-mono-code opacity-85">({crossProbe.net})</span>
                  )}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setActiveTab('spec')}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[var(--surface-panel)] border border-[var(--border-hairline)] text-[11px] font-medium text-[var(--ink-primary)] hover:border-[var(--brand-primary)] cursor-pointer"
                >
                  芯片引脚 <ArrowRight className="w-3 h-3" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  onClick={() => setActiveTab('pcb')}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[var(--surface-panel)] border border-[var(--border-hairline)] text-[11px] font-medium text-[var(--ink-primary)] hover:border-[var(--brand-primary)] cursor-pointer"
                >
                  PCB 高亮 <ArrowRight className="w-3 h-3" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  onClick={() => setActiveTab('firmware')}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[var(--surface-panel)] border border-[var(--border-hairline)] text-[11px] font-medium text-[var(--ink-primary)] hover:border-[var(--brand-primary)] cursor-pointer"
                >
                  固件宏定义 <ArrowRight className="w-3 h-3" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  onClick={clearCrossProbe}
                  aria-label="清除交叉高亮"
                  className="p-0.5 rounded hover:bg-[var(--surface-panel)] text-[var(--ink-muted)] cursor-pointer"
                >
                  <X className="w-3.5 h-3.5" aria-hidden="true" />
                </button>
              </div>
            </div>
          )}

          <div className="flex-1 min-h-0 overflow-y-auto">{children}</div>
        </main>

        <CopilotDrawer />
      </div>

      <StatusBar />

      {/* Global Overlays */}
      <ToastContainer />
      <CommandPalette />
      <NewProjectModal />
      <ChangePasswordModal />
      <AdminUsersModal />
    </div>
  );
}
