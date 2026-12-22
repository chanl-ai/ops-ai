'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';

import { usePagedQuery } from '@/hooks/paged-query';
import { api } from '@/lib/api';
import type { AuditFilters, AuditView, GrantFilters, GrantInput, GrantView, RoleFilters, RoleInput, ToolCallFilters } from '@/lib/types/governance';
import type { ListParams } from '@/lib/types/query';
import { useTeamQuery } from './team-query';

/** Logs keys start with 'logs', access keys with 'access'; an access write also adds an audit entry. */
export const gk = {
  calls: (p: unknown) => ['logs', 'calls', p] as const,
  call: (id: string) => ['logs', 'call', id] as const,
  audit: (p: unknown) => ['logs', 'audit', p] as const,
  identities: (p: unknown) => ['access', 'identities', p] as const,
  grants: (p: unknown) => ['access', 'grants', p] as const,
  roles: (p: unknown) => ['access', 'roles', p] as const,
  options: ['access', 'options'] as const,
};

/** `enabled` false while the person does not hold the call log's cell, so nothing is asked that tools-service refuses. */
export const useToolCalls = (p: ListParams<ToolCallFilters>, enabled = true) => usePagedQuery({ queryKey: gk.calls(p), queryFn: () => api.governance.toolCalls.list(p), enabled });
export const useToolCall = (id: string | null) => useTeamQuery({ queryKey: gk.call(id ?? ''), queryFn: () => api.governance.toolCalls.get(id!), enabled: !!id });
/** `enabled` false while the person's permissions say the service would refuse, so the page asks nothing it cannot read. */
export const useAudit = (p: ListParams<AuditFilters> & { view: AuditView }, enabled = true) => usePagedQuery({ queryKey: gk.audit(p), queryFn: () => api.governance.audit.list(p), enabled });
/** The view's entries as a CSV link to download; the export writes its own audit entry, so the log is read again. */
export const useExportAudit = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (p: ListParams<AuditFilters> & { view: AuditView }) => api.governance.audit.exportCsv(p),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['logs', 'audit'] }),
  });
};

export const useIdentities = (p: ListParams) => usePagedQuery({ queryKey: gk.identities(p), queryFn: () => api.governance.access.identities(p) });
export const useGrants = (p: ListParams<GrantFilters> & { view: GrantView }) => usePagedQuery({ queryKey: gk.grants(p), queryFn: () => api.governance.access.grants(p) });
export const useRoles = (p: ListParams<RoleFilters>) => usePagedQuery({ queryKey: gk.roles(p), queryFn: () => api.governance.access.roles(p) });
export const useAccessOptions = () => useTeamQuery({ queryKey: gk.options, queryFn: api.governance.access.options, staleTime: 60_000 });

function useAccessWrite<A, R>(fn: (a: A) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSuccess: () => Promise.all(['access', 'logs'].map((r) => qc.invalidateQueries({ queryKey: [r] }))) });
}

export const useGrantAccess = () => useAccessWrite((i: GrantInput) => api.governance.access.grant(i));
export const useRevokeGrants = () => useAccessWrite(({ ids, reason }: { ids: string[]; reason: string }) => api.governance.access.revoke(ids, reason));
export const useExtendGrants = () => useAccessWrite(({ ids, days }: { ids: string[]; days: number }) => api.governance.access.extend(ids, days));
export const useAssignRole = () => useAccessWrite((i: RoleInput) => api.governance.access.assignRole(i));
export const useRemoveRoles = () => useAccessWrite((ids: string[]) => api.governance.access.removeRoles(ids));
