'use client';

import * as React from 'react';

// Questions and answers in an ask sheet stay while the person follows a citation and comes back: module scope outlives
// the sheet within one page load, and session storage covers a full reload of the page they return to.
const KEPT = new Map<string, unknown[]>();

function read<T>(key: string): T[] {
  const held = KEPT.get(key);
  if (held) return held as T[];
  try {
    return JSON.parse(sessionStorage.getItem(key) ?? '[]') as T[];
  } catch {
    return [];
  }
}

/** One sheet's turns, kept under `key` across closing the sheet and following a citation. */
export function useKeptTurns<T>(key: string): [T[], React.Dispatch<React.SetStateAction<T[]>>] {
  const [turns, setTurns] = React.useState<T[]>(() => read<T>(key));
  React.useEffect(() => {
    KEPT.set(key, turns);
    try {
      sessionStorage.setItem(key, JSON.stringify(turns));
    } catch {}
  }, [key, turns]);
  return [turns, setTurns];
}

/** Marks the current history entry, which a citation's navigation leaves behind, so Back reopens the sheet there. */
export function keepOpen(flag: string): void {
  window.history.replaceState({ ...window.history.state, [flag]: true }, '');
}

/**
 * Opens the sheet when the person comes Back to an entry `keepOpen` marked, then clears the mark, so a later visit by
 * address is a new entry and starts with the sheet closed.
 */
export function useReopenOnBack(flag: string, open: () => void, dep?: unknown): void {
  React.useEffect(() => {
    if (!history.state?.[flag]) return;
    open();
    const { [flag]: _marked, ...rest } = history.state;
    history.replaceState(rest, '');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [flag, dep]);
}
