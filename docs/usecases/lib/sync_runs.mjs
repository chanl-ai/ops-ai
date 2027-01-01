// kb-service answers a sync, and an add that syncs, with the ended run (200) or, for one still going after its wait,
// with the run queued (202). A use case that reads what the sync did waits here until the run has ended. A try that may pass is queued again after a wait, so the timeout covers retries.

export async function untilEnded(run, read, timeoutMs = 600_000) {
  const deadline = Date.now() + timeoutMs;
  while (['queued', 'running'].includes(run?.status)) {
    if (Date.now() > deadline) throw new Error(`sync run ${run.id} has not ended`);
    await new Promise((done) => setTimeout(done, 500));
    run = await read(run.id);
  }
  return run;
}

export const readRun = (kb, headers) => async (id) => (await (await fetch(`${kb}/v1/sync-runs/${id}`, { headers })).json()).data;

/** The ended run of a sync, from the reply to the request. */
export async function syncEnded(kb, reply, headers) {
  if (![200, 202].includes(reply.status)) throw new Error(`sync answered ${reply.status} ${(await reply.text()).slice(0, 300)}`);
  return untilEnded((await reply.json()).data, readRun(kb, headers));
}
