'use client';

import * as React from 'react';
import { CircleAlert, CircleCheck, Clock, EyeOff, FileText, FlaskConical, Loader2, RotateCcw } from 'lucide-react';

import { TriedValues } from '@/components/document-types/tried-values';
import { callsText } from '@/components/document-types/type-draft';
import { EntityPicker } from '@/components/shared/entity-picker';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { QueryError } from '@/components/shared/query-states';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { Skeleton } from '@/components/ui/skeleton';
import { tryFileOptions, type SessionTry, useSessionTry, useStartTry, useTry, useTryEstimate } from '@/hooks/document-type-queries';
import { ApiError } from '@/lib/api/contract';
import { plural } from '@/lib/format';
import type { DocumentTypeTry, DocumentTypeVersionInput, TriedFile } from '@/lib/types/document-types';
import { cn } from '@/lib/utils';

/** The most files one try reads, as documents-service bounds it. */
const MAX_FILES = 5;

const refusedWith = (e: Error | null, status: number) => e instanceof ApiError && e.status === status;

/**
 * Reading up to five files with the version on the page before it is saved. The service compares each value with the
 * one the file holds; the sheet picks the files, shows the cost first and follows the try until it ends.
 */
export function TrySheet({ typeId, input, open, onOpenChange }: { typeId: string; input: DocumentTypeVersionInput; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full gap-0 sm:max-w-3xl" data-testid="try-sheet">
        <SheetHeader className="border-b">
          <SheetTitle className="flex items-center gap-2">
            <FlaskConical className="size-4 shrink-0" /> Try your changes
          </SheetTitle>
          <SheetDescription>Reads the files with the version on this page. No version is saved, and no value on a file changes.</SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 overflow-y-auto p-4">{open && <TryPanel typeId={typeId} input={input} />}</div>
      </SheetContent>
    </Sheet>
  );
}

function TryPanel({ typeId, input }: { typeId: string; input: DocumentTypeVersionInput }) {
  const last = useSessionTry(typeId).data;
  const start = useStartTry();
  const [picked, setPicked] = React.useState<string[] | null>(null);
  const [choosing, setChoosing] = React.useState(false);
  const files = picked ?? last?.fileIds ?? [];
  // Asked for one file before any is chosen: a team that hides personal data is refused here, before choosing.
  const cost = useTryEstimate(typeId, Math.min(Math.max(files.length, 1), MAX_FILES), input);
  const source = React.useMemo(() => tryFileOptions(typeId), [typeId]);

  if (refusedWith(cost.error, 400))
    return (
      <Alert data-testid="try-hidden">
        <EyeOff className="size-4" />
        <AlertTitle>A try cannot run in this team</AlertTitle>
        <AlertDescription>Your team hides personal data, so the values read could not be shown to you. Save the version and run a test on its samples instead.</AlertDescription>
      </Alert>
    );

  const run = () => start.mutate({ id: typeId, input, fileIds: files }, { onSuccess: () => (setPicked(null), setChoosing(false)) });
  const spend = cost.isError ? 'Cost unknown' : !cost.data ? 'Working out the cost…' : `${callsText(cost.data)}, ${cost.data.estimatedCost == null ? 'cost unknown' : `about $${cost.data.estimatedCost} to $${cost.data.maxCost}`}`;
  const refused = start.isError && (
    <Alert variant={refusedWith(start.error, 409) ? 'default' : 'destructive'} data-testid={refusedWith(start.error, 409) ? 'try-busy' : 'try-refused'}>
      {refusedWith(start.error, 409) ? <Clock className="size-4" /> : <CircleAlert className="size-4" />}
      <AlertTitle>{refusedWith(start.error, 409) ? 'A try of this type is still running' : 'The try did not start'}</AlertTitle>
      <AlertDescription>{refusedWith(start.error, 409) ? 'One runs at a time. Yours can start when it ends.' : start.error.message}</AlertDescription>
    </Alert>
  );

  if (last && !choosing)
    return (
      <div className="flex flex-col gap-4">
        {refused}
        <TryResult
          typeId={typeId}
          tried={last}
          changedSince={JSON.stringify(last.input) !== JSON.stringify(input)}
          actions={
            <div className="flex flex-wrap items-center gap-2 border-t pt-4">
              <span className="w-full text-sm text-muted-foreground tabular-nums sm:mr-auto sm:w-auto">{spend}</span>
              <Button type="button" variant="outline" size="sm" onClick={() => setChoosing(true)} data-testid="change-files">
                Change files
              </Button>
              <LoadingButton type="button" variant="outline" size="sm" isLoading={start.isPending} onClick={run} data-testid="try-again">
                <RotateCcw className="size-4" /> Run again
              </LoadingButton>
            </div>
          }
        />
      </div>
    );

  const tooMany = files.length > MAX_FILES;
  return (
    <div className="flex flex-col gap-4">
      {refused}
      <FormField id="try-files" label="Files" error={tooMany ? `Choose up to ${MAX_FILES} files.` : undefined} hint={`Up to ${MAX_FILES}. Files this type has read before show what would change.`}>
        <EntityPicker
          source={source}
          value={files}
          onChange={(next) => {
            setPicked(next);
            start.reset();
          }}
          addLabel="Add file"
          searchPlaceholder="Find a file"
          emptyText="No file matches."
          icon={FileText}
          testId="try-files"
        />
      </FormField>
      <div className="flex flex-wrap items-center gap-3 border-t pt-4">
        <span className="mr-auto text-sm text-muted-foreground tabular-nums" data-testid="try-cost">
          {files.length ? spend : 'Choose a file to see the cost.'}
        </span>
        {last && (
          <Button type="button" variant="ghost" onClick={() => (setPicked(null), setChoosing(false), start.reset())}>
            Cancel
          </Button>
        )}
        <LoadingButton type="button" isLoading={start.isPending} disabled={!files.length || tooMany} onClick={run} data-testid="try-run">
          Run
        </LoadingButton>
      </div>
    </div>
  );
}

/** What the try came to, from the service's own counts. */
function summary({ counts: c, hiddenFiles, valuesHidden, status }: DocumentTypeTry): string {
  const out: string[] = [];
  if (status === 'running') return `${c.read} of ${plural(c.files, 'file')} read. You can close this and open it again from Try.`;
  if (valuesHidden) out.push('Your team hides personal data, so the values read are not shown.');
  else if (c.changedValues) out.push(`${plural(c.changedValues, 'value')} ${c.changedValues === 1 ? 'changes' : 'change'} in ${c.changedFiles} of ${plural(c.files, 'file')}.`);
  else if (c.read > (c.firstReads ?? 0)) out.push('No value changes.');
  if (c.firstReads) out.push(`${plural(c.firstReads, 'file')} read for the first time.`);
  if (c.notRead) out.push(`${plural(c.notRead, 'file')} could not be read.`);
  if (hiddenFiles) out.push(`${plural(hiddenFiles, 'file')} left out, because you may not open ${hiddenFiles === 1 ? 'it' : 'them'}.`);
  return out.join(' ');
}

function TryResult({ typeId, tried, changedSince, actions }: { typeId: string; tried: SessionTry; changedSince: boolean; actions: React.ReactNode }) {
  const query = useTry(typeId, tried.id);
  const [chosen, setChosen] = React.useState<string | null>(null);
  const run = query.data;
  if (query.isError)
    return (
      <>
        <QueryError what="this try" onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error} />
        {actions}
      </>
    );
  if (!run) return <Skeleton className="h-40 w-full" />;
  const running = run.status === 'running';
  const shown = run.files.find((f) => f.fileId === chosen) ?? run.files.find((f) => f.status === 'done');
  return (
    <>
      <p className={cn('flex items-center gap-2 text-sm', running && 'text-muted-foreground')} role="status" data-testid="try-status">
        {running && <Loader2 className="size-4 shrink-0 animate-spin" />}
        {summary(run)}
      </p>
      {changedSince && !running && (
        <p className="text-sm text-muted-foreground" data-testid="try-stale">
          The page changed after this try. Run again to try what is on it now.
        </p>
      )}
      <ul className="flex flex-col gap-2">
        {run.files.map((f) => (
          <li key={f.fileId}>
            <button
              type="button"
              aria-pressed={f === shown}
              disabled={f.status !== 'done'}
              onClick={() => setChosen(f.fileId)}
              data-testid={`try-file-${f.fileId}`}
              className={cn('flex w-full flex-wrap items-center gap-2 rounded-md border bg-card px-3 py-2 text-left text-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none', f === shown && 'border-primary bg-primary/5')}
            >
              <FileText className="size-4 shrink-0 text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate font-medium" title={f.name}>
                {f.name}
              </span>
              <FileOutcome file={f} hidden={run.valuesHidden} />
            </button>
          </li>
        ))}
      </ul>
      {shown?.status === 'done' && !run.valuesHidden && <TriedValues key={shown.fileId} file={shown} fields={tried.input.fields} />}
      {!running && actions}
    </>
  );
}

/** How reading one file ended: how many values change, or the service's own words for why it was not read. */
function FileOutcome({ file: f, hidden }: { file: TriedFile; hidden: boolean }) {
  if (f.status === 'queued')
    return (
      <Badge variant="outline" className="gap-1 text-muted-foreground">
        <Loader2 className="size-3 animate-spin" /> Reading
      </Badge>
    );
  if (f.status !== 'done')
    return (
      <>
        <Badge variant="outline" className="gap-1 text-destructive-text">
          <CircleAlert className="size-3" /> Not read
        </Badge>
        {f.error?.message && <span className="w-full pl-6 text-xs text-muted-foreground">{f.error.message}</span>}
      </>
    );
  return (
    <>
      {!hidden && <span className="text-xs text-muted-foreground tabular-nums">{f.changedValues === null ? 'First read' : f.changedValues === 0 ? 'No change' : `${f.changedValues} changed`}</span>}
      <Badge variant="outline" className="gap-1">
        <CircleCheck className="size-3 text-success" /> Read
      </Badge>
    </>
  );
}
