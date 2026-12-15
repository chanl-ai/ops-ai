'use client';

import { FileViewer } from '@/components/files/file-viewer';
import { documentCore } from '@/components/knowledge/document-core';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { Skeleton } from '@/components/ui/skeleton';
import { useFile } from '@/hooks/file-queries';

/**
 * A file attached to a message that is not sent yet, opened in a side sheet by the one document viewer, so the person
 * can check it without leaving the draft. The file is read only while the sheet is open.
 */
export function AttachmentPreview({ fileId, name, open, onOpenChange }: { fileId: string; name: string; open: boolean; onOpenChange: (open: boolean) => void }) {
  const file = useFile(open ? fileId : null);
  const status = file.isError ? ((file.error as { status?: number }).status ?? 0) : null;
  return (
    <DetailSheet open={open} onOpenChange={onOpenChange} title={<span className="truncate">{name}</span>} testId="attachment-preview">
      {status !== null ? (
        <p className="rounded-lg border p-6 text-sm text-muted-foreground" role="alert">
          {documentCore.refusal(status, 'file')}
        </p>
      ) : file.data ? (
        <FileViewer file={file.data} shown={open} />
      ) : (
        <Skeleton className="h-64 w-full rounded-lg" />
      )}
    </DetailSheet>
  );
}
