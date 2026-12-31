// The order a reply reads in (chat presentation, "a run of calls, collapsed"): the plan's checklist first, the reply's
// plain calls folded into one quiet line under it, then the calls that are themselves cards (a Connect card, a record
// card), then the other cards, then the text. With no plan, one plain call keeps its row and two or more fold into the
// line, and so does a single one when the line is there anyway (`quiet`). A call that started a workflow run is a card
// too, since its run may go on after the reply. Loading a skill and moving through its steps are the assistant's own
// housekeeping: they stay in the call log and never show in the reply.

import { repeats, startedRun } from './chat-run.ts';
import { INTERNAL_SERVERS } from './login-words.ts';

/** The id of a reply's plan part (agents-service chat_history.PLAN_PART). */
export const PLAN_PART = 'wp_plan';
/** The id of the part a call's own result is drawn as (agents-service chat_threads). */
export const partOf = (callId: string) => `wp_${callId}`;
/** Calls the person never sees in the reply. */
export const HOUSEKEEPING = new Set(['load_skill', 'switch_skill', 'step_done', 'exit']);

export interface OrderedReply<C, P> {
  plan?: P;
  /** Plain calls shown as one quiet line ("3 steps · Salesforce"), expandable to their rows. */
  folded: C[];
  /** Calls shown as they are: cards, or the one plain call of a reply without a plan. */
  shown: C[];
  /** The reply's other parts, in their order. */
  parts: P[];
}

export function orderReply<C extends { id: string; name: string; server?: string; output?: unknown }, P extends { id: string }>(
  calls: C[],
  parts: P[],
  isOtherCard: (c: C) => boolean,
  /** The reply has something else to say in the quiet line, such as the skill it used. */
  quiet = false,
): OrderedReply<C, P> {
  const plan = parts.find((p) => p.id === PLAN_PART);
  const isCard = (c: C) => isOtherCard(c) || !!startedRun(c);
  const started = new Set(calls.filter(startedRun).map((c) => c.id));
  // A repeat of a call that started a run adds nothing, and drawn alone it would read as completed.
  const visible = calls.filter((c) => !HOUSEKEEPING.has(c.name) && !started.has(repeats(c) ?? ''));
  const cards = visible.filter(isCard);
  const plain = visible.filter((c) => !isCard(c));
  const fold = !!plan || quiet || plain.length >= 2;
  return {
    plan,
    folded: fold ? plain : [],
    shown: visible.filter((c) => isCard(c) || !fold),
    parts: parts.filter((p) => p.id !== PLAN_PART),
  };
}

/** The quiet line for folded calls: how many steps and which systems, as "3 steps · Salesforce". */
export function foldedLine(calls: { server: string }[]): string {
  const systems = [...new Set(calls.map((c) => c.server).filter((s) => s && !INTERNAL_SERVERS.has(s)))];
  const steps = `${calls.length} ${calls.length === 1 ? 'step' : 'steps'}`;
  return systems.length ? `${steps} · ${systems.join(', ')}` : steps;
}
