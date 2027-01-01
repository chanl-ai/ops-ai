import { MutationCache, type QueryClient } from '@tanstack/react-query';

/** Marks a read as rows a person looks a record up in: a picker's choices or a list page (`meta: PICK_LIST`). */
export const PICK_LIST = { pickList: true } as const;

/** Marks a write that adds, renames and removes nothing a list shows (`meta: KEEPS_LISTS`), so every list keeps its rows. */
export const KEEPS_LISTS = { keepsLists: true } as const;

/**
 * Marks every picker's kept choices and every list's kept rows out of date, after a write that may have added, renamed
 * or removed one. Each asks again when it is next opened; `refetchType: 'none'` keeps a write from sending a read for
 * each one on the page.
 *
 * A read already in flight may answer with rows from before the write, and its answer clears the mark, so it is marked
 * again once it has answered. Call this before the write's own refetches start: theirs carry the new rows.
 */
export function expirePickLists(client: QueryClient) {
  const lists = client.getQueryCache().findAll({ predicate: (q) => q.meta?.pickList === true });
  for (const list of lists) {
    // `fetch` joins the read in flight. A read that failed or was replaced by a newer one leaves nothing to mark.
    if (list.state.fetchStatus === 'fetching') void list.fetch().then(() => list.invalidate(), () => undefined);
  }
  return client.invalidateQueries({ predicate: (q) => q.meta?.pickList === true, refetchType: 'none' });
}

/**
 * The mutation cache whose every write marks the lists out of date, but for one marked `KEEPS_LISTS`. On a refusal too:
 * a write of several calls can make its record and fail on a later call. `onSuccess` here runs before the write's own.
 */
export const listsExpireAfterWrites = () =>
  new MutationCache({
    onSuccess: (_data, _input, _result, mutation, { client }) => (mutation.meta?.keepsLists ? undefined : expirePickLists(client)),
    onError: (_error, _input, _result, mutation, { client }) => (mutation.meta?.keepsLists ? undefined : expirePickLists(client)),
  });
