import assert from 'node:assert/strict';
import { test } from 'node:test';

import { accessWords, appCardLines, pickerReducer, type PickerAction, type PickerState } from './tool-picker.ts';

// The Add tools picker, by failure mode: ticks lost when the person opens another app or searches (so a job that needs
// tools from three apps took three trips), and a tool row that says "read" or "write" where a person needs to know
// whether it changes their data, on a card that names the vendor where the team named the account.

test('ticks stay while the person opens other apps and searches, and only a second tick or Clear drops them', () => {
  let s: PickerState<string> = { app: null, search: '', picked: [] };
  const run = (a: PickerAction<string>) => {
    s = pickerReducer(s, a);
  };
  run({ type: 'search', search: 'meeting' });
  run({ type: 'toggle', id: 'calendar.create_event' });
  run({ type: 'open', app: 'salesforce' });
  run({ type: 'toggle', id: 'salesforce.get_account' });
  run({ type: 'search', search: 'acc' });
  run({ type: 'open', app: null });
  assert.deepEqual(s.picked, ['calendar.create_event', 'salesforce.get_account']);
  run({ type: 'toggle', id: 'calendar.create_event' });
  assert.deepEqual(s.picked, ['salesforce.get_account']);
  run({ type: 'tick', ids: ['files.read', 'salesforce.get_account', 'files.list'] });
  assert.deepEqual(s.picked, ['salesforce.get_account', 'files.read', 'files.list']);
  run({ type: 'clear' });
  assert.deepEqual(s.picked, []);
});

test('a tool row says Reads or Changes data, and an app card leads with the team’s account name', () => {
  assert.equal(accessWords('read'), 'Reads');
  assert.equal(accessWords('write'), 'Changes data');
  assert.equal(accessWords('workflow'), 'Changes data');
  assert.deepEqual(appCardLines({ name: 'Salesforce', accountName: 'Harbor Pine Salesforce', signIn: 'Each person signs in' }), { title: 'Harbor Pine Salesforce', subtitle: 'Salesforce · Each person signs in' });
  assert.deepEqual(appCardLines({ name: 'Calendar and Mail', accountName: null, signIn: 'Everyone uses the team’s login' }), { title: 'Calendar and Mail', subtitle: 'Everyone uses the team’s login' });
  assert.deepEqual(appCardLines({ name: 'Files', accountName: null, signIn: null }), { title: 'Files', subtitle: null });
});
