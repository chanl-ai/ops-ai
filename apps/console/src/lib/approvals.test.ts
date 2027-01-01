import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { Review } from '@/lib/types/domain';

import { answerOf, approveWaits } from './approvals.ts';

// Unit test because: a walk sees the button once, not that values sent before a reload or to another task leave it on.

test('a person whose approval counts can send other values, and waits only with the ones they gave', () => {
  const ana = ['ana@harborpine.example'];
  const review = { id: 'rv_1', approvalsNeeded: 2, approvals: ana, viewerApproved: true } as unknown as Review;
  const sent = { reviewId: 'rv_1', answer: { inputs: { amount: 4500 } } };
  const waits = (amount: number, over: Partial<{ takesValues: boolean; sent: typeof sent | null }> = {}, r = review) =>
    approveWaits(r, ana, { takesValues: true, sent, ...over, now: { inputs: { amount } } });

  assert.equal(waits(4500), true);
  assert.equal(waits(450), false);
  // Sent before this visit, or to another review: not known here, so the service answers.
  assert.equal(waits(4500, { sent: null }), false);
  assert.equal(waits(4500, { sent: { ...sent, reviewId: 'rv_2' } }), false);
  // A review that takes no values has one way to approve it.
  assert.equal(waits(450, { takesValues: false, sent: null }), true);
  assert.equal(waits(4500, {}, { ...review, viewerApproved: false }), false);
});

test('another reason is another answer only when the call sends it', () => {
  const ana = ['ana@harborpine.example'];
  const waits = (input: string, before: string, after: string) => {
    const options = [{ name: 'approve', inputs: [{ name: input, required: true }] }];
    const review = { id: 'rv_1', approvalsNeeded: 2, approvals: ana, viewerApproved: true, options } as unknown as Review;
    const answer = (reason: string) => answerOf(review, { inputs: input === 'reason' ? {} : { amount: 4500 }, reason });
    return approveWaits(review, ana, { takesValues: input !== 'reason', sent: { reviewId: 'rv_1', answer: answer(before) }, now: answer(after) });
  };

  assert.equal(waits('amount', 'Checked with the branch.', 'Checked twice.'), true);
  assert.equal(waits('reason', 'Fee charged twice.', 'Fee charged in error.'), false);
  assert.equal(waits('reason', 'Fee charged twice.', 'Fee charged twice.'), true);
});
