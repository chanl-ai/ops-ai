import type { QueryClient } from '@tanstack/react-query';

/** Marks a read as rows a person looks a record up in: a picker's choices or a list page (`meta: PICK_LIST`). */
export const PICK_LIST = { pickList: true } as const;

/**
 * Marks every picker's kept choices and every list's kept rows out of date, after a write that may have added, renamed
 * or removed one. Each asks again when it is next opened; `refetchType: 'none'` keeps a write from sending a read for
 * each one on the page.
 */
export const expirePickLists = (client: QueryClient) =>
  client.invalidateQueries({ predicate: (q) => q.meta?.pickList === true, refetchType: 'none' });
