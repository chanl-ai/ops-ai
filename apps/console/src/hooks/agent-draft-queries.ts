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
}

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
