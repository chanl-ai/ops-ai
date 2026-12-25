import assert from 'node:assert/strict';
import { test } from 'node:test';

import { type Allows, AREAS, firstPageOf, NAV, type NavGate, offeredAreas, rowsOfArea, sidebarSections } from './nav.ts';

const everything = () => true;

// The one sidebar must list every page the area tabs offer, each once, or a page becomes unreachable from the sidebar.
test('an admin sees every section, each holding every row of its area exactly once', () => {
  const sections = sidebarSections(everything);
  assert.deepEqual(sections.map((s) => s.label), ['Work', 'Agent Builder', 'Data Gateway', 'Governance']);
  // Decided 2026-12-14: AI Risk is part of Governance, risk work first and administration last.
  assert.deepEqual(sections[3].items.map((i) => i.title), ['Portfolio', 'Policy library', 'AI inventory', 'Evals', 'Reviews', 'Activity', 'Access', 'Policies', 'Settings']);
  // Owner, 12 November: Workflows sits under Agents, then Channels.
  assert.deepEqual(sections[1].items.slice(0, 3).map((i) => i.title), ['Agents', 'Workflows', 'Channels']);
  const listed = sections.flatMap((s) => s.items.map((i) => i.url));
  const offered = AREAS.flatMap((a) => rowsOfArea(a, everything).map((i) => i.url));
  assert.deepEqual([...listed].sort(), [...offered].sort());
  assert.equal(new Set(listed).size, listed.length);
  // Overview first, Chat (drawn as New chat and Chats) after it, then Human Tasks, Cases and Jobs, My connections last.
  assert.deepEqual(NAV[0].items.map((i) => i.title), ['Overview', 'Chat', 'Human Tasks', 'Cases', 'Jobs', 'My connections']);
  assert.equal(NAV[0].items.at(-1)?.url, '/work/connections');
  // The name Apps is kept for the team's own apps, so the connected systems read Connected apps.
  assert.deepEqual(NAV[2].items.filter((i) => i.url === '/data/connectors').map((i) => i.title), ['Connected apps']);
  assert.ok(!sections.flatMap((s) => s.items).some((i) => i.title === 'Apps' || i.title === 'My apps'));
});

// A person who only chats sees My connections under Work and nothing else, so no empty heading is drawn above nothing.
test('a section with no row the person may open is left out', () => {
  const chatOnly = (needs?: NavGate) => !!needs && 'area' in needs && needs.area === 'chat';
  assert.deepEqual(sidebarSections(chatOnly).map((s) => [s.label, s.items.map((i) => i.title)]), [['Work', ['My connections']]]);
});

// One short link per page: a child page is a tab on its parent, so no sidebar row carries sub-rows.
test('no sidebar row carries child pages, and a title repeating its section is shortened', () => {
  const items = sidebarSections(everything).flatMap((s) => s.items);
  assert.deepEqual(items.filter((i) => i.children?.length).map((i) => i.title), []);
  assert.ok(items.some((i) => i.title === 'Knowledge') && !items.some((i) => i.title === 'Knowledge bases'));
});

// My connections is not a person's home: someone who only chats opens on Chat.
test('a person who only chats opens Work on Chat, not on My connections', () => {
  const chatOnly = (needs?: NavGate) => !!needs && 'area' in needs && needs.area === 'chat';
  assert.equal(firstPageOf('Work', chatOnly), '/chat');
});

// With the area tabs on, someone who can open the Overview (an admin, a builder who sees workflows) opens Work on it.
test('a person who can chat and open the Overview opens Work on the Overview', () => {
  assert.equal(firstPageOf('Work', everything), '/overview');
});

const RISK_ROWS = ['/risk', '/risk/library', '/govern/models'];
const riskRows = (allows: Allows) => rowsOfArea('Govern', allows).map((i) => i.url).filter((u) => RISK_ROWS.includes(u));

// The risk rows exist only while the install turns risk_area on: off, Governance reads as it did before them.
test('the Portfolio, Policy library and AI inventory rows are offered only while risk_area is on', () => {
  const flagOff = (needs?: NavGate) => !(needs && 'flag' in needs);
  assert.deepEqual(riskRows(flagOff), []);
  assert.deepEqual(rowsOfArea('Govern', flagOff).map((i) => i.title), ['Evals', 'Reviews', 'Activity', 'Access', 'Policies', 'Settings']);
  assert.deepEqual(riskRows(everything), RISK_ROWS);
});

// A person holding exactly these cells, each written `area.action`; a flag gate or a cell not listed is no.
const withCells =
  (...cells: string[]): Allows =>
  (needs) =>
    !!needs && 'area' in needs && cells.includes(`${needs.area}.${needs.action}`);
const evalsOffered = (allows: Allows) => rowsOfArea('Govern', allows).some((i) => i.url === '/govern/evals');

// Every /govern/evals read asks evals.view (assurance.py reader_of(evals)), so that is the cell the row asks too. Cells
// per seeded role are from packages/ops_access/src/ops_access/catalogue.py: _READS gives evals.view to Admin, Builder,
// Reviewer and Viewer; _DECIDES gives agents.decide to Admin, Builder and Reviewer. Chat user holds neither, and Security
// admin's grid holds neither (a holder also sees the row as Admin of the Security team).
test('Evals is offered to each seeded role that holds evals.view and to no other', () => {
  const offered = {
    Viewer: evalsOffered(withCells('agents.view', 'evals.view')),
    Builder: evalsOffered(withCells('agents.view', 'agents.decide', 'evals.view', 'evals.run')),
    Reviewer: evalsOffered(withCells('agents.view', 'agents.decide', 'evals.view')),
    'Chat user': evalsOffered(withCells('chat.view', 'chat.run')),
    'Security admin': evalsOffered(withCells('secrets_egress.manage', 'settings.view', 'activity.view')),
  };
  assert.deepEqual(offered, { Viewer: true, Builder: true, Reviewer: true, 'Chat user': false, 'Security admin': false });
});

// A custom role with agents.decide and no evals.view gets 403 on every list the Evals page calls, so the row is not offered.
test('Evals is not offered to a person who holds agents.decide without evals.view', () => {
  assert.equal(evalsOffered(withCells('agents.view', 'agents.decide')), false);
});

// platform-service answers /v1/risk/* to who holds risk.manage, so a role holding only that cell uses the area, and an
// access manager without it would be led to a refusal.
test('the risk rows are offered to a person who holds risk.manage, and only to them', () => {
  // The rule useNavAllows applies: a row naming no cell is offered, a flag is as the install has it, a cell as the person holds it.
  const holding = (...cells: string[]) => (needs?: NavGate) =>
    !needs || 'flag' in needs || !['risk.manage', 'access.manage'].includes(`${needs.area}.${needs.action}`) || cells.includes(`${needs.area}.${needs.action}`);
  assert.deepEqual(riskRows(holding()), []);
  assert.deepEqual(riskRows(holding('access.manage')), []);
  assert.deepEqual(riskRows(holding('risk.manage')), RISK_ROWS);
  assert.ok(!(AREAS as readonly string[]).includes('Risk'));
});

// The number beside a row is read out with what it counts: a failed job is not "waiting for you".
test('each sidebar count says what it counts, and a row with nothing to count has none', async () => {
  const { sidebarBadges } = (await import('./nav.ts')) as unknown as {
    sidebarBadges(of: { waiting?: number; jobs?: { failed: number; stuck: number } }): Record<string, { count: number; label: string } | undefined>;
  };
  assert.deepEqual(sidebarBadges({ waiting: 2, jobs: { failed: 2, stuck: 1 } }), {
    '/work/tasks': { count: 2, label: '2 waiting for you' },
    '/work/jobs': { count: 3, label: '3 failed or stuck jobs' },
  });
  assert.equal(sidebarBadges({ jobs: { failed: 0, stuck: 1 } })['/work/jobs']?.label, '1 failed or stuck job');
  assert.deepEqual(Object.values(sidebarBadges({ waiting: 0, jobs: { failed: 0, stuck: 0 } })).filter(Boolean), []);
});
