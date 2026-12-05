/**
 * An agent spec's eval cases (`evals.cases`, docs/design/agents-v2/evals.md) as the Evals tab shows and writes them. A
 * kept run scores these cases and the publish gate counts them, so the tab edits the spec rather than a case table.
 * The case dialog's checks map onto the spec's `expect` keys; a refusal's topic has no home in `expect` and is dropped.
 *
 * Kept free of runtime imports: the ui use-case scripts load this file directly to write a case the way the tab does.
 */
import type { AgentSpec } from '@chanl-ai/ops-ai';
import type { EvalCaseInput, EvalCheck } from '@/lib/types/evals';
import type { SkillCheck } from '@/lib/types/skills';

export type SpecEvals = NonNullable<AgentSpec['evals']>;
export type SpecCase = NonNullable<SpecEvals['cases']>[number];

/** The spec's cases, none when it names no `evals`. */
export const specCases = (spec: AgentSpec): SpecCase[] => spec.evals?.cases ?? [];

/** The case a dialog filled in, as the spec holds it: one `expect` list per check type, in the order they were added. */
export function toSpecCase(input: EvalCaseInput): SpecCase {
  const of = (type: EvalCheck['type']) => input.checks.filter((c) => c.type === type);
  const calls = of('calls_tool').map((c) => c.tool ?? '').filter(Boolean);
  const contains = of('reply_contains').map((c) => c.text ?? '').filter(Boolean);
  const rubric = of('judge').map((c) => c.rubric ?? '').filter(Boolean).join('\n');
  const expect: NonNullable<SpecCase['expect']> = {
    ...(calls.length ? { calls } : {}),
    ...(contains.length ? { contains } : {}),
    ...(of('refuses').length ? { refuses: true } : {}),
    ...(rubric ? { rubric } : {}),
  };
  return {
    name: input.name,
    say: input.input,
    ...(input.collections.length ? { context: { collections: input.collections } } : {}),
    ...(Object.keys(expect).length ? { expect } : {}),
  };
}

/** `evals` with `cases` in place of the spec's own, keeping its gate and repeat. */
export const withCases = (evals: AgentSpec['evals'], cases: SpecCase[]): SpecEvals => ({ ...(evals ?? { repeat: 1 }), cases });

/** A spec case's checks as the case chips draw them; the keys a chip has no words for are counted by `otherChecks`. */
export function caseChecks(c: SpecCase): (EvalCheck | SkillCheck)[] {
  const e = c.expect ?? {};
  return [
    ...(e.calls ?? []).map((tool): EvalCheck => ({ type: 'calls_tool', tool })),
    ...(e.notCalls ?? []).map((tool): SkillCheck => ({ type: 'not_calls_tool', tool })),
    ...(e.contains ?? []).map((text): EvalCheck => ({ type: 'reply_contains', text })),
    ...(e.refuses ? [{ type: 'refuses', text: 'out of scope' } satisfies EvalCheck] : []),
    ...(e.rubric ? [{ type: 'judge', rubric: e.rubric } satisfies EvalCheck] : []),
  ];
}

const DRAWN = new Set(['calls', 'notCalls', 'contains', 'refuses', 'rubric']);
/** How many of the case's `expect` keys the chips leave out (mode, hand-over, pauses, files, output, cost, time). */
export const otherChecks = (c: SpecCase): number => Object.entries(c.expect ?? {}).filter(([k, v]) => !DRAWN.has(k) && v != null).length;
