import type { ReferenceContext } from '@/lib/types/references';

/**
 * The agent step's prompt is written in the shared text editor, as the agent the step names; no other setting is, and
 * the step has no editor until an agent is picked (the editor needs the agent to list what it can use).
 * Mentions are off: the engine sends the text to the agent as written and does not read `@kind:id`.
 */
export function promptEditorFor(type: string, field: string, params: Record<string, unknown>): { context: ReferenceContext; mentions: false } | null {
  if (type !== 'ops.ai.agent' || field !== 'prompt') return null;
  const agent = params.agent;
  return typeof agent === 'string' && agent !== '' ? { context: { forAgent: agent }, mentions: false } : null;
}
