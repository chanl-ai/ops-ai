'use client';

import Link from 'next/link';
import { CircleAlert, CircleCheck, Loader2 } from 'lucide-react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Progress } from '@/components/ui/progress';
import { useSyncRun } from '@/hooks/knowledge-queries';
import { count, plural } from '@/lib/format';
import { syncProgress } from '@/lib/sync-progress';
import type { SyncRun } from '@/lib/types/knowledge';

/** The rebuild a settings save started, or one found running on opening the page, followed until it ends. */
export function RebuildNotice({ started, itemCount, onDismiss }: { started: SyncRun; itemCount: number; onDismiss?: () => void }) {
  const run = useSyncRun(started.id).data ?? started;
  const items = plural(run.counts.total ?? itemCount, 'item');
  const failed = run.counts.failed ?? 0;
  const live = run.status === 'queued' || run.status === 'running';
  const good = run.status === 'success';
  const Icon = live ? Loader2 : good ? CircleCheck : CircleAlert;
  const progress = syncProgress(run, 0);
  const percent = progress.kind === 'running' ? progress.percent : null;
  // The last item is counted when it starts, and its chunks still have to be made searchable after it.
  const far = percent === null ? 'Waiting to start' : percent === 100 ? 'Finishing' : `${count(run.counts.checked ?? 0)} of ${items}`;
  const title = live
    ? `Rebuilding ${items}`
    : good
      ? `Rebuilt ${items} with the new settings`
      : run.status === 'partial'
        ? `Rebuild finished, ${plural(failed, 'item')} failed`
        : run.status === 'cancelled'
          ? 'Rebuild cancelled'
          : run.status === 'skipped'
            ? 'Rebuild did not run'
            : 'Rebuild failed';
  const text = live
    ? 'Search uses the old chunks until the new ones are ready.'
    : good
      ? 'Search uses the new chunks.'
      : 'Items not rebuilt keep their old chunks. Sync history says what happened.';
  return (
    <Alert data-testid="rebuild-notice" role="status" className="sticky top-0 z-10">
      <Icon className={live ? 'size-4 animate-spin' : 'size-4'} />
      <AlertTitle>{title}</AlertTitle>
      <AlertDescription className="flex flex-col items-start gap-2">
        {live && (
          <div className="flex w-full items-center gap-3" data-testid="rebuild-progress">
            <Progress value={percent ?? 100} className={percent === null ? 'flex-1 animate-pulse' : 'flex-1'} aria-label="Rebuild progress" />
            <span className="shrink-0 text-xs tabular-nums">{far}</span>
          </div>
        )}
        <p>{text}</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" asChild>
            <Link href={`/data/sources/${run.sourceId}?tab=history&run=${run.id}`}>View run</Link>
          </Button>
          {!live && onDismiss && (
            <Button type="button" size="sm" variant="ghost" onClick={onDismiss}>
              Dismiss
            </Button>
          )}
        </div>
      </AlertDescription>
    </Alert>
  );
}
