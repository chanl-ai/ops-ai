// Which step setting is written in the shared text editor: the agent step's prompt, by the agent the step names.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { promptEditorFor } from './prompt-field.ts';

test('an agent step with an agent picked writes its prompt in the text editor, as that agent', () => {
  assert.deepEqual(promptEditorFor('ops.ai.agent', 'prompt', { agent: 'agt_1' }), { context: { forAgent: 'agt_1' }, mentions: false });
});

test('no other step, setting or an agent not yet picked uses it', () => {
  assert.equal(promptEditorFor('ops.ai.agent', 'prompt', {}), null);
  assert.equal(promptEditorFor('ops.ai.agent', 'prompt', { agent: '' }), null);
  assert.equal(promptEditorFor('ops.ai.agent', 'model', { agent: 'agt_1' }), null);
  assert.equal(promptEditorFor('ops.flow.ask', 'prompt', { agent: 'agt_1' }), null);
});

test('the agent step prompt turns mentions off, because the engine does not read them', () => {
  assert.equal(promptEditorFor('ops.ai.agent', 'prompt', { agent: 'agt_1' })?.mentions, false);
});
