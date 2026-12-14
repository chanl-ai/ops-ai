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

export const toolUseDraftOf = (_view?: ToolUseView | null): ToolUseDraft => ({ pinned: [], discoveryCap: null, knowledgeSearch: null });

export const pinsGranted = (d: ToolUseDraft, _toolIds: string[]): ToolUseDraft => d;

export const parseDiscoveryCap = (_text: string): { cap: number | null } | { problem: string } => ({ cap: null });

export const toolUseProblems = (_error: unknown, _pinned: string[]): ToolUseProblems => ({ pins: {} });

export const capReached = (_detail: Record<string, unknown> | null | undefined): boolean => false;
