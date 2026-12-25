import { sdk } from '@/lib/api/ops-sdk';
import type { Offered } from '@/lib/connect-app';

import { useTeamQuery } from './team-query';

/**
 * Every knowledge source the installed apps offer the team, those of an app that is off among them (tools-service
 * GET /v1/plugin-templates?kind=knowledge_source). Connect an app lists these; each app's state comes from its card.
 */
export const useKnowledgeOffers = (enabled: boolean) =>
  useTeamQuery({
    queryKey: ['systems', 'knowledge-offers'],
    queryFn: async () => (await sdk((ops) => ops.raw.tools.plugins_list_templates({ query: { kind: 'knowledge_source' } }))) as unknown as Offered[],
    enabled,
    staleTime: 60_000,
  });
