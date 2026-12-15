import { useEffect } from 'react';
import { Loader2 } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { applyPaletteToDom } from '@/lib/themePalettes';
import { LoginGate } from '@/components/auth/LoginGate';
import { AppShell } from '@/components/layout/AppShell';
import { DashboardView } from '@/views/DashboardView';
import { SpecPinoutView } from '@/views/SpecPinoutView';
import { PcbWorkbenchView } from '@/views/PcbWorkbenchView';
import { TianboFabView } from '@/views/TianboFabView';
import { BillingView } from '@/views/BillingView';
import { VerifyView } from '@/views/VerifyView';
import { PipelineView } from '@/views/PipelineView';
import { SkillsView } from '@/views/SkillsView';
import { SettingsView } from '@/views/SettingsView';
import { FirmwareView } from '@/views/FirmwareView';

export function App() {
  const authStatus = useStudioStore((s) => s.authStatus);
  const initAuth = useStudioStore((s) => s.initAuth);
  const activeTab = useStudioStore((s) => s.activeTab);
  const palette = useStudioStore((s) => s.palette);

  useEffect(() => {
    applyPaletteToDom(palette);
  }, [palette]);

  useEffect(() => {
    void initAuth();
  }, [initAuth]);

  if (authStatus === 'checking') {
    return (
      <div className="h-dvh w-screen flex items-center justify-center bg-[var(--surface-canvas)] text-[var(--ink-secondary)] text-xs gap-2">
        <Loader2 className="w-4 h-4 animate-spin text-[var(--brand-ink)]" aria-hidden="true" />
        <span>正在加载 Vulcan Studio...</span>
      </div>
    );
  }

  if (authStatus === 'unauthenticated') {
    return <LoginGate />;
  }

  return (
    <AppShell>
      {activeTab === 'dashboard' && <DashboardView />}
      {activeTab === 'spec' && <SpecPinoutView />}
      {activeTab === 'pcb' && <PcbWorkbenchView />}
      {activeTab === 'fab' && <TianboFabView />}
      {activeTab === 'verify' && <VerifyView />}
      {activeTab === 'billing' && <BillingView />}
      {activeTab === 'pipeline' && <PipelineView />}
      {activeTab === 'skills' && <SkillsView />}
      {activeTab === 'settings' && <SettingsView />}
      {activeTab === 'firmware' && <FirmwareView />}
    </AppShell>
  );
}

export default App;
