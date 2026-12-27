import type { Agent } from './types/domain.ts';

/**
 * The workflows that name the agent. Its own one-step workflow (`own`) is made by the service when the agent is first
 * published and is left out: nobody added it anywhere.
 */
export const workflowsRunning = (a: Pick<Agent, 'usedIn'>) => a.usedIn.filter((u) => !u.own);

/**
 * What stops the agent's delete, worded as the service refuses it (409 `in_use`): live workflows that run it, and chat
 * embeds that answer from it. A paused embed can be resumed, so it blocks; a retired one answers no page again.
 */
export function deleteBlockers(liveWorkflows: { workflowName: string }[], embeds: { name: string; retiredAt?: string | null }[]) {
  const answering = embeds.filter((e) => !e.retiredAt);
  const parts: string[] = [];
  if (liveWorkflows.length) parts.push(`Used by ${liveWorkflows.map((u) => u.workflowName).join(', ')}, which is live. Remove it from the workflow first.`);
  if (answering.length) {
    const one = answering.length === 1;
    parts.push(`The chat ${one ? 'embed' : 'embeds'} ${answering.map((e) => e.name).join(', ')} ${one ? 'answers' : 'answer'} from it. Retire ${one ? 'it' : 'them'} on Channels first.`);
  }
  return { blocked: parts.length > 0, description: parts.length ? parts.join(' ') : 'Nothing live uses it.' };
}
