import assert from 'node:assert/strict';
import { test } from 'node:test';

import { addChoices, CONNECT_APP_SHOWN, emptyDocumentsHint, emptySources, offers } from './add-choices.ts';

const values = (connectApp?: boolean) => addChoices(connectApp).map((c) => c.value);

test('Connect an app is absent from Add data source while its switch is off, and nothing else moves', () => {
  assert.deepEqual(values(false), ['files', 'text', 'website', 'attach']);
  assert.equal(offers('apps', false), false);
  for (const kept of ['files', 'text', 'website', 'attach'] as const) assert.equal(offers(kept, false), true);
});

test('Connect an app is present, after Website, when its switch is on', () => {
  assert.deepEqual(values(true), ['files', 'text', 'website', 'apps', 'attach']);
  assert.equal(addChoices(true)[3].label, 'Connect an app');
  assert.equal(offers('apps', true), true);
});

test('Connect an app is offered, and the menu follows the switch when nothing is passed', () => {
  assert.equal(CONNECT_APP_SHOWN, true);
  assert.deepEqual(values(), values(CONNECT_APP_SHOWN));
});

test('the empty Sources and Documents tabs name an app only when Connect an app is offered', () => {
  assert.deepEqual(emptySources(true), { description: 'Add a website or connect an app, and its documents follow every change there.', action: { label: 'Connect an app', opens: 'apps' } });
  assert.deepEqual(emptySources(false), { description: 'Add a website, and its documents follow every change there.', action: { label: 'Website or sitemap', opens: 'website' } });
  assert.match(emptyDocumentsHint(true), /a website, an app or typed text/);
  assert.doesNotMatch(emptyDocumentsHint(false), /website|app\b/);
});

test('Website is offered with the switch off, after Write a page, and only the apps follow the switch', () => {
  assert.deepEqual(values(false), ['files', 'text', 'website', 'attach']);
  assert.deepEqual(values(true), ['files', 'text', 'website', 'apps', 'attach']);
  assert.equal(offers('website', false), true);
  assert.equal(addChoices(false).find((c) => c.value === 'website')?.label, 'Website or sitemap');
});
