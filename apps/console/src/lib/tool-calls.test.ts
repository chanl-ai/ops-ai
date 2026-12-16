import assert from 'node:assert/strict';
import { test } from 'node:test';

import { orderReply } from './reply-order.ts';
import { agentCallDrawnAlone, askedLabel, callsToDraw, helpersToDraw, wasNotRun } from './tool-calls.ts';

// A call the reply's limits stopped before it ran did nothing; listing it as an error reads as a broken system.
test('a call stopped by the reply limit reads as not run; a real failure does not', () => {
  assert.equal(wasNotRun({ status: 'failed', output: { error: 'Not run: the reply reached the most tool calls this agent may make.' } }), true);
  assert.equal(wasNotRun({ status: 'failed', output: { error: 'Salesforce refused the query: unexpected token.' } }), false);
  assert.equal(wasNotRun({ status: 'success', output: { rows: [] } }), false);
});

// A call to another agent is told twice: by the tool call and by the turn's helper line, which carries the question,
// the answer and the link to its steps. The reply draws the helper's line, and it says Asking until the answer is in.
test('one call to another agent is one line that reads Asking, then Asked, whichever frame came first', () => {
  const running = { id: 'call_1', name: 'agent__ag_policy', status: 'running' };
  const finished = { ...running, status: 'success' };
  type Helper = { callId: string; agentName: string; status: 'started' | 'finished' };
  const started: Helper = { callId: 'call_1', agentName: 'Branch Policy', status: 'started' };
  const answered: Helper = { ...started, status: 'finished' };
  const line = (calls: (typeof running)[], helpers: Helper[]) => [
    ...callsToDraw(calls, helpers).map((c) => ({ key: c.id, text: askedLabel('Branch Policy', c.status === 'success') })),
    ...helpers.map((h) => ({ key: h.callId, text: askedLabel(h.agentName, h.status === 'finished') })),
  ];
  assert.deepEqual(line([running], [started]), [{ key: 'call_1', text: 'Asking Branch Policy' }]);
  assert.deepEqual(line([finished], [started]), [{ key: 'call_1', text: 'Asking Branch Policy' }], 'the call ends before the helper frame says so');
  assert.deepEqual(line([running], [answered]), [{ key: 'call_1', text: 'Asked Branch Policy' }], 'the helper frame ends before the call');
  assert.deepEqual(line([finished], [answered]), [{ key: 'call_1', text: 'Asked Branch Policy' }]);
  // A reply stored before turns were kept has the call alone, which still reads Asked once it answered.
  assert.deepEqual(line([finished], []), [{ key: 'call_1', text: 'Asked Branch Policy' }]);
  // agents-service sends helpers: null on a turn that asked no other agent; the reply still draws its calls.
  assert.deepEqual(callsToDraw([finished], null).map((c) => c.id), ['call_1']);
  // and toolCalls: null on a reply that made no call.
  assert.deepEqual(helpersToDraw([answered], null).map((h) => h.callId), ['call_1']);
});

// The helper frame says "finished" for any call that is no longer running (agents-service chat_threads._asked), so it
// cannot tell a failed call or one held for approval from an answered one. Those calls draw their own card, which
// carries the failed state or the approval, and the helper line steps aside for them.
test('a failed or waiting call to another agent is drawn by its own card, not as an answered helper line', () => {
  const helper = { callId: 'call_1', agentName: 'Branch Policy', status: 'finished' as const };
  for (const status of ['failed', 'waiting', 'success']) {
    const call = { id: 'call_1', name: 'agent__ag_policy', status };
    const cards = callsToDraw([call], [helper]).map((c) => c.status);
    const lines = helpersToDraw([helper], [call]).map((h) => h.status);
    assert.deepEqual([cards, lines], status === 'success' ? [[], ['finished']] : [[status], []], `${status}: one line, not two`);
    // Two other plain calls fold into "2 steps"; the card must stay outside that fold or its state is not seen.
    const plain = [{ id: 'search_1', name: 'search', status: 'success' }, { id: 'search_2', name: 'search', status: 'success' }];
    const shown = orderReply([...plain, call], [], agentCallDrawnAlone).shown.map((c) => c.id);
    assert.deepEqual(shown, status === 'success' ? [] : ['call_1'], `${status}: not folded`);
  }
});
