import assert from 'node:assert/strict';
import { test } from 'node:test';

import { addChoices, CONNECT_APP_SHOWN, emptyDocumentsHint, emptySources, offers } from './add-choices.ts';

const values = (connectApp?: boolean) => addChoices(connectApp).map((c) => c.value);

test('Connect an app is absent from Add data source while its switch is off, and nothing else moves', () => {
  assert.deepEqual(values(false), ['files', 'text', 'attach']);
  assert.equal(offers('apps', false), false);
  for (const kept of ['files', 'text', 'attach'] as const) assert.equal(offers(kept, false), true);
});

test('Connect an app is present, third, when its switch is on', () => {
  assert.deepEqual(values(true), ['files', 'text', 'apps', 'attach']);
  assert.equal(addChoices(true)[2].label, 'Connect an app');
  assert.equal(offers('apps', true), true);
});

test('the switch is off unless someone turns it on, and the menu follows it when nothing is passed', () => {
  assert.equal(CONNECT_APP_SHOWN, false);
  assert.deepEqual(values(), values(CONNECT_APP_SHOWN));
});

test('the empty Sources and Documents tabs name a website or an app only when Connect an app is offered', () => {
  assert.deepEqual(emptySources(true), { description: 'Add a website, connect an app, or upload files.', action: { label: 'Add a website or app', opens: 'apps' } });
  assert.deepEqual(emptySources(false), { description: 'Upload files, write a page, or attach a source the team already has.', action: { label: 'Upload files', opens: 'files' } });
  assert.match(emptyDocumentsHint(true), /a website, an app or typed text/);
  assert.doesNotMatch(emptyDocumentsHint(false), /website|app\b/);
});

test('Website is offered with the switch off, after Write a page, and only the apps follow the switch', { todo: 'red until Website has its own menu item' }, () => {
  assert.deepEqual(values(false), ['files', 'text', 'website', 'attach']);
  assert.deepEqual(values(true), ['files', 'text', 'website', 'apps', 'attach']);
  assert.equal(offers('website' as Parameters<typeof offers>[0], false), true);
  assert.equal(addChoices(false).find((c) => c.value === ('website' as string))?.label, 'Website or sitemap');
});
