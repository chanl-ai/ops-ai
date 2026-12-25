import type { OpsAI } from '@chanl-ai/ops-ai';

import type { JobsApi } from './jobs-contract';

async function platform<T>(call: (routes: OpsAI['raw']['platform']) => Promise<T>): Promise<T> {
  // Loaded on first use: ops-sdk reads the service addresses from index.ts, which builds this client.
  const { sdk } = await import('./ops-sdk');
  return sdk((ops) => call(ops.raw.platform));
}

/** The Jobs routes through the generated SDK. */
export const createJobsHttp = (): JobsApi => ({
  list: (query) => platform((p) => p.jobs_list({ query })),
  counts: () => platform((p) => p.jobs_counts()),
  get: (id) => platform((p) => p.jobs_get({ path: { job_id: id } })),
  retry: (id) => platform((p) => p.jobs_retry({ path: { job_id: id } })),
  cancel: (id) => platform((p) => p.jobs_cancel({ path: { job_id: id } })),
});
