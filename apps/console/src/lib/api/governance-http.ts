import type { ToolCallFilters } from '@/lib/types/governance';
import type { ListParams } from '@/lib/types/query';

import { ApiError } from './contract';
import { addSort } from './sort-query';

import type { GovernanceApi } from './governance-contract';

type Get = <T>(path: string) => Promise<T>;
type Send = <T>(method: string, path: string, body?: unknown) => Promise<T>;

/** REST routes for logs and access; `get`, `send` and `qs` come from the main HTTP client so auth and envelopes match. */
export function createGovernanceHttp(get: Get, send: Send, qs: (p: ListParams & { view?: string }) => string): GovernanceApi {
  return {
    toolCalls: {
      list: (p) => get(`/logs/tool-calls?${qs(p)}`),
      get: (id) => get(`/logs/tool-calls/${id}`),
    },
    audit: {
      list: (p) => get(`/logs/audit?${qs(p)}`),
      // Only platform-service writes the export (GET /v1/audit/export); a console without it has none to offer.
      exportCsv: () => Promise.reject(new ApiError('Exporting the audit log needs platform sign-in.', 501)),
    },
    access: {
      identities: (p) => get(`/access/identities?${qs(p)}`),
      grants: (p) => get(`/access/grants?${qs(p)}`),
      grant: (i) => send('POST', '/access/grants', i),
      revoke: (ids, reason) => send('POST', '/access/grants/revoke', { ids, reason }),
      extend: (ids, days) => send('POST', '/access/grants/extend', { ids, days }),
      roles: (p) => get(`/access/roles?${qs(p)}`),
      assignRole: (i) => send('POST', '/access/roles', i),
      removeRoles: (ids) => send('POST', '/access/roles/delete', { ids }),
      options: () => get('/access/options'),
    },
  };
}

/**
 * The tool-call log on tools-service's own `GET /v1/executions`: every gateway call, newest first, filtered by the
 * thread it ran for (`runId`), one tool (`tool`) or an app's tool sets (`moduleId`). The route serves rows, pages and the result and assistant facets, not the log's stats, and has no read of one
 * call's payloads yet, so opening a row reports that instead of a sheet.
 */
export function createExecutionsHttp(get: Get): GovernanceApi['toolCalls'] {
  return {
    list: (p: ListParams<ToolCallFilters>) => {
      const q = addSort(new URLSearchParams({ page: String(p.page), pageSize: String(p.pageSize) }), p);
      const thread = p.filters?.runId?.[0];
      if (thread) q.set('thread', thread);
      const tool = p.filters?.tool?.[0];
      if (tool) q.set('tool', tool);
      // The route takes one tool set; an app with several sends each, for the route to take them all once it does.
      for (const m of p.filters?.moduleId ?? []) q.append('moduleId', m);
      const link = p.filters?.link?.[0];
      if (link) q.set('link', link);
      if (p.search) q.set('search', p.search);
      for (const r of p.filters?.result ?? []) q.append('result', r);
      for (const a of p.filters?.assistant ?? []) q.append('assistant', a);
      const since = p.filters?.since?.[0];
      if (since) q.set('since', since);
      const until = p.filters?.until?.[0];
      if (until) q.set('until', until);
      return get(`/executions?${q}`);
    },
    get: () => Promise.reject(new ApiError('tools-service does not serve one call’s request and response yet.', 501)),
  };
}
