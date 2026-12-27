import type { EngineRun } from '@/lib/types/engine';
import type { ListResult } from '@/lib/types/query';

import type { EngineApi } from './engine-contract';

type Get = <T>(path: string) => Promise<T>;
type Send = <T>(method: string, path: string, body?: unknown) => Promise<T>;

/** The runner's routes on agents-service; `get` and `send` come from a client whose base URL ends in /v1. */
export function createEngineHttp(get: Get, send: Send): EngineApi {
  return {
    nodeTypes: () => get('/workflows/node-types'),
    definition: (id, version) => get(`/workflows/definitions/${encodeURIComponent(id)}${version ? `?version=${version}` : ''}`),
    validate: (definition) => send('POST', '/workflows/definitions/validate', { definition }),
    publish: (definition) => send('POST', '/workflows/definitions', { definition }),
    deleteDefinition: (id) => send('DELETE', `/workflows/definitions/${encodeURIComponent(id)}`),
    saveWorkingCopy: (id, definition, base) => send('PUT', `/workflows/definitions/${encodeURIComponent(id)}/working-copy`, { definition, ...base }),
    diff: (id, from, to) => get(`/workflows/definitions/${encodeURIComponent(id)}/diff?from=${from}&to=${to}`),
    publishPreview: (id) => get(`/workflows/definitions/${encodeURIComponent(id)}/publish-preview`),
    requestPublish: (id, input) => send('POST', `/workflows/definitions/${encodeURIComponent(id)}/publish-requests`, input),
    setPaused: (id, paused) => send('POST', `/workflows/definitions/${encodeURIComponent(id)}/${paused ? 'pause' : 'resume'}`),
    sample: (id, step) => get(`/workflows/definitions/${encodeURIComponent(id)}/sample?step=${encodeURIComponent(step)}`),
    options: (source) => get(`/workflows/option-sources?source=${source}`),
    startRun: (input) => send('POST', '/runs', input),
    startWorkflow: (input) => send('POST', '/runs/start', input),
    run: (runId, opts) => get(`/runs/${encodeURIComponent(runId)}${opts?.inChat ? '?inChat=true' : ''}`),
    cancelRun: (runId) => send('POST', `/runs/${encodeURIComponent(runId)}/cancel`),
    retryRun: (runId) => send('POST', `/runs/${encodeURIComponent(runId)}/retry`),
    redriveRun: (runId, version = 'pinned') => send('POST', `/runs/${encodeURIComponent(runId)}/redrive`, { version }),
    runSetAsideEmail: (eventId) => send('POST', `/runs/set-aside-emails/${encodeURIComponent(eventId)}/run`),
  };
}
