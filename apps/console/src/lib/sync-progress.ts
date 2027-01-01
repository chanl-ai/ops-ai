import { count, plural } from './format.ts';

/** The parts of a sync run the source page reads to say where a sync stands. */
export interface RunSeen {
  status: string;
  counts: { total?: number; checked?: number; listed?: number; failed?: number };
  errors: readonly { itemId?: string | null; itemTitle?: string | null; message?: string | null; errorClass?: string | null }[];
  retryReason?: string | null;
  /** What started the run: `retry` and `full` read failed files again, the others skip those that did not change. */
  trigger?: string | null;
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

/** The runs that read every failed file again; a Sync now, a scheduled run and a settings run skip unchanged ones. */
const READS_FAILED_AGAIN: readonly string[] = ['retry', 'full'];

/**
 * Why no file is named under the count of failed files: the newest run ended without reading them, is going and will
 * not read them, or is going and names them when it ends.
 */
export const NOT_READ_AGAIN = 'The last run did not read them again, so it does not name them.';
export const SKIPS_UNCHANGED = 'This run reads only what changed, so it does not name them.';
export const NAMED_WHEN_ENDED = 'This run is reading them again. They are named here when it ends.';

/** What the Sync panel shows, from the read of the newest run and the source the service returned. */
export interface PanelSeen {
  /** The read of the newest run has not answered yet. */
  pending: boolean;
  /** The read failed and nothing earlier is held. */
  failed: boolean;
  /** A sync of this source was asked for and the call has not answered: the run read may still be the one before. */
  asked?: boolean;
  run: RunSeen | null;
  source: { itemsFailed: number; canEdit?: boolean | null; revoked: boolean };
}

export interface PanelView {
  state: 'loading' | 'error' | SyncProgress['kind'];
  progress: SyncProgress;
  button: 'offer' | 'blocked' | 'hidden';
  files: FailedFile[];
  /** Said under the count of failed files when the newest run names none of them. */
  note: string | null;
}

export function panelView({ pending, failed, asked, run, source }: PanelSeen): PanelView {
  const read = syncProgress(run, source.itemsFailed);
  const files = failedFiles(run);
  const settled = !pending && !failed;
  const going = !!asked || read.kind === 'waiting' || read.kind === 'running';
  const progress: SyncProgress = asked && read.kind !== 'running' ? { kind: 'waiting' } : read;
  return {
    state: pending ? 'loading' : failed ? 'error' : progress.kind,
    progress,
    button: tryAgain(progress, source),
    files,
    note: !settled || source.itemsFailed === 0 || files.length > 0 ? null : !going ? NOT_READ_AGAIN : READS_FAILED_AGAIN.includes(run?.trigger ?? '') ? NAMED_WHEN_ENDED : SKIPS_UNCHANGED,
  };
}
