export interface QueuedDocFile {
  id: string;
  file: File;
  displayPath: string;
}

export const SUPPORTED_DOC_EXTS = new Set([
  '.pdf',
  '.doc',
  '.docx',
  '.xls',
  '.xlsx',
  '.md',
  '.markdown',
  '.txt',
  '.csv',
]);

export function isSupportedDocFile(name: string): boolean {
  const base = name.split('/').pop() || name;
  if (!base || base.startsWith('.') || base.startsWith('~$') || name.includes('__MACOSX')) {
    return false;
  }
  const dot = base.lastIndexOf('.');
  if (dot === -1) return false;
  return SUPPORTED_DOC_EXTS.has(base.slice(dot).toLowerCase());
}

export function getFileTypeBadge(name: string): { label: string; cls: string } {
  const ext = (name.split('.').pop() || '').toLowerCase();
  if (ext === 'pdf') return { label: 'PDF', cls: 'bg-rose-500/15 text-rose-600 dark:text-rose-400' };
  if (ext === 'xls' || ext === 'xlsx' || ext === 'csv') {
    return { label: 'EXCEL', cls: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-400' };
  }
  if (ext === 'doc' || ext === 'docx') {
    return { label: 'WORD', cls: 'bg-sky-500/15 text-sky-700 dark:text-sky-400' };
  }
  return { label: ext.toUpperCase() || 'DOC', cls: 'bg-[var(--surface-subtle)] text-[var(--ink-secondary)]' };
}

export function formatFileBytes(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${bytes} B`;
}

export function filterPickedFileList(fileList: FileList | null): { valid: QueuedDocFile[]; ignored: number } {
  if (!fileList || fileList.length === 0) return { valid: [], ignored: 0 };
  const valid: QueuedDocFile[] = [];
  let ignored = 0;
  for (const file of Array.from(fileList)) {
    const rel = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
    if (isSupportedDocFile(rel)) {
      valid.push({
        id: `${rel}::${file.size}::${file.lastModified}`,
        file,
        displayPath: rel,
      });
    } else {
      ignored += 1;
    }
  }
  return { valid, ignored };
}

export async function collectEntriesFromDataTransfer(dt: DataTransfer): Promise<QueuedDocFile[]> {
  const out: QueuedDocFile[] = [];

  const readEntry = (entry: FileSystemEntry, prefix = ''): Promise<void> =>
    new Promise((resolve) => {
      if (entry.isFile) {
        (entry as FileSystemFileEntry).file(
          (file) => {
            const rel = prefix ? `${prefix}/${file.name}` : file.name;
            if (isSupportedDocFile(rel)) {
              out.push({
                id: `${rel}::${file.size}::${file.lastModified}`,
                file,
                displayPath: rel,
              });
            }
            resolve();
          },
          () => resolve(),
        );
      } else if (entry.isDirectory) {
        const reader = (entry as FileSystemDirectoryEntry).createReader();
        const nextPrefix = prefix ? `${prefix}/${entry.name}` : entry.name;
        const readBatch = () => {
          reader.readEntries(
            async (entries) => {
              if (!entries.length) {
                resolve();
                return;
              }
              for (const child of entries) {
                await readEntry(child, nextPrefix);
              }
              readBatch();
            },
            () => resolve(),
          );
        };
        readBatch();
      } else {
        resolve();
      }
    });

  const items = Array.from(dt.items || []);
  const hasWebkitEntries = items.some((it) => typeof it.webkitGetAsEntry === 'function');
  if (hasWebkitEntries) {
    for (const item of items) {
      const entry = item.webkitGetAsEntry?.();
      if (entry) {
        await readEntry(entry);
      }
    }
    if (out.length > 0) return out;
  }

  for (const file of Array.from(dt.files || [])) {
    const rel = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
    if (isSupportedDocFile(rel)) {
      out.push({
        id: `${rel}::${file.size}::${file.lastModified}`,
        file,
        displayPath: rel,
      });
    }
  }
  return out;
}
