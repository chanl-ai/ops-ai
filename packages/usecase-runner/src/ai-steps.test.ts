// A use case that needs AI steps on leaves the team's setting as it was, by failure mode: the change is saved and its
// answer is lost, so the script never learns that it turned them on.
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { test } from 'node:test';

const LIB = join(import.meta.dirname, '../../../docs/usecases/lib/workflow_editor.mjs');

test('AI steps are put back when the answer to turning them on is lost', async (t) => {
  const { withAiSteps } = (await import(LIB)) as { withAiSteps(T: object, body: () => Promise<void>): Promise<void> };
  let stored = false;
  let lost = 1;
  t.mock.method(globalThis, 'fetch', async (_: string, init: RequestInit) => {
    if (init.method !== 'PUT') return Response.json({ data: { value: { team: stored } } });
    stored = (JSON.parse(String(init.body)) as { value: boolean }).value;
    if (lost-- > 0) throw new TypeError('fetch failed');
    return Response.json({});
  });
  const T = { platform: 'http://platform', team: 'team', headers: async () => ({}) };
  await assert.rejects(withAiSteps(T, async () => assert.fail('the body runs only with AI steps known to be on')), /fetch failed/);
  assert.equal(stored, false);
});
