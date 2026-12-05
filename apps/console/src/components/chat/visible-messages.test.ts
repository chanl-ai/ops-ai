import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { LiveTurn } from '../../hooks/chat-queries.ts';
import type { ChatThread } from '../../lib/types/chat.ts';
import { visibleMessages } from './visible-messages.ts';

const at = '2026-11-28T10:00:00Z';
const question = 'Which agents can I use?';

// A send that failed after the server stored its question showed it twice: the stored copy and the typed one.
test('a failed send shows its question once when the server stored it', () => {
  const thread = { messages: [{ id: 'msg_1', role: 'user', content: question, at }] } as unknown as ChatThread;
  const live: LiveTurn = {
    threadId: 'th_1',
    userMessage: { id: 'pending-user', role: 'user', content: question, at },
    assistant: { id: 'pending-assistant', role: 'assistant', content: '', at },
    phase: 'sending',
    streaming: false,
    failed: { message: 'Something went wrong', input: { content: question } },
  };
  assert.deepEqual(visibleMessages(thread, live).filter((m) => m.role === 'user').map((m) => m.id), ['msg_1']);
});
