'use client';

import { FileViewer } from '@/components/files/file-viewer';
import { DocumentViewer } from '@/components/shared/document-viewer';
import { Skeleton } from '@/components/ui/skeleton';
import { useFile } from '@/hooks/file-queries';
import { useItemText } from '@/hooks/knowledge-queries';
import type { ItemWithDetail } from '@/lib/types/knowledge';

import { documentCore } from './document-core';

// Word files and decks are drawn from the PDF the converter made of them, which only the item's text names.
const OFFICE = /^application\/vnd\.openxmlformats-officedocument\.(wordprocessingml\.document|presentationml\.presentation|spreadsheetml\.sheet)$/;

/**
 * The Content tab of the document sheet: the original, shown by the one document viewer (its pages scrolled to
 * `startPage` for a citation, its text, its table, or why there is no preview). A document with no file shows its indexed
 * text through the same viewer. Nothing is asked for until `shown`, since every preview link is logged; a member who has
 * knowledge.view but not files.view gets the plain refusal, never a raw error.
 */
export function SheetOriginal({ item, shown, startPage }: { item: ItemWithDetail; shown: boolean; startPage?: number }) {
  const office = OFFICE.test(item.mimeType);
  const text = useItemText(item.id, 1, shown && !!item.fileId && office);
  const waiting = office && !!item.fileId && text.isPending && !text.isError;
  const file = useFile(shown && item.fileId && !waiting ? (text.data?.renditionId ?? item.fileId) : null);
  if (!item.fileId) return <DocumentViewer text={item.detail?.content ?? ''} mime="text/markdown" className="max-h-[min(70vh,720px)] w-full" />;
  if (file.isError) {
    const status = (file.error as { status?: number }).status ?? 0;
    return (
      <p className="rounded-lg border p-6 text-sm text-muted-foreground" role="alert" data-testid="sheet-original-refused">
        {documentCore.refusal(status, 'file')}
      </p>
    );
  }
  if (!file.data) return <Skeleton className="h-64 w-full rounded-lg" data-testid="sheet-original-loading" />;
  return <FileViewer file={file.data} startPage={startPage} shown={shown} />;
}
