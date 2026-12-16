import assert from 'node:assert/strict';
import { test } from 'node:test';

import { type Allows, AREAS, childrenOffered, firstPageOf, NAV, type NavGate, offeredAreas, rowsOfArea, sectionFor, sidebarSections } from './nav.ts';
import * as nav from './nav.ts';

const everything = () => true;

// The one sidebar must list every page the area tabs offer, each once, or a page becomes unreachable from the sidebar.
test('an admin sees every section, each holding every row of its area exactly once', () => {
  const sections = sidebarSections(everything);
  assert.deepEqual(sections.map((s) => s.label), ['Work', 'Agent Builder', 'Data Gateway', 'Governance']);
  // Decided 2026-12-14: AI Risk is part of Governance, risk work first and administration last.
  assert.deepEqual(sections[3].items.map((i) => i.title), ['Portfolio', 'Policy library', 'Evals', 'Reviews', 'Activity', 'Access', 'Policies', 'Settings']);
  // Owner, 12 November: Workflows sits under Agents, then Channels.
  assert.deepEqual(sections[1].items.slice(0, 3).map((i) => i.title), ['Agents', 'Workflows', 'Channels']);
  const listed = sections.flatMap((s) => s.items.map((i) => i.url));
  const offered = AREAS.flatMap((a) => rowsOfArea(a, everything).map((i) => i.url));
  assert.deepEqual([...listed].sort(), [...offered].sort());
  assert.equal(new Set(listed).size, listed.length);
  // Decided 2026-12-04: Overview first, Chat (drawn as New chat and Chats) after it, then Human Tasks and Cases, My connections last.
  assert.deepEqual(NAV[0].items.map((i) => i.title), ['Overview', 'Chat', 'Human Tasks', 'Cases', 'My connections']);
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

const RISK_ROWS = ['/risk', '/risk/library'];
const riskRows = (allows: Allows) => rowsOfArea('Govern', allows).map((i) => i.url).filter((u) => RISK_ROWS.includes(u));

// The risk rows exist only while the install turns risk_area on: off, Governance reads as it did before them.
test('the Portfolio and Policy library rows are offered only while risk_area is on', () => {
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

// platform-service answers /v1/risk/* to who holds access.manage, so a row offered to everyone leads a member to a refusal.
test('the risk rows are offered only to a person who holds access.manage', () => {
  // The rule useNavAllows applies: a row naming no cell is offered, a flag is as the install has it, a cell as the person holds it.
  const holding = (accessManage: boolean) => (needs?: NavGate) =>
    !needs || 'flag' in needs || (needs.area === 'access' && needs.action === 'manage' ? accessManage : true);
  assert.deepEqual(riskRows(holding(false)), []);
  assert.deepEqual(riskRows(holding(true)), RISK_ROWS);
  assert.ok(!(AREAS as readonly string[]).includes('Risk'));
});

const evalsRow = () => NAV.find((g) => g.label === 'Govern')!.items.find((i) => i.url === '/govern/evals')!;
// The rule useNavAllows applies, for a person who holds evals.view and no other cell; the sample_settings flag answers
// `flag`, so `undefined` is a flag still loading.
const evalsReader =
  (flag: boolean | undefined): Allows =>
  (needs) => {
    if (!needs) return true;
    if ('flag' in needs) return needs.flag === 'sample_settings' ? flag : true;
    return needs.area === 'evals';
  };

// The Model inventory draws the console's mock for every model, so it exists only on an install showing sample data.
test('the Model inventory page is offered only while sample_settings is on', () => {
  for (const flag of [false, undefined]) {
    assert.deepEqual(childrenOffered(evalsReader(flag), evalsRow()), [], `flag ${flag}`);
    assert.ok(evalsOffered(evalsReader(flag)), `the Evals row itself stays, flag ${flag}`);
    assert.equal(firstPageOf('Govern', evalsReader(flag)), '/govern/evals');
  }
  assert.deepEqual(childrenOffered(evalsReader(true), evalsRow()).map((c) => c.url), ['/govern/models']);
});

// The Evals tab strip and title menu read sectionFor and keep a page whose gate answers true (title-switcher useSection),
// so a page whose gate leaves out its flag stays offered there while the sidebar drops it.
test('the title menu pages carry their flag and drop one that is off', () => {
  const pages = sectionFor('/govern/evals')!.pages;
  const kept = (flag: boolean | undefined) => pages.filter((p) => evalsReader(flag)(p.needs) === true).map((p) => p.label);
  assert.deepEqual(kept(false), ['Suites']);
  assert.deepEqual(kept(undefined), ['Suites']);
  assert.deepEqual(kept(true), ['Suites', 'Model inventory']);
});

// A flag on a child page adds to its parent's cell, never replaces it: sample data on must not offer Evals' pages to
// someone without evals: view.
const flagOnNoEvals: Allows = (needs) => (!needs ? true : 'flag' in needs ? true : needs.area !== 'evals');

test('with sample_settings on, someone without evals view is offered no Evals row and no Model inventory', () => {
  assert.deepEqual(childrenOffered(flagOnNoEvals, evalsRow()), []);
  assert.ok(!rowsOfArea('Govern', flagOnNoEvals).some((i) => i.url === '/govern/evals'));
  assert.notEqual(firstPageOf('Govern', flagOnNoEvals), '/govern/models');
});

type PageOffered = (allows: Allows, page: NonNullable<ReturnType<typeof sectionFor>>['pages'][number]) => boolean;

test('the title menu offers a flagged page only to someone offered its parent row', () => {
  const pageOffered = (nav as Record<string, unknown>).pageOffered as PageOffered | undefined;
  assert.equal(typeof pageOffered, 'function', 'nav exports pageOffered, the one answer to whether a page is offered');
  const pages = sectionFor('/govern/models')!.pages;
  const kept = (allows: Allows) => pages.filter((p) => pageOffered!(allows, p)).map((p) => p.label);
  assert.deepEqual(kept(flagOnNoEvals), []);
  assert.deepEqual(kept(evalsReader(true)), ['Suites', 'Model inventory']);
  assert.deepEqual(kept(evalsReader(false)), ['Suites']);
});
