'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';

import { usePagedQuery } from '@/hooks/paged-query';
import { api } from '@/lib/api';
import type { ListParams } from '@/lib/types/query';
import type { ProviderConnectionInput } from '@/lib/types/models';

const KEY = ['provider-connections'] as const;

/** The account's model provider connections (account admins only): endpoint, type, region and key name, never a key. */
export const useProviderConnections = (p: ListParams, enabled = true) => usePagedQuery({ queryKey: [...KEY, p], queryFn: () => api.providerConnections.list(p), retry: false, enabled });

export function useDeleteProviderConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.providerConnections.remove(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: KEY });
      // Its saved key goes with it when no other connection signs in with that key.
      qc.invalidateQueries({ queryKey: ['provider-keys'] });
    },
  });
}

export function useCreateProviderConnection() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: ({ input, scope }: { input: ProviderConnectionInput; scope?: 'install' }) => api.providerConnections.create(input, scope), onSuccess: () => {
      qc.invalidateQueries({ queryKey: KEY });
      qc.invalidateQueries({ queryKey: ['shared-default-model'] });
      // The secrets a connection is made with are saved as a key, which the Keys list shows.
      qc.invalidateQueries({ queryKey: ['provider-keys'] });
    },
  });
}
