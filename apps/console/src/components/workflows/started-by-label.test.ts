import assert from 'node:assert/strict';
import { test } from 'node:test';

import { startedByLabel } from './started-by-label.ts';

test('a run an email started is named by the mailbox address, not the name the mailbox was given', () => {
  const label = startedByLabel({ kind: 'trigger', id: 'levy@harborpine.example', name: 'GreenMail' });
  assert.equal(label.text, 'Email to levy@harborpine.example');
  assert.equal(label.title, 'Email to levy@harborpine.example');
});

test('a long mailbox address is shortened in the middle, keeps its domain, and the full address is the title', () => {
  const address = 'accounts-receivable-disputes@finance.northwind-logistics.example';
  const label = startedByLabel({ kind: 'trigger', id: address, name: 'Disputes' });
  assert.ok(label.text.includes('…'), label.text);
  assert.ok(label.text.length < `Email to ${address}`.length, label.text);
  assert.ok(label.text.endsWith('.example'), label.text);
  assert.equal(label.title, `Email to ${address}`);
});

test('a run started any other way keeps the name the server gave it', () => {
  assert.equal(startedByLabel({ kind: 'person', id: 'ada@harborpine.example', name: 'Ada Moreno' }).text, 'Ada Moreno');
  assert.equal(startedByLabel({ kind: 'key', id: 'key_1', name: 'Nightly import' }).text, 'Nightly import');
  assert.equal(startedByLabel({ kind: 'agent', id: 'agt_1', name: 'Intake agent' }).text, 'Intake agent');
  assert.equal(startedByLabel({ kind: 'trigger', id: 'form:frm_1', name: 'Card dispute form' }).text, 'Card dispute form');
});
