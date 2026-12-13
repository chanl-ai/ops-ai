/** A call the reply's own limits stopped before it ran (the kernel words these "Not run: …"): it did nothing to show. */
export function wasNotRun(call: { status?: string; output?: unknown }): boolean {
  if (call.status !== 'failed' || typeof call.output !== 'object' || call.output === null) return false;
  const error = (call.output as { error?: unknown }).error;
  return typeof error === 'string' && error.startsWith('Not run:');
}

/**
 * Whether the turn's helper line tells a call to another agent. The frame only says started or finished, and
 * agents-service (chat_threads._asked) writes finished for any call no longer running, so a failed call or one held for
 * approval would read as answered. Those calls are drawn by their own card, which carries the failed state or the approval.
 */
const toldByHelper = (c: { status?: string }) => c.status !== 'failed' && c.status !== 'waiting';

/** The name prefix of a tool that asks another agent (ops_contracts.skill_run AGENT_TOOL_PREFIX). */
export const AGENT_CALL_PREFIX = 'agent__';

/** A call to another agent that its own card draws (see toldByHelper). It is shown in the reply, never folded into "N steps". */
export const agentCallDrawnAlone = (c: { name: string; status?: string }) => c.name.startsWith(AGENT_CALL_PREFIX) && !toldByHelper(c);

/**
 * The calls a reply draws as tool lines. A call to another agent that the turn's helper line already tells (same call
 * id) is left to that line, which carries the question, the answer and the link to its steps; drawing both showed
 * "Asking" and "Asked" for one call. A reply stored without turn blocks has no helper line, so its call stays.
 */
export const callsToDraw = <T extends { id: string; status?: string; output?: unknown }>(calls: T[], helpers?: { callId: string }[] | null): T[] => {
  // agents-service sends helpers: null on a turn that asked no other agent, which a default parameter does not cover.
  const told = new Set((helpers ?? []).map((h) => h.callId));
  return calls.filter((c) => !wasNotRun(c) && !(told.has(c.id) && toldByHelper(c)));
};

/** The helper lines a reply draws: all but those whose call is drawn by its own card (see toldByHelper). */
export const helpersToDraw = <H extends { callId: string }>(helpers?: H[] | null, calls?: { id: string; status?: string }[] | null): H[] => {
  const callOf = new Map((calls ?? []).map((c) => [c.id, c]));
  return (helpers ?? []).filter((h) => toldByHelper(callOf.get(h.callId) ?? {}));
};

/** The line for a call to another agent: Asking until the answer is in, then Asked, on the same line. */
export const askedLabel = (agentName: string, answered: boolean) => `${answered ? 'Asked' : 'Asking'} ${agentName}`;
