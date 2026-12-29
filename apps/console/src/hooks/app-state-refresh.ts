'use client';

import type { QueryClient } from '@tanstack/react-query';

import { expirePickLists } from '../lib/pick-lists.ts';

/**
 * Every read that shows an app's state: the catalog, the app's page with its accounts and what it brings, Mine and the
 * chat picker, then what turned-on apps offer: the Tools list, an agent's and a step's tools, the tool pickers of a
 * skill, an MCP link and the @ menu, the templates and the kinds of knowledge source. A change to an app, an account,
 * an auth config or a sign-in reads all of them again, so no surface keeps an old state until it remounts. The
 * pickers are marked too: a sign-in that ends in another window is no mutation of this one.
 */
const APP_STATE_READS = [
  ['systems'],
  ['accounts'],
  ['apps'],
  ['app-resources'],
  ['connections', 'mine'],
  ['chat', 'connectors'],
  ['tools'],
  ['agent-grantable-tools'],
  ['tool-options'],
  ['link-tool-options'],
  ['skills', 'options'],
  ['references'],
  ['templates'],
  ['engine', 'options'],
  ['knowledge', 'source-kinds'],
] as const;

/** Any agent's tools by app (agent-tool-apps-queries.ts), without reading the rest of the agent again. */
const agentToolApps = ({ queryKey }: { queryKey: readonly unknown[] }) => queryKey[0] === 'agent' && queryKey[2] === 'tool-apps';

export const refreshAppState = (qc: QueryClient) =>
  Promise.all([
    // First: it marks a read already in flight again when that read answers, which must not be a refetch started below.
    expirePickLists(qc),
    ...APP_STATE_READS.map((queryKey) => qc.invalidateQueries({ queryKey })),
    qc.invalidateQueries({ predicate: agentToolApps }),
  ]);
