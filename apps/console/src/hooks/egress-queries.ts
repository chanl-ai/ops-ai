'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';

import { usePagedQuery } from '@/hooks/paged-query';
import { api } from '@/lib/api';
import type { EgressKind } from '@/lib/types/egress';
import type { ListParams } from '@/lib/types/query';
import { useCan } from './me-queries';
import { useTeamQuery } from './team-query';

const KEY = ['egress'] as const;

// tools-service reads the allow-list only to secrets_egress.view, so nothing is asked without it.
const useMayRead = () => useCan('secrets_egress', 'view') === true;
export const useEgress = () => useTeamQuery({ queryKey: KEY, queryFn: () => api.egress.list(), enabled: useMayRead() });
export const useEgressHosts = (p: ListParams) => usePagedQuery({ queryKey: [...KEY, 'hosts', p], queryFn: () => api.egress.hosts(p), enabled: useMayRead() });

export function useAddEgress() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (i: { kind: EgressKind; value: string; note: string }) => api.egress.add(i.kind, i.value, i.note), onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
}

export function useRemoveEgress() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (i: { kind: EgressKind; value: string }) => api.egress.remove(i.kind, i.value), onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
}
