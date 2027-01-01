import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ChatMessage, ToolCall } from '../types/chat.ts';
import { lastChangedAt, resendable } from './in-chat.ts';

const call = (c: Partial<ToolCall>): ToolCall => ({ id: 'c', name: 'create_document', server: 'Files', input: {}, status: 'success', durationMs: 1, ...c });

test('nothing up to the last reply that changed a document may be sent again, since that would apply it twice', () => {
  const said = (role: 'user' | 'assistant', more: Partial<ChatMessage> = {}) => ({ id: role, role, content: '', ...more }) as ChatMessage;
  const edit = call({ name: 'edit_document', input: { id: 'd1' }, output: { id: 'd1', revision: 2 } });
  const plain = [said('user'), said('assistant')];
  assert.equal(lastChangedAt(plain), -1);
  // Told by the reply's own save, and by the store when the save is not among its calls.
  assert.equal(lastChangedAt([said('user'), said('assistant', { toolCalls: [edit] }), ...plain]), 1);
  assert.equal(lastChangedAt([...plain, said('user'), said('assistant', { documentChanged: true })]), 3);
  // A failed reply offers no Retry once it saved something.
  assert.equal(resendable([said('user'), said('assistant', { error: 'Stopped', documentChanged: true })])(1), false);
  assert.equal(resendable([said('user'), said('assistant', { error: 'Stopped' })])(1), true);
});

