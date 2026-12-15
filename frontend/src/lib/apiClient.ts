const TOKEN_KEY = 'VULCAN_AUTH_TOKEN';
const USER_KEY = 'VULCAN_CURRENT_USER';
const CLOUD_BASE_KEY = 'TURBOPCB_CLOUD_API_BASE';

declare global {
  interface Window {
    TURBOPCB_CLOUD_API_BASE?: string;
    __TAURI_INTERNALS__?: unknown;
    __TAURI__?: {
      core?: {
        invoke: <T = unknown>(cmd: string, args?: Record<string, unknown>) => Promise<T>;
      };
    };
  }
}

let onUnauthorizedCallback: (() => void) | null = null;
let bridgeWs: WebSocket | null = null;
let bridgeHeartbeatTimer: number | null = null;

export function setOnUnauthorized(cb: () => void) {
  onUnauthorizedCallback = cb;
}

export function getStoredToken(): string {
  return localStorage.getItem(TOKEN_KEY) || '';
}

export function setStoredToken(token: string) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

export function clearStoredAuth() {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
  stopDesktopEdaBridge();
}

export function getCloudApiBase(): string {
  const stored = (localStorage.getItem(CLOUD_BASE_KEY) || '').trim();
  if (stored) return stored.replace(/\/+$/, '');
  const injected = (typeof window !== 'undefined' && window.TURBOPCB_CLOUD_API_BASE) || '';
  return injected.trim().replace(/\/+$/, '');
}

export function setCloudApiBase(url: string) {
  const clean = url.trim().replace(/\/+$/, '');
  if (clean) localStorage.setItem(CLOUD_BASE_KEY, clean);
  else localStorage.removeItem(CLOUD_BASE_KEY);
}

export function resolveApiUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) return path;
  const base = getCloudApiBase();
  return base ? `${base}${path.startsWith('/') ? path : `/${path}`}` : path;
}

export function isTauriDesktop(): boolean {
  return typeof window !== 'undefined' && Boolean(window.__TAURI_INTERNALS__ || window.__TAURI__?.core?.invoke);
}

export async function invokeTauri<T = unknown>(cmd: string, args?: Record<string, unknown>): Promise<T | null> {
  const inv = typeof window !== 'undefined' ? window.__TAURI__?.core?.invoke : undefined;
  if (!inv) return null;
  return inv<T>(cmd, args);
}

export function stopDesktopEdaBridge() {
  if (bridgeHeartbeatTimer !== null) {
    window.clearInterval(bridgeHeartbeatTimer);
    bridgeHeartbeatTimer = null;
  }
  if (bridgeWs) {
    try {
      bridgeWs.close();
    } catch {
      // ignore
    }
    bridgeWs = null;
  }
}

/**
 * 在 Tauri 桌面客户端中建立到云端后端的反向 WebSocket 桥接：
 * - 自动探测本机嘉立创 EDA 专业版 CLI (`lceda-pro`) 状态并上报心跳
 * - 实时承接云端下发的 `eda_cli_rpc` 白名单指令并回传执行结果
 */
export function startDesktopEdaBridge(onStatusChange?: () => void) {
  if (typeof window === 'undefined' || !isTauriDesktop()) return;
  const token = getStoredToken();
  if (!token) return;
  if (bridgeWs && (bridgeWs.readyState === WebSocket.OPEN || bridgeWs.readyState === WebSocket.CONNECTING)) {
    return;
  }

  const base = getCloudApiBase() || window.location.origin;
  const wsProto = base.startsWith('https://') ? 'wss://' : 'ws://';
  const hostPart = base.replace(/^https?:\/\//i, '').replace(/\/+$/, '');
  const wsUrl = `${wsProto}${hostPart}/api/eda/bridge/ws?token=${encodeURIComponent(token)}&os=tauri_desktop`;

  try {
    const ws = new WebSocket(wsUrl);
    bridgeWs = ws;

    const sendHeartbeat = async () => {
      if (ws.readyState !== WebSocket.OPEN) return;
      try {
        const probe = await invokeTauri<{
          bridge_protocol: string;
          cli_ready: boolean;
          api_gateway_ready: boolean;
          api_gateway_url: string;
          lceda_bin: string;
          lceda_version: string;
          os: string;
        }>('detect_lceda_cli');
        ws.send(
          JSON.stringify({
            type: 'heartbeat',
            metadata: {
              client_version: '1.0.0',
              os: probe?.os || 'desktop',
              bridge_protocol: probe?.bridge_protocol || 'none',
              lceda_cli_ready: Boolean(probe?.cli_ready),
              api_gateway_ready: Boolean(probe?.api_gateway_ready),
              api_gateway_url: probe?.api_gateway_url || '',
              lceda_bin: probe?.lceda_bin || '',
              lceda_version: probe?.lceda_version || '',
            },
          }),
        );
      } catch {
        // non-fatal
      }
    };

    ws.onopen = () => {
      void sendHeartbeat();
      onStatusChange?.();
      if (bridgeHeartbeatTimer !== null) window.clearInterval(bridgeHeartbeatTimer);
      bridgeHeartbeatTimer = window.setInterval(() => void sendHeartbeat(), 25000);
    };

    ws.onmessage = async (ev) => {
      try {
        const msg = JSON.parse(String(ev.data || '{}')) as {
          type?: string;
          request_id?: string;
          bridge_protocol?: string;
          action?: string;
          payload?: { subcommand?: string; args?: string[]; code?: string; stage?: string; bridge_protocol?: string };
        };
        if (msg.type === 'eda_cli_rpc' && msg.request_id) {
          const proto = msg.payload?.bridge_protocol || msg.bridge_protocol || 'native_cli';
          try {
            let execRes: unknown;
            if (proto === 'api_gateway' && msg.payload?.code) {
              execRes = await invokeTauri('run_api_gateway_script', {
                gateway_url: 'http://127.0.0.1:18666',
                code: msg.payload.code,
                stage: msg.payload.stage || msg.action || 'invoke',
              });
            } else {
              const subcmd = msg.payload?.subcommand || msg.action || 'doctor';
              const cliArgs = Array.isArray(msg.payload?.args)
                ? msg.payload!.args!
                : msg.payload?.code
                  ? ['--code', msg.payload.code]
                  : [];
              execRes = await invokeTauri('run_lceda_cli_command', {
                subcommand: subcmd,
                args: cliArgs,
              });
            }
            ws.send(JSON.stringify({ type: 'rpc_result', request_id: msg.request_id, result: execRes }));
          } catch (err) {
            ws.send(
              JSON.stringify({
                type: 'rpc_result',
                request_id: msg.request_id,
                result: { success: false, error: String(err) },
              }),
            );
          }
        }
      } catch {
        // ignore malformed frame
      }
    };

    ws.onclose = () => {
      if (bridgeWs === ws) bridgeWs = null;
      if (bridgeHeartbeatTimer !== null) {
        window.clearInterval(bridgeHeartbeatTimer);
        bridgeHeartbeatTimer = null;
      }
    };
  } catch {
    // WebSocket unavailable
  }
}

export interface ApiFetchOptions extends RequestInit {
  skipAuthRedirect?: boolean;
}

export async function apiFetch<T = Record<string, unknown>>(
  url: string,
  options: ApiFetchOptions = {},
): Promise<T> {
  const { skipAuthRedirect, ...init } = options;
  const headers = new Headers(init.headers || {});
  const tok = getStoredToken();
  if (tok) {
    headers.set('X-Vulcan-Token', tok);
  }
  if (getCloudApiBase()) {
    headers.set('X-Cloud-Mode', '1');
  }
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const resolvedUrl = resolveApiUrl(url);
  const res = await fetch(resolvedUrl, {
    ...init,
    headers,
    credentials: getCloudApiBase() ? 'omit' : 'same-origin',
  });

  if (res.status === 401 && !skipAuthRedirect && onUnauthorizedCallback) {
    onUnauthorizedCallback();
  }

  const text = await res.text();
  let data: unknown;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { success: res.ok, raw: text };
  }

  if (!res.ok) {
    const errObj = data as { error?: string; detail?: string };
    const msg = errObj?.error || errObj?.detail || `HTTP ${res.status}`;
    throw new Error(msg);
  }
  return data as T;
}

export async function apiStreamFetch<TEvent = Record<string, unknown>>(
  url: string,
  options: ApiFetchOptions,
  onEvent: (event: TEvent) => void,
): Promise<void> {
  const { skipAuthRedirect, ...init } = options;
  const headers = new Headers(init.headers || {});
  const tok = getStoredToken();
  if (tok) {
    headers.set('X-Vulcan-Token', tok);
  }
  if (getCloudApiBase()) {
    headers.set('X-Cloud-Mode', '1');
  }
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  headers.set('Accept', 'text/event-stream');

  const resolvedUrl = resolveApiUrl(url);
  const res = await fetch(resolvedUrl, {
    ...init,
    headers,
    credentials: getCloudApiBase() ? 'omit' : 'same-origin',
  });

  if (res.status === 401 && !skipAuthRedirect && onUnauthorizedCallback) {
    onUnauthorizedCallback();
  }

  if (!res.ok) {
    const text = await res.text().catch(() => '');
    let msg = `HTTP ${res.status}`;
    try {
      const parsed = JSON.parse(text) as { error?: string; detail?: string };
      msg = parsed.error || parsed.detail || msg;
    } catch {
      if (text) msg = text.slice(0, 200);
    }
    const err = new Error(msg) as Error & { status?: number };
    err.status = res.status;
    throw err;
  }

  if (!res.body) {
    throw new Error('当前浏览器不支持流式响应');
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const flushFrames = (finalFlush: boolean) => {
    const normalized = buffer.replace(/\r\n/g, '\n');
    const parts = normalized.split('\n\n');
    buffer = finalFlush ? '' : (parts.pop() ?? '');
    for (const frame of parts) {
      const dataLines: string[] = [];
      for (const line of frame.split('\n')) {
        if (line.startsWith('data:')) {
          dataLines.push(line.slice(5).trimStart());
        }
      }
      if (dataLines.length === 0) continue;
      const raw = dataLines.join('\n').trim();
      if (!raw || raw === '[DONE]') continue;
      try {
        onEvent(JSON.parse(raw) as TEvent);
      } catch {
        // ignore malformed partial frame
      }
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      flushFrames(false);
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      buffer += '\n\n';
      flushFrames(true);
    }
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // ignore
    }
  }
}

export function buildFileUrl(filePath: string, cacheBust = false): string {
  if (!filePath) return '';
  const tok = getStoredToken();
  const base = resolveApiUrl(`/api/projects/file?path=${encodeURIComponent(filePath)}`);
  const withTok = tok ? `${base}&auth_token=${encodeURIComponent(tok)}` : base;
  return cacheBust ? `${withTok}&t=${Date.now()}` : withTok;
}

export function triggerFileDownload(filePath: string, fallbackName?: string) {
  if (!filePath) return;
  const tok = getStoredToken();
  const base = resolveApiUrl(`/api/projects/download?path=${encodeURIComponent(filePath)}`);
  const href = tok ? `${base}&auth_token=${encodeURIComponent(tok)}` : base;
  const a = document.createElement('a');
  a.href = href;
  a.download = fallbackName || filePath.split('/').pop() || 'download';
  document.body.appendChild(a);
  a.click();
  a.remove();
}
