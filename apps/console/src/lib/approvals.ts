import type { Review } from '@/lib/types/domain';

/** How many different people approve this review. */
export const approvalsNeeded = (r: Review) => r.approvalsNeeded ?? (r.policy?.fourEyes ? 2 : 1);

/** "1 of 2" on a review more than one person approves, else null. */
export const approvalsSoFar = (r: Review) => (approvalsNeeded(r) > 1 ? `${r.approvals?.length ?? 0} of ${approvalsNeeded(r)}` : null);

/** Enough approvals on a review that still waits: its decision did not go through, so an approver may send it again. */
export const approvedByEnough = (r: Review) => (r.approvals?.length ?? 0) >= approvalsNeeded(r);

/** Whether the next approval can be the last one; before that, an approval sends and publishes nothing. */
export const nextIsLast = (r: Review) => (r.approvals?.length ?? 0) + 1 >= approvalsNeeded(r);

/** Whether the reader has approved it and someone else has to as well. */
export const waitsForAnother = (r: Review, me?: string[]) => !approvedByEnough(r) && (r.viewerApproved ?? !!r.approvals?.some((who) => me?.includes(who)));

/** The values a person approved a review with, as sent in this visit. */
export interface SentAnswer {
  reviewId: string;
  answer: unknown;
}

/** What a person types for a choice: its inputs, and the reason they give. */
export interface Typed {
  inputs: Record<string, unknown>;
  reason: string;
}

/** Whether the call Approve sends needs a reason that is not among the `inputs`: the decision's own reason fills it. */
const sendsReason = (r: Review, inputs: Typed['inputs'] = {}) =>
  !('reason' in inputs) && !!r.options?.some((o) => o.name === 'approve' && o.inputs?.some((i) => i.name === 'reason' && i.required));

/** What the service compares two approvals by: the values and the corrections, and the reason only when the call sends it. */
export const answerOf = (r: Review, typed?: Typed, corrected?: { edited: unknown }) => ({
  inputs: typed?.inputs,
  reason: sendsReason(r, typed?.inputs) ? typed?.reason : undefined,
  ...corrected,
});

/**
 * Whether Approve waits for somebody else. The same answer given twice is refused; other values take the place of the
 * reader's own. So a review that takes values (`takesValues`, or a reason its call sends) holds Approve only while `now`
 * is what the reader `sent`. What they sent before this visit is not known here, and the service answers then.
 */
export const approveWaits = (r: Review, me: string[] | undefined, { takesValues, sent, now }: { takesValues: boolean; sent: SentAnswer | null; now: unknown }) =>
  waitsForAnother(r, me) && (!(takesValues || sendsReason(r)) || (sent?.reviewId === r.id && JSON.stringify(sent.answer) === JSON.stringify(now)));
