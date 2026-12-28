'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';

import { usePagedQuery } from '@/hooks/paged-query';
import { api } from '@/lib/api';
import { sdk } from '@/lib/api/ops-sdk';
import type { CaseRecordFilters, CaseRecordPatch } from '@/lib/types/case-records';
import type { ListParams } from '@/lib/types/query';
import { useTeamQuery } from './team-query';

const root = ['case-records'] as const;

export const useCaseRecords = (p: { page: number; pageSize: number } & Pick<ListParams, 'sortBy' | 'sortOrder'> & CaseRecordFilters, enabled = true) =>
  usePagedQuery({
    queryKey: [...root, 'list', p],
    queryFn: () =>
      sdk((ops) =>
        ops.raw.agents.cases_list({
          query: { page: p.page, pageSize: p.pageSize, sortBy: p.sortBy, sortOrder: p.sortOrder, search: p.search, status: p.status, priority: p.priority, assignee: p.assignee, overdue: p.overdue, customerId: p.customerId },
        }),
      ),
    enabled,
  });
/** `enabled` false while no case is named, so nothing is asked. */
export const useCaseRecord = (id: string, enabled = true) => useTeamQuery({ queryKey: [...root, 'one', id], queryFn: () => api.caseRecords.get(id), enabled });

function useCaseWrite<A>(fn: (a: A) => Promise<unknown>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSuccess: () => qc.invalidateQueries({ queryKey: root }) });
}

export const useChangeCaseRecord = () => useCaseWrite(({ id, patch }: { id: string; patch: CaseRecordPatch }) => api.caseRecords.change(id, patch));
export const useAddCaseNote = () => useCaseWrite(({ id, text }: { id: string; text: string }) => api.caseRecords.addNote(id, text));
