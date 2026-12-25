import type { Agent, AgentGovernance, AgentGovernanceChange, DataClass, GovernancePerson } from '@/lib/types/domain';
import type { Member } from '@/lib/types/settings';
import type { PublishBlocker } from '@/lib/types/references';
import { SENSITIVITIES } from '@/lib/model-forms';

import { ApiError } from '../contract';

/** The class each sample tool's app declares; a tool not listed declares none. */
const TOOL_CLASSES: Record<string, DataClass> = { tl_1: 'restricted', tl_6: 'confidential', tl_8: 'confidential', tl_10: 'internal', tl_11: 'confidential' };

interface Held {
  owner: string | null;
  sponsor: string | null;
  declared: DataClass | null;
}

/** Sample agents in each state: all set, class from tools, class unknown, nothing set, and an owner who left. */
const SEED: Record<string, Held> = {
  ag_fraud: { owner: 'm.okafor@harborpine.example', sponsor: 'm.okafor@harborpine.example', declared: null },
  ag_loan: { owner: 'p.shah@harborpine.example', sponsor: null, declared: null },
  ag_kyb: { owner: 'a.singh@harborpine.example', sponsor: 'a.singh@harborpine.example', declared: null },
  ag_dispute: { owner: 'd.brooks@harborpine.example', sponsor: 'd.brooks@harborpine.example', declared: 'restricted' },
  ag_branch: { owner: 'former.colleague@harborpine.example', sponsor: 't.haddad@harborpine.example', declared: null },
};

const rank = (c: DataClass) => SENSITIVITIES.indexOf(c);

export interface AgentGovernanceDeps {
  members: () => Member[];
  /** The signed-in demo person, who counts as a member of every team. */
  me: { email: string; name: string };
  teamName: (teamId: string | null) => string;
  /** Whether the team asks for an owner before a publish (the `ownerRequired` policy). */
  ownerRequired: (teamId: string) => boolean;
}

/**
 * Owner, sponsor and declared data class as agents-service keeps them: beside the agent, never in a version, so a
 * change leaves the agent's digest alone. The refusals are the service's two 422s.
 */
export function createAgentGovernanceMock(deps: AgentGovernanceDeps) {
  const held = new Map<string, Held>(Object.entries(SEED));
  const heldOf = (agentId: string): Held => held.get(agentId) ?? { owner: null, sponsor: null, declared: null };

  const teamMembers = (teamId: string | null) => deps.members().filter((m) => m.teamId === teamId && m.status === 'active');
  const memberOf = (teamId: string | null, email: string): { name: string; role: string } | null => {
    const m = teamMembers(teamId).find((x) => x.email.toLowerCase() === email);
    if (m) return { name: m.name, role: m.role };
    return email === deps.me.email.toLowerCase() ? { name: deps.me.name, role: 'admin' } : null;
  };
  const person = (teamId: string | null, email: string | null): GovernancePerson | null => {
    if (!email) return null;
    const m = memberOf(teamId, email);
    return { email, name: m?.name ?? null, role: m?.role ?? null, admin: m?.role === 'admin', inTeam: !!m };
  };

  const fromTools = (toolIds: string[]): DataClass | null =>
    toolIds.reduce<DataClass | null>((top, t) => {
      const c = TOOL_CLASSES[t];
      return c && (!top || rank(c) > rank(top)) ? c : top;
    }, null);

  const dataClass = (declared: DataClass | null, toolIds: string[]): AgentGovernance['dataClass'] => {
    const tools = fromTools(toolIds);
    const status = tools && (!declared || rank(declared) <= rank(tools)) ? 'from_tools' : declared ? 'declared' : toolIds.length ? 'unknown' : 'not_set';
    const value = status === 'from_tools' ? tools : declared;
    return { value, status, declared, fromTools: tools, toolsUnread: false, notCounted: toolIds.filter((t) => !TOOL_CLASSES[t]) };
  };

  const of = (a: Pick<Agent, 'id' | 'teamId' | 'toolIds'>): AgentGovernance => {
    const h = heldOf(a.id);
    return { owner: person(a.teamId, h.owner), sponsor: person(a.teamId, h.sponsor), dataClass: dataClass(h.declared, a.toolIds) };
  };

  /** A new agent's owner is the person who made it; its sponsor the team's admin when there is exactly one. */
  const start = (a: Pick<Agent, 'id' | 'teamId'>) => {
    const admins = teamMembers(a.teamId).filter((m) => m.role === 'admin');
    held.set(a.id, { owner: deps.me.email.toLowerCase(), sponsor: admins.length === 1 ? admins[0].email.toLowerCase() : null, declared: null });
  };

  const set = (a: Pick<Agent, 'id' | 'teamId' | 'toolIds'>, change: AgentGovernanceChange) => {
    const next = { ...heldOf(a.id) };
    const outside: { field: 'owner' | 'sponsor'; email: string }[] = [];
    for (const field of ['owner', 'sponsor'] as const) {
      const email = change[field]?.trim().toLowerCase();
      if (change[field] === undefined) continue;
      if (email && !memberOf(a.teamId, email)) outside.push({ field, email });
      next[field] = email ?? null;
    }
    if (outside.length)
      throw new ApiError(`${outside.map((p) => p.email).join(' and ')} is not in ${deps.teamName(a.teamId)}.`, 422, undefined, 'not_in_team', { teamId: a.teamId, people: outside });
    if (change.dataClass !== undefined) {
      const lowest = fromTools(a.toolIds);
      if (change.dataClass && lowest && rank(change.dataClass) < rank(lowest))
        throw new ApiError(`This agent's tools work with ${lowest} data, so its data class cannot be ${change.dataClass}.`, 422, undefined, 'class_below_tools', { minimum: lowest });
      next.declared = change.dataClass;
    }
    held.set(a.id, next);
  };

  /** What the owner rule stops a publish with, worded as the service words it. */
  const problems = (a: Pick<Agent, 'id' | 'teamId'>): PublishBlocker[] => {
    if (!a.teamId || !deps.ownerRequired(a.teamId)) return [];
    const { owner } = heldOf(a.id);
    if (owner && memberOf(a.teamId, owner)) return [];
    const [kind, message] = owner
      ? (['owner_left', "This agent's owner has left the team. Set a new owner to publish."] as const)
      : (['owner_missing', 'This agent has no owner. Set an owner to publish.'] as const);
    return [{ kind, id: null, position: null, message }];
  };

  return { of, start, set, problems };
}
