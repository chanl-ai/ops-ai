import assert from 'node:assert/strict';
import { test } from 'node:test';

import { newChatDraft, readDraft, writeDraft } from './chat-drafts.ts';

const kept = new Map<string, string>();
Object.assign(globalThis, {
  window: { sessionStorage: { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => void kept.set(k, v), removeItem: (k: string) => void kept.delete(k) } },
});

test('words-started-for-a-document-show-with-that-document-only', () => {
  writeDraft(newChatDraft('fil_a'), 'Here are the details: ');
  assert.equal(readDraft(newChatDraft()), '', 'a plain new chat');
  assert.equal(readDraft(newChatDraft('fil_b')), '', 'a new chat on another document');
  assert.equal(readDraft(newChatDraft('fil_a')), 'Here are the details: ', 'back on the same document');
});
