'use client';

import Link from 'next/link';
import { AlertTriangle, CheckCircle2, CircleDashed, RotateCcw } from 'lucide-react';

import { documentHref } from '@/components/knowledge/document-sheet';
import { ERROR_CLASS_LABEL, retryLine, RunStatusBadge, triggerLabel, waitingWords } from '@/components/knowledge/knowledge-meta';
import { LoadingButton } from '@/components/shared/loading-button';
import { QueryError } from '@/components/shared/query-states';
import { Row, Rows, Section } from '@/components/shared/surface';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Progress } from '@/components/ui/progress';
import { Skeleton } from '@/components/ui/skeleton';
import { useSourceRuns, useSyncAsked } from '@/hooks/knowledge-queries';
import { plural, relativeTime } from '@/lib/format';
import { panelView } from '@/lib/sync-progress';
import type { SourceDetail } from '@/lib/types/knowledge';

/** The newest run alone: the list is served newest first. */
const NEWEST = { page: 1, pageSize: 1 };

/**
 * Where the source's sync stands: what is running and how far it is, what a queued run waits for, why a run failed,
 * and the files that failed, each by name with its reason. Try again reads only the failed files again; it is shown
 * to a person who may change the source (the service's own answer, `canEdit`) and the service refuses anyone else.
 * Everything comes from records the service keeps: the newest of the source's runs, the files that run names in its
 * errors, the run's own count of failures and the source's count of failed items. Nothing is filtered or counted here;
 * what to draw in each state is decided by `panelView` (lib/sync-progress.ts), which its tests cover.
 */
export function SourceSyncProgress({ source: s, busy, onTryAgain, tabHref }: { source: SourceDetail; busy: boolean; onTryAgain: () => void; tabHref: (tab: string, query?: string) => string }) {
  const runs = useSourceRuns(s.id, NEWEST);
  const run = runs.data?.data[0] ?? null;
  const asked = useSyncAsked(s.id);
  const view = panelView({ pending: runs.isPending, failed: runs.isError && !runs.data, asked, run, source: { itemsFailed: s.itemsFailed, canEdit: s.canEdit, revoked: s.status === 'revoked' } });
  const { progress, files } = view;
  // While the call is unanswered the newest run read may be the one before, which says nothing about this sync.
  const earlier = asked && progress.kind === 'waiting' && run?.status !== 'queued';

  const button =
    view.button === 'hidden' ? undefined : (
      <LoadingButton size="sm" variant="outline" isLoading={busy} disabled={view.button === 'blocked'} onClick={onTryAgain} data-testid="sync-try-again">
        <RotateCcw className="size-3.5" /> Try again
      </LoadingButton>
    );

  if (view.state === 'loading')
    return (
      <Section title="Sync">
        <div className="flex flex-col gap-2" aria-busy="true" aria-label="Loading the sync" data-testid="sync-progress-loading">
          <Skeleton className="h-4 w-56" />
          <Skeleton className="h-2 w-full" />
        </div>
      </Section>
    );
  if (view.state === 'error')
    return (
      <Section title="Sync">
        <QueryError what="the sync" onRetry={() => void runs.refetch()} retrying={runs.isFetching} error={runs.error} testId="sync-progress-error" />
      </Section>
    );

  return (
    <div data-testid="sync-progress" data-state={view.state}>
      <Section
        title="Sync"
        description={run && !earlier ? `${triggerLabel(run.trigger)} · started ${relativeTime(run.startedAt)}` : undefined}
        actions={
          <>
            {button}
            {run && !earlier && (
              <Button asChild size="sm" variant="ghost">
                <Link href={tabHref('history', `run=${run.id}`)}>Open run</Link>
              </Button>
            )}
          </>
        }
      >
        <div className="flex flex-col gap-3">
          {progress.kind === 'never' && (
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <CircleDashed className="size-4" /> No sync has run yet.
            </p>
          )}
          {progress.kind === 'idle' && (
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <CheckCircle2 className="size-4 text-success-text" /> Nothing is running. The last sync left no failed file.
            </p>
          )}
          {progress.kind === 'waiting' && (
            <div className="flex flex-col items-start gap-1.5">
              {run?.status === 'queued' ? <RunStatusBadge status={run.status} label={waitingWords(run)} /> : <RunStatusBadge status="queued" />}
              <p className="text-sm text-muted-foreground">{(run?.status === 'queued' && retryLine(run)) || 'Nothing is read until it starts.'}</p>
            </div>
          )}
          {progress.kind === 'running' && (
            <div className="flex flex-col gap-1.5">
              <span className="text-sm tabular-nums">{progress.line}</span>
              {progress.percent === null ? <Progress value={100} className="animate-pulse" aria-label="Sync in progress" /> : <Progress value={progress.percent} aria-label={`${progress.percent} percent checked`} />}
            </div>
          )}
          {progress.kind === 'failed' && (
            <Alert variant="destructive" data-testid="sync-failed">
              <AlertTriangle className="size-4" />
              <AlertTitle>The last sync failed</AlertTitle>
              <AlertDescription>
                <p>{progress.reason ?? 'It ended without saying why. Open the run for its log.'}</p>
                {(view.button === 'blocked' || s.health?.state === 'needs_reconnect') && <p>Reconnect the source’s app before trying again.</p>}
              </AlertDescription>
            </Alert>
          )}
          {s.itemsFailed > 0 && (
            <div className="flex flex-col gap-2" data-testid="sync-failed-files">
              <p className="text-sm font-medium">{plural(s.itemsFailed, 'file')} could not be read</p>
              {files.length > 0 ? (
                <Rows className="rounded-md border" testId="sync-failed-list">
                  {files.map((f) => (
                    <Row
                      key={f.key}
                      href={f.id ? documentHref(f.id) : undefined}
                      wrap
                      leading={<AlertTriangle className="size-4 text-destructive-text" />}
                      title={f.name}
                      description={f.reason ?? (f.errorClass && f.errorClass in ERROR_CLASS_LABEL ? ERROR_CLASS_LABEL[f.errorClass as keyof typeof ERROR_CLASS_LABEL] : 'No reason was recorded.')}
                    />
                  ))}
                </Rows>
              ) : (
                view.note && (
                  <p className="text-sm text-muted-foreground" data-testid="sync-failed-note">
                    {view.note}
                  </p>
                )
              )}
              <Button asChild size="sm" variant="ghost" className="self-start">
                <Link href={tabHref('items', 'status=failed')}>View items</Link>
              </Button>
            </div>
          )}
        </div>
      </Section>
    </div>
  );
}
