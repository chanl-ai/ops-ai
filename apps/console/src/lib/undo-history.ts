/** One change that can be taken back: the value before it, and whether going back over it should fit the view again. */
interface Step<T> {
  value: T;
  refit: boolean;
}

/** The changes behind the value on screen (`past`, newest last) and those taken back from it (`future`, next last). */
export interface UndoHistory<T> {
  past: Step<T>[];
  future: Step<T>[];
}

const LIMIT = 100;

export const emptyHistory = <T>(): UndoHistory<T> => ({ past: [], future: [] });

/** A new change made on `before`; what had been undone can no longer be redone. */
export const recorded = <T>(h: UndoHistory<T>, before: T, refit = false): UndoHistory<T> => ({ past: [...h.past, { value: before, refit }].slice(-LIMIT), future: [] });

function step<T>(h: UndoHistory<T>, now: T, from: 'past' | 'future'): { history: UndoHistory<T>; value: T; refit: boolean } | null {
  const to = from === 'past' ? 'future' : 'past';
  const last = h[from].at(-1);
  if (!last) return null;
  const history = { ...h, [from]: h[from].slice(0, -1), [to]: [...h[to], { value: now, refit: last.refit }] };
  return { history, value: last.value, refit: last.refit };
}

export const undone = <T>(h: UndoHistory<T>, now: T) => step(h, now, 'past');
export const redone = <T>(h: UndoHistory<T>, now: T) => step(h, now, 'future');

/**
 * Applies an edit that has no undo of its own (text typed in a step's settings) to every value kept, so taking back an
 * earlier move or delete does not take the text back with it.
 */
export function revised<T>(h: UndoHistory<T>, edit: (value: T) => T): UndoHistory<T> {
  const each = (steps: Step<T>[]) => steps.map((s) => ({ ...s, value: edit(s.value) }));
  return { past: each(h.past), future: each(h.future) };
}
