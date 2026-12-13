import type { Agent } from './types/domain.ts';

/**
 * The workflows that name the agent. Its own one-step workflow (`own`) is made by the service when the agent is first
 * published and is left out: nobody added it anywhere.
 */
export const workflowsRunning = (a: Pick<Agent, 'usedIn'>) => a.usedIn.filter((u) => !u.own);
