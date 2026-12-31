import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { askFirst, goUnlessHeld, heldByPage, holdLeaving, together, type Unsaved } from './leave.ts';

const doc = (more: Partial<Unsaved>): Unsaved => ({ unsaved: false, failed: false, canSave: true, save: async () => true, ...more });

test('a picture still uploading cannot be saved away, so leaving asks', () => {
  // Uploading reads as unsaved and as nothing to send.
  const held = together([doc({ unsaved: true }), doc({ unsaved: true, canSave: false, uploading: 'picture' })]);
  // And the question can name what is on its way.
  assert.deepEqual([held.unsaved, held.canSave, held.uploading], [true, false, 'picture']);
});

test('leaving saves every document with unsaved work, and holds when one is not stored', async () => {
  const saved: string[] = [];
  const one = (name: string, ok: boolean, unsaved = true) => doc({ unsaved, save: async () => (saved.push(name), ok) });
  assert.equal(await together([one('a', true), one('b', false), one('c', true, false)]).save(), false);
  assert.deepEqual(saved, ['a', 'b']);
});

const source = (file: string) => readFileSync(new URL(`../${file}.tsx`, import.meta.url), 'utf8');

test('a first message makes and sends nothing until the document beside is saved or given up', async () => {
  const ran: boolean[] = [];
  const handed: (() => void)[] = [];
  const release = holdLeaving((_href, then) => (handed.push(then!), true));
  const held = askFirst('/chat/new', (asked) => ran.push(asked));
  // Keep editing: nothing ran, and the message box is not told to clear.
  assert.equal(ran.length, 0);
  handed[0]();
  await held!.whenDone;
  release();
  assert.equal(askFirst('/chat/new', (asked) => ran.push(asked)), undefined);
  assert.deepEqual(ran, [true, false]);
  const chat = source('app/chat/_parts/chat-workspace');
  const start = chat.slice(chat.indexOf('onStart={'), chat.indexOf('<DocumentPanel'));
  assert.ok(start.indexOf('return askFirst(') > 0 && start.indexOf('return askFirst(') < start.indexOf('create.mutateAsync'));
});

test('a move made in code is held by the page with unsaved work, and only while it has it', () => {
  const asked: string[] = [];
  const release = holdLeaving((href) => (asked.push(href), true));
  assert.equal(heldByPage('/work/cases'), true);
  release();
  assert.equal(heldByPage('/work/cases'), false);
  assert.deepEqual(asked, ['/work/cases']);
  // What the move would store waits for the person to go: held, it is handed to the page and not run.
  let went = 0;
  const handed: (() => void)[] = [];
  const let_ = holdLeaving((_href, then) => (handed.push(then!), true));
  goUnlessHeld('/chat', () => went++);
  assert.equal(went, 0);
  handed[0]();
  let_();
  goUnlessHeld('/chat', () => went++);
  assert.equal(went, 2);
});
