'use client';

import { api } from '@/lib/api';
import { useTeamQuery } from './team-query';

/** The addresses of these members, by member id, read with the person's own rights; asks nothing for no ids. Its own
 * file, since the embedded chat draws the same cards and has no settings hooks. */
export const useMemberAddresses = (ids: string[]) =>
  useTeamQuery({
    queryKey: ['settings', 'members', 'addresses', ids],
    // An invite takes at most 50 people, so one page holds them.
    queryFn: async () => new Map((await api.settings.members.list({ page: 1, pageSize: 50, ids })).data.map((m) => [m.id, m.email])),
    enabled: ids.length > 0,
    retry: false,
  });
