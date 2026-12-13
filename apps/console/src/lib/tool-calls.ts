/** A call the reply's own limits stopped before it ran (the kernel words these "Not run: …"): it did nothing to show. */
export function wasNotRun(call: { status?: string; output?: unknown }): boolean {
  if (call.status !== 'failed' || typeof call.output !== 'object' || call.output === null) return false;
  const error = (call.output as { error?: unknown }).error;
  return typeof error === 'string' && error.startsWith('Not run:');
}

/**
 * The calls a reply draws as tool lines. A call to another agent that the turn's helper line already tells (same call
 * id) is left to that line, which carries the question, the answer and the link to its steps; drawing both showed
 * "Asking" and "Asked" for one call. A reply stored without turn blocks has no helper line, so its call stays.
 */
export const callsToDraw = <T extends { id: string; status?: string; output?: unknown }>(calls: T[], helpers: { callId: string }[] = []): T[] => {
  const told = new Set(helpers.map((h) => h.callId));
  return calls.filter((c) => !wasNotRun(c) && !told.has(c.id));
};

/** The line for a call to another agent: Asking until the answer is in, then Asked, on the same line. */
export const askedLabel = (agentName: string, answered: boolean) => `${answered ? 'Asked' : 'Asking'} ${agentName}`;
