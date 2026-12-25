import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ChatToolState } from '../components/shared/chat-blocks';

/** What a tool call's card draws for a run it named: its state, whether it links the run, and when it asks again. */
type ChatRunView = (recorded: ChatToolState, read: { data?: { status: string }; error: unknown }) => { state: ChatToolState; openRun: boolean; pollMs: number | false };

// Named by address, so this file type-checks before the module it specifies exists.
const load = async (): Promise<ChatRunView> => (await import(new URL('./chat-run.ts', import.meta.url).href)).chatRunView;

// A workflow call that outlasted the reply's wait is recorded as a call that worked, with the run still going.
const RECORDED: ChatToolState = 'success';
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

test("another team's run gives the card no state and no link, and is not asked for again", async () => {
  const chatRunView = await load();
  for (const status of [403, 404]) {
    assert.deepEqual(drawn(chatRunView(RECORDED, refused(status))), { state: RECORDED, openRun: false, pollMs: false }, String(status));
  }
  // A service that is briefly down is not a refusal.
  assert.ok(chatRunView(RECORDED, refused(503)).pollMs);
});
