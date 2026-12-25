import { count, plural } from './format.ts';

/** The parts of a sync run the source page reads to say where a sync stands. */
export interface RunSeen {
  status: string;
  counts: { total?: number; checked?: number; listed?: number; failed?: number };
  errors: readonly { itemId?: string | null; itemTitle?: string | null; message?: string | null; errorClass?: string | null }[];
  retryReason?: string | null;
}

/**
 * Where a source's sync stands, from its newest run and the service's count of its failed items: `never` before any
 * run, `waiting` for a queued one, `running` with how far it is, `failed` when the run itself failed, `failures` when
 * files failed, else `idle`.
 */
export type SyncProgress =
  | { kind: 'never' }
  | { kind: 'idle' }
  | { kind: 'waiting' }
  | { kind: 'running'; line: string; percent: number | null }
  | { kind: 'failed'; reason: string | null }
  | { kind: 'failures' };

export function syncProgress(run: RunSeen | null, failedItems: number): SyncProgress {
  if (!run) return { kind: 'never' };
  if (run.status === 'queued') return { kind: 'waiting' };
  if (run.status === 'running') {
    const { total, checked = 0, listed = 0, failed = 0 } = run.counts;
    // A run knows its total once it has listed everything; until then it can only say how many it has listed.
    if (!total) return { kind: 'running', line: `${plural(listed, 'item')} listed so far, ${count(failed)} failed`, percent: null };
    return { kind: 'running', line: `${count(checked)} of ${plural(total, 'item')} checked, ${count(failed)} failed`, percent: Math.min(100, Math.round((checked / total) * 100)) };
  }
  if (run.status === 'failed') {
    const said = run.errors.find((e) => !e.itemId && !e.itemTitle && e.message) ?? run.errors.find((e) => e.message);
    return { kind: 'failed', reason: said?.message ?? run.retryReason ?? null };
  }
  return failedItems > 0 ? { kind: 'failures' } : { kind: 'idle' };
}

/** Whether Try again is shown: `offer`, `blocked` when only a reconnect can help, `hidden` otherwise. */
export function tryAgain(p: SyncProgress, who: { canEdit?: boolean | null; revoked: boolean }): 'offer' | 'blocked' | 'hidden' {
  if ((p.kind !== 'failures' && p.kind !== 'failed') || who.canEdit === false) return 'hidden';
  return who.revoked ? 'blocked' : 'offer';
}

/** One file a run could not read, as the run recorded it. */
export interface FailedFile {
  key: string;
  /** The item's id, when the run reached one: its page can be opened. */
  id: string | null;
  name: string;
  reason: string | null;
  errorClass: string | null;
}

/** The files the run failed on, each once (its first error), in the order the run met them. */
export function failedFiles(run: RunSeen | null): FailedFile[] {
  const seen = new Set<string>();
  const files: FailedFile[] = [];
  for (const e of run?.errors ?? []) {
    const key = e.itemId ?? e.itemTitle;
    if (!key || seen.has(key)) continue;
    seen.add(key);
    files.push({ key, id: e.itemId ?? null, name: e.itemTitle || key, reason: e.message ?? null, errorClass: e.errorClass ?? null });
  }
  return files;
}
