import type { ListParams } from '@/lib/types/query';

import type { KnowledgeApi } from './knowledge-contract';
import { optionsQs } from './options';

type Get = <T>(path: string) => Promise<T>;
type Send = <T>(method: string, path: string, body?: unknown) => Promise<T>;

/** The names of the files sent: kb-service refuses one for any other, such as an upload that failed. */
const namesFor = (fileIds: string[], names?: Record<string, string>) =>
  names && Object.fromEntries(Object.entries(names).filter(([id]) => fileIds.includes(id)));

/** REST routes for knowledge; `get`, `send` and `qs` come from the main HTTP client so auth and envelopes match. */
export function createKnowledgeHttp(get: Get, send: Send, qs: (p: ListParams) => string, download: (path: string, name: string) => Promise<{ url: string; name: string }>): KnowledgeApi {
  return {
    kbs: {
      list: (p) => get(`/knowledge-bases?${qs(p)}`),
      options: (p) => get(`/knowledge-bases/options?${optionsQs(p)}`),
      get: (id) => get(`/knowledge-bases/${id}`),
      create: (i) => send('POST', '/knowledge-bases', i),
      update: (id, patch) => send('PATCH', `/knowledge-bases/${id}`, patch),
      remove: (id) => send('DELETE', `/knowledge-bases/${id}`),
      duplicate: (id) => send('POST', `/knowledge-bases/${id}/duplicate`),
      refresh: (id) => send('POST', `/knowledge-bases/${id}/refresh`),
      cancelJob: (id) => send('POST', `/knowledge-bases/${id}/refresh/cancel`),
      retryFailed: (id) => send('POST', `/knowledge-bases/${id}/retry-failed`),
      attachSources: (id, sourceIds) => send('POST', `/knowledge-bases/${id}/sources`, { sourceIds }),
      detachSource: (id, sourceId) => send('DELETE', `/knowledge-bases/${id}/sources/${sourceId}`),
      setSourceRules: (id, sourceId, rules) => send('PUT', `/knowledge-bases/${id}/sources/${sourceId}/rules`, { rules }),
      unanswered: (id, p) => get(`/knowledge-bases/${id}/unanswered?${qs(p)}`),
      changeQuestion: (questionId, input) => send('PATCH', `/knowledge-unanswered/${questionId}`, input),
      documents: (id, p) => get(`/knowledge-bases/${id}/documents?${qs(p)}`),
      exportDocuments: (id, p) => download(`/knowledge-bases/${id}/documents?format=csv&${qs(p)}`, 'documents.csv'),
      query: (id, i) => send('POST', `/knowledge-bases/${id}/query`, i),
      addPage: (id, i) => send('POST', `/knowledge-bases/${id}/pages`, i),
      addDocuments: (id, fileIds, names) => send('POST', `/knowledge-bases/${id}/documents`, { fileIds, names: namesFor(fileIds, names) }),
      bulkRefresh: (ids) => send('POST', '/knowledge-bases/bulk-refresh', { ids }),
      bulkRemove: (ids) => send('POST', '/knowledge-bases/bulk-delete', { ids }),
    },
    sources: {
      list: (p) => get(`/sources?${qs(p)}`),
      get: (id) => get(`/sources/${id}`),
      create: (i, opts) => send('POST', '/sources', { ...i, ...opts }),
      update: (id, patch) => send('PATCH', `/sources/${id}`, patch),
      remove: (id) => send('DELETE', `/sources/${id}`),
      sync: (id, opts) => send('POST', `/sources/${id}/sync`, opts),
      addFiles: (id, fileIds, names) => send('POST', `/sources/${id}/files`, { fileIds, names: namesFor(fileIds, names) }),
      putItem: (id, input) => send('POST', `/sources/${id}/items`, input),
      cancelRun: (runId) => send('POST', `/sync-runs/${runId}/cancel`),
      setPaused: (id, paused) => send('POST', `/sources/${id}/${paused ? 'pause' : 'resume'}`),
      tombstones: (id) => get(`/sources/${id}/tombstones`),
      liftTombstones: (id, ids) => send('POST', `/sources/${id}/tombstones/lift`, { ids }),
      items: (id, p) => get(`/sources/${id}/items?${qs(p)}`),
      runs: (id, p) => get(`/sources/${id}/runs?${qs(p)}`),
      run: (runId) => get(`/sync-runs/${runId}`),
      preview: (config) => send('POST', '/sources/preview', { config }),
      scopes: (input) => send('POST', '/sources/scopes', input),
      previewHeld: (i) => send('POST', '/sources/preview-held', i),
      samples: (sourceId) => get(`/ingest/samples${sourceId ? `?sourceId=${sourceId}` : ''}`),
      previewSplit: (i) => send('POST', '/ingest/preview-split', i),
      aiEstimate: (id) => get(`/sources/${id}/ai-estimate`),
      decideAiSteps: (id, decision) => send('POST', `/sources/${id}/ai-approval`, { decision }),
      bulkSync: (ids) => send('POST', '/sources/bulk-sync', { ids }),
      bulkSetPaused: (ids, paused) => send('POST', '/sources/bulk-pause', { ids, paused }),
      bulkRemove: (ids) => send('POST', '/sources/bulk-delete', { ids }),
    },
    items: {
      get: (id) => get(`/items/${id}`),
      reprocess: (ids) => send('POST', '/items/reprocess', { ids }),
      exclude: (ids) => send('POST', '/items/exclude', { ids }),
      verify: (id, verified, until) => send('POST', `/items/${id}/verify`, { verified, until }),
      markOutdated: (id, note) => send('PUT', `/items/${id}/outdated`, { note }),
      retire: (id) => send('PUT', `/items/${id}/retired`, {}),
      restore: (id) => send('DELETE', `/items/${id}/retired`),
      bulk: (input) => send('POST', '/items/bulk', input),
      flag: (id, input) => send('POST', `/items/${id}/flags`, input),
      settleFlag: (flagId, status) => send('PATCH', `/knowledge-flags/${flagId}`, { status }),
      setTags: (id, tags) => send('PUT', `/items/${id}/tags`, { tags }),
      setOwner: (id, owner) => send('PUT', `/items/${id}/owner`, { owner }),
      remove: (id) => send('DELETE', `/items/${id}`),
      addTag: (ids, tag) => send('POST', '/items/tag', { ids, tag }),
      setMetadata: (id, values) => send('PATCH', `/items/${id}/metadata`, { values }),
    },
    sourceKinds: () => get('/knowledge/source-kinds'),
    lookups: () => get('/knowledge/lookups'),
  };
}
