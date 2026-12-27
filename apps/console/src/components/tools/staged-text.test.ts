// What a save says it did at once, and what calls run right now, by failure mode: a save that changed nothing calls
// run on announcing a change, a tightening or a reviewer change that names no answer, and a staged looser row read
// as what calls run while the service's own live fields say otherwise.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { appliedNowSentence, liveOf } from './staged-text.ts';

type Op = Parameters<typeof liveOf>[0];

const ops = {
  none: { answer: 'none', waits: false, approvers: 1 },
  person: { answer: 'person', waits: true, approvers: 1 },
  reviewer: { answer: 'reviewer', waits: true, approvers: 1 },
} satisfies Record<string, Op>;

test('a save that leaves what calls run unchanged says nothing', () => {
  assert.equal(appliedNowSentence(ops.reviewer, ops.reviewer), null);
  assert.equal(appliedNowSentence(ops.none, ops.none), null);
});

test('a tightening names the answer calls now wait for', () => {
  assert.equal(appliedNowSentence(ops.none, ops.person), 'asks the person before it runs');
  assert.equal(appliedNowSentence(ops.reviewer, { ...ops.reviewer, approvers: 2 }), 'asks two people to approve every call');
});

test('a change of who is asked to a reviewer says a reviewer is asked', () => {
  assert.equal(appliedNowSentence(ops.person, ops.reviewer), 'asks a reviewer before it runs');
  assert.equal(appliedNowSentence(ops.none, ops.reviewer), 'asks a reviewer before it runs');
});

test('what calls run comes from the live fields, never from the staged row', () => {
  // The row holds a staged looser change (no approval, one approver); the service says calls still ask a reviewer
  // and need two approvers.
  const staged: Op = { answer: 'none', waits: false, approvers: 1, liveAnswer: 'reviewer', liveApprovers: 2 };
  assert.deepEqual(liveOf(staged), { answer: 'reviewer', waits: true, approvers: 2 });
  // A save that only stages a looser row changes nothing calls run, so it announces nothing.
  assert.equal(appliedNowSentence(ops.reviewer, { ...ops.person, liveAnswer: 'reviewer' }), null);
});
