import { useEffect, useState } from 'react';
import { ModalDialog } from '@/components/ui/ModalDialog';
import { apiFetch } from '@/lib/apiClient';

interface TokenUsage {
  total_tokens: number;
  weighted_tokens: number;
}

interface ProjectUsage extends TokenUsage {
  project_dir: string;
  project_name: string;
  in_workspace: boolean;
  daily: (TokenUsage & { date: string })[];
}

interface UserProjectReport {
  projects: ProjectUsage[];
  unassigned: ProjectUsage | null;
}

function ProjectDetails({ project }: { project: ProjectUsage }) {
  return (
    <details className="rounded-lg border border-[var(--border-hairline)] text-xs">
      <summary className="cursor-pointer p-3">
        <span className="font-semibold break-all">{project.project_name}</span>
        {project.project_dir && !project.in_workspace && (
          <span className="ml-2 text-[var(--ink-muted)]">仅账本记录</span>
        )}
        <span className="block mt-1 tabular-nums text-[var(--ink-secondary)]">
          累计原始 {project.total_tokens.toLocaleString()} · 累计等效 {project.weighted_tokens.toLocaleString()}
        </span>
        {project.project_dir && <span className="block mt-1 break-all text-[var(--ink-muted)]">{project.project_dir}</span>}
      </summary>
      {project.daily.length ? (
        <div tabIndex={0} role="region" aria-label={project.project_name + ' 每日用量'} className="max-h-64 overflow-auto">
          <table className="w-full whitespace-nowrap text-right tabular-nums">
            <caption className="sr-only">{project.project_name} 每日 Token 消耗</caption>
            <thead className="sticky top-0 bg-[var(--surface-subtle)]">
              <tr>
                <th scope="col" className="text-left px-3 py-2">日期（北京时间）</th>
                <th scope="col" className="px-3 py-2">当日原始 Token</th>
                <th scope="col" className="px-3 py-2">当日等效 Token</th>
              </tr>
            </thead>
            <tbody>
              {project.daily.map((day) => (
                <tr key={day.date} className="border-t border-[var(--border-hairline)]">
                  <th scope="row" className="px-3 py-2 font-normal text-left">{day.date}</th>
                  <td className="px-3 py-2">{day.total_tokens.toLocaleString()}</td>
                  <td className="px-3 py-2">{day.weighted_tokens.toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="px-3 pb-3 text-[var(--ink-muted)]">尚无 Token 消耗记录。</p>}
    </details>
  );
}

export function UserProjectUsageDialog({ username, onClose }: { username: string; onClose: () => void }) {
  const [report, setReport] = useState<UserProjectReport | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    apiFetch<UserProjectReport>(`/api/admin/users/${encodeURIComponent(username)}/projects`, { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setReport(data); })
      .catch((err) => { if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '加载失败'); });
    return () => controller.abort();
  }, [username, attempt]);

  return (
    <ModalDialog open onClose={onClose} title={username + ' · 项目用量'}
      subtitle="累计覆盖全部历史。展开项目可查看有消耗的日期。">
      <div className="space-y-2">
        {error ? (
          <p role="alert" className="text-xs">{error} <button className="underline" onClick={() => setAttempt(attempt + 1)}>重试</button></p>
        ) : !report ? <p role="status" className="text-xs">正在读取项目用量…</p> : (
          <>
            {report.projects.length === 0 && <p className="text-xs">此用户暂无项目。</p>}
            {report.projects.map((project) => <ProjectDetails key={project.project_dir} project={project} />)}
            {report.unassigned && <ProjectDetails project={report.unassigned} />}
          </>
        )}
      </div>
    </ModalDialog>
  );
}
