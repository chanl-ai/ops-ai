'use client';

/** Downloading a document as a Word, PowerPoint or PDF file: one button, and a notice that follows the file being made. */
import * as React from 'react';
import { Download, Loader2 } from 'lucide-react';
import { nanoid } from 'nanoid';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { isOffered, useAskExports, useCancelExport, useExportFile, useExportJob, useStartExport } from '@/hooks/written-queries';
import { plural } from '@/lib/format';
import { busy, mayRetry, underWay } from '@/lib/written/download';
import type { ExportChoices, ExportFormat, WrittenItem } from '@/lib/types/written';

/** The files a document can be made into, by the name people call them. */
export const DOWNLOADS = [
  { format: 'docx', name: 'Word' },
  { format: 'pptx', name: 'PowerPoint' },
  { format: 'pdf', name: 'PDF' },
] as const satisfies { format: ExportFormat; name: string }[];
/** Slides are not made as Word. */
export const downloadsOf = (kind: string) => DOWNLOADS.filter((d) => kind !== 'deck' || d.format !== 'docx');
const nameOf = (format: ExportFormat) => DOWNLOADS.find((d) => d.format === format)?.name ?? format;

/** One sentence per reason a file cannot be made. */
const REASONS: Record<string, string> = {
  empty_document: 'This document is empty.',
  item_too_large: 'This document is too large to download.',
  format_unavailable: 'This download isn’t set up here.',
  not_in_team: 'You are no longer in this team.',
  scan_failed: 'The file didn’t pass the virus check.',
  forbidden: 'This document is gone, or is no longer yours to download.',
  bad_picture: 'A picture in this document couldn’t be used. Replace or remove it, then download again.',
  interrupted: 'The download stopped. Try again.',
  pdf_failed: 'This couldn’t be made into a PDF. Download the Word or PowerPoint file instead.',
};
const GENERAL = 'The file couldn’t be made.';
const why = (code: string | null | undefined) => REASONS[code ?? ''] ?? GENERAL;

/**
 * Starts a file, or follows one, in a notice. The job is asked about only while the notice is open; `before` stores
 * what is still typed and stops the download when it cannot. `onShow` goes to the first thing not filled in.
 */
export function useDownload(item: { id: string; title: string }, { before, onShow }: { before?: () => Promise<boolean>; onShow?: () => void } = {}) {
  // `save` hands the file to the browser as soon as it is ready. `turn` gives a reopened notice a new id.
  const [watch, setWatch] = React.useState<{ exportId: string; save: boolean; turn: number; /** What is not filled in, in words. */ left: string | null } | null>(null);
  const turns = React.useRef(0);
  const job = useExportJob(item.id, watch?.exportId ?? null);
  const choices = useAskExports(item.id);
  const start = useStartExport(item.id);
  const cancel = useCancelExport(item.id);
  const file = useExportFile(item.id);
  const notice = watch ? `download-${watch.exportId}-${watch.turn}` : null;

  const refused = `download-start-${item.id}`;
  const show = (exportId: string, left: string | null) => setWatch({ exportId, save: true, turn: ++turns.current, left });
  const latestShow = React.useRef(onShow);
  React.useEffect(() => {
    latestShow.current = onShow;
  });

  const make = (format: ExportFormat, left: string | null) =>
    start.mutate({ format, key: nanoid() }, {
      onSuccess: (made) => show(made.exportId, left),
      onError: (e) => toast.error('Couldn’t make the file', { id: refused, description: REASONS[(e as { code?: string }).code ?? ''] ?? e.message }),
    });

  /** The newest text as a file: the one being made from exactly this version, or a new one. */
  const now = async (format: ExportFormat) => {
    toast.dismiss(refused);
    // What is still typed is stored first, or the file would be made without it.
    if (before && !(await before())) return void toast.error('Your last change is not saved yet', { id: refused, description: 'Save it or settle it first, then download.' });
    choices.mutate(undefined, {
      onSuccess: ({ formats, exports, toFill }) => {
        const choice = formats.find((f) => f.format === format);
        // The service's own words say why the person may not.
        if (!choice?.available) return void toast.error('Couldn’t make the file', { id: refused, description: (choice?.code === 'forbidden' ? choice.reason : REASONS[choice?.code ?? '']) ?? choice?.reason ?? GENERAL });
        const left = unfilled(toFill);
        const going = underWay(exports, format);
        if (going) return show(going.exportId, left);
        make(format, left);
      },
      onError: (e) => toast.error('Couldn’t make the file', { id: refused, description: e.message }),
    });
  };

  const fetchFile = (exportId: string, format: ExportFormat) =>
    file.mutate(exportId, {
      onSuccess: ({ url, name }) => {
        // Sample answers hold no file.
        if (!url) return void toast('Sample data. No file is saved.');
        const link = document.createElement('a');
        link.href = url;
        link.download = name ?? `${item.title.replace(/[\\/:*?"<>|]+/g, ' ').trim() || 'Document'}.${format}`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 60_000);
      },
      onError: (e) => toast.error('Couldn’t fetch the file', { description: e.message }),
    });

  const data = job.data;
  const unread = job.isError;
  React.useEffect(() => {
    if (!watch || !notice) return;
    // A replaced notice closing must not close the one that replaced it.
    const stays = { id: notice, duration: Infinity, closeButton: true, onDismiss: () => setWatch((w) => (w?.turn === watch.turn ? null : w)) };
    const act = (label: string, testId: string, onClick: () => void) => (
      <Button size="sm" variant="outline" className="ml-auto" onClick={onClick} data-testid={testId}>
        {label}
      </Button>
    );
    if (unread) return void toast.error('Couldn’t check on the file', { ...stays, action: act('Retry', 'download-check-again', () => void job.refetch()) });
    if (!data) return;
    const from = `Made from v${data.version}.${data.newerExists ? ' A newer version exists.' : ''}`;
    if (busy(data.status)) return void toast(data.status === 'preparing' ? `Preparing ${nameOf(data.format)}…` : 'Checking file…', { ...stays, description: from, action: act('Cancel', 'download-cancel', () => cancel.mutate(data.exportId, { onError: (e) => toast.error('Couldn’t cancel', { description: e.message }) })) });
    // With no notice there is nothing to ask about.
    if (data.status === 'cancelled') return void setWatch(null);
    if (data.status === 'failed') return void toast.error('Couldn’t make the file', { ...stays, description: why(data.error?.code), action: mayRetry(data.error?.code) ? act('Try again', 'download-again', () => make(data.format, watch.left)) : undefined });
    const goes = { ...stays, duration: 10_000, onAutoClose: stays.onDismiss };
    const showLeft = watch.left && latestShow.current ? act('Show me', 'download-show', () => (toast.dismiss(notice), latestShow.current?.())) : undefined;
    toast.success(`${nameOf(data.format)} file ready`, { ...goes, description: watch.left ?? from, action: showLeft });
    if (watch.save) {
      setWatch({ ...watch, save: false });
      fetchFile(data.exportId, data.format);
    }
    // The notice is redrawn when what it says changes; the calls its buttons make are the current ones.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [notice, data?.status, data?.newerExists, unread]);

  React.useEffect(() => {
    if (!notice) return;
    return () => void toast.dismiss(notice);
  }, [notice]);

  return { now: (format: ExportFormat) => void now(format), working: choices.isPending || start.isPending || (!!watch && busy(data?.status)) };
}

/** What the notice says of a document with gaps: the file is made either way, so it names what is left and blocks nothing. */
function unfilled({ count, items }: ExportChoices['toFill']): string | null {
  if (!count) return null;
  const note = items.some((i) => i.kind === 'note');
  if (note && count === 1) return 'The note on page one is still in the document.';
  // `plural` writes the number itself.
  return `${plural(count, 'thing is', 'things are')} not filled in.${note ? ' The note on page one is one of them.' : ''}`;
}

/** Choosing a kind of file makes it and hands it to the browser. Nothing is drawn for someone who may not download. */
export function DownloadButton({ item, before, onShow, small, disabled }: { item: WrittenItem; before?: () => Promise<boolean>; /** Goes to the first thing that is not filled in; gets this button, to give the focus back to. */ onShow?: (from: HTMLElement) => void; /** In a title row. */ small?: boolean; disabled?: boolean }) {
  const button = React.useRef<HTMLButtonElement>(null);
  const download = useDownload(item, { before, onShow: onShow && (() => onShow(button.current!)) });
  if (!isOffered('startExport') || item.can?.download.ok !== true) return null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button ref={button} variant={small ? 'ghost' : 'outline'} size={small ? 'icon' : 'default'} aria-label="Download" title="Download" aria-busy={download.working} disabled={disabled || download.working} data-testid="document-download">
          {download.working ? <Loader2 className="animate-spin" aria-hidden /> : <Download aria-hidden />}
          {!small && <span className="hidden sm:inline">Download</span>}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {downloadsOf(item.kind).map(({ format, name }) => (
          <DropdownMenuItem key={format} onSelect={() => download.now(format)} data-testid={`document-download-${format}`}>
            {name}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
