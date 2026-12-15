// An ask sheet's questions and answers live here, not in the sheet: the sheet unmounts when it closes or the person
// follows a citation, and an answer that arrives then is still written to its turn. Module scope outlives the sheet for
// one page load; session storage covers a reload of the page the person comes Back to. Keys carry the person and the
// team, so another sign-in or team on a shared machine never sees these turns.
const PREFIX = 'ops.ask.';
const KEPT = new Map<string, readonly unknown[]>();
const LISTENERS = new Map<string, Set<() => void>>();
// Requests sent in this page load and not yet settled, as `${key}|${turn id}`. A turn with no result that is not here
// was sent before a reload and its answer is lost.
const LIVE = new Set<string>();
export const NO_TURNS: readonly unknown[] = [];

const storage = (): Storage | undefined => (typeof window === 'undefined' ? undefined : window.sessionStorage);

/** The turns under `key`, read from session storage the first time in a page load. */
export function keptTurns(key: string): readonly unknown[] {
  const held = KEPT.get(key);
  if (held) return held;
  let found: readonly unknown[] = NO_TURNS;
  try {
    found = JSON.parse(storage()?.getItem(key) ?? '[]') as unknown[];
  } catch {
    // No storage, or a value from another build: start empty.
  }
  KEPT.set(key, found);
  return found;
}

function save(key: string, turns: readonly unknown[]): void {
  KEPT.set(key, turns);
  try {
    storage()?.setItem(key, JSON.stringify(turns));
  } catch {
    // No storage: the turns last until the page goes.
  }
  for (const l of LISTENERS.get(key) ?? []) l();
}

/** The full key for one sheet's turns, for one person in one team. */
export function keptKey(person: string, team: string, name: string): string {
  return `${PREFIX}${person}:${team}:${name}`;
}

/** Replaces the turns under `key`, from inside or outside a mounted sheet. */
export function setKept<T>(key: string, next: (turns: T[]) => T[]): void {
  save(key, next([...(keptTurns(key) as T[])]));
}

/** Calls `listener` whenever the turns under `key` change; returns the unsubscribe. */
export function watchKept(key: string, listener: () => void): () => void {
  const set = LISTENERS.get(key) ?? new Set();
  set.add(listener);
  LISTENERS.set(key, set);
  return () => {
    set.delete(listener);
  };
}

/** Runs one request for turn `id`, marked live until it settles, so a closed sheet's turn is not taken for lost. */
export async function follow<R>(key: string, id: string, work: Promise<R>): Promise<R> {
  const mark = `${key}|${id}`;
  LIVE.add(mark);
  try {
    return await work;
  } finally {
    LIVE.delete(mark);
  }
}

/** Whether turn `id`'s request is still running in this page load. */
export function isLive(key: string, id: string): boolean {
  return LIVE.has(`${key}|${id}`);
}

/** Forgets every kept question and answer; signing out calls it, so a shared machine never shows the last person's. */
export function clearKeptTurns(): void {
  for (const key of [...KEPT.keys()]) save(key, NO_TURNS);
  KEPT.clear();
  try {
    const s = storage();
    if (s) for (const k of Object.keys(s)) if (k.startsWith(PREFIX)) s.removeItem(k);
  } catch {
    // No storage, nothing kept.
  }
}
