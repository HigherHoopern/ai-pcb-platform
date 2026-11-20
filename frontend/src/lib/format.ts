export function friendlyPath(raw?: string): string {
  if (!raw) return '';
  if (raw.startsWith('virtual://')) {
    return raw.replace(/^virtual:\/\/workspaces\/(users\/[^/]+\/)?/, '');
  }
  const idx = raw.lastIndexOf('/workspaces/');
  if (idx !== -1) {
    return raw.slice(idx + '/workspaces/'.length).replace(/^users\/[^/]+\//, '');
  }
  return raw.split('/').pop() || raw;
}

export function friendlyFilename(raw?: string): string {
  if (!raw) return '';
  return raw.split('/').pop() || raw;
}

export function sanitizeModelDisplay(name?: string): string {
  if (!name) return '默认模型';
  return name.replace(/\s*\(\d{1,3}(?:\.\d{1,3}){3}[^)]*\)/g, '').replace(/\s*\(cloud-vllm-cluster\.internal\)/g, '').trim();
}

export function getStatusLabel(status?: string): { text: string; tone: 'ok' | 'warn' | 'err' | 'neutral' } {
  const s = (status || '').toLowerCase();
  if (s === 'pass' || s === 'ok' || s === 'ready') return { text: '通过', tone: 'ok' };
  if (s === 'degraded' || s === 'skipped') return { text: '静态预检', tone: 'warn' };
  if (s === 'warn' || s === 'warning') return { text: '待优化', tone: 'warn' };
  if (s === 'fail' || s === 'error') return { text: '未通过', tone: 'err' };
  return { text: '待检测', tone: 'neutral' };
}
