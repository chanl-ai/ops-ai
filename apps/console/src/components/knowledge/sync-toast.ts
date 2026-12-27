import { toast } from 'sonner';
import type { Copy } from '../../lib/added-files.ts';
import { count, plural } from '../../lib/format.ts';
import type { ItemStatus, SyncRun } from '@/lib/types/knowledge';

/** What a refresh of a whole base answers: a run for each source it synced, and each source it left out, with why. */
export interface BaseSynced {
  runs: { id: string; status: string; counts: { upserted?: number; deleted?: number; failed?: number } }[];
  skipped: { sourceId: string; reason: string }[];
}

/** Why a refresh left sources out: each reason once (sources the person cannot see share one), three at most. */
function leftOut(skipped: BaseSynced['skipped']): string {
  const why = [...new Set(skipped.map((s) => s.reason))];
  return [...why.slice(0, 3), ...(why.length > 3 ? [`${count(why.length - 3)} more were left out.`] : [])].join(' ');
}

/** The words for a sync's answer, for one source or a whole base. */
export function syncMessage({ runs, skipped }: BaseSynced, fail: string): AddMessage {
  const going = runs.filter((r) => r.status === 'queued' || r.status === 'running');
  // One line for each run, as the API counted it: a base with several sources answers several.
  const counts = runs.map((r) => `${count(r.counts.upserted ?? 0)} changed, ${count(r.counts.deleted ?? 0)} deleted, ${count(r.counts.failed ?? 0)} failed`).join('; ');
  const why = leftOut(skipped);
  const say = (text: string) => [text, why].filter(Boolean).join(' ');
  if (!runs.length) return skipped.length ? { tone: 'warning', title: 'Nothing was synced', description: why } : { tone: 'info', title: 'Nothing to sync', description: '' };
  if (going.length) return { tone: 'info', title: 'Queued, still running', description: say(`${plural(going.length, 'run')}: ${going.map((r) => r.id).join(', ')}${why && '.'}`) };
  if (runs.some((r) => r.status === 'failed' || r.status === 'cancelled')) return { tone: 'error', title: fail, description: say(`${counts}. The source's history says why.`) };
  if (skipped.length) return { tone: 'warning', title: `Synced, ${plural(skipped.length, 'source')} left out`, description: say(`${counts}.`) };
  return { tone: 'success', title: 'Synced', description: counts };
}

/**
 * One toast for a sync from click to answer. Sync now, Refresh and Retry failed answer when the sync ends or after
 * 25 s, so it shows `doing` at once, then the runs' counts, or that they are still queued.
 */
export function toastSync(asked: Promise<SyncRun | BaseSynced>, doing: string, fail: string): void {
  const id = toast.loading(doing);
  // Not the mutation's own callbacks: those are dropped when the screen that asked closes, leaving the toast loading.
  void asked.then(
    (answer) => {
      const m = syncMessage('runs' in answer ? answer : { runs: [answer], skipped: [] }, fail);
      toast[m.tone](m.title, { id, description: m.description || undefined });
    },
    (e: Error) => toast.error(fail, { id, description: e.message }),
  );
}

type FilesRun = { status: string; counts: SyncRun['counts']; errors?: { itemTitle?: string }[] };

/** What an add did, as the route answered it: a new base with its files, files into a base or a source, one page, or a new source. */
export type Added =
  | { what: 'files'; into: string; added: number; notAdded: string[]; /** Files whose content was here already, each with the document that holds it. */ copies?: Copy[]; run: FilesRun | null }
  | { what: 'base'; name: string; files?: { added: number; notAdded: string[]; run: FilesRun }; addError?: string }
  | { what: 'page'; title: string; outcome: 'created' | 'updated' | 'unchanged' | 'queued'; status?: ItemStatus; error?: string | null }
  | { what: 'source'; name: string; pushed: boolean; syncing: boolean; /** Hosts an admin has yet to approve; nothing is read until then. */ waitingHosts?: string[]; approval: { state: 'approved' } | { state: 'waiting'; reason: string } | { state: 'none' } };

export interface AddMessage {
  tone: 'success' | 'info' | 'warning' | 'error';
  title: string;
  description: string;
}

const READY = 'Ready: agents can cite it now.';

function copyWords(c: Copy): string {
  if (c.retired) return c.name === c.of ? `${c.of} is here but retired. Restore it to use it.` : `${c.name} was left out: it has the same content as ${c.of}, which is retired. Restore ${c.of} to use it.`;
  return c.name === c.of ? `${c.of} is already here, unchanged.` : `${c.name} was left out: it has the same content as ${c.of}.`;
}

/**
 * The words for an add, for every way of adding: counts in one order (ready, being read, skipped, failed), a file
 * that failed or was sent but not added by name, and a sync named only when one runs. A queued run has read nothing yet, so
 * every file it took is "being read".
 */
export function addMessage(a: Added): AddMessage {
  if (a.what === 'page') {
    if (a.outcome === 'queued') return { tone: 'success', title: `Added ${a.title}`, description: 'Being read: it is searchable when the rebuild of this knowledge base ends.' };
    if (a.outcome === 'unchanged') return { tone: 'info', title: `${a.title} is unchanged`, description: 'The text is the same as the saved page.' };
    if (a.status !== 'indexed') return { tone: 'error', title: `${a.title} was saved but not indexed`, description: a.error || 'The Documents tab says why.' };
    return { tone: 'success', title: a.outcome === 'updated' ? `${a.title} replaced` : `Added ${a.title}`, description: READY };
  }
  if (a.what === 'base') {
    const title = `Created ${a.name}`;
    if (a.addError) return { tone: 'warning', title, description: `Its files were not added: ${a.addError} Add them again on the Documents tab.` };
    if (!a.files) return { tone: 'success', title, description: 'Add documents or a source; the first index build starts then.' };
    const files = addMessage({ what: 'files', into: a.name, ...a.files });
    return { tone: files.tone === 'error' ? 'warning' : files.tone, title, description: files.description };
  }
  if (a.what === 'source') {
    const title = `${a.name} created`;
    if (a.pushed) return { tone: 'success', title, description: 'Waiting for items: it has no sync of its own.' };
    if (a.waitingHosts?.length) return { tone: 'info', title, description: `Nothing is read until an admin approves ${a.waitingHosts.join(', ')}. The first sync runs then.` };
    if (!a.syncing) return { tone: 'info', title, description: 'No sync has started: press Sync now on the source.' };
    if (a.approval.state === 'waiting') return { tone: 'warning', title, description: `The first sync is under way. Its AI steps are waiting for approval: ${a.approval.reason}` };
    return { tone: 'success', title, description: a.approval.state === 'approved' ? 'The first sync is under way, with its AI steps approved.' : 'The first sync is under way.' };
  }
  const copies = (a.copies ?? []).map(copyWords).join(' ');
  const notAdded = [copies, a.notAdded.length ? `Not added: ${a.notAdded.join(', ')}.` : ''].filter(Boolean).join(' ');
  if (!a.added && copies) return { tone: a.notAdded.length ? 'warning' : 'info', title: `Nothing new to add to ${a.into}`, description: notAdded };
  if (!a.added) return { tone: 'error', title: `No file was added to ${a.into}`, description: notAdded };
  // Null: the files are in the source and no sync could start, so they wait for the next one.
  if (!a.run) return { tone: a.notAdded.length ? 'warning' : 'info', title: `Added ${plural(a.added, 'file')} to ${a.into}`, description: [`${count(a.added)} waiting for the next sync.`, notAdded].filter(Boolean).join(' ') };
  const c = a.run.counts;
  const failed = c.failed ?? 0;
  const names = (a.run.errors ?? []).flatMap((e) => (e.itemTitle ? [e.itemTitle] : []));
  // A run counts everything the source holds, so files added earlier come back as unchanged: only what is left of
  // the files added now can have been skipped.
  const skipped = Math.min((c.skipped ?? 0) + (c.unchanged ?? 0), Math.max(0, a.added - (c.upserted ?? 0) - (c.reading ?? 0) - failed));
  const parts: [number, string][] =
    a.run.status === 'queued'
      ? [[a.added, 'being read']]
      : [
          [c.upserted ?? 0, 'ready'],
          [c.reading ?? 0, 'being read'],
          [skipped, 'skipped'],
          [failed, names.length ? `failed: ${names.join(', ')}` : 'failed'],
        ];
  const counts = parts.filter(([n]) => n > 0).map(([n, word]) => `${count(n)} ${word}`).join(', ');
  const which = failed && !names.length ? 'The Documents tab says which.' : skipped ? 'The Documents tab says why.' : '';
  return { tone: failed || a.notAdded.length ? 'warning' : 'success', title: `Added ${plural(a.added, 'file')} to ${a.into}`, description: [counts && `${counts}.`, which, notAdded].filter(Boolean).join(' ') };
}

/** How long a message with a button stays: long enough to read it and reach the button. */
export const ACTION_TOAST_MS = 20_000;

/** Shows an add's message as one toast, with an optional action. */
export function toastAdded(a: Added, action?: { label: string; onClick: () => void }): void {
  const m = addMessage(a);
  toast[m.tone](m.title, { description: m.description || undefined, action, duration: action && ACTION_TOAST_MS });
}

/**
 * What the bases list says and opens once New knowledge base answers: the message, the tab the base opens on, and
 * how many of its files could not be read (for Try again). Files that were refused are said, and Documents opens.
 */
export function baseCreated(r: { kb: { name: string }; added?: { files: readonly unknown[]; run: FilesRun }; addError?: string }): { added: Added; tab: 'documents' | 'sources'; failed: number } {
  return { added: { what: 'base', name: r.kb.name, files: r.added && { added: r.added.files.length, notAdded: [], run: r.added.run }, addError: r.addError }, tab: r.added || r.addError ? 'documents' : 'sources', failed: r.added?.run.counts.failed ?? 0 };
}
