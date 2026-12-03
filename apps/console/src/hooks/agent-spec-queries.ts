'use client';

/**
 * An agent's spec on the generated SDK: the document, the loop kinds it can run and the helper agents it names. A tab
 * that saves here changes only its own key of the spec it read, and sends the version and digest it read, so a save
 * made from an older copy is refused (409 `stale_base`) instead of writing over someone else's.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { sdk } from '@/lib/api/ops-sdk';
import type { AgentSpec, OpsAI } from '@chanl-ai/ops-ai';

import { useTeamQuery } from './team-query';

type Agents = OpsAI['raw']['agents'];
/** The spec routes' reply, with the document typed by the service's AgentSpec model (it travels as plain JSON). */
export type SpecView = Omit<Awaited<ReturnType<Agents['agents_read_spec']>>, 'spec'> & { spec: AgentSpec };
export type { AgentSpec };
export type LoopKind = Awaited<ReturnType<Agents['agents_list_loops']>>[number];
export type HelperView = Awaited<ReturnType<Agents['agents_list_helpers']>>[number];
/** The spec's keys a tab saves on its own. */
export type SpecPart = 'loop' | 'agents' | 'evals';

/** The route takes the document as plain JSON; its fields are AgentSpec's, which TypeScript cannot see as JSON values. */
const asDocument = (spec: AgentSpec) => spec as unknown as Record<string, never>;

const specKey = (id: string) => ['agent', id, 'spec'] as const;

/** The agent's newest spec, with the version and digest a save names and whether this person may change it. */
export const useAgentSpec = (agentId: string) =>
  useTeamQuery({ queryKey: specKey(agentId), queryFn: () => sdk((ops) => ops.raw.agents.agents_read_spec({ path: { agent_id: agentId } })) as Promise<SpecView> });

/** The loop kinds the install offers, each with whether it can run here and why not. */
export const useLoopKinds = () =>
  useTeamQuery({ queryKey: ['agent-loops'], queryFn: () => sdk((ops) => ops.raw.agents.agents_list_loops()), staleTime: 300_000 });

/** The helper agents the spec names, joined on the server; one the person may not open comes back hidden. */
export const useAgentHelpers = (agentId: string) =>
  useTeamQuery({ queryKey: ['agent', agentId, 'helpers'], queryFn: () => sdk((ops) => ops.raw.agents.agents_list_helpers({ path: { agent_id: agentId } })) });

/**
 * Saves keys of the spec as read: the rest of the document goes back as it came, with its version and digest. The
 * agent and its helpers are read again after, so the page's other saves start from the new version.
 */
export function useSaveSpecPatch(agentId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ base, patch }: { base: SpecView; patch: Partial<AgentSpec> | Record<string, unknown> }) =>
      sdk((ops) =>
        ops.raw.agents.agents_save_spec({
          path: { agent_id: agentId },
          body: { spec: asDocument({ ...base.spec, ...patch } as AgentSpec), baseVersion: base.version, baseDigest: base.digest },
        }),
      ),
    onSuccess: (view) => {
      qc.setQueriesData({ queryKey: specKey(agentId) }, view);
      return qc.invalidateQueries({ queryKey: ['agent', agentId] });
    },
  });
}

/** One key of the spec, saved as `useSaveSpecPatch` saves: the tabs that own a single key call this. */
export function useSaveSpecPart(agentId: string) {
  const save = useSaveSpecPatch(agentId);
  type Ask = { base: SpecView; part: SpecPart; value: AgentSpec[SpecPart] };
  type Done = Parameters<typeof save.mutate>[1];
  return {
    ...save,
    mutate: ({ base, part, value }: Ask, opts?: Done) => save.mutate({ base, patch: { [part]: value } }, opts),
    mutateAsync: ({ base, part, value }: Ask) => save.mutateAsync({ base, patch: { [part]: value } }),
  };
}
