'use client';

import * as React from 'react';

import { PURPOSE_LABEL } from '@/components/files/file-meta';
import { DialogShell } from '@/components/shared/dialog-shell';
import { DiscardDialog } from '@/components/shared/discard-dialog';
import { FilePicker } from '@/components/shared/file-picker';
import { FormField } from '@/components/shared/form-field';
import { FileUpload } from '@/components/shared/file-upload';
import { LoadingButton } from '@/components/shared/loading-button';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { useUploadLimits, type UploadItem } from '@/hooks/file-queries';
import { folderNames, wouldReplace } from '@/lib/added-files';
import { plural } from '@/lib/format';
import type { FilePurpose } from '@/lib/types/files';

/**
 * Add documents by uploading new files or picking ones already in Files. An upload goes to Files first, so
 * both ways end as file ids handed to `onSubmit`; the caller adds them to its record. Used by a knowledge base's
 * Sources tab; any page that attaches stored files can use it the same way. Without a `purpose` the person chooses one
 * of the purposes storage settings accept uploads for, and its limits apply; `pick={false}` offers upload only.
 */
export function AddDocumentsDialog({
  open,
  onOpenChange,
  title = 'Add documents',
  description,
  purpose: fixedPurpose,
  pick = true,
  noun = 'document',
  isPending,
  onSubmit,
  folder = false,
  initialFiles,
  startWith,
  uploadTitle = 'Upload new files',
  note,
  askDiscard = false,
  onClosedFocus,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  title?: string;
  description: string;
  purpose?: FilePurpose;
  pick?: boolean;
  noun?: string;
  isPending: boolean;
  /** `names` holds the name of each uploaded file by its id, so the caller can name one that was not taken; `folders`
   *  holds, by file id, the folder path of each uploaded file that came with its folder, which the add sends.
   *  `replace` is false until the person has seen which documents the add replaces: an add refused with
   *  `would_replace` names them here, and the next press sends true. */
  onSubmit: (fileIds: string[], names: Record<string, string>, folders: Record<string, string>, replace: boolean) => Promise<unknown>;
  /** Offers "Choose a folder"; see FileUpload. */
  folder?: boolean;
  /** Files dropped on the page before the dialog opened. */
  initialFiles?: File[];
  /** Opens the file or folder chooser at once. */
  startWith?: 'files' | 'folder';
  uploadTitle?: string;
  /** A line under the file controls, such as what applies to the files and where to change it. */
  note?: React.ReactNode;
  /** Asks before closing once a file was uploaded or picked. */
  askDiscard?: boolean;
  /** Puts the focus back once the dialog has closed: it opens with no trigger of its own to return to. */
  onClosedFocus?: () => void;
}) {
  const limits = useUploadLimits();
  const purposes = (limits.data?.perPurpose ?? []).map((l) => l.purpose);
  const [chosen, setChosen] = React.useState<FilePurpose>();
  const purpose = fixedPurpose ?? chosen ?? purposes[0];
  const [uploads, setUploads] = React.useState<UploadItem[]>([]);
  const [picked, setPicked] = React.useState<string[]>([]);
  const [error, setError] = React.useState<string>();
  const [asking, setAsking] = React.useState(false);
  // The documents an add of these files replaces; another choice of files withdraws it.
  const [clash, setClash] = React.useState<{ of: string; names: string[] } | null>(null);
  React.useEffect(() => {
    if (open) {
      setAsking(false);
      setUploads([]);
      setPicked([]);
      setChosen(undefined);
      setError(undefined);
      setClash(null);
    }
  }, [open]);

  const uploaded = uploads.flatMap((u) => (u.phase === 'ready' && u.fileId ? [u.fileId] : []));
  const busy = uploads.some((u) => u.phase === 'hashing' || u.phase === 'uploading' || u.phase === 'scanning');
  const ids = [...new Set([...uploaded, ...picked])];
  const chosenFiles = ids.join();
  const replaces = clash?.of === chosenFiles ? clash.names : null;
  // Under a long list of files the warning starts out of view.
  const warning = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (clash) warning.current?.scrollIntoView({ block: 'nearest' });
  }, [clash]);

  const submit = async () => {
    setError(undefined);
    try {
      await onSubmit(ids, Object.fromEntries(uploads.flatMap((u) => (u.fileId ? [[u.fileId, u.name]] : []))), folderNames(uploads), replaces !== null);
    } catch (e) {
      const names = wouldReplace(e);
      if (names) return setClash({ of: chosenFiles, names });
      setError((e as Error).message);
    }
  };

  const close = (o: boolean) => {
    if (o || isPending) return;
    if (askDiscard && (uploads.length || picked.length)) return setAsking(true);
    onOpenChange(false);
  };

  return (
    <>
    <DialogShell
      open={open}
      onOpenChange={close}
      onCloseAutoFocus={
        onClosedFocus &&
        ((e) => {
          e.preventDefault();
          onClosedFocus();
        })
      }
      size="md"
      title={title}
      description={description}
      footer={
        <div className="flex w-full items-center justify-end gap-2">
          {error && <p className="mr-auto text-xs text-destructive-text">{error}</p>}
          <Button variant="outline" onClick={() => close(false)} disabled={isPending}>
            Cancel
          </Button>
          <LoadingButton isLoading={isPending} disabled={busy || !ids.length} onClick={submit} data-testid="add-documents-submit">
            {replaces ? 'Add anyway' : ids.length ? `Add ${plural(ids.length, noun)}` : `Add ${noun}s`}
          </LoadingButton>
        </div>
      }
    >
      <div className="flex flex-col gap-4">
        {!fixedPurpose && (
          <FormField id="add-documents-purpose" label="Purpose" hint="Sets which types and sizes are accepted, and how long the files are kept.">
            <Select value={purpose} onValueChange={(v) => setChosen(v as FilePurpose)} disabled={uploads.length > 0}>
              <SelectTrigger id="add-documents-purpose" className="w-full bg-card" data-testid="add-documents-purpose">
                <SelectValue placeholder={limits.isPending ? 'Loading purposes…' : 'Choose a purpose'} />
              </SelectTrigger>
              <SelectContent>
                {purposes.map((p) => (
                  <SelectItem key={p} value={p}>
                    {PURPOSE_LABEL[p]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </FormField>
        )}
        {/* Keyed on the purpose: a new purpose starts a new upload under its own limits. */}
        {purpose && <FileUpload key={purpose} purpose={purpose} multiple onChange={setUploads} title={uploadTitle} testId="add-documents-upload" folder={folder} initialFiles={initialFiles} startWith={startWith} />}
        {pick && (
          <div className="flex flex-col gap-1.5">
            <p className="text-sm font-medium">Or pick from Files</p>
            <FilePicker value={picked} onChange={setPicked} />
          </div>
        )}
        {replaces && (
          <Alert ref={warning} data-testid="add-documents-replaces">
            <AlertTitle>{plural(replaces.length, 'document')} will be replaced</AlertTitle>
            <AlertDescription>
              <p className="break-words">
                {replaces.slice(0, 5).join(', ')}
                {replaces.length > 5 && ` and ${replaces.length - 5} more`}
              </p>
              <p>Another file has the same name, and the one added last becomes its next version. To keep both, rename the file first.</p>
            </AlertDescription>
          </Alert>
        )}
        {note}
      </div>
    </DialogShell>
    <DiscardDialog open={asking} onOpenChange={setAsking} title={`Discard these ${noun}s?`} description="Nothing is added until you press Add. Files already uploaded stay in Files." onDiscard={() => onOpenChange(false)} testId="add-documents-discard" />
    </>
  );
}
