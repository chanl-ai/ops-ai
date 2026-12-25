// What a run's card says, by failure mode: a paused, stuck, cancelled or unknown run is drawn as another state; a run
// that waits on a run it started is said to wait for something outside; an ended run shows no result, or the record the
// call left; a run waiting for a person does not lead to its task; a card that can no longer read its run looks current.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { chatRunView, type RunNow, startedRun } from './chat-run.ts';

/** What the card draws beside its state: the run's own result, and the page of the task it waits for. */
interface Shown {
  result?: { outcome?: string | null; output?: unknown } | null;
  reviewHref?: string | null;
}
type Run = Record<string, unknown>;

// The call as the reply stored it: it worked, and its run was still queued when the reply stopped waiting.
const RECORDED = startedRun({ server: 'workflows', status: 'success', output: { runId: 'wfrun_1', status: 'queued', note: 'as recorded' } })!.recorded;
const cardOf = (run?: Run, error: unknown = null): ReturnType<typeof chatRunView> & Shown =>
  chatRunView(RECORDED, { data: run && ({ id: 'wfrun_1', ...run } as unknown as RunNow), error });
const waiting = (payload: Run): Run => ({ status: 'waiting', waiting: { node: 'check', iteration: 1, payload } });
const failed = (status: number) => Object.assign(new Error('not read'), { status });

test('each state of a run has its own state and label on the card', () => {
  const rows: [what: string, run: Run, state: string, label: string][] = [
    ['stuck', { status: 'stuck' }, 'gated', 'Stuck'],
    ['timer', waiting({ kind: 'wait' }), 'running', 'Waiting on a timer'],
    ['person, a review', waiting({ kind: 'review' }), 'gated', 'Waiting for a person'],
    ['person, an approval', waiting({ kind: 'approval' }), 'gated', 'Waiting for a person'],
    ['person, an account to connect', waiting({ kind: 'external', event: 'app_account.connected' }), 'gated', 'Waiting for a person'],
    ['runs, at a step', waiting({ kind: 'children' }), 'running', 'Waiting on other runs'],
    ['runs, its own steps ended', { status: 'waiting', waiting: null, outcome: 'done' }, 'running', 'Waiting on other runs'],
    ['event', waiting({ kind: 'external', event: 'document.read' }), 'running', 'Waiting'],
    ['cancelled', { status: 'cancelled' }, 'failed', 'Cancelled'],
    ['unknown', { status: 'archiving' }, 'running', 'Running'],
  ];
  const drawn = rows.map(([what, run]) => [what, cardOf(run).state, cardOf(run).label]);
  assert.deepEqual(drawn, rows.map(([what, , state, label]) => [what, state, label]));
});

test('a run that ended after the reply shows its own result, and a run with no result yet shows none', () => {
  const output = { summary: 'Two accounts, no open cases.' };
  const ended = cardOf({ status: 'succeeded', outcome: 'summarised', outcomeText: 'Summary made', output });
  assert.deepEqual([ended.result?.outcome, ended.result?.output], ['Summary made', output]);
  const none = { running: cardOf({ status: 'running', outcome: null, output: null }), unread: cardOf(), refused: cardOf(undefined, failed(403)) };
  for (const [what, card] of Object.entries(none)) assert.equal(card.result ?? null, null, what);
});

test('a run waiting for a person links to the task it waits for, and no other wait does', () => {
  // The task's id is the pause's own: an agent step's second review ends in its number, which the step's id lacks.
  const tasks: Run[] = [
    { kind: 'review', step_id: 'wfrun_1:check:1' },
    { kind: 'review', step_id: 'wfrun_1:check:1:1' },
    { kind: 'external', event: 'app_account.connected', step_id: 'wfrun_1:check:1' },
  ];
  assert.deepEqual(
    tasks.map((payload) => cardOf(waiting(payload)).reviewHref),
    tasks.map((payload) => `/work/tasks?review=${encodeURIComponent(String(payload.step_id))}`),
  );
  // With no id of its own the task is found by the run, as the run page finds it.
  assert.equal(cardOf(waiting({ kind: 'external', event: 'app_account.connected' })).reviewHref, '/work/tasks?review=wfrun_1');
  assert.equal(cardOf(waiting({ kind: 'wait', step_id: 'wfrun_1:check:1' })).reviewHref ?? null, null);
});

test('a read that fails after a good one keeps the last state and says it could not check again', () => {
  // The query keeps the last run it read beside the error of the read that failed.
  const run = waiting({ kind: 'wait' });
  const good = cardOf(run);
  const card = cardOf(run, failed(503));
  assert.deepEqual([card.state, card.label, card.openRun], [good.state, good.label, true]);
  assert.match(card.note ?? '', /could not (be )?check(ed)?( it)? again/i);
  assert.ok(card.pollMs, 'it is asked for again');
  assert.equal(good.note, undefined, 'a good read says nothing of the kind');
});
