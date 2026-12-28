'use client';

import * as React from 'react';
import { hashKey, keepPreviousData, type QueryKey, type UseQueryOptions, type UseQueryResult } from '@tanstack/react-query';
import { toast } from 'sonner';

import { PICK_LIST } from '@/lib/pick-lists';

import { useQueryTeam, useTeamQuery } from './team-query';

/**
 * A list that pages, filters or refreshes on the server (docs/console/standards.md, Designed states, Partial). The
 * previous rows stay on screen while the next ones load, and a list that loaded keeps showing when a later fetch fails:
 * a background refetch, or a new page, view or search. React Query drops placeholder data once a new key's fetch
 * fails, so the last loaded data is kept here and the failure is a toast, not a blank page. `isError` and `error` stay
 * as React Query reports them; a page's `isError && !data` gate then shows its error only when nothing ever loaded.
 * What is kept is one team's: after a switch the new team's list loads, or says it could not. Any write marks the
 * kept rows out of date (`PICK_LIST`), so a list opened after it asks again.
 */
export function usePagedQuery<TQueryFnData, TError = Error, TData = TQueryFnData, TQueryKey extends QueryKey = QueryKey>(
  options: UseQueryOptions<TQueryFnData, TError, TData, TQueryKey> & { enabled?: boolean },
): UseQueryResult<TData, TError> {
  const query = useTeamQuery({ ...options, meta: { ...options.meta, ...PICK_LIST }, placeholderData: keepPreviousData as never });
  const team = useQueryTeam();
  const held = React.useRef<{ team: string; data: TData } | undefined>(undefined);
  if (query.data !== undefined) held.current = { team, data: query.data };
  const kept = held.current?.team === team ? held.current.data : undefined;
  const has = kept !== undefined;
  const { isError, errorUpdatedAt, refetch } = query;
  const id = hashKey(options.queryKey);
  React.useEffect(() => {
    if (!isError || !has) return;
    toast.error('Couldn’t refresh this list', {
      id,
      description: 'Showing the last results that loaded.',
      action: { label: 'Try again', onClick: () => void refetch() },
    });
  }, [isError, errorUpdatedAt, id, refetch, has]);
  return query.data === undefined && kept !== undefined ? ({ ...query, data: kept } as UseQueryResult<TData, TError>) : query;
}
