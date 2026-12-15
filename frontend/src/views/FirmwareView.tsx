import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Save,
  Play,
  Hammer,
  CheckCircle2,
  AlertTriangle,
  Sparkles,
  FileCode2,
  ExternalLink,
  Loader2,
  Activity,
  RotateCcw,
  FilePlus2,
  Trash2,
  PackagePlus,
  Cpu,
  AlertCircle,
  Terminal,
} from 'lucide-react';
import { useStudioStore } from '@/store/useStudioStore';
import { FirmwareSimulatorPanel } from '@/components/firmware/FirmwareSimulatorPanel';
import { PyocdDebugPanel } from '@/components/firmware/PyocdDebugPanel';
import { apiFetch } from '@/lib/apiClient';
import { CompilerDiagnosticItem, CompilerDiagnosticsPayload, FirmwareFileItem, ProjectDetail } from '@/types/api';

function getFileKey(f: FirmwareFileItem): string {
  return f.abs_path || f.path || f.rel_path || f.name;
}

function formatFileSize(f: FirmwareFileItem): string | null {
  if (typeof f.size_kb === 'number') return `${f.size_kb}K`;
  if (typeof f.size_bytes === 'number') {
    return f.size_bytes >= 1024 ? `${(f.size_bytes / 1024).toFixed(1)}K` : `${f.size_bytes}B`;
  }
  return null;
}

export function FirmwareView() {
  const detail = useStudioStore((s) => s.activeDetail);
  const activeProjectDir = useStudioStore((s) => s.activeProjectDir);
  const crossProbe = useStudioStore((s) => s.crossProbe);
  const triggerCrossProbe = useStudioStore((s) => s.triggerCrossProbe);
  const setActiveDetail = useStudioStore((s) => s.setActiveDetail);
  const refreshActiveDetail = useStudioStore((s) => s.refreshActiveDetail);
  const setActiveTab = useStudioStore((s) => s.setActiveTab);
  const setCopilotOpen = useStudioStore((s) => s.setCopilotOpen);
  const setCopilotDraft = useStudioStore((s) => s.setCopilotDraft);
  const pushToast = useStudioStore((s) => s.pushToast);

  const [selectedFile, setSelectedFile] = useState('');
  const [code, setCode] = useState('');
  const [dirty, setDirty] = useState(false);
  const [loadingFile, setLoadingFile] = useState(false);
  const [busyAction, setBusyAction] = useState('');
  const [buildLog, setBuildLog] = useState('');
  const [buildDiagnostics, setBuildDiagnostics] = useState<CompilerDiagnosticsPayload | null>(null);
  const [showRawBuildLog, setShowRawBuildLog] = useState(true);
  const [showSim, setShowSim] = useState(false);
  const [showPioPanel, setShowPioPanel] = useState(false);
  const [showPyocdPanel, setShowPyocdPanel] = useState(false);
  const [pioLibInput, setPioLibInput] = useState('');
  const [pendingJump, setPendingJump] = useState<{ line: number; column?: number | null } | null>(null);

  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const fw = detail?.firmware;
  const files = fw?.files || [];
  const cov = fw?.pin_coverage;
  const covTotal = cov ? (cov.total_pins ?? cov.total ?? cov.items?.length ?? 0) : 0;
  const covBound = cov ? (cov.covered_count ?? cov.bound ?? 0) : 0;
  const covUnbound = cov ? (cov.uncovered_count ?? cov.unbound ?? Math.max(0, covTotal - covBound)) : 0;
  const selectedFileObj = useMemo(() => files.find((f) => getFileKey(f) === selectedFile) || null, [files, selectedFile]);

  // Select default firmware file
  useEffect(() => {
    if (files.length === 0) {
      setSelectedFile('');
      setCode('');
      return;
    }
    if (!selectedFile || !files.some((f) => getFileKey(f) === selectedFile)) {
      const preferred =
        files.find((f) => f.name === 'app_state_machine.c') ||
        files.find((f) => f.name === 'bsp_pinout.h') ||
        files.find((f) => f.name === 'main.c') ||
        files[0];
      setSelectedFile(getFileKey(preferred));
    }
  }, [files, selectedFile]);

  // Load selected file content
  useEffect(() => {
    if (!selectedFile || !activeProjectDir) return;
    let cancelled = false;
    setLoadingFile(true);
    apiFetch<{ success?: boolean; content?: string }>(
      `/api/projects/read_source?path=${encodeURIComponent(selectedFile)}&project_dir=${encodeURIComponent(activeProjectDir)}`,
    )
      .then((res) => {
        if (!cancelled) {
          setCode(res.content ?? '');
          setDirty(false);
        }
      })
      .catch(() => {
        if (!cancelled) setCode('// 无法读取该文件内容');
      })
      .finally(() => {
        if (!cancelled) setLoadingFile(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedFile, activeProjectDir]);

  // Cross-Probing: When arriving from Pinout or PCB, jump directly to bsp_pinout.h & highlight matching macro!
  useEffect(() => {
    if (!crossProbe || (!crossProbe.pin && !crossProbe.net)) return;
    const bsp = files.find((f) => f.name === 'bsp_pinout.h');
    const bspKey = bsp ? getFileKey(bsp) : '';
    if (bspKey && selectedFile !== bspKey) {
      setSelectedFile(bspKey);
    }
    const needle = (crossProbe.net || crossProbe.pin || '').toUpperCase();
    if (needle && code && textareaRef.current) {
      const idx = code.toUpperCase().indexOf(needle);
      if (idx !== -1) {
        textareaRef.current.focus();
        textareaRef.current.setSelectionRange(idx, idx + needle.length);
      }
    }
  }, [crossProbe, files, selectedFile, code]);

  // Execute pending file:line jump once file content is loaded in the editor
  useEffect(() => {
    if (!pendingJump || loadingFile || !textareaRef.current) return;
    const lines = code.split('\n');
    const targetLine = Math.max(1, Math.min(pendingJump.line, lines.length));
    let offset = 0;
    for (let i = 0; i < targetLine - 1; i++) {
      offset += lines[i].length + 1;
    }
    const lineLen = lines[targetLine - 1]?.length ?? 0;
    const colOffset = pendingJump.column ? Math.max(0, Math.min(pendingJump.column - 1, lineLen)) : 0;
    const startPos = offset + colOffset;
    const endPos = offset + lineLen;
    const ta = textareaRef.current;
    ta.focus();
    ta.setSelectionRange(startPos, Math.max(startPos, endPos));
    // Scroll textarea smoothly to target line (line-height ~20px from leading-5)
    ta.scrollTop = Math.max(0, (targetLine - 4) * 20);
    setPendingJump(null);
  }, [pendingJump, loadingFile, code]);

  const handleJumpToDiagnostic = (diag: CompilerDiagnosticItem) => {
    const rawTarget = (diag.firmware_rel_path || diag.file || '').replace(/\\/g, '/').replace(/^firmware\//, '');
    const baseName = diag.filename || rawTarget.split('/').pop() || '';
    const matched =
      files.find((f) => {
        const rel = (f.rel_path || '').replace(/\\/g, '/').replace(/^firmware\//, '');
        return rel === rawTarget || (rawTarget && rel.endsWith(`/${rawTarget}`));
      }) ||
      files.find((f) => f.name === baseName);

    if (matched) {
      const targetKey = getFileKey(matched);
      if (selectedFile !== targetKey) {
        setSelectedFile(targetKey);
      }
      if (diag.line && diag.line > 0) {
        setPendingJump({ line: diag.line, column: diag.column });
      }
    } else if (rawTarget) {
      pushToast(`未在固件文件树中找到 ${rawTarget}`, 'warn');
    }
  };

  const handleAskVirgilFixDiagnostics = () => {
    if (!buildDiagnostics) return;
    const snippet =
      buildDiagnostics.fix_prompt_snippet ||
      `请帮我修复以下固件编译报错（${buildDiagnostics.error_count} Error / ${buildDiagnostics.warning_count} Warning）：\n${buildLog.slice(-2000)}`;
    setCopilotDraft(snippet);
    setCopilotOpen(true);
  };

  const lineCount = useMemo(() => Math.max(1, code.split('\n').length), [code]);

  const handleSave = async (andCompile = false) => {
    if (!selectedFile || !activeProjectDir) return;
    setBusyAction(andCompile ? '保存并编译中' : '保存中');
    try {
      const res = await apiFetch<{
        success?: boolean;
        build?: { log?: string; diagnostics?: CompilerDiagnosticsPayload };
        error?: string;
      }>('/api/projects/save_source', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          path: selectedFile,
          content: code,
          auto_compile: andCompile,
        }),
      });
      if (res.success) {
        setDirty(false);
        if (res.build?.log) setBuildLog(res.build.log);
        if (res.build?.diagnostics) setBuildDiagnostics(res.build.diagnostics);
        pushToast(andCompile ? '源码已保存并触发编译校验' : '源码已保存', 'success');
        if (andCompile) await refreshActiveDetail();
      } else {
        pushToast(res.error || '保存失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '保存失败', 'error');
    } finally {
      setBusyAction('');
    }
  };

  const handleBuild = async () => {
    if (!activeProjectDir) return;
    setBusyAction('多架构编译中');
    try {
      const res = await apiFetch<{
        success?: boolean;
        build?: {
          success?: boolean;
          log?: string;
          compiler_output?: string;
          error?: string;
          engine_used?: string;
          diagnostics?: CompilerDiagnosticsPayload;
        };
        detail?: ProjectDetail;
      }>('/api/firmware/pio_build', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir }),
      });
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      const rawOut = res.build?.log || res.build?.compiler_output || res.build?.error || (res.success ? '编译成功' : '编译未通过');
      setBuildLog(rawOut);
      if (res.build?.diagnostics) {
        setBuildDiagnostics(res.build.diagnostics);
        if (res.build.diagnostics.error_count > 0) {
          setShowRawBuildLog(false);
        }
      }
      pushToast(
        res.success
          ? `固件编译成功 (${res.build?.engine_used || 'GCC/PlatformIO'})`
          : res.build?.diagnostics?.summary || res.build?.error || '编译存在告警或错误，请查看结构化诊断',
        res.success ? 'success' : 'warn',
      );
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '编译请求失败', 'error');
    } finally {
      setBusyAction('');
    }
  };

  const handleResetScaffold = async () => {
    if (!activeProjectDir) return;
    setBusyAction('正在生成完整 C99 固件骨架');
    try {
      const res = await apiFetch<{
        success?: boolean;
        detail?: ProjectDetail;
        build?: { log?: string; diagnostics?: CompilerDiagnosticsPayload };
        error?: string;
      }>('/api/scaffold/firmware', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, overwrite: true }),
      });
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      if (res.build?.log) setBuildLog(res.build.log);
      if (res.build?.diagnostics) setBuildDiagnostics(res.build.diagnostics);
      pushToast('已按当前 MCU 架构重新生成全套 C99 驱动骨架与状态机工程', 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '生成骨架失败', 'error');
    } finally {
      setBusyAction('');
    }
  };

  const handleOpenVsCode = async () => {
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string }>('/api/projects/open_local', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, action: 'vscode' }),
      });
      pushToast(res.message || res.error || '已调用 VS Code', res.success ? 'success' : 'warn');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '无法打开 VS Code', 'error');
    }
  };

  const handleCreateSourceFile = async () => {
    if (!activeProjectDir) return;
    const raw = window.prompt('请输入新建固件文件的相对路径（位于 firmware/ 下，如 App/sensor_drv.c 或 Drivers/oled.h）：', 'App/user_module.c');
    if (!raw || !raw.trim()) return;
    const relPath = raw.trim().startsWith('firmware/') ? raw.trim() : `firmware/${raw.trim().replace(/^\/+/, '')}`;
    try {
      const res = await apiFetch<{ success?: boolean; path?: string; error?: string }>('/api/projects/fs/create', {
        method: 'POST',
        body: JSON.stringify({
          project_dir: activeProjectDir,
          item_type: 'file',
          rel_path: relPath,
          content: `/**\n * @file ${relPath.split('/').pop()}\n * @brief User firmware module\n */\n#include "bsp_pinout.h"\n`,
        }),
      });
      if (res.success) {
        await refreshActiveDetail();
        if (res.path) setSelectedFile(res.path);
        pushToast(`已创建固件文件：${relPath}`, 'success');
      } else {
        pushToast(res.error || '创建文件失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '创建文件失败', 'error');
    }
  };

  const handleDeleteSourceFile = async (f: FirmwareFileItem) => {
    if (!activeProjectDir) return;
    const relPath = f.rel_path || `firmware/${f.name}`;
    if (!window.confirm(`确认删除固件文件「${relPath}」吗？`)) return;
    try {
      const res = await apiFetch<{ success?: boolean; error?: string }>('/api/projects/fs/delete', {
        method: 'POST',
        body: JSON.stringify({ project_dir: activeProjectDir, rel_path: relPath }),
      });
      if (res.success) {
        if (selectedFile === getFileKey(f)) setSelectedFile('');
        await refreshActiveDetail();
        pushToast(`已删除：${relPath}`, 'info');
      } else {
        pushToast(res.error || '删除失败', 'error');
      }
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '删除失败', 'error');
    }
  };

  const handlePioGenerate = async () => {
    if (!activeProjectDir) return;
    setBusyAction('正在生成 platformio.ini');
    try {
      const res = await apiFetch<{ success?: boolean; message?: string; error?: string; detail?: ProjectDetail }>(
        '/api/firmware/pio_generate',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      pushToast(res.message || (res.success ? '已生成/刷新 platformio.ini 多架构配置' : res.error || '生成失败'), res.success ? 'success' : 'warn');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '生成 platformio.ini 失败', 'error');
    } finally {
      setBusyAction('');
    }
  };

  const handlePioInstallLib = async (overrideSpec?: string) => {
    const spec = (overrideSpec ?? pioLibInput).trim();
    if (!activeProjectDir || !spec) {
      pushToast('请输入要安装的 PlatformIO 库标识（如 adafruit/Adafruit SSD1306）', 'warn');
      return;
    }
    setBusyAction(`正在安装库 ${spec}`);
    try {
      const res = await apiFetch<{ success?: boolean; log?: string; message?: string; error?: string; detail?: ProjectDetail }>(
        '/api/firmware/pio_install_lib',
        {
          method: 'POST',
          body: JSON.stringify({ project_dir: activeProjectDir, lib_spec: spec }),
        },
      );
      if (res.detail) setActiveDetail(res.detail);
      else await refreshActiveDetail();
      if (res.log) setBuildLog(res.log);
      if (res.success) setPioLibInput('');
      pushToast(res.message || res.error || (res.success ? `已写入并安装依赖库：${spec}` : '安装失败'), res.success ? 'success' : 'warn');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : '安装库失败', 'error');
    } finally {
      setBusyAction('');
    }
  };

  if (!detail) {
    return <div className="p-10 text-center text-xs text-[var(--ink-muted)]">请先选择或新建一个工程</div>;
  }

  const pinCount = detail.pinout?.length ?? 0;
  const hasPcb = Boolean(
    detail.hardware?.primary_pcb ||
      detail.hardware?.primary_eprj3 ||
      (detail.hardware?.pcb_files?.length ?? 0) > 0,
  );
  const hasSch = Boolean((detail.hardware?.sch_files?.length ?? 0) > 0);
  const hwConfirmedReady = hasPcb || hasSch || pinCount > 0;

  return (
    <div className="h-full flex flex-col p-4 gap-3 text-xs">
      {/* Hardware-to-Firmware Stage Handoff Banner */}
      <div
        className={`shrink-0 rounded-xl border px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 ${
          hwConfirmedReady
            ? 'border-emerald-500/30 bg-[var(--status-ok-bg)]/35'
            : 'border-amber-500/35 bg-[var(--status-warn-bg)]/40'
        }`}
      >
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          {hwConfirmedReady ? (
            <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0" aria-hidden="true" />
          ) : (
            <AlertTriangle className="w-4 h-4 text-amber-500 shrink-0" aria-hidden="true" />
          )}
          <span className="font-semibold text-[var(--ink-primary)]">
            {hwConfirmedReady
              ? `硬件契约已就绪（${detail.spec?.mcu?.model || 'MCU'} · ${pinCount} 引脚${hasPcb ? ' · PCB 已生成' : ''}）`
              : '尚未检测到已确认的硬件引脚与原理图'}
          </span>
          <span className="text-[11px] text-[var(--ink-secondary)]">
            {hwConfirmedReady
              ? '本工作台与 PCB 设计完全隔离，基于已确认硬件与 bsp_pinout.h 独立编写/编译/烧录 C99 程序（绝不改动 PCB 文件）'
              : '建议先在「原理图与 PCB」完成并确认硬件设计，再回来自动绑定引脚编写 C 语言嵌入式程序'}
          </span>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {!hwConfirmedReady && (
            <button
              type="button"
              onClick={() => setActiveTab('pcb')}
              className="px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] text-[11px] font-medium text-[var(--ink-primary)] cursor-pointer"
            >
              先去确认硬件 PCB
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              setCopilotDraft(
                '请基于当前已确认的硬件规格（spec.json / schematic_ir.json）与 bsp_pinout.h 引脚定义，设计完整的嵌入式 C99 外设驱动与状态机主程序，并通过 ARM-GCC 0 Error / 0 Warning 编译验真。',
              );
              setCopilotOpen(true);
            }}
            className="inline-flex items-center gap-1.5 px-3 h-7 rounded-lg bg-[var(--brand-soft)] border border-[var(--brand-primary)]/40 text-[var(--brand-ink)] hover:bg-[var(--brand-primary)] hover:text-white font-semibold transition cursor-pointer"
          >
            <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
            <span>维吉尔设计 C 固件</span>
          </button>
        </div>
      </div>

      {/* Compact Single-Row Firmware Toolbar */}
      <div
        role="toolbar"
        aria-label="C 语言固件开发工具栏"
        className="shrink-0 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] px-3 py-2 flex flex-wrap items-center justify-between gap-2"
      >
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-semibold text-[var(--ink-primary)]">固件设计</span>
          <span className="px-2 py-0.5 rounded-md bg-[var(--brand-soft)] text-[var(--brand-ink)] font-mono-code text-[11px] font-semibold">
            {detail.spec?.mcu?.model || 'MCU'} · {fw?.mcu_arch || 'C99'}
          </span>
          {fw?.memory_usage?.flash_pct !== undefined && (
            <span className="text-[11px] font-mono-code text-[var(--ink-muted)]">
              Flash {fw.memory_usage.flash_pct}% · RAM {fw.memory_usage.ram_pct ?? 0}%
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={Boolean(busyAction)}
            onClick={() => void handleBuild()}
            className="inline-flex items-center gap-1.5 px-3 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold disabled:opacity-60 cursor-pointer"
          >
            {busyAction ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Hammer className="w-3.5 h-3.5" aria-hidden="true" />}
            <span>{busyAction || '多架构编译构建'}</span>
          </button>

          <button
            type="button"
            aria-pressed={showPyocdPanel}
            onClick={() => setShowPyocdPanel((v) => !v)}
            className={`inline-flex items-center gap-1.5 px-2.5 h-8 rounded-lg border font-medium cursor-pointer ${
              showPyocdPanel
                ? 'border-[var(--brand-primary)] bg-[var(--brand-soft)] text-[var(--brand-ink)]'
                : 'border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[var(--ink-primary)]'
            }`}
          >
            <Cpu className="w-3.5 h-3.5 text-emerald-500" aria-hidden="true" />
            pyOCD 烧录 / 调试
          </button>

          <button
            type="button"
            aria-pressed={showSim}
            onClick={() => setShowSim((v) => !v)}
            className="inline-flex items-center gap-1.5 px-2.5 h-8 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[var(--ink-primary)] font-medium cursor-pointer"
          >
            <Activity className="w-3.5 h-3.5 text-purple-500" aria-hidden="true" />
            状态机波形仿真
          </button>

          <button
            type="button"
            aria-pressed={showPioPanel}
            onClick={() => setShowPioPanel((v) => !v)}
            className="inline-flex items-center gap-1.5 px-2.5 h-8 rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[var(--ink-primary)] font-medium cursor-pointer"
          >
            <PackagePlus className="w-3.5 h-3.5 text-sky-500" aria-hidden="true" />
            PlatformIO 依赖库
          </button>

          <button
            type="button"
            onClick={() => void handleResetScaffold()}
            className="inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-[var(--border-hairline)] hover:bg-[var(--surface-subtle)] text-[var(--ink-secondary)] font-medium cursor-pointer"
          >
            <RotateCcw className="w-3.5 h-3.5" aria-hidden="true" />
            补全/重置骨架
          </button>

          <button
            type="button"
            onClick={() => void handleOpenVsCode()}
            className="inline-flex items-center gap-1 px-2.5 h-8 rounded-lg border border-[var(--border-hairline)] hover:bg-[var(--surface-subtle)] text-[var(--ink-secondary)] font-medium cursor-pointer"
          >
            <ExternalLink className="w-3.5 h-3.5" aria-hidden="true" />
            VS Code
          </button>
        </div>
      </div>

      {/* Pin Driver Coverage Strip (Cross-Probing Hub!) */}
      {cov && cov.items && cov.items.length > 0 && (
        <div className="shrink-0 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-semibold text-[var(--ink-primary)] mr-1">
              引脚驱动覆盖率 {covBound}/{covTotal} ({Math.round(cov.coverage_pct)}%)
            </span>
            {cov.items.map((item) => {
              const isCovered = Boolean(item.covered ?? item.bound);
              const macroName = item.macro || item.macro_index || item.macro_prefix || '';
              return (
                <button
                  key={`${item.pin}-${item.net_name}`}
                  type="button"
                  onClick={() => triggerCrossProbe({ pin: item.pin, net: item.net_name, macro: macroName, source: 'firmware' })}
                  title="点击定位引脚宏并联动高亮 PCB"
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-mono-code text-[11px] border cursor-pointer transition ${
                    isCovered
                      ? 'border-emerald-300 dark:border-emerald-800 bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)]'
                      : 'border-amber-300 dark:border-amber-800 bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)]'
                  }`}
                >
                  {isCovered ? (
                    <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
                  ) : (
                    <AlertTriangle className="w-3 h-3" aria-hidden="true" />
                  )}
                  <span>{item.pin}:{item.net_name}</span>
                </button>
              );
            })}
          </div>

          {covUnbound > 0 && (
            <button
              type="button"
              onClick={() => {
                setCopilotDraft(
                  `当前工程尚有 ${covUnbound} 个硬件引脚未编写外设驱动代码，请根据 bsp_pinout.h 自动补全 100% 引脚驱动并验证编译通过。`,
                );
                setCopilotOpen(true);
              }}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold cursor-pointer shrink-0"
            >
              <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
              AI 一键补全缺失驱动
            </button>
          )}
        </div>
      )}

      {/* Optional PlatformIO Library Manager */}
      {showPioPanel && (
        <div className="shrink-0 rounded-xl border border-[var(--brand-primary)]/40 bg-[var(--surface-panel)] p-3.5 space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-[var(--ink-primary)]">
              PlatformIO 多架构工程与第三方外设库管理
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={Boolean(busyAction)}
                onClick={() => void handlePioGenerate()}
                className="px-2.5 h-7 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] hover:bg-[var(--surface-subtle)] font-medium cursor-pointer"
              >
                生成/刷新 platformio.ini
              </button>
              <button
                type="button"
                onClick={() => setShowPioPanel(false)}
                className="text-[var(--ink-muted)] hover:text-[var(--ink-primary)] cursor-pointer"
              >
                收起
              </button>
            </div>
          </div>
          <div className="flex flex-wrap sm:flex-nowrap items-center gap-2">
            <input
              value={pioLibInput}
              onChange={(e) => setPioLibInput(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && void handlePioInstallLib()}
              placeholder="输入 PlatformIO 库名（如 adafruit/Adafruit SSD1306 或 bblanchon/ArduinoJson）..."
              className="flex-1 h-8 px-3 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-canvas)] font-mono-code text-xs"
            />
            <button
              type="button"
              disabled={Boolean(busyAction)}
              onClick={() => void handlePioInstallLib()}
              className="px-3.5 h-8 rounded-lg bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] text-white font-semibold whitespace-nowrap disabled:opacity-60 cursor-pointer"
            >
              安装依赖库
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            <span className="text-[var(--ink-muted)]">常用驱动快捷安装：</span>
            {['adafruit/Adafruit SSD1306', 'adafruit/Adafruit SHT31 Library', 'bblanchon/ArduinoJson', 'knolleary/PubSubClient'].map((lib) => (
              <button
                key={lib}
                type="button"
                disabled={Boolean(busyAction)}
                onClick={() => void handlePioInstallLib(lib)}
                className="px-2 py-0.5 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-canvas)] hover:border-[var(--brand-primary)] font-mono-code text-[var(--ink-secondary)] cursor-pointer"
              >
                + {lib}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Optional Cross-Platform pyOCD Flash & Live SWD Debug Panel */}
      {showPyocdPanel && (
        <PyocdDebugPanel
          projectDir={activeProjectDir}
          onClose={() => setShowPyocdPanel(false)}
        />
      )}

      {/* Optional Logic Analyzer / Simulator */}
      {showSim && (
        <FirmwareSimulatorPanel
          projectDir={activeProjectDir}
          onHighlightPin={(pin, net) => triggerCrossProbe({ pin, net, source: 'firmware' })}
        />
      )}

      {/* Split File Explorer + Code Editor */}
      <div className="flex-1 min-h-[380px] grid grid-cols-1 lg:grid-cols-12 gap-3">
        {/* File List */}
        <div className="lg:col-span-3 rounded-xl border border-[var(--border-hairline)] bg-[var(--surface-panel)] overflow-hidden flex flex-col">
          <div className="px-3 py-2 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 flex items-center justify-between gap-2">
            <span className="font-semibold text-[var(--ink-primary)]">固件工程文件 ({files.length})</span>
            <button
              type="button"
              title="新建 .c / .h 源码文件"
              onClick={() => void handleCreateSourceFile()}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-panel)] hover:border-[var(--brand-primary)] text-[11px] text-[var(--ink-secondary)] hover:text-[var(--brand-ink)] cursor-pointer"
            >
              <FilePlus2 className="w-3.5 h-3.5" aria-hidden="true" />
              新建
            </button>
          </div>
          <div className="flex-1 overflow-y-auto p-1.5 space-y-0.5">
            {files.length === 0 ? (
              <div className="p-4 text-center text-[var(--ink-muted)] space-y-2">
                <div>当前工程尚无 C99 固件源码</div>
                <button
                  type="button"
                  onClick={() => void handleResetScaffold()}
                  className="px-3 py-1 rounded-lg bg-[var(--brand-primary)] text-white font-semibold cursor-pointer"
                >
                  立即生成完整 C99 工程
                </button>
              </div>
            ) : (
              files.map((f) => {
                const fileKey = getFileKey(f);
                const active = selectedFile === fileKey;
                const sizeLabel = formatFileSize(f);
                return (
                  <div
                    key={fileKey}
                    className={`group w-full rounded-lg flex items-center justify-between gap-1 px-2 py-1 font-mono-code text-[11px] transition ${
                      active
                        ? 'bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold'
                        : 'text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)]'
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => setSelectedFile(fileKey)}
                      className="flex-1 min-w-0 text-left flex items-center justify-between gap-2 py-0.5 cursor-pointer"
                    >
                      <span className="flex items-center gap-1.5 truncate">
                        <FileCode2 className="w-3.5 h-3.5 shrink-0 opacity-75" aria-hidden="true" />
                        <span className="truncate">{f.rel_path || f.name}</span>
                      </span>
                      {sizeLabel && (
                        <span className="text-[10px] opacity-65 shrink-0">{sizeLabel}</span>
                      )}
                    </button>
                    <button
                      type="button"
                      title="删除此文件"
                      onClick={() => void handleDeleteSourceFile(f)}
                      className="opacity-0 group-hover:opacity-100 p-1 rounded hover:bg-rose-500/15 text-rose-500 transition cursor-pointer shrink-0"
                    >
                      <Trash2 className="w-3 h-3" aria-hidden="true" />
                    </button>
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* Code Editor */}
        <div className="lg:col-span-9 rounded-xl border border-[var(--border-hairline)] overflow-hidden flex flex-col bg-[var(--surface-panel)]">
          <div className="px-3.5 py-2 border-b border-[var(--border-hairline)] bg-[var(--surface-subtle)]/40 flex items-center justify-between gap-2">
            <div className="font-mono-code text-[11px] text-[var(--ink-primary)] truncate">
              {selectedFileObj?.rel_path || (selectedFile ? selectedFile.split('/firmware/').pop() : '未选择文件')}
              {dirty && <span className="ml-2 text-amber-500 font-semibold">● 未保存</span>}
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              <button
                type="button"
                disabled={!selectedFile || Boolean(busyAction)}
                onClick={() => void handleSave(false)}
                className="inline-flex items-center gap-1 px-2.5 h-7 rounded-md border border-[var(--border-strong)] bg-[var(--surface-panel)] hover:bg-[var(--surface-subtle)] font-medium cursor-pointer"
              >
                <Save className="w-3.5 h-3.5" aria-hidden="true" /> 保存
              </button>
              <button
                type="button"
                disabled={!selectedFile || Boolean(busyAction)}
                onClick={() => void handleSave(true)}
                className="inline-flex items-center gap-1 px-2.5 h-7 rounded-md bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer"
              >
                <Play className="w-3 h-3 fill-current" aria-hidden="true" /> 保存并编译
              </button>
            </div>
          </div>

          <div className="flex-1 min-h-[300px] code-surface-dark flex overflow-hidden relative">
            {loadingFile ? (
              <div className="flex-1 flex items-center justify-center text-slate-400">正在读取源码...</div>
            ) : (
              <>
                <div
                  aria-hidden="true"
                  className="py-3 px-2.5 text-right select-none text-[11px] font-mono-code text-slate-500 border-r border-slate-800 bg-[#090e1a] overflow-hidden leading-5"
                >
                  {Array.from({ length: Math.min(lineCount, 600) }, (_, i) => (
                    <div key={i}>{i + 1}</div>
                  ))}
                </div>
                <textarea
                  ref={textareaRef}
                  value={code}
                  spellCheck={false}
                  onChange={(e) => {
                    setCode(e.target.value);
                    setDirty(true);
                  }}
                  onKeyDown={(e) => {
                    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
                      e.preventDefault();
                      void handleSave(false);
                    }
                  }}
                  className="flex-1 p-3 bg-transparent text-slate-100 font-mono-code text-xs leading-5 resize-none focus:outline-none overflow-auto"
                />
              </>
            )}
          </div>

          {/* Structured Compiler & Linker Diagnostics Panel */}
          {buildDiagnostics && (
            <div className="border-t border-[var(--border-hairline)] bg-[var(--surface-panel)] px-3.5 py-2.5 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2 text-[11px]">
                  <span className="font-semibold text-[var(--ink-primary)]">结构化编译诊断</span>
                  {buildDiagnostics.error_count === 0 && buildDiagnostics.warning_count === 0 ? (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-[var(--status-ok-bg)] text-[var(--status-ok-ink)] font-semibold">
                      <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
                      0 Error · 0 Warning
                    </span>
                  ) : (
                    <>
                      {buildDiagnostics.error_count > 0 && (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-[var(--status-err-bg)] text-[var(--status-err-ink)] font-semibold">
                          <AlertCircle className="w-3 h-3" aria-hidden="true" />
                          {buildDiagnostics.error_count} Error
                        </span>
                      )}
                      {buildDiagnostics.warning_count > 0 && (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-[var(--status-warn-bg)] text-[var(--status-warn-ink)] font-semibold">
                          <AlertTriangle className="w-3 h-3" aria-hidden="true" />
                          {buildDiagnostics.warning_count} Warning
                        </span>
                      )}
                    </>
                  )}
                  <span className="text-[var(--ink-muted)]">{buildDiagnostics.summary}</span>
                </div>

                <div className="flex items-center gap-1.5">
                  {(buildDiagnostics.error_count > 0 || buildDiagnostics.warning_count > 0) && (
                    <button
                      type="button"
                      onClick={handleAskVirgilFixDiagnostics}
                      className="inline-flex items-center gap-1 px-2.5 h-7 rounded-md bg-[var(--brand-soft)] text-[var(--brand-ink)] font-semibold text-[11px] cursor-pointer"
                    >
                      <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
                      让维吉尔自动修复编译报错
                    </button>
                  )}
                  {buildLog && (
                    <button
                      type="button"
                      onClick={() => setShowRawBuildLog((v) => !v)}
                      className="inline-flex items-center gap-1 px-2 h-7 rounded-md border border-[var(--border-hairline)] text-[11px] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer"
                    >
                      <Terminal className="w-3 h-3" aria-hidden="true" />
                      {showRawBuildLog ? '隐藏原始日志' : '展开原始日志'}
                    </button>
                  )}
                </div>
              </div>

              {(buildDiagnostics.errors.length > 0 || buildDiagnostics.warnings.length > 0) && (
                <div className="max-h-44 overflow-y-auto space-y-1.5 pr-0.5">
                  {[...buildDiagnostics.errors, ...buildDiagnostics.warnings].slice(0, 30).map((item, idx) => {
                    const isErr = item.severity === 'error';
                    const locLabel = item.file
                      ? `${item.firmware_rel_path || item.file}${item.line ? `:${item.line}` : ''}${item.column ? `:${item.column}` : ''}`
                      : '<linker>';
                    return (
                      <div
                        key={`${item.code}-${locLabel}-${idx}`}
                        className={`rounded-lg border px-2.5 py-1.5 text-[11px] space-y-1 ${
                          isErr
                            ? 'border-rose-500/35 bg-[var(--status-err-bg)]/40'
                            : 'border-amber-500/35 bg-[var(--status-warn-bg)]/35'
                        }`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                            <span
                              className={`px-1.5 py-0.5 rounded font-mono-code text-[10px] font-bold uppercase ${
                                isErr
                                  ? 'bg-rose-500/20 text-[var(--status-err-ink)]'
                                  : 'bg-amber-500/20 text-[var(--status-warn-ink)]'
                              }`}
                            >
                              {item.severity}
                            </span>
                            <span className="font-mono-code text-[10px] text-[var(--ink-muted)]">{item.code}</span>
                            {item.file ? (
                              <button
                                type="button"
                                onClick={() => handleJumpToDiagnostic(item)}
                                title="点击跳转到对应源文件行号"
                                className="font-mono-code text-[11px] text-[var(--brand-ink)] hover:underline cursor-pointer truncate"
                              >
                                {locLabel}
                              </button>
                            ) : (
                              <span className="font-mono-code text-[11px] text-[var(--ink-muted)]">{locLabel}</span>
                            )}
                          </div>
                        </div>
                        <div className="font-mono-code text-[var(--ink-primary)] break-all">{item.message}</div>
                        {item.suggested_fix && (
                          <div className="text-[var(--ink-secondary)]">💡 {item.suggested_fix}</div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          {buildLog && (!buildDiagnostics || showRawBuildLog) && (
            <div className="border-t border-slate-800 bg-[#070b14] text-slate-300 px-3.5 py-2 max-h-32 overflow-y-auto font-mono-code text-[11px] whitespace-pre-wrap">
              {buildLog}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
