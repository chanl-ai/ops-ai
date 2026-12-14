'use client';

import * as React from 'react';

import { useSession } from '@/hooks/auth-queries';
import { useTeam } from '@/hooks/use-team';
import { keptKey, keptTurns, NO_TURNS, setKept, watchKept } from '@/lib/ask-turns';

export { clearKeptTurns, follow, isLive } from '@/lib/ask-turns';

/**
 * One sheet's turns, named `name` within the signed-in person's current team (`lib/ask-turns`): the turns, a setter that
 * works after the sheet has closed, and the full key for `follow` and `isLive`.
 */
export function useKeptTurns<T>(name: string): [T[], (next: (turns: T[]) => T[]) => void, string] {
  const { session } = useSession();
  const { teamId } = useTeam();
  const key = keptKey(session?.user.id ?? 'anonymous', teamId ?? 'none', name);
  const subscribe = React.useCallback((l: () => void) => watchKept(key, l), [key]);
  const turns = React.useSyncExternalStore(
    subscribe,
    () => keptTurns(key),
    () => NO_TURNS,
  ) as T[];
  const set = React.useCallback((next: (turns: T[]) => T[]) => setKept(key, next), [key]);
  return [turns, set, key];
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
