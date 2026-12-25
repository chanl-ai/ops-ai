import assert from 'node:assert/strict';
import { test } from 'node:test';

import { appRows, connectSummary } from './connect-app.ts';

const offer = (plugin: string, title: string, source = 'pages', sourceTitle = 'Pages and spaces') => ({ source: `plugin:${plugin}`, id: source, title: sourceTitle, plugin: { id: plugin, title }, body: { site: source === 'site' } });
const card = (plugin: string, name: string, appState: string, appGroup: string, mayManage = true) => ({ id: `plugin:${plugin}`, name, appState, appGroup, mayManage });
const kind = (plugin: string, over: Record<string, unknown> = {}) => ({ type: 'tool', plugin, source: 'pages', title: 'Pages', site: false, needsConnection: true, connected: true, canCreate: true, ...over });

const OFFERS = [offer('wiki', 'Team wiki'), offer('drive', 'Shared drive', 'folders', 'Folders and the files in them'), offer('desk', 'Help desk', 'articles', 'Help centre articles'), offer('web', 'Website', 'site', 'Pages of one website or sitemap')];
const cards = (manage = true) => [card('wiki', 'Team wiki', 'connected', 'on', manage), card('drive', 'Shared drive', 'needs_sign_in', 'needs_you', manage), card('desk', 'Help desk', 'needs_auth_config', 'needs_admin', manage), card('web', 'Website', 'off', 'needs_admin', manage)];
const KINDS = [kind('wiki'), kind('drive', { connected: false })];

test('each app has its state’s one next step for someone who manages the team’s apps; a website comes first', () => {
  const rows = appRows(OFFERS, cards(), KINDS);
  assert.deepEqual(rows.map((r) => [r.title, r.action]), [['Website', 'turn_on'], ['Help desk', 'add_auth_config'], ['Shared drive', 'sign_in'], ['Team wiki', 'choose']]);
  assert.equal(rows[0].why, 'Not turned on for your team yet');
  assert.equal(rows[1].why, 'Its sign-in has not been set up for this workspace');
  assert.equal(rows[2].why, 'On for your team; no account signed in yet');
  assert.equal(rows[3].offers, 'Pages and spaces');
});

test('a builder who does not manage apps is told to ask an admin for every step that is not theirs, and can still choose a connected app', () => {
  const rows = appRows(OFFERS, cards(false), KINDS);
  assert.deepEqual(rows.map((r) => [r.title, r.action]), [['Website', 'ask_admin'], ['Help desk', 'ask_admin'], ['Shared drive', 'ask_admin'], ['Team wiki', 'choose']]);
});

test('an app turned on that asks no sign-in is chosen at once, and carries its kind to the next step', () => {
  const web = kind('web', { source: 'site', site: true, needsConnection: false, connected: true });
  const rows = appRows([OFFERS[3]], [card('web', 'Website', 'connected', 'on')], [web]);
  assert.deepEqual([rows[0].action, rows[0].kind], ['choose', web]);
});

test('a search answers with fewer cards: only the apps it found are listed', () => {
  assert.deepEqual(appRows(OFFERS, [cards()[1]], KINDS).map((r) => r.title), ['Shared drive']);
});

test('a connected app whose source cannot be made says why and offers nothing', () => {
  const rows = appRows([OFFERS[0]], [cards()[0]], [kind('wiki', { canCreate: false, cannotCreateBecause: 'Each person signs in to Team wiki; a source needs a team account.' })]);
  assert.deepEqual([rows[0].action, rows[0].why], ['none', 'Each person signs in to Team wiki; a source needs a team account.']);
});

test('an app that offers two sources has a row for each, named for what it offers', () => {
  const rows = appRows([offer('wiki', 'Team wiki'), offer('wiki', 'Team wiki', 'blogs', 'Blog posts')], [cards()[0]], [kind('wiki'), kind('wiki', { source: 'blogs' })]);
  assert.deepEqual(rows.map((r) => [r.key, r.offers]), [['wiki/blogs', 'Blog posts'], ['wiki/pages', 'Pages and spaces']]);
});

test('the summary says the name, what is read, when, and that a pushed source has no schedule', () => {
  assert.equal(connectSummary({ name: 'Claims wiki', pushed: false, pages: { willFetch: 44, found: 46 }, schedule: 'every day at 02:00' }), 'Claims wiki · 44 of 46 pages found · every day at 02:00 · read by everyone on the team that uses this base.');
  assert.equal(connectSummary({ name: 'Claims wiki', pushed: false, pages: null, schedule: 'only when Sync now is pressed' }), 'Claims wiki · only when Sync now is pressed · read by everyone on the team that uses this base.');
  assert.equal(connectSummary({ name: 'Exceptions feed', pushed: true, pages: null, schedule: '' }), 'Exceptions feed · receives items your systems send · no schedule.');
});
