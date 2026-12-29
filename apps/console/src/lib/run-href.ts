/** Where the run a tool call was made in is shown: the chat for an agent's call in one, the run for a workflow's step. */
export function runHref({ runId }: { runId: string }): string | undefined {
  if (runId.startsWith('th_')) return `/chat/${encodeURIComponent(runId)}`;
  if (runId.startsWith('wfrun_')) return `/build/runs/${encodeURIComponent(runId)}`;
  return undefined;
}
