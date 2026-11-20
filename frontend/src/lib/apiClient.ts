const TOKEN_KEY = 'VULCAN_AUTH_TOKEN';
const USER_KEY = 'VULCAN_CURRENT_USER';

let onUnauthorizedCallback: (() => void) | null = null;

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
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const res = await fetch(url, {
    ...init,
    headers,
    credentials: 'same-origin',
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

export function buildFileUrl(filePath: string, cacheBust = false): string {
  if (!filePath) return '';
  const base = `/api/projects/file?path=${encodeURIComponent(filePath)}`;
  return cacheBust ? `${base}&t=${Date.now()}` : base;
}

export function triggerFileDownload(filePath: string, fallbackName?: string) {
  if (!filePath) return;
  const a = document.createElement('a');
  a.href = `/api/projects/download?path=${encodeURIComponent(filePath)}`;
  a.download = fallbackName || filePath.split('/').pop() || 'download';
  document.body.appendChild(a);
  a.click();
  a.remove();
}
