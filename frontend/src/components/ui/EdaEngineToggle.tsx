import React from 'react';
import { useStudioStore } from '@/store/useStudioStore';
import { EdaEngine } from '@/types/api';

interface EdaEngineToggleProps {
  compact?: boolean;
  className?: string;
}

const ENGINE_OPTIONS: ReadonlyArray<{
  id: EdaEngine;
  label: string;
  title: string;
}> = [
  {
    id: 'jlc',
    label: '嘉立创',
    title: '使用嘉立创 EDA 专业版 (lceda-pro) 原生 CLI 生成 .eprj3 工程',
  },
  {
    id: 'kicad',
    label: 'KiCad',
    title: '使用本机 KiCad 10 (kicad-cli + pcbnew + Freerouting v2.6) 生成 .kicad_sch / .kicad_pcb 工程',
  },
];

export const EdaEngineToggle: React.FC<EdaEngineToggleProps> = ({ compact = false, className = '' }) => {
  const edaEngine = useStudioStore((s) => s.edaEngine);
  const switching = useStudioStore((s) => s.switchingEdaEngine);
  const setEdaEngine = useStudioStore((s) => s.setEdaEngine);
  const jlcEdaStatus = useStudioStore((s) => s.jlcEdaStatus);

  const kicadVer = jlcEdaStatus?.kicad?.version;
  const kicadReady = Boolean(jlcEdaStatus?.kicad?.cli_ready);
  const lcedaReady = Boolean(
    jlcEdaStatus?.host_probe?.cli_ready || jlcEdaStatus?.desktop_bridge?.lceda_cli_ready,
  );

  return (
    <div
      role="group"
      aria-label="选择 EDA 引擎"
      data-testid="eda-engine-toggle"
      className={`eda-engine-group ${compact ? 'eda-engine-group--compact' : ''} ${className}`.trim()}
    >
      {ENGINE_OPTIONS.map((opt) => {
        const active = edaEngine === opt.id;
        const ready = opt.id === 'kicad' ? kicadReady : lcedaReady;
        const title =
          opt.id === 'kicad' && kicadVer
            ? `${opt.title}（本机 v${kicadVer} 已就绪）`
            : opt.title;

        return (
          <button
            key={opt.id}
            type="button"
            aria-pressed={active}
            disabled={switching}
            data-eda-engine={opt.id}
            title={title}
            onClick={() => {
              if (!active) void setEdaEngine(opt.id);
            }}
            className="eda-engine-btn"
          >
            <span
              aria-hidden="true"
              className={`eda-engine-dot ${ready ? 'eda-engine-dot--ready' : ''}`}
            />
            <span>{opt.label}</span>
          </button>
        );
      })}
    </div>
  );
};
