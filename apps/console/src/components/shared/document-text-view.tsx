'use client';

import * as React from 'react';
import { FileQuestion, Loader2 } from 'lucide-react';

import { DataTableGrid } from '@/components/data-table-grid';
import { plainFailure } from '@/components/knowledge/plain-failure';
import { SafeMarkdown } from '@/components/shared/safe-markdown';
import { usePreviewText } from '@/hooks/preview-text';
import { count, plural } from '@/lib/format';
import { cn } from '@/lib/utils';

import { CSV_ROW_CAP, MISSING_BYTES, TEXT_CAP, capRows, capText, drawsAsMarkdown, noPreviewReason, parseCsv } from './document-preview';

const FRAME = 'overflow-auto rounded-lg border bg-muted/30';

/** What a file shows when none of the viewer's drawings fits its type: why, and the way to open it. */
export function NoPreview({ mime, name, action, className }: { mime: string; name?: string; action?: React.ReactNode; className?: string }) {
  return (
    <div className={cn('flex flex-col items-center justify-center gap-3 rounded-lg border p-6 text-center', className)} data-testid="document-no-preview">
      <FileQuestion className="size-6 text-muted-foreground" aria-hidden />
      <p className="text-sm text-muted-foreground">{noPreviewReason(mime, name)}</p>
      {action}
    </div>
  );
}

/** The text to draw: given inline, or read from the link up to the cap. */
function useDocumentText(url: string | undefined, inline: string | undefined) {
  const read = usePreviewText(inline === undefined ? url : undefined, TEXT_CAP);
  if (inline !== undefined) return { loading: false, error: null, missing: false, ...capText(inline), complete: true };
  if (!read.read) return { loading: !read.error, error: read.error, missing: read.missing, text: '', truncated: false, complete: false };
  const cut = capText(read.read.text);
  return { loading: false, error: null, missing: false, text: cut.text, truncated: cut.truncated || !read.read.complete, complete: read.read.complete && !cut.truncated };
}

function Waiting({ className }: { className?: string }) {
  return (
    <div className={cn(FRAME, 'flex min-h-40 items-center justify-center', className)} aria-busy="true" data-testid="document-text-loading">
      <Loader2 className="size-5 animate-spin text-muted-foreground" />
    </div>
  );
}

function Failed({ message, className }: { message: string; className?: string }) {
  return (
    <p className={cn('flex items-center justify-center rounded-lg border p-6 text-sm text-destructive-text', className)} role="alert">
      {message}
    </p>
  );
}

/** Says the view shows the start of a longer file, with the way to the rest. */
function Cut({ what, action }: { what: string; action?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t bg-background px-4 py-2 text-xs text-muted-foreground" data-testid="document-cut">
      <span>{what}</span>
      {action}
    </div>
  );
}

/** A text or markdown file as its text: plain text in a mono block, markdown through the safe setting. */
export function TextDocument({ url, text, kind, action, className }: { url?: string; text?: string; kind: 'text' | 'markdown'; action?: React.ReactNode; className?: string }) {
  const doc = useDocumentText(url, text);
  if (doc.error) return <Failed message={doc.missing ? MISSING_BYTES : plainFailure('The preview')} className={className} />;
  if (doc.loading) return <Waiting className={className} />;
  const markdown = drawsAsMarkdown(kind, doc.text);
  const note = [kind === 'markdown' && !markdown && 'This file is large, so it is shown as plain text.', doc.truncated && 'Showing the start of this file. Download it to read the rest.'].filter(Boolean).join(' ');
  return (
    <div className={cn('flex min-h-0 flex-col overflow-hidden rounded-lg border bg-muted/30', className)} data-testid="document-text-view">
      <div className="min-h-0 flex-1 overflow-auto p-4">
        {markdown ? <SafeMarkdown text={doc.text} /> : <pre className="font-mono text-xs leading-relaxed break-words whitespace-pre-wrap">{doc.text}</pre>}
      </div>
      {note && <Cut what={note} action={doc.truncated ? action : undefined} />}
    </div>
  );
}

/** A CSV file as a table: the header, the first rows, and how many rows the file has when all of it was read. */
export function CsvDocument({ url, text, action, className }: { url?: string; text?: string; action?: React.ReactNode; className?: string }) {
  const doc = useDocumentText(url, text);
  const shown = React.useMemo(() => capRows(parseCsv(doc.text), doc.complete), [doc.text, doc.complete]);
  if (doc.error) return <Failed message={doc.missing ? MISSING_BYTES : plainFailure('The preview')} className={className} />;
  if (doc.loading) return <Waiting className={className} />;
  if (!shown.header.length) return <p className={cn('rounded-lg border p-6 text-sm text-muted-foreground', className)}>This file has no rows.</p>;
  const caption =
    shown.total !== null
      ? shown.more
        ? `Showing the first ${count(CSV_ROW_CAP)} of ${plural(shown.total, 'row')}.`
        : plural(shown.total, 'row')
      : `Showing the first ${count(shown.rows.length)} rows. The file is longer.`;
  return (
    <div className={cn('flex min-h-0 flex-col overflow-hidden rounded-lg border bg-muted/30', className)} data-testid="document-csv-view">
      <div className="min-h-0 flex-1 overflow-auto">
        <DataTableGrid header={shown.header} rows={shown.rows} />
      </div>
      <Cut what={caption} action={shown.more ? action : undefined} />
    </div>
  );
}
