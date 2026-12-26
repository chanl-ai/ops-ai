import assert from 'node:assert/strict';
import { test } from 'node:test';

import { readFileSync } from 'node:fs';

import { advanceTo, appListRequest, appRows, connectSummary, listState } from './connect-app.ts';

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
  assert.equal(rows[2].why, 'On for your team; its account needs signing in');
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

test('an app that is off offers Turn on though its source cannot be made yet', () => {
  const off = kind('web', { source: 'site', site: true, needsConnection: false, connected: null, canCreate: false, cannotCreateBecause: 'Website is off for this team.' });
  const [row] = appRows([OFFERS[3]], [cards()[3]], [off]);
  assert.equal(row.action, 'turn_on');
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

test('every row has a next step or a reason, whatever the app’s state and whoever looks', () => {
  const states: [string, string][] = [['connected', 'on'], ['test_failed', 'on'], ['needs_sign_in', 'needs_you'], ['auth_config_broken', 'needs_admin'], ['needs_auth_config', 'needs_admin'], ['off', 'needs_admin'], ['removed', 'gone'], ['unheard_of', 'on']];
  const kindsSeen = [[], [kind('wiki')], [kind('wiki', { connected: false })], [kind('wiki', { canCreate: false })], [kind('wiki', { canCreate: false, cannotCreateBecause: 'It signs in each person.' })]];
  const bare: string[] = [];
  for (const [state, group] of states)
    for (const manages of [true, false])
      for (const seen of kindsSeen) {
        const [row] = appRows([OFFERS[0]], [card('wiki', 'Team wiki', state, group, manages)], seen);
        if ((row.action === 'none' || (row.action === 'choose' && !row.kind)) && !row.why) bare.push(`${state} ${manages ? 'manager' : 'member'} ${JSON.stringify(seen[0] ?? null)}`);
      }
  assert.deepEqual(bare, []);
});

test('after a step taken in the list the dialog moves on only when the app offers one source, and it can be chosen', () => {
  const one = appRows([OFFERS[0]], [card('wiki', 'Team wiki', 'connected', 'on')], [kind('wiki')]);
  assert.equal(advanceTo(one, 'plugin:wiki')?.plugin, 'wiki');
  const two = appRows([OFFERS[0], offer('wiki', 'Team wiki', 'blogs', 'Blog posts')], [card('wiki', 'Team wiki', 'connected', 'on')], [kind('wiki'), kind('wiki', { source: 'blogs' })]);
  assert.equal(advanceTo(two, 'plugin:wiki'), null);
  const notYet = appRows([OFFERS[1]], [card('drive', 'Shared drive', 'needs_sign_in', 'needs_you')], [kind('drive', { source: 'folders', connected: false })]);
  assert.equal(advanceTo(notYet, 'plugin:drive'), null);
  assert.equal(advanceTo(one, 'plugin:other'), null);
});

test('with no app that offers knowledge the list says so, though Pushed by API is still offered', () => {
  assert.equal(listState({ pending: false, failed: false, offering: 0, rows: 0, pushShown: true, search: '' }), 'empty');
  assert.equal(listState({ pending: false, failed: false, offering: 3, rows: 0, pushShown: false, search: 'zz' }), 'no_match');
  assert.equal(listState({ pending: false, failed: false, offering: 3, rows: 0, pushShown: true, search: 'push' }), 'rows');
  assert.equal(listState({ pending: false, failed: false, offering: 3, rows: 2, pushShown: true, search: '' }), 'rows');
  assert.equal(listState({ pending: true, failed: true, offering: 0, rows: 0, pushShown: false, search: '' }), 'loading');
  assert.equal(listState({ pending: false, failed: true, offering: 0, rows: 0, pushShown: false, search: '' }), 'error');
});

// The three faults of a list joined in the browser, written against the served list as its shape is agreed:
// GET /v1/apps?offers=knowledge&search=&page=&pageSize=&sortBy=connected (tools-service), each row an app card with
// `knowledgeSources`, `nextStep` and `accountName`, `pagination.total` counted after the filter and the search.
// Each test calls what the screen calls (`appListRequest` for its one request, `appRows` for its rows) the way the
// served list lets it be called, so it is red while the screen still sends ids and joins three requests.
// REMOVE THE TODO MARKS when tools-service serves `offers=knowledge` and connect-app-list.tsx asks for it: the screen
// then sends `appListRequest(search, page)` and builds its rows with `appRows(servedPage)`, and these go green.
const SERVED = 'red until GET /v1/apps?offers=knowledge is served and the list calls it; then remove this mark';
/** The request and the rows as the served list lets the screen ask for and build them. */
const request = appListRequest as unknown as (search: string, page: number) => Record<string, unknown>;
const rowsOf = appRows as unknown as (served: readonly Record<string, unknown>[]) => { key: string; title: string; offers: string; action: string; account?: string | null }[];
const PAGE_SIZE = 20;
/** A row of the served list: an app card with what it offers as knowledge, its next step and its account. */
const served = (n: number, over: Record<string, unknown> = {}) => ({
  id: `plugin:app${n}`,
  name: `App ${String(n).padStart(2, '0')}`,
  pluginId: `app${n}`,
  knowledgeSources: [{ source: 'pages', title: 'Pages and spaces' }],
  appState: 'connected',
  appStateReason: null,
  appGroup: 'on',
  mayManage: true,
  nextStep: 'add_source',
  accountName: 'Operations wiki',
  connectionId: `con_${n}`,
  ...over,
});
const fiftyOne = Array.from({ length: 51 }, (_, n) => served(n + 1));
/** The served list's answer for one page of `rows`, as the shared list contract pages it. */
const pageOf = (rows: readonly Record<string, unknown>[], page: number) => ({
  data: rows.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE),
  pagination: { page, pageSize: PAGE_SIZE, total: rows.length, totalPages: Math.ceil(rows.length / PAGE_SIZE), hasNext: page * PAGE_SIZE < rows.length, hasPrev: page > 1 },
});
const list = readFileSync(new URL('../components/sources/connect-app-list.tsx', import.meta.url), 'utf8');

test('a search narrows the list: one request asks for the apps that offer knowledge with the search, and sends no ids', { todo: SERVED }, () => {
  const asked = request('wiki', 1);
  assert.deepEqual({ offers: asked.offers, search: asked.search, page: asked.page, sortBy: asked.sortBy }, { offers: 'knowledge', search: 'wiki', page: 1, sortBy: 'connected' });
  assert.equal(JSON.stringify(asked).includes('ids'), false);
  assert.equal(request('', 1).search, undefined);
  // The screen makes that one request and joins nothing to it.
  assert.match(list, /useSystems\(\{ \.\.\.appListRequest\(asked, page\)/);
  assert.doesNotMatch(list, /useKnowledgeOffers\(/);
});

test('with 51 apps that offer knowledge every one can be reached: each page is asked for and its rows are shown', { todo: SERVED }, () => {
  const reached = new Set<string>();
  let page = 1;
  for (;;) {
    assert.equal(request('', page).page, page);
    const answer = pageOf(fiftyOne, page);
    for (const row of rowsOf(answer.data)) reached.add(row.key);
    if (!answer.pagination.hasNext) break;
    page += 1;
  }
  assert.equal(page, 3);
  assert.equal(reached.size, 51);
  // The screen offers the next page while the service says there is one.
  assert.match(list, /pagination\?\.hasNext/);
});

test('the count under the list is the served total, and the rows of every page add up to it, after a search too', { todo: SERVED }, () => {
  const found = fiftyOne.filter((app) => String(app.name).includes('App 0'));
  for (const rows of [fiftyOne, found]) {
    const pages = Array.from({ length: Math.ceil(rows.length / PAGE_SIZE) }, (_, n) => pageOf(rows, n + 1));
    assert.equal(pages.flatMap((p) => rowsOf(p.data)).length, pages[0].pagination.total);
  }
  // A row is built from the served row alone: its step from `nextStep`, its account from `accountName`.
  const [ready, asks] = rowsOf([served(1), served(2, { appState: 'off', appGroup: 'needs_admin', mayManage: false, nextStep: 'ask_admin', accountName: null })]);
  assert.deepEqual([ready.action, ready.account, ready.offers], ['choose', 'Operations wiki', 'Pages and spaces']);
  assert.deepEqual([asks.action, asks.account], ['ask_admin', null]);
  // The count shown is the service's total, never a length worked out here.
  assert.match(list, /const apps = cards\.data\?\.pagination\?\.total \?\? 0;/);
});
