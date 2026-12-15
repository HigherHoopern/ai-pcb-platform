import React, { useMemo, useState } from 'react';
import { Check, Copy } from 'lucide-react';

interface MarkdownMessageProps {
  content: string;
  streaming?: boolean;
}

type BlockNode =
  | { type: 'heading'; level: number; text: string }
  | { type: 'code'; lang: string; code: string }
  | { type: 'hr' }
  | { type: 'blockquote'; lines: string[] }
  | { type: 'ul'; items: string[] }
  | { type: 'ol'; items: Array<{ num: number; text: string }> }
  | { type: 'table'; headers: string[]; rows: string[][] }
  | { type: 'paragraph'; text: string };

function isSafeUrl(raw: string): boolean {
  try {
    const parsed = new URL(raw, window.location.origin);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' || parsed.protocol === 'mailto:';
  } catch {
    return false;
  }
}

function splitTableCells(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  return trimmed.split('|').map((c) => c.trim());
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes('-')) return false;
  return /^\|?(\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$/.test(trimmed);
}

function parseMarkdownBlocks(raw: string): BlockNode[] {
  const text = (raw || '').replace(/\r\n/g, '\n');
  const lines = text.split('\n');
  const blocks: BlockNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Skip blank lines
    if (!line.trim()) {
      i++;
      continue;
    }

    // Fenced code block (``` or ~~~), resilient to unclosed fences while streaming
    const fenceMatch = line.match(/^\s*(```|~~~)([^\s`~]*)\s*$/);
    if (fenceMatch) {
      const marker = fenceMatch[1];
      const lang = fenceMatch[2] || '';
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !new RegExp(`^\\s*${marker}\\s*$`).test(lines[i])) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++; // skip closing fence
      blocks.push({ type: 'code', lang, code: codeLines.join('\n') });
      continue;
    }

    // Heading (# .. ####)
    const headingMatch = line.match(/^\s{0,3}(#{1,4})\s+(.+?)\s*#*$/);
    if (headingMatch) {
      blocks.push({ type: 'heading', level: headingMatch[1].length, text: headingMatch[2] });
      i++;
      continue;
    }

    // Horizontal rule
    if (/^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(line)) {
      blocks.push({ type: 'hr' });
      i++;
      continue;
    }

    // GFM Table (header + separator + body rows)
    if (line.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableCells(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rows.push(splitTableCells(lines[i]));
        i++;
      }
      blocks.push({ type: 'table', headers, rows });
      continue;
    }

    // Blockquote
    if (/^\s*>\s?/.test(line)) {
      const qLines: string[] = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        qLines.push(lines[i].replace(/^\s*>\s?/, ''));
        i++;
      }
      blocks.push({ type: 'blockquote', lines: qLines });
      continue;
    }

    // Unordered list
    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length) {
        const cur = lines[i];
        const m = cur.match(/^\s*[-*+]\s+(.*)$/);
        if (m) {
          items.push(m[1]);
          i++;
        } else if (/^\s{2,}\S/.test(cur) && items.length > 0 && !/^\s*\d+\.\s+/.test(cur)) {
          items[items.length - 1] += '\n' + cur.trim();
          i++;
        } else {
          break;
        }
      }
      blocks.push({ type: 'ul', items });
      continue;
    }

    // Ordered list
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items: Array<{ num: number; text: string }> = [];
      while (i < lines.length) {
        const cur = lines[i];
        const m = cur.match(/^\s*(\d+)[.)]\s+(.*)$/);
        if (m) {
          items.push({ num: Number(m[1]), text: m[2] });
          i++;
        } else if (/^\s{2,}\S/.test(cur) && items.length > 0 && !/^\s*[-*+]\s+/.test(cur)) {
          items[items.length - 1].text += '\n' + cur.trim();
          i++;
        } else {
          break;
        }
      }
      blocks.push({ type: 'ol', items });
      continue;
    }

    // Paragraph (absorb consecutive plain lines)
    const pLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^\s*(```|~~~)/.test(lines[i]) &&
      !/^\s{0,3}#{1,4}\s+/.test(lines[i]) &&
      !/^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(lines[i]) &&
      !/^\s*>\s?/.test(lines[i]) &&
      !/^\s*[-*+]\s+/.test(lines[i]) &&
      !/^\s*\d+[.)]\s+/.test(lines[i]) &&
      !(lines[i].includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
    ) {
      pLines.push(lines[i]);
      i++;
    }
    if (pLines.length > 0) {
      blocks.push({ type: 'paragraph', text: pLines.join('\n') });
    } else {
      i++;
    }
  }

  return blocks;
}

function renderInline(text: string, keyPrefix: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  // Order matters: inline code first (protects inner symbols), then links, bold+italic, bold, italic, strike
  const tokenRe =
    /`([^`\n]+)`|\[([^\]]+)\]\(([^)\s]+)\)|\*\*\*([^*]+)\*\*\*|\*\*([^*]+)\*\*|__([^_]+)__|~~([^~]+)~~|\*([^*\n]+)\*/g;

  let lastIdx = 0;
  let match: RegExpExecArray | null;
  let k = 0;

  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIdx) {
      nodes.push(...renderTextWithBreaks(text.slice(lastIdx, match.index), `${keyPrefix}-t${k++}`));
    }

    if (match[1] !== undefined) {
      nodes.push(
        <code
          key={`${keyPrefix}-c${k++}`}
          className="px-1 py-0.5 mx-0.5 rounded bg-[var(--surface-canvas)] border border-[var(--border-hairline)] font-mono-code text-[11px] text-[var(--brand-ink)] break-all"
        >
          {match[1]}
        </code>,
      );
    } else if (match[2] !== undefined && match[3] !== undefined) {
      const label = match[2];
      const href = match[3];
      if (isSafeUrl(href)) {
        nodes.push(
          <a
            key={`${keyPrefix}-a${k++}`}
            href={href}
            target="_blank"
            rel="noopener noreferrer"
            className="text-[var(--brand-ink)] underline underline-offset-2 hover:opacity-80 break-all"
          >
            {label}
          </a>,
        );
      } else {
        nodes.push(<span key={`${keyPrefix}-u${k++}`}>{label}</span>);
      }
    } else if (match[4] !== undefined) {
      nodes.push(
        <strong key={`${keyPrefix}-bi${k++}`} className="font-semibold italic">
          {renderInline(match[4], `${keyPrefix}-bi${k}`)}
        </strong>,
      );
    } else if (match[5] !== undefined || match[6] !== undefined) {
      const boldText = match[5] ?? match[6];
      nodes.push(
        <strong key={`${keyPrefix}-b${k++}`} className="font-semibold text-[var(--ink-primary)]">
          {renderInline(boldText, `${keyPrefix}-b${k}`)}
        </strong>,
      );
    } else if (match[7] !== undefined) {
      nodes.push(
        <del key={`${keyPrefix}-s${k++}`} className="opacity-70">
          {renderInline(match[7], `${keyPrefix}-s${k}`)}
        </del>,
      );
    } else if (match[8] !== undefined) {
      nodes.push(
        <em key={`${keyPrefix}-i${k++}`} className="italic">
          {renderInline(match[8], `${keyPrefix}-i${k}`)}
        </em>,
      );
    }

    lastIdx = tokenRe.lastIndex;
  }

  if (lastIdx < text.length) {
    nodes.push(...renderTextWithBreaks(text.slice(lastIdx), `${keyPrefix}-e${k++}`));
  }

  return nodes;
}

function renderTextWithBreaks(chunk: string, keyPrefix: string): React.ReactNode[] {
  if (!chunk.includes('\n')) return [chunk];
  const parts = chunk.split('\n');
  const out: React.ReactNode[] = [];
  parts.forEach((p, idx) => {
    if (idx > 0) out.push(<br key={`${keyPrefix}-br${idx}`} />);
    if (p) out.push(p);
  });
  return out;
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    void navigator.clipboard?.writeText(code).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    });
  };

  return (
    <div className="my-2 rounded-lg border border-[var(--border-hairline)] overflow-hidden">
      <div className="flex items-center justify-between px-2.5 py-1 bg-[#141c2f] text-[10px] text-slate-400 border-b border-slate-800">
        <span className="font-mono-code uppercase tracking-wider">{lang || 'code'}</span>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 text-slate-300 hover:text-white cursor-pointer"
          aria-label="复制代码"
        >
          {copied ? <Check className="w-3 h-3 text-emerald-400" /> : <Copy className="w-3 h-3" />}
          <span>{copied ? '已复制' : '复制'}</span>
        </button>
      </div>
      <pre className="code-surface-dark p-2.5 text-[11px] font-mono-code overflow-x-auto leading-relaxed m-0">
        <code>{code}</code>
      </pre>
    </div>
  );
}

export const MarkdownMessage = React.memo(function MarkdownMessage({
  content,
  streaming = false,
}: MarkdownMessageProps) {
  const blocks = useMemo(() => parseMarkdownBlocks(content), [content]);

  if (blocks.length === 0) {
    return streaming ? <span className="virgil-stream-cursor" aria-hidden="true" /> : null;
  }

  return (
    <div className="virgil-md space-y-1.5 text-xs leading-[1.65] break-words">
      {blocks.map((block, idx) => {
        const isLast = idx === blocks.length - 1;
        const cursor = streaming && isLast ? <span className="virgil-stream-cursor" aria-hidden="true" /> : null;

        switch (block.type) {
          case 'heading': {
            const cls =
              block.level === 1
                ? 'text-[13.5px] font-bold mt-2.5 mb-1 text-[var(--ink-primary)]'
                : block.level === 2
                  ? 'text-[13px] font-bold mt-2 mb-1 text-[var(--ink-primary)]'
                  : 'text-xs font-semibold mt-2 mb-0.5 text-[var(--ink-primary)]';
            return (
              <div key={idx} className={cls}>
                {renderInline(block.text, `h-${idx}`)}
                {cursor}
              </div>
            );
          }

          case 'code':
            return (
              <div key={idx}>
                <CodeBlock lang={block.lang} code={block.code} />
                {cursor}
              </div>
            );

          case 'hr':
            return <hr key={idx} className="my-2 border-0 border-t border-[var(--border-hairline)]" />;

          case 'blockquote':
            return (
              <blockquote
                key={idx}
                className="my-1.5 pl-2.5 py-0.5 border-l-2 border-[var(--brand-primary)]/60 text-[var(--ink-secondary)]"
              >
                {renderInline(block.lines.join('\n'), `q-${idx}`)}
                {cursor}
              </blockquote>
            );

          case 'ul':
            return (
              <ul key={idx} className="my-1 pl-4 list-disc space-y-1 marker:text-[var(--ink-muted)]">
                {block.items.map((item, li) => (
                  <li key={li} className="leading-[1.6]">
                    {renderInline(item, `ul-${idx}-${li}`)}
                    {isLast && li === block.items.length - 1 ? cursor : null}
                  </li>
                ))}
              </ul>
            );

          case 'ol':
            return (
              <ol
                key={idx}
                start={block.items[0]?.num || 1}
                className="my-1 pl-4 list-decimal space-y-1 marker:text-[var(--ink-muted)]"
              >
                {block.items.map((item, li) => (
                  <li key={li} className="leading-[1.6]">
                    {renderInline(item.text, `ol-${idx}-${li}`)}
                    {isLast && li === block.items.length - 1 ? cursor : null}
                  </li>
                ))}
              </ol>
            );

          case 'table':
            return (
              <div
                key={idx}
                className="my-2 overflow-x-auto rounded-lg border border-[var(--border-hairline)] bg-[var(--surface-panel)]"
              >
                <table className="w-full text-[11px] border-collapse">
                  <thead>
                    <tr className="bg-[var(--surface-subtle)] border-b border-[var(--border-hairline)]">
                      {block.headers.map((h, hi) => (
                        <th key={hi} className="px-2 py-1.5 text-left font-semibold text-[var(--ink-primary)] whitespace-nowrap">
                          {renderInline(h, `th-${idx}-${hi}`)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {block.rows.map((row, ri) => (
                      <tr key={ri} className="border-b last:border-b-0 border-[var(--border-hairline)]">
                        {row.map((cell, ci) => (
                          <td key={ci} className="px-2 py-1 text-[var(--ink-secondary)] align-top">
                            {renderInline(cell, `td-${idx}-${ri}-${ci}`)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
                {cursor}
              </div>
            );

          case 'paragraph':
          default:
            return (
              <p key={idx} className="my-1 leading-[1.65]">
                {renderInline(block.text, `p-${idx}`)}
                {cursor}
              </p>
            );
        }
      })}
    </div>
  );
});
