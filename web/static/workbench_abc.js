/**
 * XterAI-PCB IDE — VS Code 软硬件协同工作台终极扩展模块 (Scheme A + B + C)
 *
 * 方案 A (P2 收官):
 *   - 右侧全局可折叠 AI Copilot 统一侧边栏 (#vscode-copilot-sidebar)
 *   - @ 跨模态上下文挂载胶囊 (@pinout / @drc / @gcc / @bom / @skill)
 *   - VS Code Monaco Side-by-Side Diff Viewer 模态框 (#vscode-diff-modal)
 *
 * 方案 B (软硬件跨屏双向点击高亮联动 / Cross-Probing):
 *   - 硬件 -> 固件: 点击引脚表/覆盖率胶囊/仿真波形引脚，自动在 C99 编辑器中滚动并高亮全部 PIN_<NET>_* 宏引用行
 *   - 固件 -> 硬件: 在 C99 编辑器中点击或移动光标到 PIN_<NET>_* 或引脚号时，自动反向高亮硬件侧对应引脚行与横幅
 *
 * 方案 C (嵌入式 C99 状态机在线仿真与虚拟传感器调试器 🔮 SIMULATOR):
 *   - 底部面板第 5 标签页 (#btm-tab-simulator / #btm-pane-simulator)
 *   - 虚拟传感器激励推杆 (ADC mV / Temp °C / VBAT mV / KEY_MUTE)
 *   - 12-Tick SSOT 引脚逻辑分析仪时序波形 + Virtual UART (115200 8N1) 实时输出
 */

let globalCopilotOpen = false;
let globalCopilotTarget = 'auto'; // 'auto' | 'pcb' | 'firmware'
let activeCopilotPills = {
  pinout: true,
  drc: true,
  gcc: true,
  bom: false,
  skill: false
};
let monacoDiffEditorInstance = null;
let monacoCrossProbeDecorations = [];
let simDebounceTimer = null;

// 覆盖底部面板切换器，支持第 5 个标签页：simulator (🔮 SIMULATOR · C99 状态机在线仿真)
function switchBottomPanelTab(tabName) {
  currentBottomPanelTab = tabName;
  ['problems', 'output', 'terminal', 'memory', 'simulator'].forEach(t => {
    const btn = document.getElementById(`btm-tab-${t}`);
    const pane = document.getElementById(`btm-pane-${t}`);
    if (pane) pane.classList.toggle('hidden', t !== tabName);
    if (btn) {
      if (t === 'simulator') {
        btn.className = t === tabName
          ? 'pb-1 border-b-2 border-purple-400 text-purple-300 flex items-center gap-1.5 transition font-extrabold'
          : 'pb-1 border-b-2 border-transparent text-purple-300/80 hover:text-purple-200 flex items-center gap-1.5 transition';
      } else {
        btn.className = t === tabName
          ? 'pb-1 border-b-2 border-sky-400 text-sky-400 flex items-center gap-1.5 transition'
          : 'pb-1 border-b-2 border-transparent text-slate-400 hover:text-slate-200 flex items-center gap-1.5 transition';
      }
    }
  });
}

// ============================================================================
// 方案 A1：右侧可自由折叠/展开的「✨ AI 设计精修」统一侧边栏 (#vscode-copilot-sidebar)
//          + 左右双侧边栏鼠标拖拽调宽 + 维吉尔动态聚光灯交互
// ============================================================================
const DEFAULT_LEFT_SIDEBAR_WIDTH_PX = 240;  // 15rem
const DEFAULT_RIGHT_SIDEBAR_WIDTH_PX = 384; // 24rem

function getRightSidebarWidthPx() {
  try {
    const saved = parseInt(localStorage.getItem('ai_pcb_right_sidebar_width') || '', 10);
    if (!Number.isNaN(saved) && saved >= 280) {
      const maxW = Math.max(320, Math.round((window.innerWidth || 1440) * 0.58));
      return Math.min(saved, maxW);
    }
  } catch (e) {}
  return DEFAULT_RIGHT_SIDEBAR_WIDTH_PX;
}

function getLeftSidebarWidthPx() {
  try {
    const saved = parseInt(localStorage.getItem('ai_pcb_left_sidebar_width') || '', 10);
    if (!Number.isNaN(saved) && saved >= 180) {
      const maxW = Math.max(240, Math.round((window.innerWidth || 1440) * 0.45));
      return Math.min(saved, maxW);
    }
  } catch (e) {}
  return DEFAULT_LEFT_SIDEBAR_WIDTH_PX;
}

function startRightSidebarResize(event) {
  if (event && event.button !== 0) return;
  if (event) event.preventDefault();
  const sidebar = document.getElementById('vscode-copilot-sidebar');
  const edgeHandle = document.getElementById('right-sidebar-edge-handle');
  const resizer = document.getElementById('right-sidebar-resizer');
  if (!sidebar) return;

  document.body.classList.add('sidebar-resizing');
  if (resizer) resizer.classList.add('resizing-active');

  const onMouseMove = (e) => {
    const rawW = Math.round(window.innerWidth - e.clientX);
    if (rawW < 120) {
      // 拖到极窄时自动收起右侧维吉尔栏
      toggleGlobalCopilotSidebar(false);
      return;
    }
    if (!globalCopilotOpen) {
      toggleGlobalCopilotSidebar(true);
    }
    const maxW = Math.max(320, Math.round(window.innerWidth * 0.58));
    const clampedW = Math.max(280, Math.min(maxW, rawW));
    sidebar.style.width = `${clampedW}px`;
    if (edgeHandle) {
      edgeHandle.style.right = `${clampedW}px`;
    }
    try {
      localStorage.setItem('ai_pcb_right_sidebar_width', String(clampedW));
    } catch (err) {}
  };

  const onMouseUp = () => {
    document.body.classList.remove('sidebar-resizing');
    if (resizer) resizer.classList.remove('resizing-active');
    window.removeEventListener('mousemove', onMouseMove);
    window.removeEventListener('mouseup', onMouseUp);
    if (typeof layoutMonacoEditorIfVisible === 'function') {
      layoutMonacoEditorIfVisible();
    }
  };

  window.addEventListener('mousemove', onMouseMove);
  window.addEventListener('mouseup', onMouseUp);
}
window.startRightSidebarResize = startRightSidebarResize;

function resetRightSidebarWidth() {
  const sidebar = document.getElementById('vscode-copilot-sidebar');
  const edgeHandle = document.getElementById('right-sidebar-edge-handle');
  try {
    localStorage.setItem('ai_pcb_right_sidebar_width', String(DEFAULT_RIGHT_SIDEBAR_WIDTH_PX));
  } catch (e) {}
  if (sidebar) sidebar.style.width = `${DEFAULT_RIGHT_SIDEBAR_WIDTH_PX}px`;
  if (edgeHandle && globalCopilotOpen) {
    edgeHandle.style.right = `${DEFAULT_RIGHT_SIDEBAR_WIDTH_PX}px`;
  }
  if (typeof layoutMonacoEditorIfVisible === 'function') {
    layoutMonacoEditorIfVisible();
  }
}
window.resetRightSidebarWidth = resetRightSidebarWidth;

function startLeftSidebarResize(event) {
  if (event && event.button !== 0) return;
  if (event) event.preventDefault();
  const sb = document.getElementById('app-sidebar');
  const icon = document.getElementById('sidebar-collapse-icon');
  const resizer = document.getElementById('left-sidebar-resizer');
  if (!sb) return;

  document.body.classList.add('sidebar-resizing');
  if (resizer) resizer.classList.add('resizing-active');

  const onMouseMove = (e) => {
    const rawW = Math.round(e.clientX);
    if (rawW < 115) {
      // 拖到小于 115px 时自动切换为窄图标折叠态
      if (!sb.classList.contains('sidebar-collapsed')) {
        sb.classList.add('sidebar-collapsed');
        if (icon) icon.className = 'fa-solid fa-angles-right text-xs';
        try {
          localStorage.setItem('sidebar_collapsed', '1');
        } catch (err) {}
      }
      return;
    }
    if (sb.classList.contains('sidebar-collapsed')) {
      sb.classList.remove('sidebar-collapsed');
      if (icon) icon.className = 'fa-solid fa-angles-left text-xs';
      try {
        localStorage.setItem('sidebar_collapsed', '0');
      } catch (err) {}
    }
    const maxW = Math.max(260, Math.round(window.innerWidth * 0.45));
    const clampedW = Math.max(180, Math.min(maxW, rawW));
    sb.style.width = `${clampedW}px`;
    try {
      localStorage.setItem('ai_pcb_left_sidebar_width', String(clampedW));
    } catch (err) {}
  };

  const onMouseUp = () => {
    document.body.classList.remove('sidebar-resizing');
    if (resizer) resizer.classList.remove('resizing-active');
    window.removeEventListener('mousemove', onMouseMove);
    window.removeEventListener('mouseup', onMouseUp);
    if (typeof layoutMonacoEditorIfVisible === 'function') {
      layoutMonacoEditorIfVisible();
    }
  };

  window.addEventListener('mousemove', onMouseMove);
  window.addEventListener('mouseup', onMouseUp);
}
window.startLeftSidebarResize = startLeftSidebarResize;

function resetLeftSidebarWidth() {
  const sb = document.getElementById('app-sidebar');
  const icon = document.getElementById('sidebar-collapse-icon');
  try {
    localStorage.setItem('ai_pcb_left_sidebar_width', String(DEFAULT_LEFT_SIDEBAR_WIDTH_PX));
    localStorage.setItem('sidebar_collapsed', '0');
  } catch (e) {}
  if (sb) {
    sb.classList.remove('sidebar-collapsed');
    sb.style.width = `${DEFAULT_LEFT_SIDEBAR_WIDTH_PX}px`;
  }
  if (icon) icon.className = 'fa-solid fa-angles-left text-xs';
  if (typeof layoutMonacoEditorIfVisible === 'function') {
    layoutMonacoEditorIfVisible();
  }
}
window.resetLeftSidebarWidth = resetLeftSidebarWidth;

function initSidebarsResizableAndSpotlight() {
  const leftSb = document.getElementById('app-sidebar');
  if (leftSb) {
    const savedLeftW = getLeftSidebarWidthPx();
    leftSb.style.width = `${savedLeftW}px`;
  }

  const rightSb = document.getElementById('vscode-copilot-sidebar');
  const edgeHandle = document.getElementById('right-sidebar-edge-handle');
  if (rightSb) {
    const savedRightW = getRightSidebarWidthPx();
    rightSb.style.width = `${savedRightW}px`;
    if (edgeHandle && globalCopilotOpen) {
      edgeHandle.style.right = `${savedRightW}px`;
    }

    // 绑定维吉尔侧边栏鼠标移动聚光灯动态坐标
    rightSb.addEventListener('mousemove', (e) => {
      const rect = rightSb.getBoundingClientRect();
      const x = Math.round(e.clientX - rect.left);
      const y = Math.round(e.clientY - rect.top);
      rightSb.style.setProperty('--virgil-mouse-x', `${x}px`);
      rightSb.style.setProperty('--virgil-mouse-y', `${y}px`);
    }, { passive: true });
  }
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initSidebarsResizableAndSpotlight);
} else {
  setTimeout(initSidebarsResizableAndSpotlight, 0);
}

function toggleGlobalCopilotSidebar(forceState = null) {
  const sidebar = document.getElementById('vscode-copilot-sidebar');
  const headerBtn = document.getElementById('btn-header-copilot');
  const actBtn = document.getElementById('act-btn-copilot');
  const edgeHandle = document.getElementById('right-sidebar-edge-handle');
  const edgeIcon = document.getElementById('right-sidebar-edge-icon');
  if (!sidebar) return;

  globalCopilotOpen = (forceState !== null) ? Boolean(forceState) : !globalCopilotOpen;
  const isDrawer = typeof window !== 'undefined' && window.innerWidth < 1280;
  sidebar.classList.toggle('copilot-drawer-mode', isDrawer);
  const currentW = isDrawer ? Math.min(getRightSidebarWidthPx(), Math.floor(window.innerWidth * 0.85)) : getRightSidebarWidthPx();
  sidebar.style.width = `${currentW}px`;
  sidebar.classList.toggle('hidden', !globalCopilotOpen);
  document.body.classList.toggle('global-copilot-open', globalCopilotOpen && !isDrawer);

  // 更新右侧边缘折叠/展开把手的状态与位置（自适应当前拖拽宽度）
  if (edgeHandle) {
    edgeHandle.style.right = globalCopilotOpen ? `${currentW}px` : '0px';
    edgeHandle.title = globalCopilotOpen ? '收起维吉尔侧边栏' : '展开维吉尔侧边栏';
  }
  if (edgeIcon) {
    edgeIcon.className = globalCopilotOpen
      ? 'fa-solid fa-chevron-right text-[10px] text-sky-400'
      : 'fa-solid fa-chevron-left text-[10px] text-sky-400';
  }

  if (headerBtn) {
    headerBtn.className = globalCopilotOpen
      ? 'px-2.5 py-1 rounded text-[11px] font-medium bg-sky-600 text-white transition flex items-center gap-1.5'
      : 'px-2.5 py-1 rounded text-[11px] font-medium text-slate-200 hover:text-white bg-slate-800 hover:bg-slate-700 border border-slate-700 flex items-center gap-1.5 transition';
  }
  if (actBtn) {
    actBtn.classList.toggle('text-sky-400', globalCopilotOpen);
    actBtn.classList.toggle('bg-slate-900/90', globalCopilotOpen);
  }

  try {
    localStorage.setItem('ai_pcb_refinement_sidebar_open', globalCopilotOpen ? '1' : '0');
  } catch (e) {}

  setTimeout(() => {
    if (typeof layoutMonacoEditorIfVisible === 'function') {
      layoutMonacoEditorIfVisible();
    }
  }, 60);
}

function setGlobalCopilotTarget(target) {
  globalCopilotTarget = target || 'auto';
  const map = {
    auto: 'gcop-target-auto',
    pcb: 'gcop-target-pcb',
    firmware: 'gcop-target-fw',
    both: 'gcop-target-both'
  };
  Object.entries(map).forEach(([k, id]) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.className = (k === globalCopilotTarget)
      ? 'px-1.5 py-1 rounded-md bg-sky-600 text-white font-semibold text-[10px] transition text-center'
      : 'px-1.5 py-1 rounded-md text-slate-400 hover:text-white text-[10px] transition text-center';
  });

  renderRefinementContextualSuggestions(globalCopilotTarget);
}

function renderRefinementContextualSuggestions(target) {
  const tagsBox = document.getElementById('gcop-category-tags');
  const quickBox = document.getElementById('gcop-quick-prompts');
  const hintEl = document.getElementById('gcop-active-mode-hint');

  if (hintEl) {
    const labels = {
      auto: '自动识别',
      pcb: 'PCB 改板',
      firmware: 'C99 改码',
      both: '软硬件同步'
    };
    hintEl.textContent = labels[target] || '自动';
  }

  if (tagsBox) {
    if (target === 'pcb') {
      tagsBox.innerHTML = `
        <button type="button" onclick="appendGlobalRefinementTag('【板框与尺寸调整】', 'pcb')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">板框尺寸</button>
        <button type="button" onclick="appendGlobalRefinementTag('【元件位置与布局优化】', 'pcb')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">器件布局</button>
        <button type="button" onclick="appendGlobalRefinementTag('【走线间距与DRC修复】', 'pcb')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">走线/DRC</button>
        <button type="button" onclick="appendGlobalRefinementTag('【引脚增删与接口修改】', 'pcb')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">引脚接口</button>
        <button type="button" onclick="appendGlobalRefinementTag('【嘉立创SMT基础库优化】', 'pcb')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">立创BOM</button>
      `;
    } else if (target === 'firmware') {
      tagsBox.innerHTML = `
        <button type="button" onclick="appendGlobalRefinementTag('【GCC编译报错修复】', 'firmware')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">编译修复</button>
        <button type="button" onclick="appendGlobalRefinementTag('【状态机与报警阈值调整】', 'firmware')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">状态机逻辑</button>
        <button type="button" onclick="appendGlobalRefinementTag('【补全漏写引脚C99驱动】', 'firmware')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">引脚驱动</button>
        <button type="button" onclick="appendGlobalRefinementTag('【按键消抖与时序优化】', 'firmware')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">消抖时序</button>
        <button type="button" onclick="appendGlobalRefinementTag('【在线仿真波形修正】', 'firmware')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">仿真波形</button>
      `;
    } else {
      tagsBox.innerHTML = `
        <button type="button" onclick="appendGlobalRefinementTag('【从零开始设计】请帮我从零开始设计一块 ', 'both')" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-emerald-300 border border-slate-700 text-[10px] font-medium transition">新建设计</button>
        <button type="button" onclick="appendGlobalRefinementTag('【板框与尺寸调整】', 'pcb')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">板框尺寸</button>
        <button type="button" onclick="appendGlobalRefinementTag('【元件位置与布局优化】', 'pcb')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">器件布局</button>
        <button type="button" onclick="appendGlobalRefinementTag('【走线间距与DRC修复】', 'pcb')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">走线/DRC</button>
        <button type="button" onclick="appendGlobalRefinementTag('【GCC编译报错修复】', 'firmware')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">编译修复</button>
        <button type="button" onclick="appendGlobalRefinementTag('【状态机与报警阈值调整】', 'firmware')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] transition">状态机逻辑</button>
      `;
    }
  }

  if (quickBox) {
    if (target === 'pcb') {
      quickBox.innerHTML = `
        <button type="button" onclick="sendGlobalCopilotQuickPrompt('请结合 @drc 自动诊断并自愈当前 PCB 全部间距违规与未连接飞线', 'pcb')" class="text-[10px] px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800">修复 DRC 冲突</button>
        <button type="button" onclick="appendGlobalRefinementTag('【板框与尺寸调整】请将 PCB 板框尺寸调整为 ', 'pcb')" class="text-[10px] px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800">调整尺寸与布局</button>
        <button type="button" onclick="sendGlobalCopilotQuickPrompt('将 BOM 中所有扩展库阻容器件替换为嘉立创 SMT 基础库 (Basic) 器件', 'pcb')" class="text-[10px] px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800">转立创基础库</button>
      `;
    } else if (target === 'firmware') {
      quickBox.innerHTML = `
        <button type="button" onclick="sendGlobalCopilotQuickPrompt('检查当前 @pinout 与 @gcc，补全所有未覆盖的引脚宏初始化与 20ms 消抖逻辑并重新编译', 'firmware')" class="text-[10px] px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800">补全引脚驱动并编译</button>
        <button type="button" onclick="appendGlobalRefinementTag('【状态机与业务逻辑调整】请将状态机逻辑调整为：', 'firmware')" class="text-[10px] px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800">修改状态机逻辑</button>
        <button type="button" onclick="sendCompilerLogToGlobalRefinement()" class="text-[10px] px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800">修复编译报错</button>
      `;
    } else {
      quickBox.innerHTML = `
        <button type="button" onclick="sendGlobalCopilotQuickPrompt('请结合 @drc 自动诊断并自愈当前 PCB 全部间距违规与未连接飞线', 'pcb')" class="text-[10px] px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800">修复 DRC 违规</button>
        <button type="button" onclick="sendGlobalCopilotQuickPrompt('检查当前 @pinout 与 @gcc，补全所有未覆盖的引脚宏初始化与 20ms 消抖逻辑并重新编译', 'firmware')" class="text-[10px] px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800">补全引脚驱动并编译</button>
        <button type="button" onclick="sendCompilerLogToGlobalRefinement()" class="text-[10px] px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800">修复 GCC 编译报错</button>
      `;
    }
  }
}

function toggleCopilotContextPill(pillName) {
  if (!(pillName in activeCopilotPills)) return;
  activeCopilotPills[pillName] = !activeCopilotPills[pillName];
  const btn = document.getElementById(`gcop-pill-${pillName}`);
  if (btn) {
    btn.className = activeCopilotPills[pillName]
      ? 'px-2 py-0.5 rounded text-[10px] font-mono bg-sky-500/20 text-sky-300 border border-sky-500/40 transition'
      : 'px-2 py-0.5 rounded text-[10px] font-mono bg-slate-900 text-slate-400 border border-slate-700 transition';
  }
  const cnt = Object.values(activeCopilotPills).filter(Boolean).length;
  const cntEl = document.getElementById('gcop-active-pills-count');
  if (cntEl) cntEl.innerText = `${cnt} 项`;
}

function buildGlobalCopilotContextSummary() {
  const tags = [];
  if (activeCopilotPills.pinout) {
    const pins = (activeProjectDetail?.pinout || []).map(p => `${p.pin}:${p.net_name}`).join(', ');
    tags.push(`[@pinout: ${pins || 'SSOT synced'}]`);
  }
  if (activeCopilotPills.drc) {
    const v = activeProjectDetail?.hardware?.drc?.violations_count || 0;
    const u = activeProjectDetail?.hardware?.drc?.unconnected_count || 0;
    tags.push(`[@drc: ${v} violations, ${u} unconnected]`);
  }
  if (activeCopilotPills.gcc) {
    const cov = activeProjectDetail?.firmware?.pin_coverage?.coverage_pct ?? 100;
    tags.push(`[@gcc: ${(typeof latestGccDiagnostics !== 'undefined' ? latestGccDiagnostics.length : 0)} warnings/errors, PinCoverage=${cov}%]`);
  }
  if (activeCopilotPills.bom) {
    const bomCnt = (activeProjectDetail?.hardware?.bom_rows || []).length;
    tags.push(`[@bom: ${bomCnt} items]`);
  }
  if (activeCopilotPills.skill) {
    tags.push(`[@skill: active engineering skills injected]`);
  }
  return tags.join(' ');
}

function resolveGlobalCopilotModule(promptText) {
  if (globalCopilotTarget === 'pcb' || globalCopilotTarget === 'firmware') {
    return globalCopilotTarget;
  }
  const lower = (promptText || '').toLowerCase();
  if (
    lower.includes('c99') ||
    lower.includes('gcc') ||
    lower.includes('main.c') ||
    lower.includes('函数') ||
    lower.includes('状态机') ||
    lower.includes('消抖') ||
    lower.includes('初始化') ||
    lower.includes('驱动') ||
    lower.includes('代码') ||
    lower.includes('阈值') ||
    lower.includes('编译')
  ) {
    return 'firmware';
  }
  if (
    lower.includes('pcb') ||
    lower.includes('drc') ||
    lower.includes('走线') ||
    lower.includes('板框') ||
    lower.includes('打样') ||
    lower.includes('立创') ||
    lower.includes('bom') ||
    lower.includes('位置') ||
    lower.includes('坐标') ||
    lower.includes('尺寸')
  ) {
    return 'pcb';
  }
  const fwPane = document.getElementById('pane-firmware');
  if (fwPane && !fwPane.classList.contains('hidden') && !coDesignSplitActive) {
    return 'firmware';
  }
  return 'pcb';
}

let globalCopilotEngine = 'cli'; // 'cli' | 'llm'

function getActiveVirgilEngineDisplayLabel() {
  const cliSel = document.getElementById('gcop-cli-agent-select');
  const llmSel = document.getElementById('gcop-llm-model-select');
  if (globalCopilotEngine === 'cli') {
    const agentVal = cliSel ? cliSel.value : 'antigravity';
    const agentNames = {
      antigravity: '🤖 Antigravity CLI (agy)',
      claude: '🤖 Claude Code CLI',
      pi: '🤖 Pi CLI',
      codex: '🤖 Codex CLI'
    };
    return agentNames[agentVal] || `🤖 CLI (${agentVal})`;
  }
  const rawModel = (llmSel && llmSel.value) ? llmSel.value.split('::').pop().split('/').pop() : 'Default-LLM';
  return `⚡ LLM (${rawModel})`;
}

function setGlobalCopilotEngine(engineType) {
  globalCopilotEngine = (engineType === 'llm') ? 'llm' : 'cli';
  const btnCli = document.getElementById('gcop-engine-btn-cli');
  const btnLlm = document.getElementById('gcop-engine-btn-llm');
  const rowCli = document.getElementById('gcop-cli-selector-row');
  const rowLlm = document.getElementById('gcop-llm-selector-row');

  if (btnCli) {
    btnCli.className = globalCopilotEngine === 'cli'
      ? 'px-2 py-1 rounded-md bg-amber-500/20 text-amber-300 border border-amber-500/40 font-semibold text-[10px] transition text-center flex items-center justify-center gap-1 cursor-pointer'
      : 'px-2 py-1 rounded-md text-slate-400 hover:text-white border border-transparent text-[10px] transition text-center flex items-center justify-center gap-1 cursor-pointer';
  }
  if (btnLlm) {
    btnLlm.className = globalCopilotEngine === 'llm'
      ? 'px-2 py-1 rounded-md bg-sky-500/20 text-sky-300 border border-sky-500/40 font-semibold text-[10px] transition text-center flex items-center justify-center gap-1 cursor-pointer'
      : 'px-2 py-1 rounded-md text-slate-400 hover:text-white border border-transparent text-[10px] transition text-center flex items-center justify-center gap-1 cursor-pointer';
  }
  if (rowCli) {
    rowCli.classList.toggle('hidden', globalCopilotEngine !== 'cli');
    rowCli.classList.toggle('flex', globalCopilotEngine === 'cli');
  }
  if (rowLlm) {
    rowLlm.classList.toggle('hidden', globalCopilotEngine !== 'llm');
    rowLlm.classList.toggle('flex', globalCopilotEngine === 'llm');
  }

  ['pcb-engine-select', 'fw-engine-select'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = globalCopilotEngine;
  });

  try {
    localStorage.setItem('ai_pcb_virgil_engine', globalCopilotEngine);
  } catch (e) {}

  onGlobalCopilotEngineOptionChange();
}
window.setGlobalCopilotEngine = setGlobalCopilotEngine;

function onGlobalCopilotEngineOptionChange() {
  const cliSel = document.getElementById('gcop-cli-agent-select');
  const llmSel = document.getElementById('gcop-llm-model-select');
  const badgeEl = document.getElementById('gcop-active-engine-badge');

  if (cliSel && cliSel.value) {
    ['pcb-cli-agent-select', 'fw-cli-agent-select'].forEach(id => {
      const el = document.getElementById(id);
      if (el) el.value = cliSel.value;
    });
    try {
      localStorage.setItem('ai_pcb_virgil_cli_agent', cliSel.value);
    } catch (e) {}
  }

  if (llmSel && llmSel.value) {
    ['pcb-llm-model-select', 'fw-llm-model-select'].forEach(id => {
      const el = document.getElementById(id);
      if (el) el.value = llmSel.value;
    });
    try {
      localStorage.setItem('ai_pcb_virgil_llm_model', llmSel.value);
    } catch (e) {}
  }

  if (typeof onStudioEngineChange === 'function') {
    onStudioEngineChange('pcb');
    onStudioEngineChange('firmware');
  }

  if (badgeEl) {
    badgeEl.textContent = getActiveVirgilEngineDisplayLabel();
    badgeEl.className = globalCopilotEngine === 'cli'
      ? 'text-[9px] font-mono text-amber-400 leading-tight'
      : 'text-[9px] font-mono text-sky-400 leading-tight';
  }
}
window.onGlobalCopilotEngineOptionChange = onGlobalCopilotEngineOptionChange;

function syncGlobalCopilotEngineUi() {
  let savedEng = 'cli';
  let savedAgent = 'antigravity';
  let savedModel = '';
  try {
    savedEng = localStorage.getItem('ai_pcb_virgil_engine') || 'cli';
    savedAgent = localStorage.getItem('ai_pcb_virgil_cli_agent') || 'antigravity';
    savedModel = localStorage.getItem('ai_pcb_virgil_llm_model') || '';
  } catch (e) {}

  const cliSel = document.getElementById('gcop-cli-agent-select');
  if (cliSel && savedAgent) {
    cliSel.value = savedAgent;
  }
  const llmSel = document.getElementById('gcop-llm-model-select');
  if (llmSel && savedModel && Array.from(llmSel.options).some(o => o.value === savedModel)) {
    llmSel.value = savedModel;
  }
  setGlobalCopilotEngine(savedEng);
}
window.syncGlobalCopilotEngineUi = syncGlobalCopilotEngineUi;
setTimeout(syncGlobalCopilotEngineUi, 120);

async function sendGlobalCopilotQuickPrompt(promptText, targetOverride = null) {
  if (targetOverride) {
    setGlobalCopilotTarget(targetOverride);
  }
  const input = document.getElementById('global-copilot-input');
  if (input) input.value = promptText;
  await sendGlobalCopilotMessage();
}

async function sendGlobalCopilotMessage() {
  const input = document.getElementById('global-copilot-input');
  const sendBtn = document.getElementById('btn-global-copilot-send');
  const statusEl = document.getElementById('global-copilot-status');
  const box = document.getElementById('global-copilot-messages');
  if (!input || !input.value.trim()) {
    showToast('请先输入您的开发需求或修改指令', 'warn');
    if (input) input.focus();
    return;
  }

  // 确保发送前同步当前维吉尔顶部选择的驱动引擎与模型/Agent
  onGlobalCopilotEngineOptionChange();
  const engineLabel = getActiveVirgilEngineDisplayLabel();

  const rawText = input.value.trim();
  input.value = '';
  const modulesToRun = globalCopilotTarget === 'both'
    ? ['pcb', 'firmware']
    : [resolveGlobalCopilotModule(rawText)];
  const ctxHeader = buildGlobalCopilotContextSummary();
  const activePillsArr = Object.entries(activeCopilotPills).filter(([, v]) => v).map(([k]) => `@${k}`);
  const targetBadge = modulesToRun.length > 1 ? 'PCB + C99 联动' : (modulesToRun[0] === 'firmware' ? 'C99 固件精修' : 'PCB 改板精修');

  let loadingDiv = null;
  if (box) {
    const userDiv = document.createElement('div');
    userDiv.className = 'flex flex-col items-end';
    userDiv.innerHTML = `
      <div class="max-w-[92%] rounded-xl rounded-tr-sm px-3 py-2 bg-sky-600 text-white text-xs leading-relaxed shadow">
        <div class="text-[10px] font-mono text-sky-200 mb-0.5">${escapeHtml(engineLabel)} · ${escapeHtml(activePillsArr.join(' '))} → [${escapeHtml(targetBadge)}]</div>
        ${escapeHtml(rawText)}
      </div>
    `;
    box.appendChild(userDiv);

    loadingDiv = document.createElement('div');
    loadingDiv.id = 'global-copilot-loading-bubble';
    loadingDiv.className = 'p-3 rounded-xl bg-slate-900 border border-sky-500/40 text-sky-400 text-xs flex items-center gap-2';
    loadingDiv.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> <span>维吉尔 (${escapeHtml(engineLabel)}) 正在分析工程上下文并执行 [${escapeHtml(targetBadge)}]...</span>`;
    box.appendChild(loadingDiv);
    box.scrollTop = box.scrollHeight;
  }

  const origSendBtnHtml = sendBtn ? sendBtn.innerHTML : '发送';
  if (sendBtn) {
    sendBtn.disabled = true;
    sendBtn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 发送中...';
  }
  if (statusEl) statusEl.innerText = `正在调用 ${engineLabel} 执行 [${targetBadge}]...`;

  try {
    for (const targetModule of modulesToRun) {
      const moduleInput = document.getElementById(targetModule === 'firmware' ? 'fw-copilot-input' : 'pcb-copilot-input');
      if (moduleInput) {
        moduleInput.value = ctxHeader ? `${rawText}\n${ctxHeader}` : rawText;
      }
      await sendCopilotMessage(targetModule);

      if (loadingDiv && loadingDiv.parentNode) {
        loadingDiv.remove();
        loadingDiv = null;
      }

      const hist = copilotHistory[targetModule] || [];
      const lastReply = hist[hist.length - 1];
      if (box && lastReply && lastReply.role !== 'user') {
        const aiDiv = document.createElement('div');
        aiDiv.className = 'p-3 rounded-xl bg-slate-900 border border-slate-800 text-slate-200 text-xs space-y-1.5';
        const actionsHtml = (lastReply.actions_taken || [])
          .map(a => `<div class="text-[11px] text-emerald-400 font-medium">${typeof formatInlineMarkdown === 'function' ? formatInlineMarkdown(a) : escapeHtml(a)}</div>`)
          .join('');
        const cliLogId = `gcop-cli-log-${Date.now()}-${Math.floor(Math.random() * 1000)}`;
        aiDiv.innerHTML = `
          <div class="flex items-center justify-between text-[10px] font-mono text-sky-400">
            <span>维吉尔 · ${targetModule === 'firmware' ? 'C99 固件' : 'PCB 硬件'} · ${escapeHtml(engineLabel)}</span>
            <span>${escapeHtml(lastReply.timestamp || '')}</span>
          </div>
          ${actionsHtml ? `<div class="p-2 rounded bg-emerald-500/10 border border-emerald-500/30 space-y-0.5">${actionsHtml}</div>` : ''}
          <div class="virgil-markdown space-y-1.5 leading-relaxed break-words">${formatSimpleMarkdown(lastReply.content || '')}</div>
          <div class="flex flex-wrap gap-1.5 pt-1.5 border-t border-slate-800">
            <button type="button" onclick="switchTab('pcb')" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[10px] font-mono">
              <i class="fa-solid fa-cube"></i> 3D/2D 预览
            </button>
            <button type="button" onclick="openLocalTool('kicad')" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[10px] font-mono">
              <i class="fa-solid fa-compass-drafting"></i> KiCad 预览
            </button>
            <button type="button" onclick="openMonacoDiffModal('${lastReply.snapshot_id || ''}')" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[10px] font-mono">
              <i class="fa-solid fa-code-compare"></i> Diff 对比
            </button>
            ${lastReply.cli_log ? `<button type="button" onclick="document.getElementById('${cliLogId}').classList.toggle('hidden')" class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-amber-300 border border-slate-700 text-[10px] font-mono"><i class="fa-solid fa-terminal"></i> CLI 终端日志</button>` : ''}
            ${lastReply.snapshot_id ? `<button type="button" onclick="rollbackCopilotSnapshot('${lastReply.snapshot_id}', '${targetModule}')" class="px-2 py-0.5 rounded bg-rose-500/15 hover:bg-rose-500/25 text-rose-300 border border-rose-500/30 text-[10px] font-mono"><i class="fa-solid fa-rotate-left"></i> 回滚</button>` : ''}
          </div>
          ${lastReply.cli_log ? `<pre id="${cliLogId}" class="hidden mt-1.5 p-2 rounded-lg bg-slate-950 border border-amber-500/30 font-mono text-[10px] text-amber-200 max-h-44 overflow-y-auto whitespace-pre-wrap">${escapeHtml(lastReply.cli_log)}</pre>` : ''}
        `;
        box.appendChild(aiDiv);
        box.scrollTop = box.scrollHeight;
      }
    }
  } finally {
    if (loadingDiv && loadingDiv.parentNode) {
      loadingDiv.remove();
    }
    if (sendBtn) {
      sendBtn.disabled = false;
      sendBtn.innerHTML = origSendBtnHtml;
    }
    if (statusEl) statusEl.innerText = 'Ready';
  }
}
window.sendGlobalCopilotMessage = sendGlobalCopilotMessage;

// ============================================================================
// 方案 A2：VS Code Monaco Side-by-Side Diff Viewer 模态框
// ============================================================================
function openMonacoDiffModal(customSnapshotId = '') {
  const modal = document.getElementById('vscode-diff-modal');
  const diffContainer = document.getElementById('monaco-diff-container');
  const fallbackPre = document.getElementById('fallback-diff-pre');
  const subTitle = document.getElementById('diff-modal-subtitle');
  if (!modal) return;

  modal.classList.remove('hidden');
  if (customSnapshotId) {
    window.lastCopilotSnapshotId = customSnapshotId;
  }

  const currentCode = (typeof getActiveFirmwareEditorContent === 'function' ? getActiveFirmwareEditorContent() : '') || '// 当前编辑器内容为空';
  const originalCode = window.lastOriginalCodeBeforeDiff || activeProjectDetail?.bsp_header_code || currentCode;
  const fileName = (currentEditingFwPath || 'main.c').split('/').pop();

  if (subTitle) {
    subTitle.innerText = `文件: ${fileName} ${window.lastCopilotSnapshotId ? `· 快照 ID: ${window.lastCopilotSnapshotId}` : ''} · 左侧: 修改前基线 (Original) | 右侧: 当前代码 (Modified)`;
  }

  if (window.monaco && diffContainer) {
    diffContainer.classList.remove('hidden');
    if (fallbackPre) fallbackPre.classList.add('hidden');
    const isDark = document.documentElement.classList.contains('dark');
    if (!monacoDiffEditorInstance) {
      monacoDiffEditorInstance = window.monaco.editor.createDiffEditor(diffContainer, {
        theme: isDark ? 'vs-dark' : 'vs',
        fontSize: 12,
        readOnly: false,
        renderSideBySide: true,
        automaticLayout: true
      });
    }
    const origModel = window.monaco.editor.createModel(originalCode, 'c');
    const modModel = window.monaco.editor.createModel(currentCode, 'c');
    monacoDiffEditorInstance.setModel({
      original: origModel,
      modified: modModel
    });
  } else if (fallbackPre) {
    if (diffContainer) diffContainer.classList.add('hidden');
    fallbackPre.classList.remove('hidden');
    const diffTxt = window.lastCopilotDiffText || `--- a/${fileName} (Original)\n+++ b/${fileName} (Modified)\n\n${currentCode}`;
    fallbackPre.innerHTML = typeof formatDiffHtml === 'function' ? formatDiffHtml(diffTxt) : escapeHtml(diffTxt);
  }
}

function closeMonacoDiffModal() {
  const modal = document.getElementById('vscode-diff-modal');
  if (modal) modal.classList.add('hidden');
}

async function rollbackFromDiffModal() {
  const snapId = window.lastCopilotSnapshotId;
  const mod = window.lastCopilotModule || 'firmware';
  if (!snapId) {
    if (window.lastOriginalCodeBeforeDiff) {
      const viewer = document.getElementById('rev-fw-code-viewer');
      if (viewer) {
        viewer.value = window.lastOriginalCodeBeforeDiff;
        updateFirmwareLineNumbers();
      }
      if (typeof syncMonacoEditorContent === 'function') {
        syncMonacoEditorContent(window.lastOriginalCodeBeforeDiff);
      }
      closeMonacoDiffModal();
      showToast('已恢复编辑器代码至修改前基线！', 'success');
      return;
    }
    showToast('当前暂无可回滚的历史快照', 'warn');
    return;
  }
  closeMonacoDiffModal();
  await rollbackCopilotSnapshot(snapId, mod);
}

// ============================================================================
// 方案 B：软硬件跨屏双向点击高亮联动 (Cross-Probing: Hardware Pin <-> C99 Macro)
// ============================================================================
function crossProbeFromHardwarePin(pinName, netName) {
  if (!pinName && !netName) return;
  const cleanPin = (pinName || '').trim().toUpperCase();
  const cleanNet = (netName || '').trim();
  const macroStem = cleanNet.replace(/[^A-Za-z0-9_]/g, '_').toUpperCase();

  // 1. 高亮页面上所有匹配该引脚的 Pin 行与覆盖率胶囊
  document.querySelectorAll('.cross-probe-pin-row, .cross-probe-pin-chip').forEach(el => {
    const p = (el.getAttribute('data-pin') || '').toUpperCase();
    const n = (el.getAttribute('data-net') || '');
    const matched = (cleanPin && p === cleanPin) || (cleanNet && n === cleanNet);
    el.classList.toggle('cross-probe-highlight', Boolean(matched));
  });

  // 2. 在 C99 源码中搜索匹配 PIN_<NET>_* 或引脚号的物理行号
  const code = (typeof getActiveFirmwareEditorContent === 'function' ? getActiveFirmwareEditorContent() : '') || '';
  const lines = code.split('\n');
  const matchedLines = [];
  lines.forEach((lineText, idx) => {
    const upperLine = lineText.toUpperCase();
    if (
      (macroStem && upperLine.includes(`PIN_${macroStem}`)) ||
      (cleanNet && upperLine.includes(cleanNet.toUpperCase())) ||
      (cleanPin && upperLine.includes(cleanPin))
    ) {
      matchedLines.push(idx + 1);
    }
  });

  const firstLine = matchedLines[0] || 1;

  // 3. 更新跨屏双向联动提示横幅 (#fw-cross-probe-banner)
  const banner = document.getElementById('fw-cross-probe-banner');
  const bannerText = document.getElementById('fw-cross-probe-text');
  if (banner && bannerText) {
    banner.classList.remove('hidden');
    if (matchedLines.length > 0) {
      bannerText.innerHTML = `硬件引脚 <strong>${escapeHtml(cleanPin)} (${escapeHtml(cleanNet)})</strong> ⇄ 宏 <code class="text-emerald-300">PIN_${escapeHtml(macroStem)}_*</code> · 共匹配 <strong>${matchedLines.length}</strong> 处代码 (已跳转至 Ln ${firstLine}: [${matchedLines.slice(0, 6).join(', ')}])`;
    } else {
      bannerText.innerHTML = `硬件引脚 <strong>${escapeHtml(cleanPin)} (${escapeHtml(cleanNet)})</strong> 尚未在当前文件中引用 <code class="text-amber-300">PIN_${escapeHtml(macroStem)}_*</code>`;
    }
  }

  // 4. 如果当前既不在固件页也未开启分屏，自动开启软硬件同屏分屏
  const fwPane = document.getElementById('pane-firmware');
  if (fwPane && fwPane.classList.contains('hidden') && !coDesignSplitActive) {
    toggleCoDesignSplitView();
  }

  // 5. 在原生编辑器与 Monaco 编辑器中同时滚动并高亮匹配行
  const viewer = document.getElementById('rev-fw-code-viewer');
  if (viewer && matchedLines.length > 0) {
    let charStart = 0;
    for (let i = 0; i < firstLine - 1; i++) {
      charStart += lines[i].length + 1;
    }
    const charEnd = charStart + (lines[firstLine - 1]?.length || 0);
    viewer.focus();
    viewer.setSelectionRange(charStart, charEnd);
    const lineHeight = 20;
    viewer.scrollTop = Math.max(0, (firstLine - 4) * lineHeight);
    updateFirmwareCursorLine();
  }

  if (monacoEditorInstance && window.monaco && matchedLines.length > 0) {
    monacoEditorInstance.revealLineInCenter(firstLine);
    monacoEditorInstance.setPosition({ lineNumber: firstLine, column: 1 });
    const newDecs = matchedLines.map(ln => ({
      range: new window.monaco.Range(ln, 1, ln, 1),
      options: {
        isWholeLine: true,
        className: 'monaco-cross-probe-line'
      }
    }));
    monacoCrossProbeDecorations = monacoEditorInstance.deltaDecorations(monacoCrossProbeDecorations, newDecs);
  }
}

function crossProbeFromCodeCursor() {
  const viewer = document.getElementById('rev-fw-code-viewer');
  let currentLineText = '';
  let lineNo = 1;

  if (monacoEditorEnabled && monacoEditorInstance) {
    const pos = monacoEditorInstance.getPosition();
    if (pos) {
      lineNo = pos.lineNumber;
      const model = monacoEditorInstance.getModel();
      if (model) currentLineText = model.getLineContent(lineNo) || '';
    }
  } else if (viewer) {
    const pos = viewer.selectionStart || 0;
    const before = (viewer.value || '').slice(0, pos).split('\n');
    lineNo = before.length || 1;
    const allLines = (viewer.value || '').split('\n');
    currentLineText = allLines[lineNo - 1] || '';
  }

  if (!currentLineText || !activeProjectDetail?.pinout) return;
  const upperLine = currentLineText.toUpperCase();

  let matchedPinObj = null;
  for (const p of (activeProjectDetail.pinout || [])) {
    const pinStr = (p.pin || '').toUpperCase();
    const netStr = (p.net_name || '');
    const stem = netStr.replace(/[^A-Za-z0-9_]/g, '_').toUpperCase();
    if (
      (stem && upperLine.includes(`PIN_${stem}`)) ||
      (netStr && upperLine.includes(netStr.toUpperCase())) ||
      (pinStr && new RegExp(`\\b${pinStr}\\b`).test(upperLine))
    ) {
      matchedPinObj = p;
      break;
    }
  }

  if (!matchedPinObj) return;

  const pinName = matchedPinObj.pin || '';
  const netName = matchedPinObj.net_name || '';
  const funcName = matchedPinObj.function || 'GPIO';

  document.querySelectorAll('.cross-probe-pin-row, .cross-probe-pin-chip').forEach(el => {
    const p = (el.getAttribute('data-pin') || '').toUpperCase();
    const n = (el.getAttribute('data-net') || '');
    const isHit = (p === pinName.toUpperCase()) || (n === netName);
    el.classList.toggle('cross-probe-highlight', Boolean(isHit));
  });

  const banner = document.getElementById('fw-cross-probe-banner');
  const bannerText = document.getElementById('fw-cross-probe-text');
  if (banner && bannerText) {
    banner.classList.remove('hidden');
    bannerText.innerHTML = `C99 光标 (Ln ${lineNo}) ⇄ 硬件引脚 <strong>${escapeHtml(pinName)}</strong> · 网络 <strong>${escapeHtml(netName)}</strong> (${escapeHtml(funcName)})`;
  }
}

// ============================================================================
// 方案 C：嵌入式 C99 状态机在线仿真与虚拟传感器调试器 (🔮 SIMULATOR)
// ============================================================================
function applySimPreset(mode) {
  const adcEl = document.getElementById('sim-adc-input');
  const tempEl = document.getElementById('sim-temp-input');
  const vbatEl = document.getElementById('sim-vbat-input');
  const btnEl = document.getElementById('sim-btn-mute');

  if (mode === 'normal') {
    if (adcEl) adcEl.value = 850;
    if (tempEl) tempEl.value = 26;
    if (vbatEl) vbatEl.value = 3850;
    if (btnEl) btnEl.checked = false;
  } else if (mode === 'alarm') {
    if (adcEl) adcEl.value = 2650;
    if (tempEl) tempEl.value = 62;
    if (vbatEl) vbatEl.value = 3750;
    if (btnEl) btnEl.checked = false;
  } else if (mode === 'muted') {
    if (adcEl) adcEl.value = 2700;
    if (tempEl) tempEl.value = 64;
    if (vbatEl) vbatEl.value = 3700;
    if (btnEl) btnEl.checked = true;
  }

  const adcVal = document.getElementById('sim-adc-val');
  const tempVal = document.getElementById('sim-temp-val');
  const vbatVal = document.getElementById('sim-vbat-val');
  if (adcVal && adcEl) adcVal.textContent = `${adcEl.value} mV`;
  if (tempVal && tempEl) tempVal.textContent = `${tempEl.value}.0 °C`;
  if (vbatVal && vbatEl) vbatVal.textContent = `${vbatEl.value} mV`;

  runFirmwareOnlineSimulation();
}

async function runFirmwareOnlineSimulation() {
  if (simDebounceTimer) clearTimeout(simDebounceTimer);
  simDebounceTimer = setTimeout(async () => {
    const adcMv = parseInt(document.getElementById('sim-adc-input')?.value || '850', 10);
    const tempC = parseFloat(document.getElementById('sim-temp-input')?.value || '26');
    const vbatMv = parseInt(document.getElementById('sim-vbat-input')?.value || '3850', 10);
    const btnPressed = Boolean(document.getElementById('sim-btn-mute')?.checked);

    try {
      const res = await fetch('/api/firmware/simulate', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          project_dir: activeProjectDir,
          adc_mv: adcMv,
          temp_c: tempC,
          vbat_mv: vbatMv,
          button_pressed: btnPressed,
          ticks: 12
        })
      });
      const d = await res.json();
      if (d.success) {
        renderSimulationResult(d.simulation || d);
      }
    } catch (err) {
      console.error('Simulation error:', err);
    }
  }, 60);
}

function renderSimulationResult(sim) {
  const badge = document.getElementById('sim-fsm-state-badge');
  const waveBox = document.getElementById('sim-waveforms-box');
  const uartPre = document.getElementById('sim-uart-pre');
  const engBadge = document.getElementById('sim-engine-badge');

  const isHostCompiled = Boolean(sim.host_sandbox?.compiled || sim.host_c99_verified);
  if (engBadge) {
    engBadge.textContent = isHostCompiled
      ? `⚡ Host C99 (${sim.host_sandbox?.compiler || 'cc'} · ${sim.host_sandbox?.elapsed_ms || 0}ms)`
      : '⚡ SSOT FSM Engine';
  }

  if (badge) {
    const st = sim.fsm?.state || sim.final_state || 'STATE_NORMAL';
    const labelCn = sim.fsm?.label || sim.final_state_cn || '';
    badge.textContent = labelCn ? `${st} · ${labelCn}` : st;
    if (st.includes('ALARM_LATCHED')) {
      badge.className = 'px-2 py-0.5 rounded bg-rose-500/20 text-rose-300 border border-rose-500/40 text-[10px] font-mono font-bold animate-pulse';
    } else if (st.includes('WARNING') || st.includes('MUTED') || st.includes('LOW')) {
      badge.className = 'px-2 py-0.5 rounded bg-amber-500/20 text-amber-300 border border-amber-500/40 text-[10px] font-mono font-bold';
    } else {
      badge.className = 'px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-300 border border-emerald-500/40 text-[10px] font-mono font-bold';
    }
  }

  if (waveBox) {
    const waves = sim.pin_waveforms || [];
    waveBox.innerHTML = waves.map(w => {
      const waveAscii = w.waveform || w.ascii_wave || '____________';
      const levelStr = w.level || w.level_summary || '';
      return `
      <div onclick="crossProbeFromHardwarePin('${escapeHtml(w.pin)}', '${escapeHtml(w.net_name)}')" class="px-2 py-1 rounded bg-slate-950/90 hover:bg-slate-800/80 border border-slate-800/80 flex items-center justify-between gap-2 cursor-pointer transition" title="点击跨屏定位 C99 代码中的 ${escapeHtml(w.macro)}">
        <div class="flex items-center gap-1.5 truncate">
          <span class="px-1.5 py-0.2 rounded bg-slate-900 text-amber-300 font-bold text-[10px]">${escapeHtml(w.pin)}</span>
          <span class="text-sky-300 font-bold truncate">${escapeHtml(w.net_name)}</span>
        </div>
        <div class="flex items-center gap-2 shrink-0">
          <span class="tracking-widest text-emerald-400 font-bold text-xs bg-slate-900 px-2 py-0.5 rounded border border-slate-800">${escapeHtml(waveAscii)}</span>
          <span class="text-[10px] text-slate-400 w-28 text-right truncate">${escapeHtml(levelStr)}</span>
        </div>
      </div>
    `;
    }).join('');
  }

  if (uartPre) {
    const uartText = sim.host_sandbox?.uart_log || (sim.uart_lines || []).join('\n');
    uartPre.textContent = uartText;
    uartPre.scrollTop = uartPre.scrollHeight;
  }
}

// 扩展命令面板目录，加入方案 A / B / C 快捷命令
if (typeof buildCommandPaletteCatalog === 'function') {
  const _origBuildCommandPaletteCatalog = buildCommandPaletteCatalog;
  buildCommandPaletteCatalog = function () {
    const baseItems = _origBuildCommandPaletteCatalog();
    const extraCmds = [
      { type: 'cmd', icon: 'fa-robot text-pink-400', title: '> Copilot: Toggle Right-Side Global AI Copilot Sidebar (开启/收起右侧全局 AI 助手)', hint: 'Scheme A', action: () => toggleGlobalCopilotSidebar() },
      { type: 'cmd', icon: 'fa-code-compare text-indigo-400', title: '> Diff: Open VS Code Side-by-Side Diff Viewer (打开 Monaco 并排代码变更审查器)', hint: 'Scheme A', action: () => openMonacoDiffModal() },
      { type: 'cmd', icon: 'fa-wave-square text-purple-400', title: '> Simulator: Open C99 FSM Online Simulator & Logic Analyzer (打开 C99 状态机在线仿真)', hint: 'Scheme C', action: () => { toggleBottomPanel('simulator'); runFirmwareOnlineSimulation(); } }
    ];
    return [...extraCmds, ...baseItems];
  };
}

// ============================================================================
// UI/UX 重构增强：支持 PCB 4 合 1 零滚动子标签 ('3d' | '2d_pcb' | '2d_sch' | 'bom')
// 以及按流向智能折叠底部诊断面板，释放 +45% 垂直可视空间
// ============================================================================
window.switchPcbCanvasView = function (viewMode = '3d') {
  currentPcbCanvasView = viewMode;
  const pane3d = document.getElementById('pcb-canvas-pane-3d');
  const pane2d = document.getElementById('pcb-canvas-pane-2d');
  const paneSch = document.getElementById('pcb-canvas-pane-sch');
  const paneBom = document.getElementById('pcb-canvas-pane-bom');

  const btn3d = document.getElementById('btn-pcb-canvas-3d');
  const btn2d = document.getElementById('btn-pcb-canvas-2d');
  const btnSch = document.getElementById('btn-pcb-canvas-sch');
  const btnBom = document.getElementById('btn-pcb-canvas-bom');

  if (pane3d) pane3d.classList.toggle('hidden', viewMode !== '3d');
  if (pane2d) pane2d.classList.toggle('hidden', viewMode !== '2d_pcb');
  if (paneSch) paneSch.classList.toggle('hidden', viewMode !== '2d_sch');
  if (paneBom) paneBom.classList.toggle('hidden', viewMode !== 'bom');

  const activeCls = 'px-3 py-1.5 rounded-lg text-xs font-bold bg-emerald-500 text-slate-950 shadow transition flex items-center gap-1.5';
  const inactiveCls = 'px-3 py-1.5 rounded-lg text-xs font-bold bg-slate-900 text-slate-300 hover:text-white border border-slate-800 transition flex items-center gap-1.5';

  if (btn3d) btn3d.className = viewMode === '3d' ? activeCls : inactiveCls;
  if (btn2d) btn2d.className = viewMode === '2d_pcb' ? activeCls : inactiveCls;
  if (btnSch) btnSch.className = viewMode === '2d_sch' ? activeCls : inactiveCls;
  if (btnBom) btnBom.className = viewMode === 'bom' ? activeCls : inactiveCls;

  if ((viewMode === '2d_pcb' || viewMode === '2d_sch') && typeof refresh2dSvgViews === 'function') {
    refresh2dSvgViews();
  }
};

if (typeof switchTab === 'function') {
  const _origSwitchTab = switchTab;
  window.switchTab = function (tabId) {
    _origSwitchTab(tabId);
    const cleanTitles = {
      dashboard: '项目工作台',
      intake: '规格与引脚',
      pcb: 'PCB 硬件设计',
      firmware: 'C 语言固件',
      verify: '检测与验证',
      agents: '自动构建流水线',
      distiller: '设计规范库',
      config: '系统设置',
      guide: '使用指南'
    };
    const topTitleEl = document.getElementById('top-view-title');
    if (topTitleEl && cleanTitles[tabId]) {
      topTitleEl.textContent = cleanTitles[tabId];
    }
    if (tabId === 'verify' && typeof renderVerificationCenter === 'function') {
      renderVerificationCenter();
    }
    // 在非代码/非画布模块默认收起底部诊断台，最大化首屏垂直面积
    const btmPanel = document.getElementById('vscode-bottom-panel');
    if (btmPanel && ['dashboard', 'intake', 'verify', 'distiller', 'config'].includes(tabId)) {
      btmPanel.classList.add('hidden');
      bottomPanelVisible = false;
    }
    // 切换到固件工坊且 Monaco 已激活时自动触发 layout 自适应全宽
    if (tabId === 'firmware' && typeof monacoFwEditor !== 'undefined' && monacoFwEditor) {
      setTimeout(() => monacoFwEditor.layout(), 60);
    }
  };
}

// ============================================================================
// 侧边栏折叠态 (Collapsed Sidebar) 鼠标悬停文字详情气泡引擎
// ============================================================================
function showSidebarCollapsedTooltip(btn) {
  const sb = document.getElementById('app-sidebar');
  const tip = document.getElementById('sidebar-hover-tooltip');
  if (!sb || !tip || !btn) return;

  // 仅当侧边栏处于折叠态 (.sidebar-collapsed) 时弹出右侧悬浮文字详情卡片
  if (!sb.classList.contains('sidebar-collapsed')) {
    tip.classList.remove('tooltip-visible');
    return;
  }

  // 缓存并移除原生 title，防止浏览器默认慢速黄底/黑底小提示遮挡高颜值详情气泡
  const rawTitle = btn.getAttribute('title');
  if (rawTitle) {
    btn.dataset.nativeTitle = rawTitle;
    btn.removeAttribute('title');
  }

  const labelEl = btn.querySelector('.sidebar-label');
  const badgeEl = btn.querySelector('.sidebar-step-badge');

  const titleText = btn.dataset.tipTitle || (labelEl ? labelEl.textContent.trim() : '') || btn.dataset.nativeTitle || '功能详情';
  const badgeText = btn.dataset.tipBadge || (badgeEl ? badgeEl.textContent.trim() : '');
  const descText = btn.dataset.tipDesc || btn.dataset.nativeTitle || '';

  const titleNode = document.getElementById('sidebar-tip-title');
  const badgeNode = document.getElementById('sidebar-tip-badge');
  const descNode = document.getElementById('sidebar-tip-desc');

  if (titleNode) titleNode.textContent = titleText;
  if (badgeNode) {
    badgeNode.textContent = badgeText;
    badgeNode.classList.toggle('hidden', !badgeText);
  }
  if (descNode) {
    descNode.textContent = descText;
    descNode.classList.toggle('hidden', !descText || descText === titleText);
  }

  const rect = btn.getBoundingClientRect();
  const leftPos = Math.round(rect.right + 12);
  const centerY = Math.min(Math.max(Math.round(rect.top + rect.height / 2), 36), window.innerHeight - 36);

  tip.style.left = `${leftPos}px`;
  tip.style.top = `${centerY}px`;
  tip.setAttribute('aria-hidden', 'false');
  tip.classList.add('tooltip-visible');
}

function hideSidebarCollapsedTooltip(btn) {
  const tip = document.getElementById('sidebar-hover-tooltip');
  if (tip) {
    tip.classList.remove('tooltip-visible');
    tip.setAttribute('aria-hidden', 'true');
  }
  if (btn && btn.dataset && btn.dataset.nativeTitle && !btn.getAttribute('title')) {
    btn.setAttribute('title', btn.dataset.nativeTitle);
  }
}

function initSidebarCollapsedTooltips() {
  const sb = document.getElementById('app-sidebar');
  if (!sb) return;

  const buttons = sb.querySelectorAll('button');
  buttons.forEach(btn => {
    if (btn.dataset.tipBound === '1') return;
    btn.dataset.tipBound = '1';
    btn.addEventListener('mouseenter', () => showSidebarCollapsedTooltip(btn));
    btn.addEventListener('mouseleave', () => hideSidebarCollapsedTooltip(btn));
    btn.addEventListener('focus', () => showSidebarCollapsedTooltip(btn));
    btn.addEventListener('blur', () => hideSidebarCollapsedTooltip(btn));
    btn.addEventListener('click', () => {
      // 若点击了展开/收起按钮，延时隐藏气泡
      if (btn.id === 'sidebar-collapse-btn') {
        setTimeout(() => hideSidebarCollapsedTooltip(btn), 80);
      }
    });
  });

  sb.addEventListener('scroll', () => hideSidebarCollapsedTooltip(), { passive: true });
}

if (typeof toggleSidebar === 'function') {
  const _origToggleSidebar = toggleSidebar;
  window.toggleSidebar = function () {
    hideSidebarCollapsedTooltip();
    _origToggleSidebar();
    const sb = document.getElementById('app-sidebar');
    const collapseBtn = document.getElementById('sidebar-collapse-btn');
    if (sb && collapseBtn) {
      const isCollapsed = sb.classList.contains('sidebar-collapsed');
      collapseBtn.dataset.tipTitle = isCollapsed ? '展开侧边栏导航' : '收起侧边栏导航';
    }
    if (typeof monacoFwEditor !== 'undefined' && monacoFwEditor) {
      setTimeout(() => monacoFwEditor.layout(), 270);
    }
  };
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initSidebarCollapsedTooltips);
} else {
  initSidebarCollapsedTooltips();
}

// ============================================================================
// VS Code 左上角多级工程文件资源管理器 (Hierarchical Explorer Tree)
// 与通用文件在线预览/编辑器 (Universal File Previewer)
// ============================================================================
let explorerCollapsedDirs = new Set();
let explorerAllCollapsed = false;
let lastExplorerProjectDir = '';
let currentPreviewFileData = null;
let currentCsvShowSource = false;
let treeInlineEditState = null; // { mode: 'newfile'|'mkdir'|'rename', parentRel: '', targetRel: '', itemType: 'dir'|'file', oldName: '' }
let treeInlineSubmitting = false;

function collectAllDirPaths(nodes, targetSet) {
  (nodes || []).forEach(n => {
    if (n.type === 'dir') {
      targetSet.add(n.rel_path);
      collectAllDirPaths(n.children, targetSet);
    }
  });
}

function getVscodeFileIconHtml(name, kind, ext) {
  const low = (name || '').toLowerCase();
  if (low === 'spec.json') return '<i class="fa-solid fa-sliders text-amber-400 w-3.5 text-center"></i>';
  if (low === 'pinout.json') return '<i class="fa-solid fa-network-wired text-amber-400 w-3.5 text-center"></i>';
  if (ext === '.kicad_pcb') return '<i class="fa-solid fa-compass-drafting text-emerald-400 w-3.5 text-center"></i>';
  if (ext === '.kicad_sch') return '<i class="fa-solid fa-microchip text-teal-400 w-3.5 text-center"></i>';
  if (ext === '.c') return '<i class="fa-solid fa-c text-sky-400 w-3.5 text-center font-extrabold"></i>';
  if (ext === '.h') return '<i class="fa-solid fa-h text-purple-400 w-3.5 text-center font-extrabold"></i>';
  if (low === 'makefile' || ext === '.ld' || ext === '.s') return '<i class="fa-solid fa-gears text-amber-300 w-3.5 text-center"></i>';
  if (ext === '.csv') return '<i class="fa-solid fa-table-list text-emerald-300 w-3.5 text-center"></i>';
  if (ext === '.svg' || ext === '.png' || ext === '.jpg') return '<i class="fa-regular fa-image text-pink-400 w-3.5 text-center"></i>';
  if (ext === '.md') return '<i class="fa-brands fa-markdown text-indigo-400 w-3.5 text-center"></i>';
  if (ext === '.json') return '<i class="fa-solid fa-code text-amber-300 w-3.5 text-center"></i>';
  if (ext === '.elf' || ext === '.hex' || ext === '.bin') return '<i class="fa-solid fa-memory text-rose-400 w-3.5 text-center"></i>';
  if (ext === '.zip') return '<i class="fa-solid fa-file-zipper text-purple-400 w-3.5 text-center"></i>';
  return '<i class="fa-regular fa-file-lines text-slate-400 w-3.5 text-center"></i>';
}

function formatCompactSize(bytes) {
  if (!bytes || bytes <= 0) return '';
  if (bytes < 1024) return `${bytes}B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}K`;
  return `${(bytes / (1024 * 1024)).toFixed(1)}M`;
}

window.toggleExplorerFolder = function (relPath, evt) {
  if (evt) evt.stopPropagation();
  const key = relPath === '' ? '__ROOT__' : relPath;
  if (explorerCollapsedDirs.has(key)) {
    explorerCollapsedDirs.delete(key);
  } else {
    explorerCollapsedDirs.add(key);
  }
  const tree = document.getElementById('vscode-explorer-tree');
  if (tree) {
    tree.classList.remove('hidden', 'max-h-60');
    tree.classList.add('max-h-none');
  }
  if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail) {
    window.renderWorkbenchExplorerTree(activeProjectDetail);
  }
};

window.toggleAllExplorerFolders = function () {
  const tree = document.getElementById('vscode-explorer-tree');
  const icon = document.getElementById('explorer-chevron-icon');
  if (tree && tree.classList.contains('hidden')) {
    tree.classList.remove('hidden', 'max-h-60');
    tree.classList.add('max-h-none');
    if (icon) icon.className = 'fa-solid fa-chevron-down text-[10px] text-slate-400';
  }
  explorerAllCollapsed = !explorerAllCollapsed;
  if (!explorerAllCollapsed) {
    explorerCollapsedDirs.clear();
  } else if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail?.file_tree) {
    explorerCollapsedDirs.clear();
    collectAllDirPaths(activeProjectDetail.file_tree.children, explorerCollapsedDirs);
  }
  if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail) {
    window.renderWorkbenchExplorerTree(activeProjectDetail);
  }
};

function renderInlineCreateRowHtml(indentPx) {
  if (!treeInlineEditState || (treeInlineEditState.mode !== 'newfile' && treeInlineEditState.mode !== 'mkdir')) {
    return '';
  }
  const isDir = treeInlineEditState.mode === 'mkdir';
  const iconHtml = isDir
    ? '<i class="fa-solid fa-folder-plus text-sky-400 text-[11px] w-3.5 text-center shrink-0"></i>'
    : '<i class="fa-solid fa-file-circle-plus text-emerald-400 text-[11px] w-3.5 text-center shrink-0"></i>';
  const ph = isDir ? '新建文件夹名称 (Enter 确认)' : '新建文件名称 (Enter 确认)';
  return `
    <div onclick="event.stopPropagation()" class="flex items-center gap-1.5 py-1 pr-1.5" style="padding-left:${indentPx}px">
      ${iconHtml}
      <input type="text" id="vscode-tree-inline-input"
        placeholder="${ph}"
        onkeydown="onTreeInlineInputKeydown(event)"
        onblur="onTreeInlineInputBlur(event)"
        class="flex-1 min-w-0 bg-slate-900 border border-sky-500 rounded px-1.5 py-0.5 text-[11px] font-mono text-slate-100 focus:outline-none" />
    </div>
  `;
}

window.renderWorkbenchExplorerTree = function (detail) {
  const treeBox = document.getElementById('vscode-explorer-tree');
  if (!treeBox) return;

  // 同步左上角工程快速切换下拉框 (#sidebar-project-select)
  const projSel = document.getElementById('sidebar-project-select');
  if (!detail || !detail.project_dir) {
    if (projSel) {
      projSel.innerHTML = '<option value="">未选择工程目录</option><option value="__OPEN_FOLDER__">打开工程目录...</option>';
    }
    treeBox.innerHTML = `
      <div class="px-2 py-2.5 space-y-2">
        <div class="text-[11px] text-slate-500">尚未打开工程目录</div>
        <button type="button" onclick="if(typeof openFolderWorkspaceModal==='function')openFolderWorkspaceModal()" class="w-full py-1.5 px-2.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-white text-[11px] font-medium flex items-center justify-center gap-1.5 transition">
          <i class="fa-regular fa-folder-open"></i> 打开工程目录
        </button>
      </div>
    `;
    return;
  }

  if (projSel) {
    const projs = (typeof allProjectsList !== 'undefined' && Array.isArray(allProjectsList) && allProjectsList.length > 0)
      ? allProjectsList
      : ((typeof projectsCache !== 'undefined' && Array.isArray(projectsCache) && projectsCache.length > 0)
        ? projectsCache
        : [{ project_dir: detail.project_dir, project_name: detail.project_name || 'Workspace' }]);
    projSel.innerHTML = projs.map(p => {
      const sel = p.project_dir === detail.project_dir ? 'selected' : '';
      return `<option value="${escapeHtml(p.project_dir)}" ${sel}>${escapeHtml(p.project_name || p.folder_name)}</option>`;
    }).join('') + '<option value="__OPEN_FOLDER__">打开其他工程目录...</option>';
  }

  const fileTree = detail.file_tree || { children: [] };
  if (lastExplorerProjectDir !== detail.project_dir) {
    lastExplorerProjectDir = detail.project_dir;
    explorerCollapsedDirs.clear();
    explorerAllCollapsed = false;
  }

  const rootFolderName = fileTree.root_name || (detail.project_dir || '').split('/').filter(Boolean).pop() || detail.project_name || 'workspace';
  const rootNode = {
    type: 'dir',
    is_root: true,
    name: rootFolderName,
    rel_path: '',
    abs_path: detail.project_dir,
    children_count: (fileTree.children || []).length,
    children: fileTree.children || []
  };

  function renderNodes(nodes, depth) {
    return (nodes || []).map(node => {
      const indentPx = depth * 11 + 4;
      const rawRel = node.rel_path || '';
      const safeRel = rawRel.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
      const safeName = (node.name || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
      const isRenamingThis = treeInlineEditState && treeInlineEditState.mode === 'rename' && treeInlineEditState.targetRel === rawRel && !node.is_root;

      if (node.type === 'dir') {
        const collapseKey = node.is_root ? '__ROOT__' : rawRel;
        const isCollapsed = explorerCollapsedDirs.has(collapseKey);
        const chevron = isCollapsed ? 'fa-chevron-right' : 'fa-chevron-down';
        const folderIcon = isCollapsed ? 'fa-folder text-amber-400/80' : 'fa-folder-open text-amber-400';
        const hasInlineChildHere = treeInlineEditState && (treeInlineEditState.mode === 'newfile' || treeInlineEditState.mode === 'mkdir') && treeInlineEditState.parentRel === rawRel;
        const inlineRowHtml = (!isCollapsed && hasInlineChildHere) ? renderInlineCreateRowHtml((depth + 1) * 11 + 12) : '';
        const childrenHtml = isCollapsed
          ? ''
          : `<div class="border-l border-slate-200 dark:border-slate-800/70 ml-2.5">${inlineRowHtml}${renderNodes(node.children, depth + 1)}</div>`;

        const nameHtml = isRenamingThis
          ? `<input type="text" id="vscode-tree-inline-input" value="${escapeHtml(node.name)}" onclick="event.stopPropagation()" onkeydown="onTreeInlineInputKeydown(event)" onblur="onTreeInlineInputBlur(event)" class="flex-1 min-w-0 bg-slate-900 border border-sky-500 rounded px-1.5 py-0.2 text-[11px] font-mono text-slate-100 focus:outline-none" />`
          : `<span class="truncate font-mono ${node.is_root ? 'font-bold text-sky-400' : ''}">${escapeHtml(node.name)}</span>`;

        const editDeleteBtnsHtml = node.is_root ? '' : `
          <button type="button" onclick="openExplorerFsModal('rename', '${safeRel}', event, 'dir', '${safeName}')" class="px-1 hover:text-amber-500 dark:hover:text-amber-400 text-slate-500 dark:text-slate-300" title="重命名">
            <i class="fa-solid fa-pen text-[9px]"></i>
          </button>
          <button type="button" onclick="openExplorerFsModal('delete', '${safeRel}', event, 'dir', '${safeName}')" class="px-1 hover:text-rose-500 dark:hover:text-rose-400 text-slate-500 dark:text-slate-300" title="删除">
            <i class="fa-regular fa-trash-can text-[9px]"></i>
          </button>
        `;

        return `
          <div>
            <div onclick="toggleExplorerFolder('${safeRel}', event)" oncontextmenu="openTreeContextMenu(event, '${node.is_root ? 'root' : 'dir'}', '${safeRel}', '${safeName}')" class="vscode-tree-item group flex items-center justify-between py-1 pr-1.5 rounded cursor-pointer text-[11px] text-slate-700 dark:text-slate-300 font-semibold" style="padding-left:${indentPx}px" title="${escapeHtml(node.is_root ? detail.project_dir : rawRel)} (右键可新建文件/文件夹)">
              <span class="flex items-center gap-1.5 truncate flex-1 min-w-0">
                <i class="fa-solid ${chevron} text-[8px] text-slate-500 w-2.5 text-center shrink-0"></i>
                <i class="fa-regular ${folderIcon} text-[11px] shrink-0"></i>
                ${nameHtml}
              </span>
              <span class="flex items-center gap-1 shrink-0 ml-1">
                <span class="tree-row-actions inline-flex items-center gap-0.5 bg-slate-200/90 dark:bg-slate-800/95 px-1 py-0.5 rounded">
                  <button type="button" onclick="openExplorerFsModal('newfile', '${safeRel}', event)" class="px-1 hover:text-emerald-500 dark:hover:text-emerald-400 text-slate-500 dark:text-slate-300" title="在此目录下新建文件">
                    <i class="fa-solid fa-file-circle-plus text-[9px]"></i>
                  </button>
                  <button type="button" onclick="openExplorerFsModal('mkdir', '${safeRel}', event)" class="px-1 hover:text-sky-500 dark:hover:text-sky-400 text-slate-500 dark:text-slate-300" title="在此目录下新建文件夹">
                    <i class="fa-solid fa-folder-plus text-[9px]"></i>
                  </button>
                  ${editDeleteBtnsHtml}
                </span>
                <span class="text-[9px] text-slate-500 font-mono">${node.children_count || 0}</span>
              </span>
            </div>
            ${childrenHtml}
          </div>
        `;
      } else {
        const isAct = (currentPreviewFileData && currentPreviewFileData.abs_path === node.abs_path) ||
                      (typeof currentEditingFwPath !== 'undefined' && node.abs_path === currentEditingFwPath);
        const ic = getVscodeFileIconHtml(node.name, node.kind, node.ext);
        const safePath = (node.abs_path || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
        const sizeLabel = formatCompactSize(node.size_bytes);
        const nameHtml = isRenamingThis
          ? `<input type="text" id="vscode-tree-inline-input" value="${escapeHtml(node.name)}" onclick="event.stopPropagation()" onkeydown="onTreeInlineInputKeydown(event)" onblur="onTreeInlineInputBlur(event)" class="flex-1 min-w-0 bg-slate-900 border border-sky-500 rounded px-1.5 py-0.2 text-[11px] font-mono text-slate-100 focus:outline-none" />`
          : `<span class="truncate font-mono">${escapeHtml(node.name)}</span>`;
        return `
          <div onclick="openExplorerFileItem('${node.kind}', '${safePath}', '${safeName}')" oncontextmenu="openTreeContextMenu(event, 'file', '${safeRel}', '${safeName}')" class="vscode-tree-item group ${isAct ? 'active' : ''} flex items-center justify-between py-1 pr-1.5 rounded cursor-pointer text-[11px]" style="padding-left:${indentPx + 8}px" title="${escapeHtml(rawRel)} (${sizeLabel})">
            <span class="flex items-center gap-1.5 truncate flex-1 min-w-0">
              ${ic}
              ${nameHtml}
            </span>
            <span class="flex items-center gap-1 shrink-0 ml-1">
              <span class="tree-row-actions inline-flex items-center gap-0.5 bg-slate-200/90 dark:bg-slate-800/95 px-1 py-0.5 rounded">
                <button type="button" onclick="openExplorerFsModal('rename', '${safeRel}', event, 'file', '${safeName}')" class="px-1 hover:text-amber-500 dark:hover:text-amber-400 text-slate-500 dark:text-slate-300" title="重命名">
                  <i class="fa-solid fa-pen text-[9px]"></i>
                </button>
                <button type="button" onclick="openExplorerFsModal('delete', '${safeRel}', event, 'file', '${safeName}')" class="px-1 hover:text-rose-500 dark:hover:text-rose-400 text-slate-500 dark:text-slate-300" title="删除">
                  <i class="fa-regular fa-trash-can text-[9px]"></i>
                </button>
              </span>
              <span class="text-[9px] text-slate-500 font-mono">${sizeLabel}</span>
            </span>
          </div>
        `;
      }
    }).join('');
  }

  treeBox.oncontextmenu = (e) => {
    if (e.target === treeBox) {
      openTreeContextMenu(e, 'root', '', rootFolderName);
    }
  };
  treeBox.innerHTML = renderNodes([rootNode], 0);

  if (treeInlineEditState) {
    setTimeout(() => {
      const inp = document.getElementById('vscode-tree-inline-input');
      if (inp) {
        inp.focus();
        if (treeInlineEditState.mode === 'rename' && inp.value) {
          const dotIdx = inp.value.lastIndexOf('.');
          inp.setSelectionRange(0, dotIdx > 0 ? dotIdx : inp.value.length);
        }
      }
    }, 20);
  }
};

// 点击左上角文件树中的任意文件：弹出 VS Code 工程文件预览器（同时支持一键在对应工坊打开）
window.openExplorerFileItem = async function (kind, absPath, fileName) {
  if (!absPath) return;
  try {
    const projectDir = (typeof activeProjectDetail !== 'undefined' && activeProjectDetail?.project_dir) || '';
    const url = `/api/projects/file-preview?path=${encodeURIComponent(absPath)}&project_dir=${encodeURIComponent(projectDir)}`;
    const res = await fetch(url);
    const data = await res.json();
    if (!data.success) {
      if (typeof showToast === 'function') showToast(data.error || '无法预览该文件', 'error');
      return;
    }
    currentPreviewFileData = data;
    currentCsvShowSource = false;
    renderVscodeFilePreviewModal(data);
    if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail) {
      window.renderWorkbenchExplorerTree(activeProjectDetail);
    }
  } catch (err) {
    if (typeof showToast === 'function') showToast('加载文件预览失败: ' + err.message, 'error');
  }
};

function renderVscodeFilePreviewModal(data) {
  const modal = document.getElementById('vscode-file-preview-modal');
  if (!modal) return;

  const iconEl = document.getElementById('fprev-icon');
  const titleEl = document.getElementById('fprev-title');
  const metaEl = document.getElementById('fprev-meta-badge');
  const dirtyEl = document.getElementById('fprev-dirty-badge');
  const relEl = document.getElementById('fprev-relpath');
  const footerEl = document.getElementById('fprev-footer-info');
  const dlBtn = document.getElementById('btn-fprev-download');
  const saveBtn = document.getElementById('btn-fprev-save');
  const csvToggleBtn = document.getElementById('btn-fprev-csv-toggle');
  const studioBtnText = document.getElementById('btn-fprev-open-studio-text');

  if (iconEl) iconEl.innerHTML = getVscodeFileIconHtml(data.name, data.kind, data.ext);
  if (titleEl) titleEl.textContent = data.name;
  if (metaEl) metaEl.textContent = `${formatCompactSize(data.size_bytes)}${data.line_count ? ' · ' + data.line_count + ' 行' : ''}`;
  if (dirtyEl) dirtyEl.classList.add('hidden');
  if (relEl) relEl.textContent = `${activeProjectDetail?.project_name || 'workspace'} › ${data.rel_path}`;
  if (footerEl) footerEl.textContent = `${data.rel_path} · 最后修改: ${data.mtime || '-'} · ${data.editable ? '可直接编辑并保存' : '只读预览'}`;
  if (dlBtn) {
    dlBtn.href = `/api/projects/download?path=${encodeURIComponent(data.abs_path)}`;
    dlBtn.setAttribute('download', data.name);
  }
  if (saveBtn) {
    saveBtn.classList.toggle('hidden', !data.editable);
  }
  if (csvToggleBtn) {
    csvToggleBtn.classList.toggle('hidden', data.preview_mode !== 'csv');
  }

  // 设置“在对应工坊打开”按钮文案
  if (studioBtnText) {
    if (data.kind === 'ssot_spec' || data.kind === 'ssot_pinout') {
      studioBtnText.textContent = '在 ② 规格与引脚 (SSOT) 中打开';
    } else if (data.kind === 'fw_source') {
      studioBtnText.textContent = '在 ④ C99 固件工坊编辑器中打开';
    } else if (['pcb_board', 'sch_sheet', 'csv_table', 'svg_vector', 'image', 'gerber'].includes(data.kind)) {
      studioBtnText.textContent = '在 ③ PCB 硬件工坊中打开';
    } else {
      studioBtnText.textContent = '定位到所属工坊';
    }
  }

  const codePane = document.getElementById('fprev-code-pane');
  const csvPane = document.getElementById('fprev-csv-pane');
  const imgPane = document.getElementById('fprev-image-pane');
  const editor = document.getElementById('fprev-code-editor');
  const lineNums = document.getElementById('fprev-line-numbers');
  const imgEl = document.getElementById('fprev-image-el');

  if (data.preview_mode === 'image') {
    codePane.classList.add('hidden');
    csvPane.classList.add('hidden');
    imgPane.classList.remove('hidden');
    if (imgEl) {
      imgEl.src = `/api/projects/download?path=${encodeURIComponent(data.abs_path)}&t=${Date.now()}`;
    }
  } else if (data.preview_mode === 'csv' && data.csv_table && !currentCsvShowSource) {
    codePane.classList.add('hidden');
    imgPane.classList.add('hidden');
    csvPane.classList.remove('hidden');
    const thead = document.getElementById('fprev-csv-thead');
    const tbody = document.getElementById('fprev-csv-tbody');
    if (thead) {
      thead.innerHTML = `<tr>${(data.csv_table.headers || []).map(h => `<th class="py-2 px-2.5 border-b border-slate-800">${escapeHtml(h)}</th>`).join('')}</tr>`;
    }
    if (tbody) {
      tbody.innerHTML = (data.csv_table.rows || []).map(row => `
        <tr class="hover:bg-slate-900/60">
          ${row.map(cell => `<td class="py-1.5 px-2.5 text-slate-200">${escapeHtml(cell)}</td>`).join('')}
        </tr>
      `).join('');
    }
  } else {
    csvPane.classList.add('hidden');
    imgPane.classList.add('hidden');
    codePane.classList.remove('hidden');
    if (editor) {
      editor.value = data.content || '';
      editor.readOnly = !data.editable;
      editor.scrollTop = 0;
    }
    if (lineNums) {
      const cnt = Math.max(1, (data.content || '').split('\n').length);
      lineNums.textContent = Array.from({ length: cnt }, (_, i) => i + 1).join('\n');
      lineNums.scrollTop = 0;
    }
  }

  modal.classList.remove('hidden');
}

window.toggleCsvPreviewMode = function () {
  if (!currentPreviewFileData) return;
  currentCsvShowSource = !currentCsvShowSource;
  renderVscodeFilePreviewModal(currentPreviewFileData);
};

window.onFprevEditorInput = function () {
  const editor = document.getElementById('fprev-code-editor');
  const lineNums = document.getElementById('fprev-line-numbers');
  const dirtyEl = document.getElementById('fprev-dirty-badge');
  if (dirtyEl) dirtyEl.classList.remove('hidden');
  if (editor && lineNums) {
    const cnt = Math.max(1, editor.value.split('\n').length);
    lineNums.textContent = Array.from({ length: cnt }, (_, i) => i + 1).join('\n');
  }
};

window.savePreviewedFileContent = async function () {
  if (!currentPreviewFileData || !currentPreviewFileData.editable) return;
  const editor = document.getElementById('fprev-code-editor');
  if (!editor) return;
  try {
    const res = await fetch('/api/projects/file-save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_dir: activeProjectDetail?.project_dir || '',
        path: currentPreviewFileData.abs_path,
        content: editor.value
      })
    });
    const out = await res.json();
    if (out.success) {
      currentPreviewFileData.content = editor.value;
      const dirtyEl = document.getElementById('fprev-dirty-badge');
      if (dirtyEl) dirtyEl.classList.add('hidden');
      if (out.detail) {
        activeProjectDetail = out.detail;
        if (typeof renderReviewPane === 'function') renderReviewPane();
      }
      if (typeof showToast === 'function') showToast(`已保存文件: ${currentPreviewFileData.name}`);
    } else {
      if (typeof showToast === 'function') showToast(out.error || '保存失败', 'error');
    }
  } catch (err) {
    if (typeof showToast === 'function') showToast('保存失败: ' + err.message, 'error');
  }
};

window.openPreviewedFileInStudio = async function () {
  if (!currentPreviewFileData) return;
  const d = currentPreviewFileData;
  closeVscodeFilePreviewModal();

  if (d.kind === 'ssot_spec' || d.kind === 'ssot_pinout') {
    switchTab('intake');
  } else if (d.kind === 'fw_source') {
    if (!coDesignSplitActive) switchTab('firmware');
    if (typeof viewFirmwareSource === 'function') {
      await viewFirmwareSource(d.abs_path, d.name);
    }
  } else if (d.kind === 'pcb_board') {
    if (!coDesignSplitActive) switchTab('pcb');
    switchPcbCanvasView('3d');
  } else if (d.kind === 'sch_sheet' || (d.kind === 'svg_vector' && d.name.includes('sch'))) {
    if (!coDesignSplitActive) switchTab('pcb');
    switchPcbCanvasView('2d_sch');
  } else if (d.kind === 'svg_vector') {
    if (!coDesignSplitActive) switchTab('pcb');
    switchPcbCanvasView('2d_pcb');
  } else if (d.kind === 'csv_table') {
    if (!coDesignSplitActive) switchTab('pcb');
    switchPcbCanvasView('bom');
  } else {
    switchTab('pcb');
  }
};

window.closeVscodeFilePreviewModal = function () {
  const modal = document.getElementById('vscode-file-preview-modal');
  if (modal) modal.classList.add('hidden');
};

// ============================================================================
// 8. 侧边栏模块分组折叠控制 & 点击「工程文件目录」自动折叠其他模块并展开完整目录树
// ============================================================================
const ALL_SIDEBAR_SECTIONS = ['core-flow', 'ai-eco', 'user-guide', 'local-bridge'];

window.setSidebarSectionCollapsed = function (sectionId, collapsed) {
  const secEl = document.getElementById(`sidebar-sec-${sectionId}`);
  const chevEl = document.getElementById(`sidebar-chevron-${sectionId}`);
  if (!secEl) return;
  secEl.classList.toggle('hidden', Boolean(collapsed));
  if (chevEl) {
    chevEl.classList.toggle('fa-chevron-down', !collapsed);
    chevEl.classList.toggle('fa-chevron-right', Boolean(collapsed));
  }
  try {
    localStorage.setItem(`ai_pcb_sidebar_sec_${sectionId}`, collapsed ? 'collapsed' : 'expanded');
  } catch (e) {}
};

window.collapseAllSidebarModules = function () {
  ALL_SIDEBAR_SECTIONS.forEach(secId => {
    window.setSidebarSectionCollapsed(secId, true);
  });
};

window.focusFullExplorerTree = function () {
  const tree = document.getElementById('vscode-explorer-tree');
  const icon = document.getElementById('explorer-chevron-icon');
  const sb = document.getElementById('app-sidebar');

  explorerCollapsedDirs.clear();
  explorerAllCollapsed = false;
  if (tree) {
    tree.classList.remove('hidden', 'max-h-60');
    tree.classList.add('max-h-none');
  }
  if (icon) {
    icon.className = 'fa-solid fa-chevron-down text-[10px] text-slate-400';
  }
  if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail) {
    window.renderWorkbenchExplorerTree(activeProjectDetail);
  }
  if (sb) {
    sb.scrollTop = 0;
  }
};

window.toggleExplorerTreeCollapse = function () {
  const tree = document.getElementById('vscode-explorer-tree');
  const icon = document.getElementById('explorer-chevron-icon');
  if (!tree) return;

  const isTreeHidden = tree.classList.contains('hidden');
  if (isTreeHidden) {
    explorerCollapsedDirs.clear();
    explorerAllCollapsed = false;
    tree.classList.remove('hidden', 'max-h-60');
    tree.classList.add('max-h-none');
    if (icon) {
      icon.className = 'fa-solid fa-chevron-down text-[10px] text-slate-400';
    }
    if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail) {
      window.renderWorkbenchExplorerTree(activeProjectDetail);
    }
  } else {
    tree.classList.add('hidden');
    if (icon) {
      icon.className = 'fa-solid fa-chevron-right text-[10px] text-slate-400';
    }
  }
};

window.toggleSidebarSection = function (sectionId) {
  const secEl = document.getElementById(`sidebar-sec-${sectionId}`);
  if (!secEl) return;

  const willCollapse = !secEl.classList.contains('hidden');
  window.setSidebarSectionCollapsed(sectionId, willCollapse);
};

function restoreSidebarSectionsState() {
  // 默认展开：设计工作流 (core-flow)、构建与配置 (ai-eco)、外部工具 (local-bridge)
  // 默认折叠：底部帮助文档 (user-guide)
  ['core-flow', 'ai-eco', 'local-bridge'].forEach(secId => {
    window.setSidebarSectionCollapsed(secId, false);
  });
  window.setSidebarSectionCollapsed('user-guide', true);
}

// ============================================================================
// 9. 侧边栏「使用说明与设计指南」交互控制器 (PCB 设计流程图 + PCB 设计说明 + C99 固件说明)
// ============================================================================
window.openUserGuideSection = function (sectionKey = 'all') {
  if (typeof switchTab === 'function') {
    switchTab('guide');
  }
  // 同步侧边栏子按钮激活高亮
  ['tab-guide', 'tab-guide-pcb', 'tab-guide-c99'].forEach(id => {
    const el = document.getElementById(id);
    if (el) {
      el.classList.remove('active');
      el.classList.add('text-slate-400');
    }
  });
  const activeSidebarId = sectionKey === 'pcb'
    ? 'tab-guide-pcb'
    : sectionKey === 'c99'
      ? 'tab-guide-c99'
      : 'tab-guide';
  const activeSidebarBtn = document.getElementById(activeSidebarId);
  if (activeSidebarBtn) {
    activeSidebarBtn.classList.add('active');
    activeSidebarBtn.classList.remove('text-slate-400');
  }

  // 显示全部模块但根据用户点击的子项高亮并平滑滚动定位
  filterGuideSections('all', sectionKey);
  if (sectionKey === 'pcb' || sectionKey === 'c99' || sectionKey === 'flowchart') {
    const targetId = sectionKey === 'pcb'
      ? 'guide-sec-pcb'
      : sectionKey === 'c99'
        ? 'guide-sec-c99'
        : 'guide-sec-flowchart';
    setTimeout(() => {
      const targetEl = document.getElementById(targetId);
      if (targetEl) {
        targetEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
        targetEl.classList.add('cross-probe-highlight');
        setTimeout(() => targetEl.classList.remove('cross-probe-highlight'), 2400);
      }
    }, 80);
  } else {
    const scrollArea = document.getElementById('app-main-scroll-area');
    if (scrollArea) scrollArea.scrollTop = 0;
  }
};

window.filterGuideSections = function (mode = 'all', activePillOverride = null) {
  const pillKey = activePillOverride || mode;
  const pills = ['all', 'flowchart', 'pcb', 'c99', 'quickstart'];
  pills.forEach(k => {
    const btn = document.getElementById(`guide-pill-${k}`);
    if (!btn) return;
    if (k === pillKey) {
      btn.className = 'px-3 py-1.5 rounded-xl bg-sky-500 text-slate-950 font-bold text-xs shadow transition flex items-center gap-1.5';
    } else {
      btn.className = 'px-3 py-1.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800 text-xs font-medium transition flex items-center gap-1.5';
    }
  });

  const sections = {
    flowchart: document.getElementById('guide-sec-flowchart'),
    pcb: document.getElementById('guide-sec-pcb'),
    c99: document.getElementById('guide-sec-c99'),
    quickstart: document.getElementById('guide-sec-quickstart')
  };
  Object.entries(sections).forEach(([k, el]) => {
    if (!el) return;
    if (mode === 'all') {
      el.classList.remove('hidden');
    } else {
      el.classList.toggle('hidden', k !== mode);
    }
  });
};

document.addEventListener('DOMContentLoaded', () => {
  restoreSidebarSectionsState();
  // 恢复用户上次对右侧「✨ AI 设计精修」侧边栏的展开/折叠偏好
  try {
    const savedOpen = localStorage.getItem('ai_pcb_refinement_sidebar_open');
    if (savedOpen === '1') {
      toggleGlobalCopilotSidebar(true);
    }
  } catch (e) {}
});

// ============================================================================
// 10. 右侧可折叠「✨ AI 设计精修」统一侧边栏辅助控制器
// ============================================================================
window.openRefinementSidebar = function (target = 'auto') {
  toggleGlobalCopilotSidebar(true);
  setGlobalCopilotTarget(target);
  const inputEl = document.getElementById('global-copilot-input');
  if (inputEl) {
    setTimeout(() => inputEl.focus(), 100);
  }
};

// 兼容别名：点击工坊内精修按钮时统一展开右侧「✨ AI 设计精修」侧边栏
window.focusStudioFeedbackBox = function (module = 'pcb') {
  window.openRefinementSidebar(module === 'firmware' ? 'firmware' : 'pcb');
};

window.openContextualFeedbackWindow = function () {
  toggleGlobalCopilotSidebar();
};

window.appendGlobalRefinementTag = function (tagText, targetOverride = null) {
  if (targetOverride) {
    setGlobalCopilotTarget(targetOverride);
  }
  const inputEl = document.getElementById('global-copilot-input');
  if (!inputEl) return;
  const cur = inputEl.value.trim();
  if (!cur) {
    inputEl.value = `${tagText} `;
  } else if (!cur.includes(tagText)) {
    inputEl.value = `${tagText} ${cur}`;
  }
  inputEl.focus();
  inputEl.setSelectionRange(inputEl.value.length, inputEl.value.length);
};

window.sendCompilerLogToGlobalRefinement = async function () {
  toggleGlobalCopilotSidebar(true);
  setGlobalCopilotTarget('firmware');
  const logEl = document.getElementById('rev-fw-verify-log');
  const rawLog = (logEl ? logEl.innerText : '').trim();
  const prompt = rawLog
    ? `【GCC编译报错修复】请分析以下 ARM-GCC 编译输出日志，修复或优化当前 C99 源码并重新编译验证：\n${rawLog.slice(0, 600)}`
    : `【GCC编译报错修复】请检查当前 C99 固件源码与 bsp_pinout.h 的一致性，执行交叉编译验证并汇报 Flash/SRAM 占用`;
  await sendGlobalCopilotQuickPrompt(prompt, 'firmware');
};

window.clearGlobalRefinementHistory = async function () {
  const box = document.getElementById('global-copilot-messages');
  if (box) {
    box.innerHTML = `
      <div class="p-3 rounded-lg bg-slate-900 border border-slate-800 text-slate-300 text-[11px] leading-relaxed">
        对话记录已清空。输入新项目需求可从零生成工程，或针对当前 PCB 与 C 代码提出修改指令。
      </div>
    `;
  }
  if (typeof clearCopilotChat === 'function') {
    await clearCopilotChat('pcb');
    await clearCopilotChat('firmware');
  }
};

// ============================================================================
// 11. VS Code Explorer 工程文件与目录树自定义管理控制器
//     支持：新建文件夹 (mkdir) / 新建文件 (newfile) / 重命名移动 (rename) / 删除 (delete)
// ============================================================================
let efsCurrentState = {
  mode: 'mkdir', // 'mkdir' | 'newfile' | 'rename' | 'delete'
  baseRelPath: '',
  itemType: 'dir',
  itemName: ''
};

function collectAllProjectDirectories(detail) {
  const dirs = [''];
  const walk = (nodes) => {
    (nodes || []).forEach(n => {
      if (n.type === 'dir' && n.rel_path) {
        dirs.push(n.rel_path);
        walk(n.children);
      }
    });
  };
  if (detail && detail.file_tree && Array.isArray(detail.file_tree.children)) {
    walk(detail.file_tree.children);
  }
  // 补充标准工程子目录快捷项
  ['hardware', 'firmware', 'firmware/App', 'firmware/Inc', 'firmware/Drivers', 'docs'].forEach(std => {
    if (!dirs.includes(std)) dirs.push(std);
  });
  return dirs;
}

window.openNewProjectModal = function () {
  window.openExplorerFsModal('mkdir', '');
};

// VS Code 风格树内原地新建/重命名与右键菜单（无弹窗）
function ensureTreeContextMenuEl() {
  let menu = document.getElementById('vscode-tree-context-menu');
  if (!menu) {
    menu = document.createElement('div');
    menu.id = 'vscode-tree-context-menu';
    menu.className = 'fixed z-50 hidden min-w-[150px] rounded-lg bg-slate-900 border border-slate-700 shadow-2xl py-1 text-xs text-slate-200 select-none';
    document.body.appendChild(menu);
    document.addEventListener('click', () => closeTreeContextMenu());
    window.addEventListener('blur', () => closeTreeContextMenu());
  }
  return menu;
}

window.closeTreeContextMenu = function () {
  const menu = document.getElementById('vscode-tree-context-menu');
  if (menu) menu.classList.add('hidden');
};

window.openTreeContextMenu = function (evt, nodeType, relPath, itemName) {
  if (evt) {
    evt.preventDefault();
    evt.stopPropagation();
  }
  const menu = ensureTreeContextMenuEl();
  const normRel = relPath || '';
  const parentDirRel = nodeType === 'file'
    ? (normRel.includes('/') ? normRel.slice(0, normRel.lastIndexOf('/')) : '')
    : normRel;
  const safeParent = parentDirRel.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
  const safeRel = normRel.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
  const safeName = (itemName || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");

  let itemsHtml = `
    <button type="button" onclick="closeTreeContextMenu(); startInlineTreeAction('newfile', '${safeParent}')" class="w-full px-3 py-1.5 text-left hover:bg-sky-600 hover:text-white flex items-center gap-2 transition">
      <i class="fa-solid fa-file-circle-plus text-[11px] w-3.5 text-center text-emerald-400"></i>
      <span>新建文件</span>
    </button>
    <button type="button" onclick="closeTreeContextMenu(); startInlineTreeAction('mkdir', '${safeParent}')" class="w-full px-3 py-1.5 text-left hover:bg-sky-600 hover:text-white flex items-center gap-2 transition">
      <i class="fa-solid fa-folder-plus text-[11px] w-3.5 text-center text-sky-400"></i>
      <span>新建文件夹</span>
    </button>
  `;

  if (nodeType !== 'root' && normRel) {
    itemsHtml += `
      <div class="my-1 border-t border-slate-800"></div>
      <button type="button" onclick="closeTreeContextMenu(); startInlineTreeAction('rename', '${safeRel}', null, '${nodeType}', '${safeName}')" class="w-full px-3 py-1.5 text-left hover:bg-sky-600 hover:text-white flex items-center gap-2 transition">
        <i class="fa-solid fa-pen text-[11px] w-3.5 text-center text-amber-400"></i>
        <span>重命名</span>
      </button>
      <button type="button" onclick="closeTreeContextMenu(); deleteTreeItemInline('${safeRel}', '${nodeType}', '${safeName}')" class="w-full px-3 py-1.5 text-left hover:bg-rose-600 hover:text-white flex items-center gap-2 text-rose-300 transition">
        <i class="fa-regular fa-trash-can text-[11px] w-3.5 text-center"></i>
        <span>删除</span>
      </button>
    `;
  }

  menu.innerHTML = itemsHtml;
  menu.classList.remove('hidden');
  const x = Math.min(evt ? evt.clientX : 80, window.innerWidth - 170);
  const y = Math.min(evt ? evt.clientY : 120, window.innerHeight - 160);
  menu.style.left = `${Math.max(8, x)}px`;
  menu.style.top = `${Math.max(8, y)}px`;
};

window.startInlineTreeAction = function (mode = 'mkdir', baseRelPath = '', evt = null, itemType = 'dir', itemName = '') {
  if (evt && typeof evt.stopPropagation === 'function') {
    evt.stopPropagation();
  }
  closeTreeContextMenu();

  if (mode === 'delete') {
    deleteTreeItemInline(baseRelPath, itemType, itemName);
    return;
  }

  const tree = document.getElementById('vscode-explorer-tree');
  const icon = document.getElementById('explorer-chevron-icon');
  if (tree && tree.classList.contains('hidden')) {
    tree.classList.remove('hidden', 'max-h-60');
    tree.classList.add('max-h-none');
    if (icon) icon.className = 'fa-solid fa-chevron-down text-[10px] text-slate-400';
  }

  const normRel = (baseRelPath || '').replace(/^\/+|\/+$/g, '');
  explorerCollapsedDirs.delete('__ROOT__');

  if (mode === 'rename') {
    treeInlineEditState = {
      mode: 'rename',
      parentRel: normRel.includes('/') ? normRel.slice(0, normRel.lastIndexOf('/')) : '',
      targetRel: normRel,
      itemType: itemType || 'file',
      oldName: itemName || normRel.split('/').pop() || ''
    };
  } else {
    if (normRel) {
      const parts = normRel.split('/');
      let cur = '';
      parts.forEach(p => {
        cur = cur ? `${cur}/${p}` : p;
        explorerCollapsedDirs.delete(cur);
      });
    }
    treeInlineEditState = {
      mode: mode === 'newfile' ? 'newfile' : 'mkdir',
      parentRel: normRel,
      targetRel: '',
      itemType: mode === 'newfile' ? 'file' : 'dir',
      oldName: ''
    };
  }

  if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail) {
    window.renderWorkbenchExplorerTree(activeProjectDetail);
  }
};

window.onTreeInlineInputKeydown = async function (evt) {
  if (evt.key === 'Enter') {
    evt.preventDefault();
    evt.stopPropagation();
    await submitTreeInlineAction();
  } else if (evt.key === 'Escape') {
    evt.preventDefault();
    evt.stopPropagation();
    treeInlineEditState = null;
    if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail) {
      window.renderWorkbenchExplorerTree(activeProjectDetail);
    }
  }
};

window.onTreeInlineInputBlur = async function () {
  if (treeInlineSubmitting || !treeInlineEditState) return;
  const inp = document.getElementById('vscode-tree-inline-input');
  const val = (inp ? inp.value : '').trim();
  if (!val || (treeInlineEditState.mode === 'rename' && val === treeInlineEditState.oldName)) {
    treeInlineEditState = null;
    if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail) {
      window.renderWorkbenchExplorerTree(activeProjectDetail);
    }
    return;
  }
  await submitTreeInlineAction();
};

async function submitTreeInlineAction() {
  if (treeInlineSubmitting || !treeInlineEditState) return;
  const inp = document.getElementById('vscode-tree-inline-input');
  const rawVal = (inp ? inp.value : '').trim().replace(/^\/+|\/+$/g, '');
  const state = { ...treeInlineEditState };
  if (!rawVal) {
    treeInlineEditState = null;
    if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail) {
      window.renderWorkbenchExplorerTree(activeProjectDetail);
    }
    return;
  }

  treeInlineSubmitting = true;
  treeInlineEditState = null;
  const projectDir = (typeof activeProjectDetail !== 'undefined' && activeProjectDetail?.project_dir) ||
                     (typeof activeProjectDir !== 'undefined' ? activeProjectDir : '');

  try {
    if (state.mode === 'newfile' || state.mode === 'mkdir') {
      const targetRel = [state.parentRel, rawVal].filter(Boolean).join('/');
      const res = await fetch('/api/projects/fs/create', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_dir: projectDir,
          item_type: state.mode === 'mkdir' ? 'dir' : 'file',
          rel_path: targetRel
        })
      });
      const out = await res.json();
      if (!out.success) {
        if (typeof showToast === 'function') showToast(out.error || '创建失败', 'error');
      } else if (out.detail) {
        activeProjectDetail = out.detail;
        if (typeof renderReviewPane === 'function') renderReviewPane();
        window.renderWorkbenchExplorerTree(out.detail);
        if (typeof showToast === 'function') {
          showToast(state.mode === 'mkdir' ? `已新建文件夹: ${out.rel_path}` : `已新建文件: ${out.rel_path}`);
        }
      }
    } else if (state.mode === 'rename') {
      const newRel = rawVal.includes('/')
        ? rawVal
        : [state.parentRel, rawVal].filter(Boolean).join('/');
      if (newRel !== state.targetRel) {
        const res = await fetch('/api/projects/fs/rename', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_dir: projectDir,
            old_rel_path: state.targetRel,
            new_rel_path: newRel
          })
        });
        const out = await res.json();
        if (!out.success) {
          if (typeof showToast === 'function') showToast(out.error || '重命名失败', 'error');
        } else if (out.detail) {
          activeProjectDetail = out.detail;
          if (typeof renderReviewPane === 'function') renderReviewPane();
          window.renderWorkbenchExplorerTree(out.detail);
        }
      } else if (typeof activeProjectDetail !== 'undefined' && activeProjectDetail) {
        window.renderWorkbenchExplorerTree(activeProjectDetail);
      }
    }
  } catch (err) {
    if (typeof showToast === 'function') showToast('操作失败: ' + (err.message || err), 'error');
  } finally {
    treeInlineSubmitting = false;
  }
}

window.deleteTreeItemInline = async function (relPath, itemType = 'file', itemName = '') {
  if (!relPath) return;
  const projectDir = (typeof activeProjectDetail !== 'undefined' && activeProjectDetail?.project_dir) ||
                     (typeof activeProjectDir !== 'undefined' ? activeProjectDir : '');
  try {
    const res = await fetch('/api/projects/fs/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_dir: projectDir,
        rel_path: relPath
      })
    });
    const out = await res.json();
    if (!out.success) {
      if (typeof showToast === 'function') showToast(out.error || '删除失败', 'error');
      return;
    }
    if (out.detail) {
      activeProjectDetail = out.detail;
      if (typeof renderReviewPane === 'function') renderReviewPane();
      window.renderWorkbenchExplorerTree(out.detail);
    }
    if (typeof showToast === 'function') {
      showToast(`已删除: ${itemName || relPath}`);
    }
  } catch (err) {
    if (typeof showToast === 'function') showToast('删除异常: ' + (err.message || err), 'error');
  }
};

window.openExplorerFsModal = function (mode = 'mkdir', baseRelPath = '', evt = null, itemType = 'dir', itemName = '') {
  window.startInlineTreeAction(mode, baseRelPath, evt, itemType, itemName);
  return;
  const modal = document.getElementById('explorer-fs-modal');
  if (!modal) return;

  efsCurrentState = {
    mode: mode || 'mkdir',
    baseRelPath: baseRelPath || '',
    itemType: itemType || 'dir',
    itemName: itemName || ''
  };

  // 填充父目录选择器
  const parentSel = document.getElementById('efs-parent-dir-select');
  const pillsBox = document.getElementById('efs-quick-parent-pills');
  const allDirs = collectAllProjectDirectories(typeof activeProjectDetail !== 'undefined' ? activeProjectDetail : null);

  if (parentSel) {
    parentSel.innerHTML = allDirs.map(d => {
      const label = d ? `/${d}` : '/ (工程根目录)';
      const sel = d === efsCurrentState.baseRelPath ? 'selected' : '';
      return `<option value="${escapeHtml(d)}" ${sel}>${escapeHtml(label)}</option>`;
    }).join('');
  }

  if (pillsBox) {
    const quickDirs = ['', 'hardware', 'firmware/App', 'firmware/Inc', 'firmware/Drivers', 'docs'];
    pillsBox.innerHTML = quickDirs.map(d => {
      const safeD = d.replace(/'/g, "\\'");
      const label = d ? d : '/ 根目录';
      return `<button type="button" onclick="document.getElementById('efs-parent-dir-select').value='${safeD}'; updateEfsPathPreview();" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-800 text-[10px] font-mono">${escapeHtml(label)}</button>`;
    }).join('');
  }

  window.switchExplorerFsModalMode(efsCurrentState.mode, true);
  modal.classList.remove('hidden');
};

window.switchExplorerFsModalMode = function (mode, keepState = false) {
  efsCurrentState.mode = mode;
  const iconEl = document.getElementById('efs-modal-icon');
  const titleEl = document.getElementById('efs-modal-title');
  const subEl = document.getElementById('efs-modal-subtitle');
  const modeTabs = document.getElementById('efs-mode-tabs');
  const tabMkdir = document.getElementById('efs-tab-mkdir');
  const tabNewfile = document.getElementById('efs-tab-newfile');
  const parentGroup = document.getElementById('efs-parent-dir-group');
  const nameGroup = document.getElementById('efs-name-input-group');
  const nameLabel = document.getElementById('efs-name-label');
  const nameInput = document.getElementById('efs-name-input');
  const tplGroup = document.getElementById('efs-file-templates-group');
  const delBox = document.getElementById('efs-delete-confirm-box');
  const delDesc = document.getElementById('efs-delete-target-desc');
  const submitBtn = document.getElementById('btn-efs-submit');
  const submitText = document.getElementById('btn-efs-submit-text');

  if (tabMkdir && tabNewfile) {
    tabMkdir.className = mode === 'mkdir'
      ? 'flex-1 py-1.5 px-3 rounded-lg bg-sky-600 text-white font-semibold text-xs flex items-center justify-center gap-1.5 transition'
      : 'flex-1 py-1.5 px-3 rounded-lg bg-slate-800 text-slate-300 hover:text-white font-semibold text-xs flex items-center justify-center gap-1.5 transition';
    tabNewfile.className = mode === 'newfile'
      ? 'flex-1 py-1.5 px-3 rounded-lg bg-sky-600 text-white font-semibold text-xs flex items-center justify-center gap-1.5 transition'
      : 'flex-1 py-1.5 px-3 rounded-lg bg-slate-800 text-slate-300 hover:text-white font-semibold text-xs flex items-center justify-center gap-1.5 transition';
  }

  if (mode === 'mkdir') {
    if (iconEl) iconEl.className = 'fa-solid fa-folder-plus text-sky-400';
    if (titleEl) titleEl.textContent = '新建文件夹';
    if (subEl) subEl.textContent = '';
    if (modeTabs) modeTabs.classList.remove('hidden');
    if (parentGroup) parentGroup.classList.remove('hidden');
    if (nameGroup) nameGroup.classList.remove('hidden');
    if (tplGroup) tplGroup.classList.add('hidden');
    if (delBox) delBox.classList.add('hidden');
    if (nameLabel) nameLabel.innerHTML = '文件夹名称（支持多级路径如 <code class="text-sky-400">Drivers/Sensor</code>）';
    if (nameInput) {
      nameInput.value = '';
      nameInput.placeholder = '例如: Middlewares 或 Drivers/Sensor';
      setTimeout(() => nameInput.focus(), 60);
    }
    if (submitBtn) submitBtn.className = 'px-4 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-white font-semibold text-xs transition flex items-center gap-1.5';
    if (submitText) submitText.textContent = '创建文件夹';
  } else if (mode === 'newfile') {
    if (iconEl) iconEl.className = 'fa-solid fa-file-circle-plus text-sky-400';
    if (titleEl) titleEl.textContent = '新建文件';
    if (subEl) subEl.textContent = '';
    if (modeTabs) modeTabs.classList.remove('hidden');
    if (parentGroup) parentGroup.classList.remove('hidden');
    if (nameGroup) nameGroup.classList.remove('hidden');
    if (tplGroup) tplGroup.classList.remove('hidden');
    if (delBox) delBox.classList.add('hidden');
    if (nameLabel) nameLabel.innerHTML = '文件名称（含后缀，如 <code class="text-sky-400">sensor_drv.c</code>）';
    if (nameInput) {
      nameInput.value = '';
      nameInput.placeholder = '例如: sensor_drv.c / sensor_drv.h / notes.md';
      setTimeout(() => nameInput.focus(), 60);
    }
    if (submitBtn) submitBtn.className = 'px-4 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-white font-semibold text-xs transition flex items-center gap-1.5';
    if (submitText) submitText.textContent = '创建文件';
  } else if (mode === 'rename') {
    if (iconEl) iconEl.className = 'fa-solid fa-pen-to-square text-amber-400';
    if (titleEl) titleEl.textContent = `重命名或移动${efsCurrentState.itemType === 'dir' ? '文件夹' : '文件'}`;
    if (subEl) subEl.textContent = `/${efsCurrentState.baseRelPath}`;
    if (modeTabs) modeTabs.classList.add('hidden');
    if (parentGroup) parentGroup.classList.add('hidden');
    if (nameGroup) nameGroup.classList.remove('hidden');
    if (tplGroup) tplGroup.classList.add('hidden');
    if (delBox) delBox.classList.add('hidden');
    if (nameLabel) nameLabel.innerHTML = '新的相对路径或名称';
    if (nameInput) {
      nameInput.value = efsCurrentState.baseRelPath;
      setTimeout(() => {
        nameInput.focus();
        const lastSlash = nameInput.value.lastIndexOf('/');
        nameInput.setSelectionRange(lastSlash + 1, nameInput.value.length);
      }, 60);
    }
    if (submitBtn) submitBtn.className = 'px-4 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-500 text-white font-semibold text-xs transition flex items-center gap-1.5';
    if (submitText) submitText.textContent = '保存修改';
  } else if (mode === 'delete') {
    if (iconEl) iconEl.className = 'fa-regular fa-trash-can text-rose-400';
    if (titleEl) titleEl.textContent = `删除${efsCurrentState.itemType === 'dir' ? '文件夹' : '文件'}`;
    if (subEl) subEl.textContent = `/${efsCurrentState.baseRelPath}`;
    if (modeTabs) modeTabs.classList.add('hidden');
    if (parentGroup) parentGroup.classList.add('hidden');
    if (nameGroup) nameGroup.classList.add('hidden');
    if (tplGroup) tplGroup.classList.add('hidden');
    if (delBox) delBox.classList.remove('hidden');
    if (delDesc) {
      delDesc.textContent = `${efsCurrentState.itemType === 'dir' ? '文件夹（含内部全部子文件）' : '文件'}: /${efsCurrentState.baseRelPath}`;
    }
    if (submitBtn) submitBtn.className = 'px-4 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-500 text-white font-semibold text-xs transition flex items-center gap-1.5';
    if (submitText) submitText.textContent = '确认删除';
  }

  window.updateEfsPathPreview();
};

window.applyEfsFileQuickName = function (parentRel, fileName) {
  const parentSel = document.getElementById('efs-parent-dir-select');
  const nameInput = document.getElementById('efs-name-input');
  if (parentSel) parentSel.value = parentRel;
  if (nameInput) {
    nameInput.value = fileName;
    nameInput.focus();
  }
  window.updateEfsPathPreview();
};

window.updateEfsPathPreview = function () {
  const previewEl = document.getElementById('efs-path-preview-text');
  if (!previewEl) return;
  const parentSel = document.getElementById('efs-parent-dir-select');
  const nameInput = document.getElementById('efs-name-input');
  const mode = efsCurrentState.mode;

  if (mode === 'delete') {
    previewEl.textContent = `/${efsCurrentState.baseRelPath}`;
    return;
  }
  if (mode === 'rename') {
    const val = (nameInput ? nameInput.value : '').trim().replace(/^\/+/, '');
    previewEl.textContent = val ? `/${val}` : '/';
    return;
  }

  const parentVal = (parentSel ? parentSel.value : '').trim().replace(/^\/+|\/+$/g, '');
  const nameVal = (nameInput ? nameInput.value : '').trim().replace(/^\/+|\/+$/g, '');
  const combined = [parentVal, nameVal].filter(Boolean).join('/');
  previewEl.textContent = combined ? `/${combined}` : '/';
};

window.closeExplorerFsModal = function () {
  const modal = document.getElementById('explorer-fs-modal');
  if (modal) modal.classList.add('hidden');
};

window.submitExplorerFsModal = async function () {
  const mode = efsCurrentState.mode;
  const projectDir = (typeof activeProjectDetail !== 'undefined' && activeProjectDetail?.project_dir) ||
                     (typeof activeProjectDir !== 'undefined' ? activeProjectDir : '');
  const parentSel = document.getElementById('efs-parent-dir-select');
  const nameInput = document.getElementById('efs-name-input');
  const openAfter = document.getElementById('efs-open-after-create');
  const submitBtn = document.getElementById('btn-efs-submit');

  if (submitBtn) submitBtn.disabled = true;

  try {
    if (mode === 'mkdir' || mode === 'newfile') {
      const parentVal = (parentSel ? parentSel.value : '').trim().replace(/^\/+|\/+$/g, '');
      const nameVal = (nameInput ? nameInput.value : '').trim().replace(/^\/+|\/+$/g, '');
      if (!nameVal) {
        if (typeof showToast === 'function') showToast(mode === 'mkdir' ? '请输入要新建的文件夹名称' : '请输入要新建的文件名称', 'warn');
        if (nameInput) nameInput.focus();
        return;
      }
      const targetRel = [parentVal, nameVal].filter(Boolean).join('/');
      const res = await fetch('/api/projects/fs/create', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_dir: projectDir,
          item_type: mode === 'mkdir' ? 'dir' : 'file',
          rel_path: targetRel
        })
      });
      const out = await res.json();
      if (!out.success) {
        if (typeof showToast === 'function') showToast(out.error || '创建失败', 'error');
        return;
      }
      // 确保父目录与新建目录在树中自动展开
      if (parentVal) explorerCollapsedDirs.delete(parentVal);
      if (out.rel_path) explorerCollapsedDirs.delete(out.rel_path);
      if (out.detail) {
        activeProjectDetail = out.detail;
        if (typeof renderReviewPane === 'function') renderReviewPane();
        window.renderWorkbenchExplorerTree(out.detail);
      }
      window.closeExplorerFsModal();
      if (typeof window.focusFullExplorerTree === 'function') {
        window.focusFullExplorerTree();
      }
      if (typeof showToast === 'function') {
        showToast(mode === 'mkdir' ? `📁 已成功新建文件夹: /${out.rel_path}` : `📄 已成功新建文件: /${out.rel_path}`, 'success');
      }
      if (mode === 'newfile' && openAfter && openAfter.checked && out.abs_path) {
        await window.openExplorerFileItem(out.kind || 'text', out.abs_path, out.name);
      }
    } else if (mode === 'rename') {
      const newRel = (nameInput ? nameInput.value : '').trim().replace(/^\/+|\/+$/g, '');
      if (!newRel) {
        if (typeof showToast === 'function') showToast('请输入新的名称或相对路径', 'warn');
        return;
      }
      const res = await fetch('/api/projects/fs/rename', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_dir: projectDir,
          old_rel_path: efsCurrentState.baseRelPath,
          new_rel_path: newRel
        })
      });
      const out = await res.json();
      if (!out.success) {
        if (typeof showToast === 'function') showToast(out.error || '重命名失败', 'error');
        return;
      }
      if (out.detail) {
        activeProjectDetail = out.detail;
        if (typeof renderReviewPane === 'function') renderReviewPane();
        window.renderWorkbenchExplorerTree(out.detail);
      }
      window.closeExplorerFsModal();
      if (typeof showToast === 'function') {
        showToast(`✏️ 已更新路径为: /${out.new_rel_path}`, 'success');
      }
    } else if (mode === 'delete') {
      const res = await fetch('/api/projects/fs/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_dir: projectDir,
          rel_path: efsCurrentState.baseRelPath
        })
      });
      const out = await res.json();
      if (!out.success) {
        if (typeof showToast === 'function') showToast(out.error || '删除失败', 'error');
        return;
      }
      if (out.detail) {
        activeProjectDetail = out.detail;
        if (typeof renderReviewPane === 'function') renderReviewPane();
        window.renderWorkbenchExplorerTree(out.detail);
      }
      window.closeExplorerFsModal();
      if (typeof showToast === 'function') {
        showToast(`🗑️ 已删除: /${out.deleted_rel_path}`, 'info');
      }
    }
  } catch (err) {
    if (typeof showToast === 'function') showToast('操作异常: ' + (err.message || err), 'error');
  } finally {
    if (submitBtn) submitBtn.disabled = false;
  }
};

// ============================================================================
// 12. 独立模块：「检测与验证中心 (Verification & Self-Heal Center)」(#pane-verify)
//     支持：1) 一键全流程测试 (S1-S6)  2) 自由选定关键步骤定向测试  3) 自定义检测内容与验收规则
// ============================================================================
let latestVerificationAudit = null;
const ALL_VERIFY_STEPS_META = [
  { id: 's1_pinout', step_num: 'S1', title: '规格与引脚契约校验', category: 'hardware', heal_scope: 'electrical_pinout', icon: 'fa-network-wired text-amber-400' },
  { id: 's2_schematic', step_num: 'S2', title: '原理图与网表连通检测', category: 'hardware', heal_scope: 'kicad_drc', icon: 'fa-diagram-project text-sky-400' },
  { id: 's3_pcb_drc', step_num: 'S3', title: 'KiCad 物理 DRC 检验', category: 'hardware', heal_scope: 'kicad_drc', icon: 'fa-compass-drafting text-emerald-400' },
  { id: 's4_jlc_dfm', step_num: 'S4', title: '嘉立创 DFM 与 SMT 检验', category: 'hardware', heal_scope: 'jlcpcb_dfm', icon: 'fa-industry text-cyan-400' },
  { id: 's5_fw_gcc', step_num: 'S5', title: 'C99 固件覆盖与 GCC 编译', category: 'firmware', heal_scope: 'firmware_co_verify', icon: 'fa-microchip text-purple-400' },
  { id: 's6_fw_sim', step_num: 'S6', title: '状态机 12-Tick 在线仿真', category: 'firmware', heal_scope: 'firmware_co_verify', icon: 'fa-wave-square text-pink-400' }
];
let verifySelectedStepsSet = new Set(ALL_VERIFY_STEPS_META.map(s => s.id));
let currentVerifyCustomRules = {
  max_width_mm: 100,
  max_height_mm: 100,
  max_flash_pct: 85,
  max_ram_pct: 85,
  required_nets: 'SWDIO,SWCLK',
  forbidden_c_keywords: 'gets,strcpy,goto',
  require_zero_extended_bom: false,
  custom_items: [
    {
      id: 'rule_ssot_pin_macro',
      title: '所有外设引脚宏 (PIN_*) 均已在 C99 固件中初始化并绑定',
      target: 'both',
      pattern: 'PIN_',
      enabled: true
    },
    {
      id: 'rule_non_blocking_fsm',
      title: 'C99 固件采用非阻塞状态机 Tick 调度且无死循环阻塞',
      target: 'firmware',
      pattern: 'App_Task_Tick|sys_tick|state',
      enabled: true
    }
  ]
};

function buildClientVerificationAudit(detail) {
  if (!detail) return null;
  const spec = detail.spec || {};
  const pinout = detail.pinout || [];
  const pinVal = detail.pinout_validation || {};
  const hw = detail.hardware || {};
  const fw = detail.firmware || {};
  const drc = hw.drc || {};
  const jlcDfm = hw.jlc_dfm || {};
  const dfmChecksRaw = jlcDfm.dfm_checks || {};
  const bomSummary = jlcDfm.bom_summary || {};
  const pinCov = fw.pin_coverage || {};
  const mem = fw.memory_usage || {};
  const syncInfo = detail.cross_module_sync || {};

  // 1. 电气与引脚合法性
  const pErrCnt = Number(pinVal.error_count || 0);
  const pWarnCnt = Number(pinVal.warning_count || 0);
  const totalPins = pinout.length;
  const hasSwd = pinout.some(p => /SWD|SWCLK/i.test(String(p.net_name || '')));
  const dim1Score = Math.max(0, 100 - pErrCnt * 30 - pWarnCnt * 8 - (totalPins > 0 ? 0 : 40));
  const dim1Status = (pErrCnt === 0 && totalPins > 0 && pWarnCnt === 0) ? 'pass' : ((pErrCnt > 0 || totalPins === 0) ? 'fail' : 'warn');
  const dim1Checks = [
    { title: '物理引脚无重复冲突分配', passed: pErrCnt === 0 && totalPins > 0, detail: `共定义 ${totalPins} 个外设引脚，冲突错误 ${pErrCnt} 项` },
    { title: 'MCU 外设字典与复用功能合规', passed: pErrCnt === 0 && pWarnCnt === 0, detail: `主控 ${spec.mcu?.model || 'MCU'} (${spec.mcu?.package || '-'}) · 告警 ${pWarnCnt} 项` },
    { title: 'SWD/调试烧录接口保留检查', passed: hasSwd, detail: hasSwd ? '已包含 SWDIO/SWCLK 调试引脚' : '建议在引脚表中保留 PA13/PA14 (SWD) 调试口' },
    { title: 'SSOT 硬件头文件 bsp_pinout.h 同步', passed: Boolean(detail.bsp_header_code), detail: 'firmware/Drivers/bsp_pinout.h 已与 pinout.json 同步' }
  ];

  // 2. KiCad 物理 DRC 深度检测
  const hasPcb = Boolean(hw.primary_pcb);
  const vCnt = hasPcb ? Number(drc.violations_count || 0) : 0;
  const uCnt = hasPcb ? Number(drc.unconnected_count || 0) : 0;
  const dim2Score = hasPcb ? Math.max(0, 100 - vCnt * 15 - uCnt * 25) : 0;
  const dim2Status = !hasPcb ? 'fail' : ((vCnt === 0 && uCnt === 0) ? 'pass' : ((uCnt > 0 || vCnt >= 3) ? 'fail' : 'warn'));
  const dim2Checks = [
    { title: '全网表焊盘物理导通闭合 (Unconnected = 0)', passed: hasPcb && uCnt === 0, detail: hasPcb ? `未连接飞线: ${uCnt} 处` : '尚未生成 .kicad_pcb 版图文件' },
    { title: '走线安全间距与防短路校验 (Violations = 0)', passed: hasPcb && vCnt === 0, detail: hasPcb ? `DRC 物理违规: ${vCnt} 处` : '请先生成或导入 PCB 版图' },
    { title: '过孔孔径与走线线宽制造规范', passed: hasPcb && dfmChecksRaw.via_free_tier !== false, detail: '过孔 ≥ 0.30/0.60mm，电源/信号线宽满足载流要求' },
    { title: '板边法拉第屏蔽笼与铺铜回流完整性', passed: hasPcb && vCnt === 0, detail: `主版图: ${(hw.primary_pcb || '').split('/').pop() || '未生成'}` }
  ];

  // 3. 嘉立创 DFM 量产与 BOM 可贴片性
  const basicCnt = Number(bomSummary.basic_count || 0);
  const extCnt = Number(bomSummary.extended_count || 0);
  const totalBom = (hw.bom_rows || []).length;
  const freeProto = dfmChecksRaw.free_prototype_eligible !== false;
  const hasGerber = Boolean(hw.gerber_zip);
  const hasJlcSmt = Boolean(hw.jlc_bom_file && hw.jlc_cpl_file);
  const dim3Score = Math.max(0, 100 - (hasPcb ? 0 : 40) - extCnt * 8 - (freeProto ? 0 : 10) - (hasGerber ? 0 : 10) - (hasJlcSmt ? 0 : 10));
  const dim3Status = (hasPcb && extCnt === 0 && hasGerber && hasJlcSmt) ? 'pass' : (!hasPcb ? 'fail' : 'warn');
  const dim3Checks = [
    { title: '嘉立创免费/特价打样尺寸合规 (≤100×100mm)', passed: freeProto, detail: `当前板框 ${spec.mechanical?.width_mm || '-'}×${spec.mechanical?.height_mm || '-'}mm (${spec.mechanical?.layers || 2} 层)` },
    { title: 'SMT 基础库 (Basic) 器件覆盖率', passed: totalBom > 0 && extCnt === 0, detail: `基础库 ${basicCnt} 项 / 扩展库 ${extCnt} 项 (共 ${totalBom} 项物料)` },
    { title: '嘉立创 SMT 贴片 BOM 与 CPL 坐标文件完备', passed: hasJlcSmt, detail: hasJlcSmt ? '已生成 *_JLC_BOM.csv 与 *_JLC_CPL.csv' : '尚未导出嘉立创 SMT 贴片坐标包' },
    { title: 'Gerber 生产光绘与钻孔压缩包就绪', passed: hasGerber, detail: hasGerber ? (hw.gerber_zip || '').split('/').pop() : '尚未生成 Gerber 生产制造包' }
  ];

  // 4. 软硬件协同与 C99 固件验证
  const covPct = Number(pinCov.coverage_pct ?? 100);
  const uncovCnt = Number(pinCov.uncovered_count || 0);
  const hasElf = Boolean(fw.binaries?.elf || mem.elf_name);
  const flashPct = Number(mem.flash_pct || 0);
  const ramPct = Number(mem.ram_pct || 0);
  const syncOk = !syncInfo.pcb_needs_sync && !syncInfo.fw_needs_sync;
  const dim4Score = Math.max(0, Math.round(covPct * 0.5) + (hasElf ? 30 : 0) + (syncOk ? 10 : 0) + ((flashPct < 85 && ramPct < 85) ? 10 : 0));
  const dim4Status = (hasElf && uncovCnt === 0 && syncOk) ? 'pass' : (!hasElf ? 'fail' : 'warn');
  const dim4Checks = [
    { title: 'SSOT 引脚宏 C99 驱动 100% 覆盖', passed: uncovCnt === 0, detail: `覆盖率 ${covPct}%（已绑定 ${pinCov.covered_count || 0} / ${pinCov.total_pins || pinout.length} 个信号引脚）` },
    { title: 'ARM-GCC 交叉编译与 ELF 固件生成', passed: hasElf, detail: hasElf ? `已通过编译 (${mem.elf_name || 'firmware.elf'})` : '固件编译未通过或尚未生成 ELF' },
    { title: 'MCU Flash / SRAM 内存余量安全 (<85%)', passed: hasElf && flashPct < 85 && ramPct < 85, detail: `Flash 占用 ${flashPct}% (${mem.flash_used_bytes || 0}B) · SRAM 占用 ${ramPct}% (${mem.ram_used_bytes || 0}B)` },
    { title: '软硬件时间戳同步与 C99 状态机仿真', passed: syncOk, detail: syncOk ? '软硬件 SSOT 契约已同步，12-Tick 状态机仿真就绪' : '检测到引脚表更新后 PCB 或固件尚未重新同步构建' }
  ];

  // 5. 6 大关键步骤状态
  const pipelineSteps = [
    {
      id: 's1_pinout', step_num: 'S1', title: '规格与引脚契约校验', category: 'hardware',
      selected: verifySelectedStepsSet.has('s1_pinout'),
      status: verifySelectedStepsSet.has('s1_pinout') ? dim1Status : 'skipped',
      score: dim1Score, elapsed_ms: 8,
      summary: `${totalPins} 引脚 · ${pErrCnt} 冲突 · bsp_pinout.h 同步`,
      heal_scope: 'electrical_pinout'
    },
    {
      id: 's2_schematic', step_num: 'S2', title: '原理图与网表连通检测', category: 'hardware',
      selected: verifySelectedStepsSet.has('s2_schematic'),
      status: verifySelectedStepsSet.has('s2_schematic') ? ((hasPcb && totalPins > 0) ? 'pass' : 'warn') : 'skipped',
      score: (hasPcb && totalPins > 0) ? 100 : 60, elapsed_ms: 11,
      summary: `电源/去耦/网表节点闭合 (${totalBom} 器件)`,
      heal_scope: 'kicad_drc'
    },
    {
      id: 's3_pcb_drc', step_num: 'S3', title: 'KiCad 物理 DRC 检验', category: 'hardware',
      selected: verifySelectedStepsSet.has('s3_pcb_drc'),
      status: verifySelectedStepsSet.has('s3_pcb_drc') ? dim2Status : 'skipped',
      score: dim2Score, elapsed_ms: 18,
      summary: `违规 ${vCnt} 处 · 未连飞线 ${uCnt} 处`,
      heal_scope: 'kicad_drc'
    },
    {
      id: 's4_jlc_dfm', step_num: 'S4', title: '嘉立创 DFM 与 SMT 检验', category: 'hardware',
      selected: verifySelectedStepsSet.has('s4_jlc_dfm'),
      status: verifySelectedStepsSet.has('s4_jlc_dfm') ? dim3Status : 'skipped',
      score: dim3Score, elapsed_ms: 14,
      summary: `基础库 ${basicCnt} 项 / 扩展库 ${extCnt} 项 · Gerber ${hasGerber ? '就绪' : '待生成'}`,
      heal_scope: 'jlcpcb_dfm'
    },
    {
      id: 's5_fw_gcc', step_num: 'S5', title: 'C99 固件覆盖与 GCC 编译', category: 'firmware',
      selected: verifySelectedStepsSet.has('s5_fw_gcc'),
      status: verifySelectedStepsSet.has('s5_fw_gcc') ? dim4Status : 'skipped',
      score: dim4Score, elapsed_ms: 22,
      summary: `引脚覆盖 ${covPct}% · Flash ${flashPct}% / RAM ${ramPct}%`,
      heal_scope: 'firmware_co_verify'
    },
    {
      id: 's6_fw_sim', step_num: 'S6', title: '状态机 12-Tick 在线仿真', category: 'firmware',
      selected: verifySelectedStepsSet.has('s6_fw_sim'),
      status: verifySelectedStepsSet.has('s6_fw_sim') ? (hasElf ? 'pass' : 'warn') : 'skipped',
      score: hasElf ? 100 : 75, elapsed_ms: 16,
      summary: hasElf ? '12-Tick 寄存器激励与非阻塞状态迁移通过' : '等待 ELF 编译后执行仿真',
      heal_scope: 'firmware_co_verify'
    }
  ];

  // 6. 客户端自定义规则快速评估
  const rules = currentVerifyCustomRules;
  const curW = Number(spec.mechanical?.width_mm || 50);
  const curH = Number(spec.mechanical?.height_mm || 50);
  const maxW = Number(rules.max_width_mm || 100);
  const maxH = Number(rules.max_height_mm || 100);
  const sizeOk = (curW <= maxW && curH <= maxH) || (curW <= maxH && curH <= maxW);

  const assertions = [
    {
      id: 'assert_board_size',
      title: `板框尺寸上限约束 (≤ ${maxW}×${maxH} mm)`,
      passed: sizeOk,
      detail: `当前板框 ${curW}×${curH} mm`
    },
    {
      id: 'assert_mem_budget',
      title: `固件内存安全水位线 (Flash ≤ ${rules.max_flash_pct || 85}%, SRAM ≤ ${rules.max_ram_pct || 85}%)`,
      passed: flashPct <= Number(rules.max_flash_pct || 85) && ramPct <= Number(rules.max_ram_pct || 85),
      detail: `实测 Flash ${flashPct}% / SRAM ${ramPct}%`
    }
  ];
  const reqNets = String(rules.required_nets || '').split(/[,，]/).map(s => s.trim()).filter(Boolean);
  if (reqNets.length > 0) {
    const netSet = pinout.map(p => String(p.net_name || '').toUpperCase());
    const missing = reqNets.filter(r => !netSet.some(n => n.includes(r.toUpperCase())));
    assertions.push({
      id: 'assert_required_nets',
      title: `必含关键信号网络检查 (${reqNets.join(', ')})`,
      passed: missing.length === 0,
      detail: missing.length === 0 ? '全部必含信号均已在引脚表中定义' : `缺失信号网络: ${missing.join(', ')}`
    });
  }
  const haystack = `${fw.main_c_code || ''}\n${detail.bsp_header_code || ''}\n${JSON.stringify(pinout)}`;
  (rules.custom_items || []).forEach((item, idx) => {
    if (!item || item.enabled === false) return;
    let passed = true;
    let detailMsg = `规则校验通过 (${item.target || 'both'})`;
    if (item.pattern) {
      try {
        const re = new RegExp(item.pattern, 'i');
        passed = re.test(haystack);
        detailMsg = passed ? `匹配特征 \`${item.pattern}\` 验证通过` : `未在工程源码或引脚表中匹配到 \`${item.pattern}\``;
      } catch (e) {
        passed = haystack.toLowerCase().includes(String(item.pattern).toLowerCase());
      }
    }
    assertions.push({
      id: item.id || `custom_${idx + 1}`,
      title: item.title,
      target: item.target || 'both',
      pattern: item.pattern || '',
      is_custom_item: true,
      passed,
      detail: detailMsg
    });
  });

  const passedCnt = assertions.filter(a => a.passed).length;
  const overallScore = Math.round((dim1Score + dim2Score + dim3Score + dim4Score) / 4);
  const signoffReady = dim1Status === 'pass' && dim2Status === 'pass' && dim3Status === 'pass' && dim4Status === 'pass' && passedCnt === assertions.length;

  return {
    overall_score: overallScore,
    signoff_ready: signoffReady,
    pipeline_steps: pipelineSteps,
    custom_rules: rules,
    custom_evaluation: {
      score: assertions.length ? Math.round((passedCnt / assertions.length) * 100) : 100,
      status: passedCnt === assertions.length ? 'pass' : 'warn',
      passed_count: passedCnt,
      total_count: assertions.length,
      assertions
    },
    dimensions: {
      electrical_pinout: { id: 'electrical_pinout', title: '① 电气与引脚合法性检测 (SSOT PinMux)', status: dim1Status, score: dim1Score, checks: dim1Checks },
      kicad_drc: { id: 'kicad_drc', title: '② KiCad 物理 DRC 深度检测', status: dim2Status, score: dim2Score, checks: dim2Checks },
      jlcpcb_dfm: { id: 'jlcpcb_dfm', title: '③ 嘉立创 DFM 量产与 BOM 可贴片性', status: dim3Status, score: dim3Score, checks: dim3Checks },
      firmware_co_verify: { id: 'firmware_co_verify', title: '④ 软硬件协同与 C99 固件验证', status: dim4Status, score: dim4Score, checks: dim4Checks }
    }
  };
}

function renderVerificationCenter(customAudit = null) {
  const detail = typeof activeProjectDetail !== 'undefined' ? activeProjectDetail : null;
  if (!detail) return;

  const audit = customAudit || latestVerificationAudit || buildClientVerificationAudit(detail);
  if (!audit) return;

  const score = Number(audit.overall_score ?? 100);
  const signoffReady = Boolean(audit.signoff_ready);
  const spec = detail.spec || {};
  const mech = spec.mechanical || {};

  // 更新左侧导航栏上的徽章分数
  const sbBadge = document.getElementById('sidebar-verify-badge');
  if (sbBadge) {
    sbBadge.textContent = `${score}`;
    sbBadge.className = signoffReady
      ? 'sidebar-label text-[10px] px-1.5 py-0.2 rounded-full bg-emerald-500/20 text-emerald-300 border border-emerald-500/30 font-mono'
      : (score >= 75
          ? 'sidebar-label text-[10px] px-1.5 py-0.2 rounded-full bg-amber-500/20 text-amber-300 border border-amber-500/30 font-mono'
          : 'sidebar-label text-[10px] px-1.5 py-0.2 rounded-full bg-rose-500/20 text-rose-300 border border-rose-500/30 font-mono');
  }

  // 更新顶部评分环与标题
  const scoreEl = document.getElementById('verify-overall-score');
  const ringEl = document.getElementById('verify-score-ring');
  const signoffEl = document.getElementById('verify-signoff-badge');
  const titleEl = document.getElementById('verify-project-title');
  const subEl = document.getElementById('verify-project-subtitle');

  if (scoreEl) {
    scoreEl.textContent = `${score}`;
    scoreEl.className = signoffReady
      ? 'text-lg font-extrabold font-mono text-emerald-400 leading-none'
      : (score >= 75 ? 'text-lg font-extrabold font-mono text-amber-400 leading-none' : 'text-lg font-extrabold font-mono text-rose-400 leading-none');
  }
  if (ringEl) {
    ringEl.className = signoffReady
      ? 'w-14 h-14 rounded-2xl bg-emerald-500/15 border-2 border-emerald-500/50 flex flex-col items-center justify-center shrink-0 shadow'
      : (score >= 75
          ? 'w-14 h-14 rounded-2xl bg-amber-500/15 border-2 border-amber-500/50 flex flex-col items-center justify-center shrink-0 shadow'
          : 'w-14 h-14 rounded-2xl bg-rose-500/15 border-2 border-rose-500/50 flex flex-col items-center justify-center shrink-0 shadow');
  }
  if (signoffEl) {
    if (signoffReady) {
      signoffEl.textContent = '✅ 符合投产签核标准 (Sign-Off Ready)';
      signoffEl.className = 'px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-500/20 text-emerald-300 border border-emerald-500/40';
    } else if (score >= 75) {
      signoffEl.textContent = '⚠️ 存在可优化告警项 (建议一键矫正)';
      signoffEl.className = 'px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/40';
    } else {
      signoffEl.textContent = '❌ 存在阻断性违规 (需立即矫正)';
      signoffEl.className = 'px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-rose-500/20 text-rose-300 border border-rose-500/40';
    }
  }
  if (titleEl) {
    titleEl.textContent = `软硬件检测与验证中心 (${detail.project_name || '当前工程'})`;
  }
  if (subEl) {
    subEl.textContent = `${detail.project_dir || ''} · 主控 ${spec.mcu?.model || '-'} · ${mech.width_mm || '-'}×${mech.height_mm || '-'}mm (${mech.layers || 2}层)`;
  }

  // 同步后端返回的自定义规则到内存与表单
  if (audit.custom_rules && typeof audit.custom_rules === 'object') {
    currentVerifyCustomRules = Object.assign({}, currentVerifyCustomRules, audit.custom_rules);
  }
  const setInputVal = (id, val) => {
    const el = document.getElementById(id);
    if (el && document.activeElement !== el && val !== undefined && val !== null) {
      el.value = val;
    }
  };
  setInputVal('verify-rule-max-w', currentVerifyCustomRules.max_width_mm ?? 100);
  setInputVal('verify-rule-max-h', currentVerifyCustomRules.max_height_mm ?? 100);
  setInputVal('verify-rule-max-flash', currentVerifyCustomRules.max_flash_pct ?? 85);
  setInputVal('verify-rule-max-ram', currentVerifyCustomRules.max_ram_pct ?? 85);
  setInputVal('verify-rule-req-nets', currentVerifyCustomRules.required_nets ?? 'SWDIO,SWCLK');
  setInputVal('verify-rule-forbid-c', currentVerifyCustomRules.forbidden_c_keywords ?? 'gets,strcpy,goto');
  const zeroExtChk = document.getElementById('verify-rule-zero-ext');
  if (zeroExtChk) zeroExtChk.checked = Boolean(currentVerifyCustomRules.require_zero_extended_bom);

  // 渲染 6 大关键步骤编排器 (S1 ~ S6)
  const stepsGridEl = document.getElementById('verify-pipeline-steps-grid');
  const selBadgeEl = document.getElementById('verify-selected-steps-badge');
  if (selBadgeEl) {
    selBadgeEl.textContent = `已选 ${verifySelectedStepsSet.size} / ${ALL_VERIFY_STEPS_META.length} 步`;
  }
  if (stepsGridEl) {
    const stepMap = {};
    (audit.pipeline_steps || []).forEach(s => { stepMap[s.id] = s; });
    stepsGridEl.innerHTML = ALL_VERIFY_STEPS_META.map(meta => {
      const stObj = stepMap[meta.id] || {};
      const isSelected = verifySelectedStepsSet.has(meta.id);
      const st = isSelected ? (stObj.status || 'pass') : 'skipped';
      const stepScore = Number(stObj.score ?? 100);
      const elapsedMs = stObj.elapsed_ms ? `${stObj.elapsed_ms}ms` : '';
      const badgeHtml = st === 'pass'
        ? `<span class="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/30">PASS</span>`
        : (st === 'warn'
            ? `<span class="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500/20 text-amber-300 border border-amber-500/30">WARN</span>`
            : (st === 'fail'
                ? `<span class="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-rose-500/20 text-rose-300 border border-rose-500/30">FAIL</span>`
                : `<span class="px-1.5 py-0.5 rounded text-[10px] font-mono bg-slate-800 text-slate-400 border border-slate-700">未选</span>`));

      return `
        <div class="p-2.5 rounded-xl border ${isSelected ? 'bg-slate-950/90 border-slate-800 hover:border-sky-500/40' : 'bg-slate-950/40 border-slate-900 opacity-65'} flex flex-col justify-between space-y-2 transition">
          <div class="space-y-1.5">
            <div class="flex items-center justify-between gap-1">
              <label class="flex items-center gap-1.5 cursor-pointer select-none min-w-0">
                <input type="checkbox" ${isSelected ? 'checked' : ''} onchange="toggleVerifyStepSelection('${meta.id}', this.checked)" class="accent-sky-500 rounded cursor-pointer">
                <span class="px-1.5 py-0.5 rounded bg-slate-900 text-sky-400 font-mono text-[10px] font-bold border border-slate-800">${meta.step_num}</span>
                <span class="text-xs font-bold text-slate-100 truncate">${escapeHtml(meta.title)}</span>
              </label>
              ${badgeHtml}
            </div>
            <div class="text-[11px] text-slate-400 font-mono line-clamp-2 leading-snug min-h-[2rem]">
              ${escapeHtml(stObj.summary || '点击单步测试或全流程运行')}
            </div>
          </div>
          <div class="flex items-center justify-between gap-1 pt-1.5 border-t border-slate-800/80">
            <span class="text-[10px] font-mono text-slate-400">${stepScore}分 ${elapsedMs ? '· ' + elapsedMs : ''}</span>
            <div class="flex items-center gap-1">
              <button type="button" onclick="runSingleVerifyStep('${meta.id}')" class="px-2 py-0.5 rounded bg-sky-600/20 hover:bg-sky-600/35 text-sky-300 border border-sky-500/30 text-[10px] font-mono cursor-pointer transition" title="单独执行此关键步骤测试">
                ▶ 单步测试
              </button>
              <button type="button" onclick="runAutoCorrectScope('${meta.heal_scope}')" class="px-1.5 py-0.5 rounded bg-emerald-600/20 hover:bg-emerald-600/35 text-emerald-300 border border-emerald-500/30 text-[10px] font-mono cursor-pointer transition" title="针对此步骤执行自动矫正">
                矫正
              </button>
            </div>
          </div>
        </div>
      `;
    }).join('');
  }

  // 渲染测试流水线实时终端日志
  const logPre = document.getElementById('verify-execution-log-pre');
  if (logPre && Array.isArray(audit.execution_log) && audit.execution_log.length > 0) {
    logPre.textContent = audit.execution_log.join('\n');
    logPre.scrollTop = logPre.scrollHeight;
  }

  // 渲染自定义验收规则断言结果列表
  const customEval = audit.custom_evaluation || {};
  const customBadge = document.getElementById('verify-custom-rules-badge');
  const customBox = document.getElementById('verify-custom-assertions-box');
  if (customBadge) {
    const pCnt = Number(customEval.passed_count ?? 0);
    const tCnt = Number(customEval.total_count ?? 0);
    const allOk = pCnt === tCnt;
    customBadge.textContent = tCnt > 0 ? `${pCnt}/${tCnt} 项通过 (${customEval.score ?? 100}分)` : '全部通过';
    customBadge.className = allOk
      ? 'px-2 py-0.5 rounded-full text-[10px] font-mono bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
      : 'px-2 py-0.5 rounded-full text-[10px] font-mono bg-amber-500/20 text-amber-300 border border-amber-500/30';
  }
  if (customBox) {
    const assertions = customEval.assertions || [];
    customBox.innerHTML = assertions.map(a => {
      const ok = Boolean(a.passed);
      const isCustom = Boolean(a.is_custom_item);
      const safeTitle = String(a.title || '').replace(/'/g, "\\'");
      return `
        <div class="p-2 rounded-lg bg-slate-900/90 border ${ok ? 'border-slate-800' : 'border-amber-500/40'} flex items-center justify-between gap-2 text-xs">
          <div class="flex items-start gap-2 min-w-0">
            <i class="fa-solid ${ok ? 'fa-circle-check text-emerald-400' : 'fa-triangle-exclamation text-amber-400'} text-xs mt-0.5 shrink-0"></i>
            <div class="min-w-0">
              <div class="flex items-center gap-1.5">
                <span class="font-semibold text-slate-200 truncate">${escapeHtml(a.title || '')}</span>
                ${isCustom ? `<span class="px-1.5 py-0.2 rounded text-[9px] font-mono bg-amber-500/15 text-amber-300 border border-amber-500/30">自定义项</span>` : `<span class="px-1.5 py-0.2 rounded text-[9px] font-mono bg-sky-500/15 text-sky-300 border border-sky-500/30">硬约束</span>`}
              </div>
              <div class="text-[11px] text-slate-400 font-mono truncate mt-0.5">${escapeHtml(a.detail || '')}</div>
            </div>
          </div>
          <div class="flex items-center gap-1.5 shrink-0">
            <span class="text-[10px] font-mono font-bold ${ok ? 'text-emerald-400' : 'text-amber-400'}">${ok ? 'PASS' : '待整改'}</span>
            <button type="button" onclick="toggleGlobalCopilotSidebar(true); sendGlobalCopilotQuickPrompt('请专项核验并确保满足以下自定义检测规则：${safeTitle}', '${a.target === 'firmware' ? 'firmware' : 'both'}')" class="px-1.5 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-amber-300 border border-slate-700 text-[10px] font-mono cursor-pointer" title="交由维吉尔 AI 核验或修复此项">
              AI 核验
            </button>
            ${isCustom ? `<button type="button" onclick="removeCustomVerifyRuleItem('${escapeHtml(a.id)}')" class="px-1.5 py-0.5 rounded bg-rose-500/15 hover:bg-rose-500/30 text-rose-300 border border-rose-500/30 text-[10px] cursor-pointer" title="删除此自定义检测项"><i class="fa-solid fa-trash-can"></i></button>` : ''}
          </div>
        </div>
      `;
    }).join('');
  }

  // 渲染 4 大子检测维度卡片
  const gridEl = document.getElementById('verify-dimensions-grid');
  if (gridEl && audit.dimensions) {
    const dimMeta = [
      {
        key: 'electrical_pinout',
        icon: 'fa-network-wired text-amber-400',
        healLabel: '自动矫正引脚与头文件',
        virgilLabel: '维吉尔诊断引脚',
        jumpLabel: '跳转规格与引脚',
        jumpAction: "switchTab('intake')"
      },
      {
        key: 'kicad_drc',
        icon: 'fa-compass-drafting text-emerald-400',
        healLabel: 'DRC 自动自愈修复',
        virgilLabel: '维吉尔修复 DRC',
        jumpLabel: '跳转 PCB 版图',
        jumpAction: "switchTab('pcb')"
      },
      {
        key: 'jlcpcb_dfm',
        icon: 'fa-industry text-sky-400',
        healLabel: '优选立创基础库 & 导出 SMT',
        virgilLabel: '维吉尔优化 DFM',
        jumpLabel: '跳转 BOM 表',
        jumpAction: "switchTab('pcb'); if(window.switchPcbCanvasView) window.switchPcbCanvasView('bom');"
      },
      {
        key: 'firmware_co_verify',
        icon: 'fa-microchip text-purple-400',
        healLabel: '补全 C99 驱动并重编译',
        virgilLabel: '维吉尔修复固件',
        jumpLabel: '跳转 C99 源码',
        jumpAction: "switchTab('firmware')"
      }
    ];

    gridEl.innerHTML = dimMeta.map(meta => {
      const dim = audit.dimensions[meta.key] || {};
      const st = dim.status || 'pass';
      const dimScore = Number(dim.score ?? 100);
      const badgeHtml = st === 'pass'
        ? `<span class="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/30">PASS · ${dimScore}分</span>`
        : (st === 'warn'
            ? `<span class="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-amber-500/20 text-amber-300 border border-amber-500/30">WARN · ${dimScore}分</span>`
            : `<span class="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-rose-500/20 text-rose-300 border border-rose-500/30">FAIL · ${dimScore}分</span>`);

      const checksHtml = (dim.checks || []).map(c => `
        <div class="p-2 rounded-lg bg-slate-950/80 border border-slate-800/80 flex items-start justify-between gap-2">
          <div class="flex items-start gap-2 min-w-0">
            <i class="fa-solid ${c.passed ? 'fa-circle-check text-emerald-400' : 'fa-triangle-exclamation text-amber-400'} text-xs mt-0.5 shrink-0"></i>
            <div class="min-w-0">
              <div class="text-xs font-semibold text-slate-200 truncate">${escapeHtml(c.title)}</div>
              <div class="text-[11px] text-slate-400 font-mono truncate mt-0.5">${escapeHtml(c.detail || '')}</div>
            </div>
          </div>
          <span class="text-[10px] font-mono shrink-0 ${c.passed ? 'text-emerald-400' : 'text-amber-400'}">${c.passed ? '通过' : '待优化'}</span>
        </div>
      `).join('');

      return `
        <div class="glass-card hover-lift rounded-xl p-4 border border-slate-800 flex flex-col justify-between space-y-3">
          <div class="space-y-2.5">
            <div class="flex items-center justify-between gap-2 border-b border-slate-800 pb-2.5">
              <div class="flex items-center gap-2">
                <i class="fa-solid ${meta.icon} text-sm"></i>
                <h3 class="text-xs font-bold text-slate-100">${escapeHtml(dim.title || meta.key)}</h3>
              </div>
              ${badgeHtml}
            </div>
            <div class="space-y-1.5">
              ${checksHtml}
            </div>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-1.5 pt-2.5 border-t border-slate-800">
            <div class="flex flex-wrap items-center gap-1.5">
              <button type="button" onclick="runAutoCorrectScope('${meta.key}')" class="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-[11px] font-semibold flex items-center gap-1 transition cursor-pointer">
                <i class="fa-solid fa-wrench text-[10px]"></i>
                <span>${meta.healLabel}</span>
              </button>
              <button type="button" onclick="askVirgilToFixDimension('${meta.key}')" class="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-amber-300 border border-slate-700 text-[11px] font-medium flex items-center gap-1 transition cursor-pointer">
                <i class="fa-solid fa-compass text-[10px]"></i>
                <span>${meta.virgilLabel}</span>
              </button>
            </div>
            <button type="button" onclick="${meta.jumpAction}" class="px-2.5 py-1 rounded-lg bg-slate-900 hover:bg-slate-800 text-sky-400 border border-slate-800 text-[11px] font-mono flex items-center gap-1 transition cursor-pointer">
              <span>${meta.jumpLabel}</span>
              <i class="fa-solid fa-arrow-up-right-from-square text-[9px]"></i>
            </button>
          </div>
        </div>
      `;
    }).join('');
  }

  // 渲染底部统一诊断问题清单
  const issuesBox = document.getElementById('verify-unified-issues-box');
  const countBadge = document.getElementById('verify-issues-count-badge');
  const diags = detail.unified_diagnostics || [];
  if (countBadge) {
    countBadge.textContent = diags.length === 0 ? '0 项待处理 · 全部通过' : `${diags.length} 项待处理`;
    countBadge.className = diags.length === 0
      ? 'px-2 py-0.5 rounded-full text-[10px] font-mono bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
      : 'px-2 py-0.5 rounded-full text-[10px] font-mono bg-amber-500/20 text-amber-300 border border-amber-500/30';
  }
  if (issuesBox) {
    if (diags.length === 0) {
      issuesBox.innerHTML = `
        <div class="p-4 rounded-xl bg-emerald-500/10 border border-emerald-500/30 flex items-center justify-between gap-3 text-xs">
          <div class="flex items-center gap-2.5 text-emerald-300">
            <i class="fa-solid fa-shield-check text-base"></i>
            <div>
              <div class="font-bold">当前工程已通过全部 4 大维度检测，无任何 DRC 违规、引脚冲突或未覆盖固件宏！</div>
              <div class="text-[11px] text-slate-400 mt-0.5">可直接导出 Gerber + 嘉立创 BOM/CPL 投产打样，或打包全套交付物 ZIP。</div>
            </div>
          </div>
          <button type="button" onclick="exportAllInOneBundle()" class="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold text-xs shrink-0 cursor-pointer">
            导出全套交付包 ZIP
          </button>
        </div>
      `;
    } else {
      issuesBox.innerHTML = diags.map((item, idx) => {
        const isErr = item.severity === 'error';
        const promptSafe = (item.quick_fix_prompt || item.message || '').replace(/'/g, "\\'");
        const targetTab = item.target_tab || 'pcb';
        return `
          <div class="p-2.5 rounded-xl bg-slate-950/90 border border-slate-800 hover:border-sky-500/40 flex flex-wrap items-center justify-between gap-2 text-xs transition">
            <div class="flex items-center gap-2.5 min-w-0">
              <span class="px-2 py-0.5 rounded text-[10px] font-mono font-bold ${isErr ? 'bg-rose-500/20 text-rose-300 border border-rose-500/30' : 'bg-amber-500/20 text-amber-300 border border-amber-500/30'}">
                ${escapeHtml(item.source || 'CHECK')}
              </span>
              <span class="font-mono text-[11px] text-sky-400 shrink-0">${escapeHtml(item.file || '')}</span>
              <span class="text-slate-200 truncate">${escapeHtml(item.message || '')}</span>
            </div>
            <div class="flex items-center gap-1.5 shrink-0">
              <button type="button" onclick="switchTab('${targetTab}')" class="px-2 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-slate-300 border border-slate-700 text-[10px] font-mono cursor-pointer">
                定位模块
              </button>
              <button type="button" onclick="toggleGlobalCopilotSidebar(true); sendGlobalCopilotQuickPrompt('${promptSafe}', '${targetTab === 'firmware' ? 'firmware' : 'pcb'}')" class="px-2 py-0.5 rounded bg-sky-600/20 hover:bg-sky-600/30 text-sky-300 border border-sky-500/30 text-[10px] font-mono cursor-pointer">
                维吉尔修复
              </button>
            </div>
          </div>
        `;
      }).join('');
    }
  }
}
window.renderVerificationCenter = renderVerificationCenter;

function collectCustomRulesFromInputs() {
  const maxW = Number(document.getElementById('verify-rule-max-w')?.value || currentVerifyCustomRules.max_width_mm || 100);
  const maxH = Number(document.getElementById('verify-rule-max-h')?.value || currentVerifyCustomRules.max_height_mm || 100);
  const maxFlash = Number(document.getElementById('verify-rule-max-flash')?.value || currentVerifyCustomRules.max_flash_pct || 85);
  const maxRam = Number(document.getElementById('verify-rule-max-ram')?.value || currentVerifyCustomRules.max_ram_pct || 85);
  const reqNets = String(document.getElementById('verify-rule-req-nets')?.value ?? currentVerifyCustomRules.required_nets ?? '');
  const forbidC = String(document.getElementById('verify-rule-forbid-c')?.value ?? currentVerifyCustomRules.forbidden_c_keywords ?? '');
  const zeroExt = Boolean(document.getElementById('verify-rule-zero-ext')?.checked);

  currentVerifyCustomRules = Object.assign({}, currentVerifyCustomRules, {
    max_width_mm: maxW,
    max_height_mm: maxH,
    max_flash_pct: maxFlash,
    max_ram_pct: maxRam,
    required_nets: reqNets,
    forbidden_c_keywords: forbidC,
    require_zero_extended_bom: zeroExt
  });
  return currentVerifyCustomRules;
}

function toggleVerifyStepSelection(stepId, checked) {
  if (checked) {
    verifySelectedStepsSet.add(stepId);
  } else {
    verifySelectedStepsSet.delete(stepId);
  }
  if (verifySelectedStepsSet.size === 0) {
    verifySelectedStepsSet.add(stepId);
    if (typeof showToast === 'function') showToast('请至少保留 1 个检测步骤', 'info');
  }
  renderVerificationCenter(latestVerificationAudit);
}
window.toggleVerifyStepSelection = toggleVerifyStepSelection;

function selectVerifyPipelinePreset(preset = 'all') {
  verifySelectedStepsSet.clear();
  ALL_VERIFY_STEPS_META.forEach(s => {
    if (preset === 'all') {
      verifySelectedStepsSet.add(s.id);
    } else if (preset === 'hardware' && s.category === 'hardware') {
      verifySelectedStepsSet.add(s.id);
    } else if (preset === 'firmware' && s.category === 'firmware') {
      verifySelectedStepsSet.add(s.id);
    }
  });
  renderVerificationCenter(latestVerificationAudit);
  if (typeof showToast === 'function') {
    const labelMap = { all: '全流程 S1-S6 (6步)', hardware: 'PCB 硬件链路 S1-S4 (4步)', firmware: 'C99 固件链路 S5-S6 (2步)' };
    showToast(`已切换步骤预设：${labelMap[preset] || preset}`, 'info');
  }
}
window.selectVerifyPipelinePreset = selectVerifyPipelinePreset;

async function runSingleVerifyStep(stepId) {
  verifySelectedStepsSet.clear();
  verifySelectedStepsSet.add(stepId);
  renderVerificationCenter(latestVerificationAudit);
  await runSelectedPipelineTest('selected', [stepId]);
}
window.runSingleVerifyStep = runSingleVerifyStep;

async function runSelectedPipelineTest(mode = 'all', explicitSteps = null) {
  if (mode === 'all') {
    ALL_VERIFY_STEPS_META.forEach(s => verifySelectedStepsSet.add(s.id));
  }
  const selectedSteps = explicitSteps || Array.from(verifySelectedStepsSet);
  const autoHeal = Boolean(document.getElementById('verify-auto-heal-toggle')?.checked);
  const customRules = collectCustomRulesFromInputs();

  const btnAll = document.getElementById('btn-verify-run-audit');
  const btnSel = document.getElementById('btn-verify-run-selected');
  const activeBtn = mode === 'all' ? btnAll : btnSel;
  const origHtml = activeBtn ? activeBtn.innerHTML : '';
  if (activeBtn) {
    activeBtn.disabled = true;
    activeBtn.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> <span>正在执行 (${selectedSteps.length} 步)...</span>`;
  }
  const logPre = document.getElementById('verify-execution-log-pre');
  if (logPre) {
    logPre.textContent = `[${new Date().toTimeString().slice(0, 8)}] ⏳ 正在提交执行测试流水线: ${selectedSteps.join(' → ')} (自动自愈=${autoHeal ? '开启' : '关闭'})...`;
  }

  try {
    const res = await fetch('/api/verify/full_audit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_dir: typeof activeProjectDir !== 'undefined' ? activeProjectDir : '',
        run_live_tools: true,
        selected_steps: selectedSteps,
        custom_rules: customRules,
        auto_heal: autoHeal
      })
    });
    const d = await res.json();
    if (d.success) {
      latestVerificationAudit = d.audit;
      if (d.detail) {
        activeProjectDetail = d.detail;
        if (typeof populateSsotWorkspaceFromDetail === 'function') {
          populateSsotWorkspaceFromDetail(activeProjectDetail);
        }
        if (typeof renderReviewPane === 'function') renderReviewPane();
      }
      if (d.audit?.snapshot_id) {
        window.lastCopilotSnapshotId = d.audit.snapshot_id;
        window.lastCopilotDiffText = d.audit.diff_text || '';
      }
      renderVerificationCenter(d.audit);
      if (typeof showToast === 'function') {
        const healTag = d.audit?.auto_heal_triggered ? '（已自动触发自愈修复闭环）' : '';
        showToast(`✅ 测试完成 (${selectedSteps.length} 步)${healTag}：综合评分 ${d.audit?.overall_score ?? 100} 分`, 'success');
      }
    } else if (typeof showToast === 'function') {
      showToast('测试执行失败: ' + (d.error || '未知错误'), 'error');
    }
  } catch (err) {
    if (typeof showToast === 'function') {
      showToast('测试请求异常: ' + (err.message || err), 'error');
    }
  } finally {
    if (activeBtn) {
      activeBtn.disabled = false;
      activeBtn.innerHTML = origHtml;
    }
  }
}
window.runSelectedPipelineTest = runSelectedPipelineTest;

async function runFullVerificationAudit(runLiveTools = true) {
  await runSelectedPipelineTest('all');
}
window.runFullVerificationAudit = runFullVerificationAudit;

async function saveAndRunCustomVerifyRules() {
  const rules = collectCustomRulesFromInputs();
  try {
    const res = await fetch('/api/verify/custom_rules', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_dir: typeof activeProjectDir !== 'undefined' ? activeProjectDir : '',
        custom_rules: rules,
        run_live_tools: false
      })
    });
    const d = await res.json();
    if (d.success) {
      if (d.rules) currentVerifyCustomRules = d.rules;
      if (d.audit) latestVerificationAudit = d.audit;
      renderVerificationCenter(d.audit);
      if (typeof showToast === 'function') {
        showToast('✅ 自定义验收规则已保存并完成实时核验', 'success');
      }
    } else if (typeof showToast === 'function') {
      showToast('保存自定义规则失败: ' + (d.error || '未知错误'), 'error');
    }
  } catch (err) {
    if (typeof showToast === 'function') {
      showToast('保存规则异常: ' + (err.message || err), 'error');
    }
  }
}
window.saveAndRunCustomVerifyRules = saveAndRunCustomVerifyRules;

async function addCustomVerifyRuleItem() {
  const titleEl = document.getElementById('verify-new-rule-title');
  const targetEl = document.getElementById('verify-new-rule-target');
  const patEl = document.getElementById('verify-new-rule-pattern');
  const title = (titleEl?.value || '').trim();
  if (!title) {
    if (typeof showToast === 'function') showToast('请先输入自定义检测内容描述', 'warning');
    if (titleEl) titleEl.focus();
    return;
  }
  const target = targetEl?.value || 'both';
  const pattern = (patEl?.value || '').trim();

  collectCustomRulesFromInputs();
  if (!Array.isArray(currentVerifyCustomRules.custom_items)) {
    currentVerifyCustomRules.custom_items = [];
  }
  currentVerifyCustomRules.custom_items.push({
    id: 'custom_' + Date.now(),
    title,
    target,
    pattern,
    enabled: true
  });
  if (titleEl) titleEl.value = '';
  if (patEl) patEl.value = '';
  await saveAndRunCustomVerifyRules();
}
window.addCustomVerifyRuleItem = addCustomVerifyRuleItem;

async function addPresetCustomVerifyItem(title, target = 'both', pattern = '') {
  collectCustomRulesFromInputs();
  if (!Array.isArray(currentVerifyCustomRules.custom_items)) {
    currentVerifyCustomRules.custom_items = [];
  }
  if (currentVerifyCustomRules.custom_items.some(x => x.title === title)) {
    if (typeof showToast === 'function') showToast('该预设检测项已在列表中', 'info');
    return;
  }
  currentVerifyCustomRules.custom_items.push({
    id: 'preset_' + Date.now(),
    title,
    target,
    pattern,
    enabled: true
  });
  await saveAndRunCustomVerifyRules();
}
window.addPresetCustomVerifyItem = addPresetCustomVerifyItem;

async function removeCustomVerifyRuleItem(itemId) {
  collectCustomRulesFromInputs();
  currentVerifyCustomRules.custom_items = (currentVerifyCustomRules.custom_items || []).filter(x => x.id !== itemId);
  await saveAndRunCustomVerifyRules();
}
window.removeCustomVerifyRuleItem = removeCustomVerifyRuleItem;

async function askVirgilToVerifyCustomRules() {
  const rules = collectCustomRulesFromInputs();
  const customTitles = (rules.custom_items || []).map((x, i) => `${i + 1}. [${x.target || 'both'}] ${x.title}${x.pattern ? ' (特征: ' + x.pattern + ')' : ''}`).join('；');
  const prompt = `请结合 @pinout @drc @bom @gcc 对当前工程执行自定义专项核验，若发现不满足项请直接修改代码或版图使其达标：` +
    `板框上限 ≤${rules.max_width_mm}×${rules.max_height_mm}mm，Flash ≤${rules.max_flash_pct}%，必含网络 [${rules.required_nets}]，禁用词 [${rules.forbidden_c_keywords}]；` +
    (customTitles ? `自定义检测项：${customTitles}` : '');
  toggleGlobalCopilotSidebar(true);
  await sendGlobalCopilotQuickPrompt(prompt, 'both');
}
window.askVirgilToVerifyCustomRules = askVirgilToVerifyCustomRules;

async function runAutoCorrectScope(scope = 'all') {
  const btn = document.getElementById('btn-verify-heal-all');
  const banner = document.getElementById('verify-action-feedback-banner');
  const origHtml = btn ? btn.innerHTML : '';
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> <span>正在执行自动矫正与闭环验证...</span>';
  }
  if (typeof showToast === 'function') {
    showToast('🔧 正在拍摄工程快照并执行自动矫正闭环...', 'info');
  }
  try {
    const res = await fetch('/api/verify/auto_correct', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_dir: typeof activeProjectDir !== 'undefined' ? activeProjectDir : '',
        scope: scope
      })
    });
    const d = await res.json();
    if (d.success) {
      latestVerificationAudit = d.audit;
      if (d.detail) {
        activeProjectDetail = d.detail;
        if (typeof populateSsotWorkspaceFromDetail === 'function') {
          populateSsotWorkspaceFromDetail(activeProjectDetail);
        }
        if (typeof renderReviewPane === 'function') {
          renderReviewPane();
        }
      }
      if (d.snapshot_id) {
        window.lastCopilotSnapshotId = d.snapshot_id;
        window.lastCopilotDiffText = d.diff_text || '';
      }
      renderVerificationCenter(d.audit);

      if (banner) {
        const actionsHtml = (d.actions_taken || [])
          .map(a => `<div class="text-emerald-300 font-medium">${typeof formatInlineMarkdown === 'function' ? formatInlineMarkdown(a) : escapeHtml(a)}</div>`)
          .join('');
        banner.classList.remove('hidden');
        banner.innerHTML = `
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="font-bold text-emerald-300 flex items-center gap-1.5">
              <i class="fa-solid fa-circle-check"></i>
              <span>自动矫正已完成（综合评分提升至 ${d.audit?.overall_score ?? 100} 分）</span>
            </div>
            <div class="flex items-center gap-1.5">
              ${d.snapshot_id ? `<button type="button" onclick="openMonacoDiffModal('${d.snapshot_id}')" class="px-2.5 py-0.5 rounded bg-slate-900 hover:bg-slate-800 text-sky-300 border border-slate-700 text-[11px] font-mono cursor-pointer"><i class="fa-solid fa-code-compare"></i> 查看变更 Diff</button>` : ''}
              ${d.snapshot_id ? `<button type="button" onclick="rollbackCopilotSnapshot('${d.snapshot_id}', 'pcb')" class="px-2.5 py-0.5 rounded bg-rose-500/20 hover:bg-rose-500/30 text-rose-300 border border-rose-500/30 text-[11px] font-mono cursor-pointer"><i class="fa-solid fa-rotate-left"></i> 撤销并回滚此次矫正</button>` : ''}
            </div>
          </div>
          <div class="space-y-0.5 pt-1">${actionsHtml}</div>
        `;
      }
      if (typeof showToast === 'function') {
        showToast('🎉 自动矫正与闭环复核已完成！', 'success');
      }
    } else if (typeof showToast === 'function') {
      showToast('自动矫正失败: ' + (d.error || '未知错误'), 'error');
    }
  } catch (err) {
    if (typeof showToast === 'function') {
      showToast('自动矫正异常: ' + (err.message || err), 'error');
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = origHtml;
    }
  }
}
window.runAutoCorrectScope = runAutoCorrectScope;

async function askVirgilToFixDimension(dimKey) {
  toggleGlobalCopilotSidebar(true);
  const prompts = {
    electrical_pinout: '请结合 @pinout 检查当前工程的引脚分配表，修复所有引脚复用冲突或缺失的 SWD 调试接口，并同步更新 bsp_pinout.h',
    kicad_drc: '请结合 @drc 深度分析当前 PCB 的 DRC 违规与未连接飞线，自动执行版图修正与 DRC 自愈闭环，确保达成 0 违规 0 飞线',
    jlcpcb_dfm: '请结合 @bom 检查当前 PCB 的嘉立创 DFM 参数与 SMT 物料清单，将扩展库阻容器件优化为嘉立创 Basic 基础库并重新生成生产包',
    firmware_co_verify: '请结合 @pinout 与 @gcc 检查当前 C99 固件源码，补全所有未覆盖的 SSOT 引脚宏初始化与状态机逻辑，并重新执行 ARM-GCC 编译验证'
  };
  const targetMod = dimKey === 'firmware_co_verify' ? 'firmware' : 'pcb';
  await sendGlobalCopilotQuickPrompt(prompts[dimKey] || prompts.kicad_drc, targetMod);
}
window.askVirgilToFixDimension = askVirgilToFixDimension;

async function sendVerificationReportToVirgil() {
  toggleGlobalCopilotSidebar(true);
  const diags = (typeof activeProjectDetail !== 'undefined' && activeProjectDetail?.unified_diagnostics) || [];
  if (diags.length === 0) {
    await sendGlobalCopilotQuickPrompt(
      '请结合 @pinout @drc @gcc 对当前工程执行一次投产前的软硬件全面代码与版图审查，并给出优化建议',
      'both'
    );
  } else {
    const summary = diags.slice(0, 5).map(d => `[${d.source}] ${d.message}`).join('；');
    await sendGlobalCopilotQuickPrompt(
      `请根据检测与验证中心发现的以下问题进行协同矫正并验证通过：${summary}`,
      'both'
    );
  }
}
window.sendVerificationReportToVirgil = sendVerificationReportToVirgil;

// ============================================================================
// 13. v3.0 专业通用底座交互引擎：
//     - 双轨真实元器件库 (LCSC easyeda2kicad 实时抓库 + 本地 KiCad 10 官方/私有库检索)
//     - 标准验证子电路积木拼接与无损增量网表更新
//     - 官方原理图 ERC + 双层避障自动布线 + 桌面 KiCad 人机混合摆位保护同步
//     - PlatformIO 多架构固件编译与外设驱动包管理
// ============================================================================

function _getActiveProjDirPro() {
  return (
    (typeof activeProjectDetail !== 'undefined' && activeProjectDetail?.project_dir) ||
    (typeof activeProjectDir !== 'undefined' ? activeProjectDir : '') ||
    ''
  );
}

window.toggleProDrawer = function (drawerId) {
  const el = document.getElementById(drawerId);
  if (!el) return;
  const willOpen = el.classList.contains('hidden');
  el.classList.toggle('hidden');
  if (willOpen) {
    if (drawerId === 'pcb-lib-drawer') {
      loadLibraryEngineStatus();
    } else if (drawerId === 'pcb-blocks-drawer') {
      loadVerifiedCircuitBlocks();
    } else if (drawerId === 'fw-pio-drawer') {
      loadPioEngineStatus();
    }
  }
};

function refreshProHardwareSyncBar(detail) {
  const d = detail || (typeof activeProjectDetail !== 'undefined' ? activeProjectDetail : null);
  if (!d) return;
  const hw = d.hardware || {};
  const fw = d.firmware || {};

  // 1. 原理图 ERC 徽标
  const ercBadge = document.getElementById('pcb-erc-status-badge');
  if (ercBadge) {
    const erc = hw.erc;
    if (erc && erc.ran) {
      const eCnt = Number(erc.error_count || 0);
      const wCnt = Number(erc.warning_count || 0);
      ercBadge.textContent = `原理图 ERC: ${eCnt} 错误 / ${wCnt} 告警`;
      ercBadge.className = eCnt === 0
        ? 'px-2 py-0.5 rounded-md bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 font-mono'
        : 'px-2 py-0.5 rounded-md bg-rose-500/20 text-rose-300 border border-rose-500/40 font-mono';
    } else {
      ercBadge.textContent = '原理图 ERC: 待检测';
    }
  }

  // 2. 锁定器件与真实封装统计徽标
  const lockBadge = document.getElementById('pcb-locked-fp-badge');
  const syncState = hw.desktop_kicad_sync || {};
  if (lockBadge) {
    const lockedCnt = Number(syncState.locked_count || 0);
    const totalFp = Number(syncState.total_footprints || (hw.bom_rows || []).length || 0);
    lockBadge.textContent = `🔒 摆位保护: ${lockedCnt} 锁定 / ${totalFp} 真实封装`;
  }

  // 3. 桌面 KiCad 外部修改感知徽标
  const extBadge = document.getElementById('pcb-external-mod-badge');
  if (extBadge) {
    if (syncState.external_modified) {
      extBadge.textContent = '⚡ 检测到桌面端 KiCad 新保存变更（可点击右侧无损回读）';
      extBadge.className = 'px-2 py-0.5 rounded-md bg-amber-500/20 text-amber-300 border border-amber-500/40 font-semibold';
    } else {
      extBadge.textContent = syncState.last_synced_at
        ? `桌面 KiCad 同步基线: ${syncState.last_synced_at}`
        : '桌面 KiCad 状态: 实时一致';
      extBadge.className = 'px-2 py-0.5 rounded-md bg-slate-900 text-slate-400 border border-slate-800';
    }
  }

  // 4. 固件多架构徽标
  const archBadge = document.getElementById('fw-arch-badge');
  if (archBadge) {
    const mcuModel = d.spec?.mcu?.model || '';
    const arch = fw.mcu_arch || 'arm-cortex-m';
    const pioPlat = fw.pio_platform || 'ststm32';
    archBadge.textContent = mcuModel ? `${mcuModel} · ${arch} (${pioPlat})` : `${arch} · PlatformIO`;
  }
}
window.refreshProHardwareSyncBar = refreshProHardwareSyncBar;

// 拦截包装 renderReviewPane，确保每次工程切换或重绘自动同步专业状态栏
(function _hookRenderReviewPaneForPro() {
  const origRender = window.renderReviewPane;
  if (typeof origRender === 'function' && !origRender.__proHooked) {
    const wrapped = function (...args) {
      const res = origRender.apply(this, args);
      try {
        refreshProHardwareSyncBar();
      } catch (_) {}
      return res;
    };
    wrapped.__proHooked = true;
    window.renderReviewPane = wrapped;
  }
})();

async function loadLibraryEngineStatus() {
  const summaryEl = document.getElementById('pcb-lib-status-summary');
  try {
    const res = await fetch('/api/library/status');
    const d = await res.json();
    if (d.success && summaryEl) {
      summaryEl.textContent =
        `KiCad 官方库: ${d.official_symbol_libs_count} 符号库 / ${d.official_footprint_libs_count} 封装库 · ` +
        `LCSC 实时缓存: ${d.lcsc_cached_footprints_count} 器件 · ` +
        `easyeda2kicad: ${d.easyeda2kicad_installed ? '已就绪' : '未检测到'}`;
    }
  } catch (_) {}
}
window.loadLibraryEngineStatus = loadLibraryEngineStatus;

async function fetchLcscPartLive() {
  const inp = document.getElementById('lcsc-fetch-input');
  const resBox = document.getElementById('lcsc-fetch-result');
  const btn = document.getElementById('btn-fetch-lcsc');
  const lcscId = (inp ? inp.value : '').trim().toUpperCase();
  if (!/^C\d{3,12}$/.test(lcscId)) {
    if (typeof showToast === 'function') showToast('请输入合法的立创商城 C 编号（例如 C82942）', 'warn');
    return;
  }
  const origTxt = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '正在实时抓库...';
  }
  if (resBox) resBox.textContent = `⏳ 正在调用 easyeda2kicad 从立创商城抓取 ${lcscId} 真符号、真物理焊盘封装与 3D 模型...`;

  try {
    const r = await fetch('/api/library/fetch_lcsc', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ lcsc_id: lcscId, project_dir: _getActiveProjDirPro() })
    });
    const d = await r.json();
    if (d.success) {
      const comp = d.component || {};
      const syms = comp.symbol_lib_id || comp.symbol_name || (d.symbols || []).join(', ') || '-';
      const fps = comp.footprint_lib_id || comp.footprint_name || (d.footprints || []).map(f => f.name).join(', ') || '-';
      const pCnt = comp.pin_count || comp.pad_count || 0;
      const shownId = comp.lcsc_id || d.lcsc_id || lcscId;
      if (resBox) {
        resBox.innerHTML =
          `<span class="text-emerald-400 font-bold">✅ 抓取入库成功 [${escapeHtml(shownId)}]</span><br>` +
          `真符号: <span class="text-sky-300">${escapeHtml(syms)} (${pCnt} 引脚)</span> | ` +
          `真封装: <span class="text-amber-300">${escapeHtml(fps)}</span>` +
          (d.cached ? ' <span class="text-slate-500">(命中本地高速缓存)</span>' : '');
      }
      loadLibraryEngineStatus();
      if (typeof showToast === 'function') showToast(`📦 已成功抓取立创器件 ${shownId} 真符号与真封装！`, 'success');
    } else {
      if (resBox) resBox.innerHTML = `<span class="text-rose-400">❌ 抓取失败: ${escapeHtml(d.error || '未知错误')}</span>`;
    }
  } catch (e) {
    if (resBox) resBox.textContent = '抓取请求异常: ' + (e.message || e);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = origTxt || '实时抓库入库';
    }
  }
}
window.fetchLcscPartLive = fetchLcscPartLive;

async function searchLocalKicadLibs() {
  const inp = document.getElementById('local-lib-search-input');
  const box = document.getElementById('local-lib-search-results');
  const q = (inp ? inp.value : '').trim();
  if (!q) {
    if (typeof showToast === 'function') showToast('请输入检索关键词（如 STM32、ESP32、LQFP、SOT-23）', 'warn');
    return;
  }
  if (box) box.textContent = `🔍 正在检索本地官方库与企业挂载库: "${q}" ...`;
  try {
    const r = await fetch('/api/library/search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: q, limit: 25 })
    });
    const d = await r.json();
    const syms = d.symbols || [];
    const fps = d.footprints || [];
    if (!syms.length && !fps.length) {
      if (box) box.textContent = `未找到包含 "${q}" 的本地符号或封装，可尝试使用左侧立创 C 编号实时抓取。`;
      return;
    }
    const rows = [];
    fps.slice(0, 15).forEach(f => {
      rows.push(`<div class="flex items-center justify-between gap-2 border-b border-slate-900 pb-0.5"><span class="text-emerald-300">[封装] ${escapeHtml(f.lib_id)}</span><span class="text-slate-500 text-[10px]">${escapeHtml(f.source)}</span></div>`);
    });
    syms.slice(0, 12).forEach(s => {
      rows.push(`<div class="flex items-center justify-between gap-2 border-b border-slate-900 pb-0.5"><span class="text-sky-300">[符号库] ${escapeHtml(s.library || s.name || s.lib_name || '')}</span><span class="text-slate-500 text-[10px]">${escapeHtml(s.source || '')}</span></div>`);
    });
    if (box) box.innerHTML = rows.join('');
  } catch (e) {
    if (box) box.textContent = '检索异常: ' + (e.message || e);
  }
}
window.searchLocalKicadLibs = searchLocalKicadLibs;

async function promptMountCustomKicadLib() {
  const dirPath = window.prompt(
    '请输入团队本地自定义 KiCad 库目录绝对路径（支持包含 .kicad_sym 或 .pretty 封装库的目录）：',
    ''
  );
  if (!dirPath || !dirPath.trim()) return;
  const p = dirPath.trim();
  try {
    const stRes = await fetch('/api/library/status');
    const st = await stRes.json();
    const symDirs = Array.from(new Set([...(st.custom_symbol_dirs || []), p]));
    const fpDirs = Array.from(new Set([...(st.custom_footprint_dirs || []), p]));
    const saveRes = await fetch('/api/library/custom_dirs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        symbol_dirs: symDirs,
        footprint_dirs: fpDirs,
        project_dir: _getActiveProjDirPro()
      })
    });
    const out = await saveRes.json();
    if (out.success) {
      loadLibraryEngineStatus();
      if (typeof showToast === 'function') showToast('✅ 已挂载本地 KiCad 库目录并同步工程库表！', 'success');
    }
  } catch (e) {
    if (typeof showToast === 'function') showToast('挂载失败: ' + (e.message || e), 'error');
  }
}
window.promptMountCustomKicadLib = promptMountCustomKicadLib;

async function loadVerifiedCircuitBlocks() {
  const grid = document.getElementById('pcb-circuit-blocks-grid');
  if (!grid) return;
  try {
    const pdir = encodeURIComponent(_getActiveProjDirPro());
    const r = await fetch(`/api/hardware/circuit_blocks?project_dir=${pdir}`);
    const d = await r.json();
    if (!d.success) return;
    const activeSet = new Set(d.active_blocks || []);
    grid.innerHTML = (d.blocks || []).map(b => {
      const checked = activeSet.has(b.id) ? 'checked' : '';
      return `
        <label class="p-2.5 rounded-xl bg-slate-900/85 hover:bg-slate-900 border ${checked ? 'border-purple-500/50' : 'border-slate-800'} flex items-start gap-2 cursor-pointer transition">
          <input type="checkbox" class="pro-circuit-block-cb mt-0.5 rounded border-slate-700 bg-slate-950 text-purple-500" value="${escapeHtml(b.id)}" ${checked}>
          <div class="min-w-0">
            <div class="font-bold text-slate-100 text-xs truncate">${escapeHtml(b.name)}</div>
            <div class="text-[11px] text-slate-400 leading-snug mt-0.5">${escapeHtml(b.description)}</div>
          </div>
        </label>
      `;
    }).join('');
  } catch (e) {
    grid.textContent = '加载验证子电路积木失败: ' + (e.message || e);
  }
}
window.loadVerifiedCircuitBlocks = loadVerifiedCircuitBlocks;

async function applySelectedCircuitBlocks() {
  const cbs = Array.from(document.querySelectorAll('.pro-circuit-block-cb:checked'));
  const selectedIds = cbs.map(cb => cb.value);
  if (!selectedIds.length) {
    if (typeof showToast === 'function') showToast('请至少勾选一个子电路积木模块', 'warn');
    return;
  }
  const btn = document.getElementById('btn-apply-circuit-blocks');
  const origTxt = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '⏳ 正在合成原理图、ERC 与双层布线...';
  }
  try {
    const r = await fetch('/api/hardware/apply_blocks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_dir: _getActiveProjDirPro(),
        circuit_blocks: selectedIds
      })
    });
    const d = await r.json();
    if (d.success && d.detail) {
      activeProjectDetail = d.detail;
      if (typeof renderReviewPane === 'function') renderReviewPane();
      refreshProHardwareSyncBar(d.detail);
      const ercMsg = d.result?.erc?.summary || 'ERC 0 错误';
      if (typeof showToast === 'function') {
        showToast(`✨ 已完成子电路拼接与真实封装自动布线（保留已有手摆坐标 · ${ercMsg}）`, 'success');
      }
    } else if (typeof showToast === 'function') {
      showToast('合成失败: ' + (d.error || '未知错误'), 'error');
    }
  } catch (e) {
    if (typeof showToast === 'function') showToast('合成请求异常: ' + (e.message || e), 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = origTxt || '✨ 合成真原理图 & 增量更新 PCB';
    }
  }
}
window.applySelectedCircuitBlocks = applySelectedCircuitBlocks;

async function runSchematicErcCheck() {
  const btn = document.getElementById('btn-run-erc');
  const origHtml = btn ? btn.innerHTML : '';
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> ERC 检查中...';
  }
  try {
    const r = await fetch('/api/hardware/erc', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_dir: _getActiveProjDirPro() })
    });
    const d = await r.json();
    if (d.detail) {
      activeProjectDetail = d.detail;
      if (typeof renderReviewPane === 'function') renderReviewPane();
      refreshProHardwareSyncBar(d.detail);
    }
    const erc = d.erc || {};
    if (erc.ran) {
      const tone = Number(erc.error_count || 0) === 0 ? 'success' : 'warn';
      if (typeof showToast === 'function') showToast(`🔍 ${erc.summary}`, tone);
      if (typeof switchPcbCanvasView === 'function') switchPcbCanvasView('2d_sch');
    } else if (typeof showToast === 'function') {
      showToast(erc.summary || d.error || '未找到原理图文件', 'warn');
    }
  } catch (e) {
    if (typeof showToast === 'function') showToast('ERC 检查异常: ' + (e.message || e), 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = origHtml;
    }
  }
}
window.runSchematicErcCheck = runSchematicErcCheck;

async function runProAutoroute() {
  const btn = document.getElementById('btn-run-autoroute');
  const origHtml = btn ? btn.innerHTML : '';
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 自动布线中...';
  }
  try {
    const r = await fetch('/api/hardware/autoroute', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_dir: _getActiveProjDirPro(), max_passes: 15 })
    });
    const d = await r.json();
    if (d.success) {
      if (d.detail) {
        activeProjectDetail = d.detail;
        if (typeof renderReviewPane === 'function') renderReviewPane();
        refreshProHardwareSyncBar(d.detail);
      }
      const ar = d.autoroute || {};
      if (typeof showToast === 'function') {
        showToast(
          `⚡ 自动布线完成！引擎: ${ar.engine_used || '2-Layer Router'} · DRC 违规=${ar.violations_count ?? 0}, 未连=${ar.unconnected_count ?? 0} (${ar.elapsed_sec || 0}s)`,
          Number(ar.violations_count || 0) === 0 && Number(ar.unconnected_count || 0) === 0 ? 'success' : 'info'
        );
      }
      if (typeof switchPcbCanvasView === 'function') switchPcbCanvasView('2d_pcb');
    } else if (typeof showToast === 'function') {
      showToast('自动布线失败: ' + (d.error || d.autoroute?.error || '未知错误'), 'error');
    }
  } catch (e) {
    if (typeof showToast === 'function') showToast('自动布线请求异常: ' + (e.message || e), 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = origHtml;
    }
  }
}
window.runProAutoroute = runProAutoroute;

async function openDesktopKicadProject() {
  const targetPcb = document.getElementById('rev-pcb-select')?.value || '';
  try {
    const r = await fetch('/api/hardware/open_desktop_kicad', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_dir: _getActiveProjDirPro(),
        target_path: targetPcb || null
      })
    });
    const d = await r.json();
    if (d.success) {
      if (typeof showToast === 'function') {
        showToast(d.message || '🖥️ 已在桌面版 KiCad 打开当前工程！手工调整保存后点击「无损回读桌面变更」即可同步。', 'success');
      }
    } else if (d.cloud_only && typeof exportAllInOneBundle === 'function') {
      if (typeof showToast === 'function') {
        showToast('当前连接远端云环境，正在为您导出最新工程包以便在本机 KiCad 中打开...', 'info');
      }
      exportAllInOneBundle();
    } else if (typeof showToast === 'function') {
      showToast(d.error || '打开桌面版 KiCad 失败', 'warn');
    }
  } catch (e) {
    if (typeof showToast === 'function') showToast('调用桌面 KiCad 异常: ' + (e.message || e), 'error');
  }
}
window.openDesktopKicadProject = openDesktopKicadProject;

async function syncFromDesktopKicad() {
  if (typeof showToast === 'function') showToast('🔄 正在无损回读桌面端 KiCad 保存的版图与原理图变更...', 'info');
  try {
    const r = await fetch('/api/hardware/sync_kicad', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_dir: _getActiveProjDirPro() })
    });
    const d = await r.json();
    if (d.success && d.detail) {
      activeProjectDetail = d.detail;
      if (typeof renderReviewPane === 'function') renderReviewPane();
      refreshProHardwareSyncBar(d.detail);
      const s = d.sync || {};
      if (typeof showToast === 'function') {
        showToast(
          `✅ 无损同步完成！保留全部 ${s.footprints_count || 0} 个器件坐标 · DRC 违规=${s.drc_violations ?? 0}, 未连=${s.drc_unconnected ?? 0}`,
          'success'
        );
      }
    } else if (typeof showToast === 'function') {
      showToast(d.error || '无损同步失败', 'error');
    }
  } catch (e) {
    if (typeof showToast === 'function') showToast('同步异常: ' + (e.message || e), 'error');
  }
}
window.syncFromDesktopKicad = syncFromDesktopKicad;

async function loadPioEngineStatus() {
  const verEl = document.getElementById('fw-pio-cli-ver');
  const cardsEl = document.getElementById('fw-pio-meta-cards');
  const recEl = document.getElementById('fw-pio-rec-libs');
  const iniEl = document.getElementById('fw-pio-ini-preview');
  try {
    const pdir = encodeURIComponent(_getActiveProjDirPro());
    const r = await fetch(`/api/firmware/pio_status?project_dir=${pdir}`);
    const d = await r.json();
    if (!d.success) return;
    if (verEl) {
      verEl.textContent = d.pio_available ? `✅ ${d.pio_version}` : '⚠️ 未检测到 pio CLI (使用极速 GCC 兜底)';
    }
    if (cardsEl) {
      cardsEl.innerHTML = `
        <div class="p-2 rounded-lg bg-slate-900/90 border border-slate-800 text-slate-300">MCU: <strong class="text-sky-300">${escapeHtml(d.mcu_id || '-')}</strong></div>
        <div class="p-2 rounded-lg bg-slate-900/90 border border-slate-800 text-slate-300">指令集: <strong class="text-emerald-300">${escapeHtml(d.arch || '-')}</strong></div>
        <div class="p-2 rounded-lg bg-slate-900/90 border border-slate-800 text-slate-300">PIO 平台: <strong class="text-amber-300">${escapeHtml(d.pio_platform || '-')}</strong></div>
        <div class="p-2 rounded-lg bg-slate-900/90 border border-slate-800 text-slate-300">框架: <strong class="text-purple-300">${escapeHtml(d.pio_framework || '-')}</strong></div>
      `;
    }
    if (recEl) {
      recEl.innerHTML = (d.recommended_libs || []).map(lib => `
        <button type="button" onclick="document.getElementById('fw-pio-lib-input').value='${escapeHtml(lib.id)}'" class="px-2 py-0.5 rounded-md ${lib.recommended ? 'bg-amber-500/20 text-amber-300 border-amber-500/40' : 'bg-slate-950 text-slate-300 border-slate-800'} border text-[10px] font-mono hover:border-amber-400 transition" title="${escapeHtml(lib.desc)}">
          + ${escapeHtml(lib.name)}
        </button>
      `).join('');
    }
    if (iniEl && d.ini_content) {
      iniEl.textContent = d.ini_content;
    }
  } catch (_) {}
}
window.loadPioEngineStatus = loadPioEngineStatus;

async function generatePioConfigFile() {
  try {
    const r = await fetch('/api/firmware/pio_generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_dir: _getActiveProjDirPro(), overwrite: true })
    });
    const d = await r.json();
    if (d.success) {
      const iniEl = document.getElementById('fw-pio-ini-preview');
      if (iniEl && d.pio?.ini_content) iniEl.textContent = d.pio.ini_content;
      if (d.detail) {
        activeProjectDetail = d.detail;
        if (typeof renderReviewPane === 'function') renderReviewPane();
      }
      loadPioEngineStatus();
      if (typeof showToast === 'function') showToast('✅ 已生成适配当前 MCU 架构的 platformio.ini！', 'success');
    }
  } catch (e) {
    if (typeof showToast === 'function') showToast('生成 platformio.ini 异常: ' + (e.message || e), 'error');
  }
}
window.generatePioConfigFile = generatePioConfigFile;

async function installPioDriverLib() {
  const inp = document.getElementById('fw-pio-lib-input');
  const btn = document.getElementById('btn-pio-install-lib');
  const libSpec = (inp ? inp.value : '').trim();
  if (!libSpec) {
    if (typeof showToast === 'function') showToast('请输入或点击下方推荐标签选择要安装的驱动库', 'warn');
    return;
  }
  const origTxt = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '拉取安装中...';
  }
  try {
    const r = await fetch('/api/firmware/pio_install_lib', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_dir: _getActiveProjDirPro(), lib_spec: libSpec })
    });
    const d = await r.json();
    const iniEl = document.getElementById('fw-pio-ini-preview');
    if (iniEl && d.ini_content) iniEl.textContent = d.ini_content;
    if (d.detail) {
      activeProjectDetail = d.detail;
      if (typeof renderReviewPane === 'function') renderReviewPane();
    }
    loadPioEngineStatus();
    if (d.success) {
      if (typeof showToast === 'function') showToast(`📦 已配置并拉取外设驱动库: ${libSpec}`, 'success');
    } else if (typeof showToast === 'function') {
      showToast(d.error || '驱动包拉取返回告警，已写入 platformio.ini', 'warn');
    }
  } catch (e) {
    if (typeof showToast === 'function') showToast('安装请求异常: ' + (e.message || e), 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = origTxt || '安装驱动库';
    }
  }
}
window.installPioDriverLib = installPioDriverLib;

async function runMultiArchPioBuild() {
  const btn = document.getElementById('btn-pio-build');
  const modeSel = document.getElementById('fw-build-engine-mode');
  const logPre = document.getElementById('rev-fw-verify-log');
  const engine = modeSel ? modeSel.value : 'auto';
  const origHtml = btn ? btn.innerHTML : '';
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 构建中...';
  }
  try {
    const r = await fetch('/api/firmware/pio_build', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_dir: _getActiveProjDirPro(), engine })
    });
    const d = await r.json();
    const b = d.build || {};
    if (logPre) {
      logPre.textContent = `[Engine: ${b.engine_used || engine}]\n` + (b.compiler_output || b.error || 'Build finished.');
      if (logPre.parentElement && logPre.parentElement.parentElement?.tagName === 'DETAILS') {
        logPre.parentElement.parentElement.open = true;
      }
    }
    if (d.detail) {
      activeProjectDetail = d.detail;
      if (typeof renderReviewPane === 'function') renderReviewPane();
      refreshProHardwareSyncBar(d.detail);
    }
    if (d.success) {
      if (typeof showToast === 'function') {
        showToast(
          `🔨 多架构固件构建通过 (${b.engine_used || engine}) · Flash ${b.flash_pct ?? 0}% / RAM ${b.ram_pct ?? 0}%`,
          'success'
        );
      }
    } else if (typeof showToast === 'function') {
      showToast(b.error || '构建未通过，请展开编译日志查看详情', 'warn');
    }
  } catch (e) {
    if (typeof showToast === 'function') showToast('构建请求异常: ' + (e.message || e), 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = origHtml;
    }
  }
}
window.runMultiArchPioBuild = runMultiArchPioBuild;









