'use client';

import { keepPreviousData, useMutation, useQueryClient } from '@tanstack/react-query';

import type { OptionSource } from '@/hooks/options-queries';
import { usePagedQuery } from '@/hooks/paged-query';
import { api } from '@/lib/api';
import type { UnansweredFilters, UnansweredQuestionInput } from '@/lib/types/knowledge';
import type { ListParams } from '@/lib/types/query';

const key = (kbId: string) => ['knowledge', 'unanswered', kbId] as const;

export const useQuestions = (kbId: string, params: ListParams<UnansweredFilters>) =>
  usePagedQuery({ queryKey: [...key(kbId), params], queryFn: () => api.knowledge.kbs.unanswered(kbId, params) });

/** How many questions of the base are open, for its view's label. */
export function useOpenQuestions(kbId: string | undefined) {
  const query = usePagedQuery({
    queryKey: [...key(kbId ?? ''), 'open-count'],
    queryFn: () => api.knowledge.kbs.unanswered(kbId!, { page: 1, pageSize: 1, filters: { status: ['open'] } }),
    enabled: !!kbId,
    placeholderData: keepPreviousData,
  });
  return query.data?.pagination.total;
}

export function useChangeQuestions(kbId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ ids, input }: { ids: string[]; input: UnansweredQuestionInput }) => Promise.all(ids.map((id) => api.knowledge.kbs.changeQuestion(id, input))),
    onSettled: () => qc.invalidateQueries({ queryKey: key(kbId) }),
  });
}

/** The base's documents, to name the one that solved a question. */
export const documentsOf = (kbId: string): OptionSource => ({
  key: `kb-documents-options-${kbId}`,
  fetch: async (p) => {
    const found = await api.knowledge.kbs.documents(kbId, { page: 1, pageSize: p.limit ?? 25, search: p.search });
    return { data: found.data.map((d) => ({ id: d.id, label: d.title })), nextCursor: null };
  },
});
