import type { OpsAI } from '@chanl-ai/ops-ai';

/** How the agent read says the agent uses its tools; the install's cap default rides beside the agent's own value. */
export type ToolUseView = NonNullable<Awaited<ReturnType<OpsAI['raw']['agents']['agents_get']>>['tools']>;

/** The three settings as the page edits them. Null is unset: the install's cap, and knowledge on when the agent has bases. */
export interface ToolUseDraft {
  pinned: string[];
  discoveryCap: number | null;
  knowledgeSearch: boolean | null;
}

export interface ToolUseProblems {
  /** A plain line for each pinned tool id the service refused. */
  pins: Record<string, string>;
  cap?: string;
  /** One line for the whole block, shown when a refused pin sits in an app row that is closed. */
  summary?: string;
}

/** The service refuses a cap outside this range (`discovery_cap_out_of_range`). */
export const DISCOVERY_CAP_MAX = 20;

const CAP_WORDS = `a whole number from 0 to ${DISCOVERY_CAP_MAX}`;

/** The draft from the agent read; the install's default is shown beside the field and is never part of the draft. */
export const toolUseDraftOf = (view?: ToolUseView | null): ToolUseDraft => ({
  pinned: view?.pinned ?? [],
  discoveryCap: view?.discoveryCap ?? null,
  knowledgeSearch: view?.knowledgeSearch ?? null,
});

/** Whether the switch reads on: an agent with no say searches its knowledge when it has any. */
export const knowledgeSearchOn = (d: ToolUseDraft, hasKnowledge: boolean): boolean => d.knowledgeSearch ?? hasKnowledge;

/** What an agent's knowledge search reaches: all of the team's knowledge, its own bases, or nothing. */
export type KnowledgeReach = 'team' | 'bases' | 'none';

/** The agent's knowledge as the read gives it. */
export interface AgentKnowledge {
  allTeamKnowledgeBases?: boolean;
  collections: readonly string[];
}

export const knowledgeReach = (a: AgentKnowledge): KnowledgeReach => (a.collections.length ? 'bases' : 'none');

/** What the switch shows: on when there is knowledge to search and the agent was not told off, off otherwise. */
export const searchesKnowledge = (d: ToolUseDraft, a: AgentKnowledge): boolean => d.knowledgeSearch ?? a.collections.length > 0;

/**
 * A pin follows its grant. The service drops a pin when it removes the grant, and refuses a save that pins a tool the
 * agent does not hold, which would stop every save of the page; so a draft never keeps one.
 */
export function pinsGranted(d: ToolUseDraft, toolIds: string[]): ToolUseDraft {
  const pinned = d.pinned.filter((id) => toolIds.includes(id));
  return pinned.length === d.pinned.length ? d : { ...d, pinned };
}

/** The cap field's text: empty is the install's default, 0 turns tool discovery off for the agent, the rest is 1 to 20. */
export function parseDiscoveryCap(text: string): { cap: number | null } | { problem: string } {
  const t = text.trim();
  if (!t) return { cap: null };
  const n = Number(t);
  if (!/^\d+$/.test(t) || n > DISCOVERY_CAP_MAX) return { problem: `Enter ${CAP_WORDS}, or leave it empty for the default.` };
  return { cap: n };
}

const PIN_REFUSED = 'The agent does not hold this tool, so it cannot always offer it.';
const CAP_REFUSED = `Tool searches per reply must be ${CAP_WORDS}.`;

/**
 * A refused save (422 `spec_invalid`) as plain lines beside the fields it is about. `pinned` is the list the save sent,
 * since a problem names a pin by its place in it. The service's own sentences carry tool ids and field names, so they
 * are not shown; a problem that is not about the tools belongs to the page's own save note.
 */
export function toolUseProblems(error: unknown, pinned: string[]): ToolUseProblems {
  const out: ToolUseProblems = { pins: {} };
  const listed = (error as { details?: { problems?: unknown } } | null)?.details?.problems;
  if (!Array.isArray(listed)) return out;
  let unplaced = false;
  for (const p of listed as { path?: unknown }[]) {
    const path = typeof p?.path === 'string' ? p.path : '';
    const pin = /^\/tools\/pinned\/(\d+)$/.exec(path);
    if (pin) {
      const id = pinned[Number(pin[1])];
      if (id) out.pins[id] = PIN_REFUSED;
      else unplaced = true;
    } else if (path === '/tools/discoveryCap') out.cap = CAP_REFUSED;
    else if (path === '/tools' || path.startsWith('/tools/')) unplaced = true;
  }
  const refused = Object.keys(out.pins).length;
  if (refused) out.summary = refused === 1 ? 'Always offer was refused for 1 tool. Open its app below to see which.' : `Always offer was refused for ${refused} tools. Open their apps below to see which.`;
  else if (unplaced || out.cap) out.summary = 'The tool settings were refused. Check them and save again.';
  return out;
}

/** A step's detail marks a run that hit the agent's tool search limit; the mark is the cap, so a cap of 0 counts. */
export const capReached = (detail: Record<string, unknown> | null | undefined): boolean => detail?.discoveryCapReached != null;
