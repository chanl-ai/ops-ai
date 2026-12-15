'use client';

import { Loader2 } from 'lucide-react';

import { FileDownloadButton } from '@/components/files/file-actions';
import { previewKind, wantsPreviewBytes } from '@/components/shared/document-preview';
import { NoPreview } from '@/components/shared/document-text-view';
import { DocumentViewer, type ViewerBox } from '@/components/shared/document-viewer';
import { useFilePreviewUrl } from '@/hooks/extraction-queries';
import { plainFailure } from '@/components/knowledge/plain-failure';
import type { FileDetail } from '@/lib/types/files';

/**
 * A stored file, shown by the one document viewer: the scan gate first (nothing is drawn, and no link is asked for, until
 * the scan has cleared the file), then the bytes as a link, only while this viewer is on screen (`shown`), since each link
 * is logged. A type with no drawing offers the download and says why.
 */
export function FileViewer({
  file,
  boxes,
  selected,
  onSelect,
  page,
  startPage,
  shown = true,
  className,
}: {
  file: FileDetail;
  boxes?: ViewerBox[];
  selected?: string | null;
  onSelect?: (key: string) => void;
  /** Shows only this page (1-based), for a viewer with a page stepper. */
  page?: number;
  /** Opens scrolled to this page, for a citation. */
  startPage?: number;
  /** False while the viewer is mounted but not on screen: no link is asked for until it is. */
  shown?: boolean;
  className?: string;
}) {
  const clean = file.scan.status === 'clean';
  const kind = previewKind(file.mime, file.name);
  const preview = useFilePreviewUrl(file.id, wantsPreviewBytes({ scan: file.scan.status, kind, shown }), kind !== 'pages' && kind !== 'image');
  // Pages scroll inside a frame of a fixed height. One page at a time sizes to that page, so a wide slide leaves no empty
  // frame below it (and on a phone, the text beside it stays in reach). Text and tables size to their content up to the cap.
  const capped = 'max-h-[min(78vh,960px)] w-full rounded-lg border bg-muted/30';
  const frame = className ?? (kind === 'pages' && !page ? 'h-[min(78vh,960px)] w-full rounded-lg border bg-muted/30' : kind === 'image' && !page ? 'h-[min(78vh,960px)] w-full rounded-lg border bg-muted/30' : capped);
  const download = <FileDownloadButton fileId={file.id} name={file.name} />;
  if (!clean) return <p className={`${frame} flex items-center justify-center p-6 text-sm text-muted-foreground`}>{file.scan.status === 'pending' ? 'Shown once the scan finishes.' : 'Not shown: the scan did not clear it.'}</p>;
  if (kind === 'none') return <NoPreview mime={file.mime} name={file.name} action={download} />;
  if (preview.missing) return <p className={`${frame} flex items-center justify-center p-6 text-center text-sm text-muted-foreground`}>This file&apos;s content is missing from storage. Upload it again to open it.</p>;
  if (preview.error) return <p className={`${frame} flex items-center justify-center p-6 text-sm text-destructive-text`}>{plainFailure('The preview')}</p>;
  if (!preview.url)
    return (
      <div className={`${frame} flex items-center justify-center`} aria-busy="true">
        <Loader2 className="size-5 animate-spin text-muted-foreground" />
      </div>
    );
  return <DocumentViewer url={preview.url} mime={file.mime} name={file.name} boxes={boxes} selected={selected} onSelect={onSelect} page={page} startPage={startPage} action={download} className={frame} />;
}
