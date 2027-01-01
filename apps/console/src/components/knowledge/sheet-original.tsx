'use client';

import * as React from 'react';

import { FileViewer } from '@/components/files/file-viewer';
import { isOfficeFile, isWebPage } from '@/components/shared/document-preview';
import { DocumentViewer } from '@/components/shared/document-viewer';
import { QueryError } from '@/components/shared/query-states';
import { Skeleton } from '@/components/ui/skeleton';
import { useFile } from '@/hooks/file-queries';
import { useItemText } from '@/hooks/knowledge-queries';
import type { ItemWithDetail } from '@/lib/types/knowledge';

import { documentCore } from './document-core';
import { DocumentText, RemovedTextSwitch } from './document-text';
import { useLeaveOut } from './leave-out';

/**
 * The Content tab of the document sheet: the original, shown by the one document viewer (its pages scrolled to
 * `startPage` for a citation, its text, its table, or why there is no preview). A document with no file shows its indexed
 * text through the same viewer, and a web page shows the text read from it, since its original is code. Nothing is
 * asked for until `shown`, since every preview link is logged; a member who has knowledge.view but not files.view gets
 * the plain refusal, never a raw error.
 */
export function SheetOriginal({ item, shown, startPage }: { item: ItemWithDetail; shown: boolean; startPage?: number }) {
  // Word files and decks are drawn from the PDF the converter made of them, which only the item's text names.
  const office = isOfficeFile(item.mimeType);
  const webPage = isWebPage(item.mimeType, item.path);
  const [removed, setRemoved] = React.useState(false);
  const leaveOut = useLeaveOut(shown && webPage ? item.sourceId : undefined);
  const text = useItemText(item.id, 1, shown && !!item.fileId && (office || webPage), webPage && removed);
  const waiting = office && !!item.fileId && text.isPending && !text.isError;
  const file = useFile(shown && item.fileId && !waiting && !webPage ? (text.data?.renditionId ?? item.fileId) : null);
  if (!item.fileId) return <DocumentViewer text={item.detail?.content ?? ''} mime="text/markdown" className="max-h-[min(70vh,720px)] w-full" />;
  if (webPage) {
    if (text.isError) return <QueryError what="the text read from this page" onRetry={() => text.refetch()} retrying={text.isFetching} error={text.error} />;
    if (!text.data) return <Skeleton className="h-64 w-full rounded-lg" data-testid="sheet-original-loading" />;
    return (
      <div className="flex flex-col gap-3">
        <RemovedTextSwitch text={text.data} shown={removed} onShown={setRemoved} />
        <div className="max-h-[min(70vh,720px)] w-full overflow-y-auto rounded-lg border p-3">
          <DocumentText text={text.data} selected={null} drawn={false} leaveOut={leaveOut.offer} />
        </div>
        {leaveOut.dialog}
      </div>
    );
  }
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
