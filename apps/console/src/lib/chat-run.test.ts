import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ChatToolState } from '../components/shared/chat-blocks';

/** What the reply kept about the call: the call's own state, and the run's status when the reply ended. */
type Recorded = { state: ChatToolState; runStatus: string };
/** What a tool call's card draws for a run it named: its state, whether it links the run, when it asks again, and a
 * line for the person when the state is the recorded one and not the run's own. */
type ChatRunView = (recorded: Recorded, read: { data?: { status: string }; error: unknown }) => { state: ChatToolState; openRun: boolean; pollMs: number | false; note?: string };

// Named by address, so this file type-checks before the module it specifies exists.
const load = async (): Promise<ChatRunView> => (await import(new URL('./chat-run.ts', import.meta.url).href)).chatRunView;

// A workflow call that outlasted the reply's wait is recorded as a call that worked, with the run still going.
const RECORDED: Recorded = { state: 'success', runStatus: 'queued' };
// Only what the card is held to: the module may answer with more, such as its words for the run.
const drawn = ({ state, openRun, pollMs }: ReturnType<ChatRunView>) => ({ state, openRun, pollMs });
const run = (status: string) => ({ data: { status }, error: null });
const refused = (status: number) => ({ data: undefined, error: Object.assign(new Error('refused'), { status }) });

test('a workflow card follows its run from running to success or failed, and then stops asking', async () => {
  const chatRunView = await load();
  for (const status of ['queued', 'running']) {
    const view = chatRunView(RECORDED, run(status));
    assert.equal(view.state, 'running', status);
    assert.ok(view.pollMs, `${status} is asked for again`);
  }
  assert.ok(chatRunView(RECORDED, run('waiting')).pollMs, 'a waiting run is asked for again');
  assert.deepEqual(drawn(chatRunView(RECORDED, run('succeeded'))), { state: 'success', openRun: true, pollMs: false });
  assert.deepEqual(drawn(chatRunView(RECORDED, run('failed'))), { state: 'failed', openRun: true, pollMs: false });
  assert.deepEqual(drawn(chatRunView(RECORDED, run('cancelled'))), { state: 'failed', openRun: true, pollMs: false });
});

test('a run that cannot be read keeps its recorded state, says when that was, and never turns into a result', async () => {
  const chatRunView = await load();
  for (const status of [403, 404]) {
    const view = chatRunView(RECORDED, refused(status));
    assert.deepEqual(drawn(view), { state: 'running', openRun: false, pollMs: false }, String(status));
    assert.match(view.note ?? '', /when the reply ended/, String(status));
  }
  // A service that is briefly down is not a refusal: the card asks again, and still claims no result.
  const down = chatRunView(RECORDED, refused(503));
  assert.equal(down.state, 'running');
  assert.ok(down.pollMs);
  assert.match(down.note ?? '', /when the reply ended/);
  // A run that had ended by then keeps its result.
  assert.equal(chatRunView({ state: 'success', runStatus: 'succeeded' }, refused(404)).state, 'success');
});
