import type { QueryClient } from '@tanstack/react-query';

/** Marks a read as the choices of a picker (`meta: PICK_LIST`). */
export const PICK_LIST = { pickList: true } as const;

/**
 * Marks every picker's kept choices out of date, after a write that may have added, renamed or removed one. A picker
 * asks again when it is next opened; `refetchType: 'none'` keeps a write from sending a read for each picker on the page.
 */
export const expirePickLists = (client: QueryClient) =>
  client.invalidateQueries({ predicate: (q) => q.meta?.pickList === true, refetchType: 'none' });
