import type { ChatStreamEvent, TurnBlocks } from '@/lib/types/chat';

/**
 * Folds the frames that say how a turn worked (mode, plan, helper, hand-over) into the blocks drawn beside the reply.
 * `replyLength` is how much of the reply was written when a hand-over arrived, so its divider falls between the two
 * agents' text. Any other frame leaves the blocks as they were.
 */
export function applyTurnFrame(blocks: TurnBlocks | undefined, ev: ChatStreamEvent, replyLength: number): TurnBlocks | undefined {
  const b = blocks ?? {};
  if (ev.type === 'mode') return { ...b, mode: b.mode ?? { mode: ev.mode, reason: ev.reason, fixed: ev.fixed } };
  if (ev.type === 'plan') return { ...b, plan: { title: ev.title, steps: ev.steps, revision: ev.revision } };
  if (ev.type === 'agent_asked') {
    const ask = { callId: ev.callId, agentId: ev.agentId, agentName: ev.agentName, question: ev.question, status: ev.status, summary: ev.summary };
    const known = (b.helpers ?? []).some((h) => h.callId === ev.callId);
    return { ...b, helpers: known ? (b.helpers ?? []).map((h) => (h.callId === ev.callId ? ask : h)) : [...(b.helpers ?? []), ask] };
  }
  if (ev.type === 'handoff') return { ...b, handoffs: [...(b.handoffs ?? []), { to: ev.to, toName: ev.toName, message: ev.message, at: replyLength }] };
  return blocks;
}

/** Blocks kept for the replies of this session, by message id: the service stores none of them on the message. */
const settled = new Map<string, TurnBlocks>();
export const keepTurnBlocks = (messageId: string, blocks: TurnBlocks | undefined) => {
  if (blocks) settled.set(messageId, blocks);
};
export const keptTurnBlocks = (messageId: string) => settled.get(messageId);
