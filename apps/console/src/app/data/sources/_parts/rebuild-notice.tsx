'use client';

import Link from 'next/link';
import { CircleAlert, CircleCheck, Layers } from 'lucide-react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { useSyncRun } from '@/hooks/knowledge-queries';
import { plural } from '@/lib/format';
import type { SyncRun } from '@/lib/types/knowledge';

/**
 * The rebuild a settings save started, followed until it ends. `reads` is true when the save changed how files are read,
 * false when it only changed what is done with the text, and undefined for a rebuild found running on opening the page.
 */
export function RebuildNotice({ started, reads, itemCount, onDismiss }: { started: SyncRun; reads?: boolean; itemCount: number; onDismiss?: () => void }) {
  const run = useSyncRun(started.id).data ?? started;
  const items = plural(run.counts.total ?? itemCount, 'item');
  const failed = run.counts.failed ?? 0;
  const live = run.status === 'queued' || run.status === 'running';
  const good = run.status === 'success';
  const Icon = live ? Layers : good ? CircleCheck : CircleAlert;
  const title = live
    ? `Rebuilding ${items} in the background`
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
    ? `${reads === undefined ? '' : reads ? 'Every file is read again, then split into chunks. ' : 'Chunks are made again from the text already read; no file is read or fetched again. '}Search uses the old chunks of an item until its new ones are ready.`
    : good
      ? 'Search uses the new chunks.'
      : 'Items not rebuilt keep their old chunks. Sync history says what happened.';
  return (
    <Alert data-testid="rebuild-notice" role="status">
      <Icon className="size-4" />
      <AlertTitle>{title}</AlertTitle>
      <AlertDescription className="flex flex-col items-start gap-2">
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
