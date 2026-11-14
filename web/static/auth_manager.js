/**
 * Vulcan Studio — 多用户身份认证与角色权限管理中心 (Auth & Admin User Console)
 *
 * 职责：
 *   1. 登录门禁拦截：未登录状态下锁定全屏登录界面 (#vulcan-login-gate)，阻断未授权工作区加载。
 *   2. 全局请求注入：自动为 `/api/*` 请求附加 `X-Vulcan-Token` 与同源 Cookie，并在会话 401 失效时自动唤起重新登录。
 *   3. 角色权限适配：区分系统管理员 (`admin`) 与普通研发用户 (`user`)，按角色控制「👥 用户管理」入口与全局系统配置写权限。
 *   4. 管理员用户控制台：支持在线创建普通用户/管理员、重置密码、启用/停用账号、删除账号及查看各用户独立工作空间工程数量。
 */
(function () {
  const TOKEN_STORAGE_KEY = 'VULCAN_AUTH_TOKEN';
  const USER_STORAGE_KEY = 'VULCAN_CURRENT_USER';

  window.VULCAN_CURRENT_USER = null;
  let _authState = 'checking'; // 'checking' | 'authenticated' | 'unauthenticated'

  const _origFetch = window.fetch.bind(window);

  let _resolveAuthGate;
  const _authGatePromise = new Promise(function (resolve) {
    _resolveAuthGate = resolve;
  });
  window.authGatePromise = _authGatePromise;

  function isAuthEndpoint(urlStr) {
    return (
      urlStr.indexOf('/api/auth/login') !== -1 ||
      urlStr.indexOf('/api/auth/logout') !== -1 ||
      urlStr.indexOf('/api/auth/me') !== -1
    );
  }

  // 包装全局 fetch：等待初始鉴权状态确认，自动注入令牌并拦截 401 过期会话
  window.fetch = async function (input, init) {
    const urlStr = typeof input === 'string' ? input : (input && input.url ? input.url : '');
    const isApi = urlStr.indexOf('/api/') !== -1;

    if (isApi && !isAuthEndpoint(urlStr)) {
      if (_authState === 'checking') {
        await _authGatePromise;
      }
      if (_authState === 'unauthenticated') {
        return new Response(
          JSON.stringify({ success: false, auth_required: true, projects: [], installed: [] }),
          { status: 401, headers: { 'Content-Type': 'application/json' } }
        );
      }
    }

    const opts = init ? Object.assign({}, init) : {};
    if (isApi) {
      const headers = new Headers(opts.headers || {});
      const tok = localStorage.getItem(TOKEN_STORAGE_KEY) || '';
      if (tok) {
        headers.set('X-Vulcan-Token', tok);
      }
      opts.headers = headers;
      if (!opts.credentials) {
        opts.credentials = 'same-origin';
      }
    }

    const resp = await _origFetch(input, opts);
    if (isApi && !isAuthEndpoint(urlStr) && resp.status === 401) {
      handleSessionExpired('登录会话已失效或账号权限已变更，请重新登录');
    }
    return resp;
  };

  function showLoginGate(reasonMsg) {
    const gate = document.getElementById('vulcan-login-gate');
    if (gate) {
      gate.classList.remove('hidden');
      gate.classList.add('flex');
    }
    if (reasonMsg) {
      setLoginError(reasonMsg);
    }
    setTimeout(function () {
      const uInput = document.getElementById('vulcan-login-username');
      if (uInput) uInput.focus();
    }, 60);
  }

  function hideLoginGate() {
    const gate = document.getElementById('vulcan-login-gate');
    if (gate) {
      gate.classList.add('hidden');
      gate.classList.remove('flex');
    }
  }

  function setLoginError(msg) {
    const box = document.getElementById('vulcan-login-error');
    if (!box) return;
    if (!msg) {
      box.classList.add('hidden');
      box.textContent = '';
    } else {
      box.classList.remove('hidden');
      box.textContent = msg;
    }
  }

  function handleSessionExpired(msg) {
    _authState = 'unauthenticated';
    window.VULCAN_CURRENT_USER = null;
    localStorage.removeItem(TOKEN_STORAGE_KEY);
    localStorage.removeItem(USER_STORAGE_KEY);
    showLoginGate(msg);
  }

  function escapeHtmlSafe(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function applyUserRoleToUI(user) {
    if (!user) return;
    window.VULCAN_CURRENT_USER = user;
    const isAdmin = user.role === 'admin';

    const bar = document.getElementById('header-user-account-bar');
    const nameEl = document.getElementById('header-user-display-name');
    const roleEl = document.getElementById('header-user-role-badge');
    const adminBtn = document.getElementById('btn-open-admin-users');
    const sidebarAdminBtn = document.getElementById('sidebar-btn-admin-users');

    if (bar) bar.classList.remove('hidden');
    if (nameEl) {
      nameEl.textContent = user.display_name || user.username;
      nameEl.title = '登录账号: ' + user.username + ' | 工作空间: ' + (user.workspace_root || '');
    }
    if (roleEl) {
      roleEl.textContent = isAdmin ? '管理员' : '普通用户';
      roleEl.className = isAdmin
        ? 'px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/40'
        : 'px-1.5 py-0.5 rounded text-[10px] font-semibold bg-emerald-500/20 text-emerald-300 border border-emerald-500/40';
    }
    if (adminBtn) {
      if (isAdmin) {
        adminBtn.classList.remove('hidden');
        adminBtn.classList.add('inline-flex');
      } else {
        adminBtn.classList.add('hidden');
        adminBtn.classList.remove('inline-flex');
      }
    }
    if (sidebarAdminBtn) {
      if (isAdmin) {
        sidebarAdminBtn.classList.remove('hidden');
        sidebarAdminBtn.classList.add('flex');
      } else {
        sidebarAdminBtn.classList.add('hidden');
        sidebarAdminBtn.classList.remove('flex');
      }
    }

    // 普通用户隐藏宿主机 Finder 目录选择器并提示独立沙箱模式
    const nativeFolderBtn = document.getElementById('btn-pick-native-folder');
    if (nativeFolderBtn) {
      if (!isAdmin) {
        nativeFolderBtn.classList.add('hidden');
      } else {
        nativeFolderBtn.classList.remove('hidden');
      }
    }
    const pathInput = document.getElementById('open-folder-path-input');
    if (pathInput && !isAdmin) {
      pathInput.placeholder = '输入您个人空间下的工程目录名 (例如: sensor-board-v2)';
    }

    // 普通用户隐藏命令行代理调度卡片
    const dispCard = document.getElementById('agent-dispatcher-card');
    if (dispCard) {
      if (!isAdmin) {
        dispCard.classList.add('hidden');
      } else {
        dispCard.classList.remove('hidden');
      }
    }

    // 普通用户只读锁定系统设置 pane-config
    const paneConfig = document.getElementById('pane-config');
    if (paneConfig) {
      const inputs = paneConfig.querySelectorAll('input, select, textarea');
      inputs.forEach(el => {
        el.disabled = !isAdmin;
      });
      const saveBtn = paneConfig.querySelector('button[onclick*="saveGlobalPlatformConfig"]');
      if (saveBtn) {
        saveBtn.classList.toggle('hidden', !isAdmin);
      }
      let roBanner = document.getElementById('pane-config-readonly-banner');
      if (!isAdmin) {
        if (!roBanner) {
          roBanner = document.createElement('div');
          roBanner.id = 'pane-config-readonly-banner';
          roBanner.className = 'p-3 rounded-xl bg-amber-500/10 border border-amber-500/30 text-amber-300 text-xs flex items-center gap-2 mb-4';
          roBanner.innerHTML = '<i class="fa-solid fa-lock text-sm"></i> <span>当前以普通研发用户登录，系统与模型配置处于只读状态。如需修改请联系管理员。</span>';
          paneConfig.insertBefore(roBanner, paneConfig.firstChild);
        }
      } else if (roBanner) {
        roBanner.remove();
      }
    }

    // 隐藏遗留授权设置徽章
    const cloudBadge = document.getElementById('header-cloud-mode-badge');
    if (cloudBadge) {
      cloudBadge.classList.add('hidden');
      cloudBadge.style.display = 'none';
    }
  }

  async function bootstrapAuthCheck() {
    try {
      const headers = {};
      const savedTok = localStorage.getItem(TOKEN_STORAGE_KEY) || '';
      if (savedTok) {
        headers['X-Vulcan-Token'] = savedTok;
      }
      const res = await _origFetch('/api/auth/me', {
        method: 'GET',
        headers: headers,
        credentials: 'same-origin'
      });
      const data = await res.json();
      if (res.ok && data && data.authenticated && data.user) {
        _authState = 'authenticated';
        localStorage.setItem(USER_STORAGE_KEY, JSON.stringify(data.user));
        hideLoginGate();
        applyUserRoleToUI(data.user);
        _resolveAuthGate(true);
        return;
      }
    } catch (e) {
      console.warn('Auth check error:', e);
    }

    _authState = 'unauthenticated';
    localStorage.removeItem(TOKEN_STORAGE_KEY);
    localStorage.removeItem(USER_STORAGE_KEY);
    showLoginGate('');
    _resolveAuthGate(false);
  }

  // 立即发起鉴权探测
  bootstrapAuthCheck();

  document.addEventListener('DOMContentLoaded', function () {
    if (window.VULCAN_CURRENT_USER) {
      hideLoginGate();
      applyUserRoleToUI(window.VULCAN_CURRENT_USER);
    } else if (_authState === 'unauthenticated') {
      showLoginGate('');
    }
  });

  // ===========================================================================
  // 1. 登录与退出交互函数
  // ===========================================================================
  window.toggleLoginPasswordVisibility = function () {
    const pwInput = document.getElementById('vulcan-login-password');
    const icon = document.getElementById('vulcan-login-pw-eye');
    if (!pwInput) return;
    if (pwInput.type === 'password') {
      pwInput.type = 'text';
      if (icon) icon.className = 'fa-regular fa-eye-slash text-xs';
    } else {
      pwInput.type = 'password';
      if (icon) icon.className = 'fa-regular fa-eye text-xs';
    }
  };

  window.submitVulcanLogin = async function (evt) {
    if (evt && typeof evt.preventDefault === 'function') {
      evt.preventDefault();
    }
    const uInput = document.getElementById('vulcan-login-username');
    const pInput = document.getElementById('vulcan-login-password');
    const btn = document.getElementById('btn-vulcan-login-submit');

    const username = (uInput ? uInput.value : '').trim();
    const password = pInput ? pInput.value : '';

    if (!username || !password) {
      setLoginError('请输入用户名和登录密码');
      return;
    }

    setLoginError('');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-1.5"></i> 正在验证身份...';
    }

    try {
      const res = await _origFetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ username: username, password: password })
      });
      const data = await res.json();
      if (!res.ok || !data.success) {
        setLoginError(data.error || '用户名或密码错误');
        if (btn) {
          btn.disabled = false;
          btn.innerHTML = '<i class="fa-solid fa-right-to-bracket mr-1.5"></i> 登录平台';
        }
        return;
      }

      if (data.token) {
        localStorage.setItem(TOKEN_STORAGE_KEY, data.token);
      }
      if (data.user) {
        localStorage.setItem(USER_STORAGE_KEY, JSON.stringify(data.user));
      }
      window.location.reload();
    } catch (err) {
      setLoginError('网络请求异常，请检查服务器连接: ' + err.message);
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = '<i class="fa-solid fa-right-to-bracket mr-1.5"></i> 登录平台';
      }
    }
  };

  window.logoutVulcanUser = async function () {
    if (!confirm('确认退出当前登录账号吗？')) return;
    try {
      await _origFetch('/api/auth/logout', {
        method: 'POST',
        credentials: 'same-origin'
      });
    } catch (e) {}
    localStorage.removeItem(TOKEN_STORAGE_KEY);
    localStorage.removeItem(USER_STORAGE_KEY);
    window.location.reload();
  };

  // ===========================================================================
  // 2. 个人修改密码弹窗
  // ===========================================================================
  window.openChangePasswordModal = function () {
    const modal = document.getElementById('vulcan-change-pw-modal');
    if (!modal) return;
    const oldEl = document.getElementById('cpw-old-password');
    const newEl = document.getElementById('cpw-new-password');
    const confEl = document.getElementById('cpw-confirm-password');
    const msgEl = document.getElementById('cpw-status-msg');
    if (oldEl) oldEl.value = '';
    if (newEl) newEl.value = '';
    if (confEl) confEl.value = '';
    if (msgEl) {
      msgEl.className = 'hidden';
      msgEl.textContent = '';
    }
    modal.classList.remove('hidden');
    modal.classList.add('flex');
  };

  window.closeChangePasswordModal = function () {
    const modal = document.getElementById('vulcan-change-pw-modal');
    if (!modal) return;
    modal.classList.add('hidden');
    modal.classList.remove('flex');
  };

  window.submitChangeOwnPassword = async function () {
    const oldPw = (document.getElementById('cpw-old-password') || {}).value || '';
    const newPw = (document.getElementById('cpw-new-password') || {}).value || '';
    const confPw = (document.getElementById('cpw-confirm-password') || {}).value || '';
    const msgEl = document.getElementById('cpw-status-msg');

    function showMsg(text, ok) {
      if (!msgEl) return;
      msgEl.className = ok
        ? 'p-2.5 rounded-lg bg-emerald-500/15 border border-emerald-500/40 text-xs text-emerald-300'
        : 'p-2.5 rounded-lg bg-rose-500/15 border border-rose-500/40 text-xs text-rose-300';
      msgEl.textContent = text;
    }

    if (!oldPw || !newPw) {
      showMsg('请填写原密码与新密码', false);
      return;
    }
    if (newPw.length < 6) {
      showMsg('新密码长度不能少于 6 位字符', false);
      return;
    }
    if (newPw !== confPw) {
      showMsg('两次输入的新密码不一致', false);
      return;
    }

    try {
      const res = await window.fetch('/api/auth/change_password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ old_password: oldPw, new_password: newPw })
      });
      const data = await res.json();
      if (!data.success) {
        showMsg(data.error || '密码修改失败', false);
        return;
      }
      if (data.token) {
        localStorage.setItem(TOKEN_STORAGE_KEY, data.token);
      }
      showMsg('✅ 密码修改成功！', true);
      setTimeout(closeChangePasswordModal, 900);
    } catch (e) {
      showMsg('请求失败: ' + e.message, false);
    }
  };

  // ===========================================================================
  // 3. 管理员专属：用户管理中心 (#vulcan-admin-users-modal)
  // ===========================================================================
  window.openAdminUsersModal = async function () {
    if (!window.VULCAN_CURRENT_USER || window.VULCAN_CURRENT_USER.role !== 'admin') {
      alert('权限不足：仅管理员可访问用户管理控制台');
      return;
    }
    const modal = document.getElementById('vulcan-admin-users-modal');
    if (!modal) return;
    modal.classList.remove('hidden');
    modal.classList.add('flex');
    const feedback = document.getElementById('admin-user-action-feedback');
    if (feedback) {
      feedback.className = 'hidden';
      feedback.innerHTML = '';
    }
    await loadAdminUsersList();
  };

  window.closeAdminUsersModal = function () {
    const modal = document.getElementById('vulcan-admin-users-modal');
    if (!modal) return;
    modal.classList.add('hidden');
    modal.classList.remove('flex');
  };

  function showAdminFeedback(html, isSuccess) {
    const el = document.getElementById('admin-user-action-feedback');
    if (!el) return;
    el.className = isSuccess
      ? 'p-3 rounded-xl bg-emerald-500/15 border border-emerald-500/40 text-xs text-emerald-200'
      : 'p-3 rounded-xl bg-rose-500/15 border border-rose-500/40 text-xs text-rose-200';
    el.innerHTML = html;
  }

  window.generateRandomUserPassword = function () {
    const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789@#';
    let out = '';
    for (let i = 0; i < 10; i++) {
      out += chars.charAt(Math.floor(Math.random() * chars.length));
    }
    const pwEl = document.getElementById('admin-new-password');
    if (pwEl) {
      pwEl.type = 'text';
      pwEl.value = out;
    }
  };

  window.loadAdminUsersList = async function () {
    const tbody = document.getElementById('admin-users-table-body');
    const countBadge = document.getElementById('admin-users-count-badge');
    if (!tbody) return;

    tbody.innerHTML = '<tr><td colspan="6" class="px-4 py-6 text-center text-slate-400 text-xs"><i class="fa-solid fa-spinner fa-spin mr-1.5"></i>正在加载用户列表...</td></tr>';

    try {
      const res = await window.fetch('/api/admin/users');
      const data = await res.json();
      if (!data.success) {
        tbody.innerHTML = `<tr><td colspan="6" class="px-4 py-6 text-center text-rose-400 text-xs">${escapeHtmlSafe(data.error || '加载失败')}</td></tr>`;
        return;
      }
      const users = data.users || [];
      if (countBadge) {
        countBadge.textContent = `共 ${users.length} 个账号`;
      }
      if (!users.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="px-4 py-6 text-center text-slate-400 text-xs">暂无用户</td></tr>';
        return;
      }

      tbody.innerHTML = users.map(function (u) {
        const isRootAdmin = u.username === 'admin';
        const isAdminRole = u.role === 'admin';
        const roleBadge = isAdminRole
          ? '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/40">管理员</span>'
          : '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-sky-500/20 text-sky-300 border border-sky-500/40">普通用户</span>';
        const statusBadge = u.active
          ? '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/20 text-emerald-300 border border-emerald-500/30">正常启用</span>'
          : '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-500/20 text-rose-300 border border-rose-500/30">已停用</span>';

        const toggleBtn = isRootAdmin
          ? ''
          : `<button type="button" onclick="toggleAdminUserActive('${escapeHtmlSafe(u.username)}', ${!u.active})" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-[11px] ${u.active ? 'text-amber-300' : 'text-emerald-300'} border border-slate-700 transition">${u.active ? '停用' : '启用'}</button>`;

        const delBtn = isRootAdmin
          ? ''
          : `<button type="button" onclick="deleteAdminUserAccount('${escapeHtmlSafe(u.username)}')" class="px-2 py-1 rounded bg-rose-500/15 hover:bg-rose-500/25 text-[11px] text-rose-300 border border-rose-500/30 transition">删除</button>`;

        return `
          <tr class="border-b border-slate-800/80 hover:bg-slate-800/40 transition">
            <td class="px-3 py-2.5">
              <div class="font-mono font-bold text-slate-100 text-xs">${escapeHtmlSafe(u.username)}</div>
              <div class="text-[11px] text-slate-400">${escapeHtmlSafe(u.display_name || '')}</div>
            </td>
            <td class="px-3 py-2.5">${roleBadge}</td>
            <td class="px-3 py-2.5">${statusBadge}</td>
            <td class="px-3 py-2.5 font-mono text-[11px] text-slate-300">
              <div>${u.project_count || 0} 个工程</div>
              <div class="text-[10px] text-slate-500 truncate max-w-[180px]" title="${escapeHtmlSafe(u.workspace_root || '')}">${isAdminRole ? '全局主工作空间' : ('users/' + escapeHtmlSafe(u.username))}</div>
            </td>
            <td class="px-3 py-2.5 font-mono text-[11px] text-slate-400">
              <div>${escapeHtmlSafe(u.last_login_at || '尚未登录')}</div>
              <div class="text-[10px] text-slate-500">创建: ${escapeHtmlSafe((u.created_at || '').slice(0, 10))}</div>
            </td>
            <td class="px-3 py-2.5 text-right space-x-1 whitespace-nowrap">
              <button type="button" onclick="promptAdminResetPassword('${escapeHtmlSafe(u.username)}')" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-[11px] text-sky-300 border border-slate-700 transition">重置密码</button>
              ${toggleBtn}
              ${delBtn}
            </td>
          </tr>
        `;
      }).join('');
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="px-4 py-6 text-center text-rose-400 text-xs">加载异常: ${escapeHtmlSafe(err.message)}</td></tr>`;
    }
  };

  window.submitAdminCreateUser = async function () {
    const uEl = document.getElementById('admin-new-username');
    const pEl = document.getElementById('admin-new-password');
    const nEl = document.getElementById('admin-new-displayname');
    const rEl = document.getElementById('admin-new-role');

    const username = (uEl ? uEl.value : '').trim();
    const password = pEl ? pEl.value : '';
    const displayName = (nEl ? nEl.value : '').trim();
    const role = rEl ? rEl.value : 'user';

    if (!username || !password) {
      showAdminFeedback('请填写新建用户的「登录用户名」和「初始密码」（至少 6 位）', false);
      return;
    }

    try {
      const res = await window.fetch('/api/admin/users/create', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          username: username,
          password: password,
          display_name: displayName,
          role: role
        })
      });
      const data = await res.json();
      if (!data.success) {
        showAdminFeedback(escapeHtmlSafe(data.error || '创建用户失败'), false);
        return;
      }

      const createdUser = (data.user && data.user.username) || username;
      showAdminFeedback(
        `<div class="flex flex-wrap items-center justify-between gap-2">
          <span>✅ <strong>${escapeHtmlSafe(data.message)}</strong> — 用户名: <code class="px-1.5 py-0.5 rounded bg-slate-900 text-sky-300 font-mono">${escapeHtmlSafe(createdUser)}</code> 初始密码: <code class="px-1.5 py-0.5 rounded bg-slate-900 text-amber-300 font-mono">${escapeHtmlSafe(password)}</code></span>
        </div>`,
        true
      );
      if (uEl) uEl.value = '';
      if (pEl) pEl.value = '';
      if (nEl) nEl.value = '';
      if (rEl) rEl.value = 'user';
      await loadAdminUsersList();
    } catch (e) {
      showAdminFeedback('创建失败: ' + escapeHtmlSafe(e.message), false);
    }
  };

  window.promptAdminResetPassword = async function (targetUsername) {
    const newPw = prompt(`请输入用户 [${targetUsername}] 的新登录密码（不少于 6 位字符）：`);
    if (newPw === null) return;
    if (newPw.length < 6) {
      alert('新密码长度不能少于 6 位字符');
      return;
    }
    try {
      const res = await window.fetch('/api/admin/users/reset_password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: targetUsername, new_password: newPw })
      });
      const data = await res.json();
      if (!data.success) {
        showAdminFeedback(escapeHtmlSafe(data.error || '重置密码失败'), false);
        return;
      }
      showAdminFeedback(`✅ ${escapeHtmlSafe(data.message)}`, true);
      await loadAdminUsersList();
    } catch (e) {
      showAdminFeedback('重置密码异常: ' + escapeHtmlSafe(e.message), false);
    }
  };

  window.toggleAdminUserActive = async function (targetUsername, nextActive) {
    try {
      const res = await window.fetch('/api/admin/users/toggle_active', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: targetUsername, active: Boolean(nextActive) })
      });
      const data = await res.json();
      if (!data.success) {
        showAdminFeedback(escapeHtmlSafe(data.error || '状态更新失败'), false);
        return;
      }
      showAdminFeedback(`✅ ${escapeHtmlSafe(data.message)}`, true);
      await loadAdminUsersList();
    } catch (e) {
      showAdminFeedback('操作失败: ' + escapeHtmlSafe(e.message), false);
    }
  };

  window.deleteAdminUserAccount = async function (targetUsername) {
    if (!confirm(`确定要删除用户账号 [${targetUsername}] 吗？\n（默认保留该用户的历史工程目录归档，账号将立即无法登录）`)) {
      return;
    }
    try {
      const res = await window.fetch('/api/admin/users/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: targetUsername, delete_workspace: false })
      });
      const data = await res.json();
      if (!data.success) {
        showAdminFeedback(escapeHtmlSafe(data.error || '删除失败'), false);
        return;
      }
      showAdminFeedback(`✅ ${escapeHtmlSafe(data.message)}`, true);
      await loadAdminUsersList();
    } catch (e) {
      showAdminFeedback('删除失败: ' + escapeHtmlSafe(e.message), false);
    }
  };
})();
