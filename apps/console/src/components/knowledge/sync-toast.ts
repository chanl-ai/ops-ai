import { toast } from 'sonner';
import { count, plural } from '@/lib/format';
import type { SyncRun } from '@/lib/types/knowledge';

/**
 * One toast for a sync from click to answer. Sync now, Refresh and Retry failed answer when the sync ends or after
 * 25 s, so it shows `doing` at once, then the runs' counts, or that they are still queued.
 */
export function toastSync(asked: Promise<SyncRun | SyncRun[]>, doing: string, fail: string): void {
  const id = toast.loading(doing);
  // Not the mutation's own callbacks: those are dropped when the screen that asked closes, leaving the toast loading.
  void asked.then(
    (answer) => {
      const runs = [answer].flat();
      const going = runs.filter((r) => r.status === 'queued' || r.status === 'running');
      // One line for each run, as the API counted it: a base with several sources answers several.
      const counts = runs.map((r) => `${count(r.counts.upserted ?? 0)} changed, ${count(r.counts.deleted ?? 0)} deleted, ${count(r.counts.failed ?? 0)} failed`).join('; ');
      if (going.length) toast.info('Queued, still running', { id, description: `${plural(going.length, 'run')}: ${going.map((r) => r.id).join(', ')}` });
      else if (!runs.length) toast.info('Nothing to sync', { id, description: undefined });
      else if (runs.some((r) => r.status === 'failed' || r.status === 'cancelled')) toast.error(fail, { id, description: `${counts}. The source's history says why.` });
      else toast.success('Synced', { id, description: counts });
    },
    (e: Error) => toast.error(fail, { id, description: e.message }),
  );
}
