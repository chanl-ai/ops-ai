'use client';

/**
 * The chat builder's calls, on the generated SDK through `sdk()`: draft a spec from a description (and revise it with
 * the parts the person accepted and skipped), try the unsaved spec on one message, and create the agent from it.
 * Draft and try run a model turn of about a minute, so they wait up to the SDK's MODEL_TURN_MS rather than its
 * 30-second default, and take Stop's signal. Nothing here is cached: a draft is the page's own state until Create.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { sdk } from '@/lib/api/ops-sdk';
import type { OpsAI } from '@chanl-ai/ops-ai';

type Agents = OpsAI['raw']['agents'];
type Data<K extends keyof Agents> = Awaited<ReturnType<Agents[K]>>;

export type SpecDraft = Data<'agents_draft_spec'>;
export type DraftSection = SpecDraft['sections'][number];
export type PartName = DraftSection['name'];
export type SpecTry = Data<'agents_try_spec'>;
export type Spec = Record<string, unknown>;

export interface DraftAsk {
  description: string;
  message?: string;
  draft?: Spec;
  accepted: PartName[];
  skipped: PartName[];
  /** Set when drafting a part of an existing agent: the caller must be able to edit it. */
  agentId?: string;
}

/** Every part the drafter returns, in its order: a tab drafting one part marks the rest accepted. */
export const ALL_PARTS: PartName[] = ['basics', 'instructions', 'tools', 'knowledge', 'skills', 'helpers', 'guardrails', 'output', 'limits', 'tests', 'loop', 'sandbox', 'hooks'];

export const NOTHING_PROPOSED = 'Nothing proposed.';


export function draftSpec(ask: DraftAsk, signal: AbortSignal): Promise<SpecDraft> {
  const { description, ...rest } = ask;
  return sdk((ops) => ops.agents.draft(description, rest, { signal })) as Promise<SpecDraft>;
}

export function trySpec(spec: Spec, say: string, signal: AbortSignal): Promise<SpecTry> {
  return sdk((ops) => ops.agents.trySpec(spec, say, { signal })) as Promise<SpecTry>;
}

/** One call with the whole spec; the agent starts as a draft owned by the caller's team. */
export function useCreateFromSpec() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (spec: Spec) => sdk((ops) => ops.raw.agents.agents_create({ body: { spec } as never })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['agents'] }),
  });
}

export type SpecCheck = Data<'agents_validate_spec'>;

/** Every rule a save checks, with nothing saved: the upload dialog's check before Create agent is on. */
export function validateSpec(spec: Spec): Promise<SpecCheck> {
  return sdk((ops) => ops.raw.agents.agents_validate_spec({ body: { spec } as never })) as Promise<SpecCheck>;
}

/**
 * What a part holds, in a line a person can read: its text, the names of what it lists, or a count. Field names
 * (callersMayAddInstructions) are never shown; "4 cases" is, since a plain list name reads as words.
 */
export function partSummary(p: DraftSection, spec: Spec): string {
  if (p.items.length) return p.items.map((i) => i.name).join(', ');
  const values = Object.keys(p.patch).map((k) => [k, spec[k] ?? p.patch[k]] as const);
  const text = values.filter(([, v]) => typeof v === 'string' && v).map(([, v]) => v as string);
  if (text.length) return text.join(' · ');
  const lists: [string, unknown][] = values.flatMap(([k, v]): [string, unknown][] => (Array.isArray(v) ? [[k, v]] : v && typeof v === 'object' ? Object.entries(v) : []));
  const named = lists.find(([k, v]) => /^[a-z]+$/.test(k) && Array.isArray(v) && v.length > 0);
  if (named) return `${(named[1] as unknown[]).length} ${named[0]}`;
  const set = values.filter(([, v]) => v !== null && v !== undefined && !(Array.isArray(v) && !v.length)).length;
  return set ? `${set} ${set === 1 ? 'setting' : 'settings'} drafted` : NOTHING_PROPOSED;
}
