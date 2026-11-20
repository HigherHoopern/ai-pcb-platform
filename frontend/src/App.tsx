import { useEffect } from 'react';
import { Loader2 } from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { LoginGate } from '@/components/auth/LoginGate';
import { AppShell } from '@/components/layout/AppShell';
import { DashboardView } from '@/views/DashboardView';
import { SpecPinoutView } from '@/views/SpecPinoutView';
import { PcbWorkbenchView } from '@/views/PcbWorkbenchView';
import { FirmwareView } from '@/views/FirmwareView';
import { VerifyView } from '@/views/VerifyView';
import { PipelineView } from '@/views/PipelineView';
import { SkillsView } from '@/views/SkillsView';
import { SettingsView } from '@/views/SettingsView';

export function App() {
  const authStatus = useStudioStore((s) => s.authStatus);
  const initAuth = useStudioStore((s) => s.initAuth);
  const activeTab = useStudioStore((s) => s.activeTab);

  useEffect(() => {
    void initAuth();
  }, [initAuth]);

  if (authStatus === 'checking') {
    return (
      <div className="h-dvh w-screen flex items-center justify-center bg-[#0b1120] text-slate-300 text-xs gap-2">
        <Loader2 className="w-4 h-4 animate-spin text-sky-400" aria-hidden="true" />
        <span>正在初始化 Vulcan Studio 工作空间...</span>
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
      {activeTab === 'firmware' && <FirmwareView />}
      {activeTab === 'verify' && <VerifyView />}
      {activeTab === 'pipeline' && <PipelineView />}
      {activeTab === 'skills' && <SkillsView />}
      {activeTab === 'settings' && <SettingsView />}
    </AppShell>
  );
}

export default App;
