import assert from 'node:assert/strict';
import { test } from 'node:test';

import { appKinds, createInput, sitePreset } from './add-source.ts';
import type { BaseSourceDefaults, SourceKindOption } from './types/knowledge.ts';

const defaults = (strategies: string[]) =>
  ({
    parsing: { ocr: 'auto', tables: true, vision: false },
    cleaning: { furniture: true, mainContent: true, siteRepeats: true, duplicates: 'flag' },
    ingest: { preset: 'help_centre', strategies, size: 400, overlap: 40, childSize: 120, questionsPerSection: 3, columns: [], model: 'bank-standard', approval: { status: 'not_needed', approvedSteps: [] } },
    rules: [],
    metadataMapping: [],
    schedule: { kind: 'daily', time: '02:00', tz: 'UTC' },
  }) as unknown as SourceKindOption['defaults'];

const builtIn = (type: 'file' | 'text' | 'push', title: string): SourceKindOption => ({ type, kind: type, group: 'built_in', title, canCreate: true, connected: true, needsConnection: false, pickers: false, previews: false, site: false, files: false, defaults: defaults(['structure', 'context_headers']) }) as SourceKindOption;
const website: SourceKindOption = { type: 'tool', kind: 'web', group: 'apps', title: 'Website', plugin: 'web', source: 'site', site: true, files: false, previews: true, canCreate: true, connected: true, needsConnection: false, pickers: false, inputs: { start: { type: 'array' } }, defaults: defaults(['structure', 'context_headers']) };
const articles = { ...website, kind: 'tool', title: 'Help articles', plugin: 'salesforce', source: 'articles', site: false } as SourceKindOption;
// What kb-service lists for a team with no app on: the built-in kinds only.
const none = [builtIn('file', 'Files'), builtIn('text', 'Typed text'), builtIn('push', 'Pushed by API')];

test('Website or sitemap opens the website’s step when the app is on, and says the app is off when it is not', () => {
  assert.deepEqual(sitePreset([...none, website], { mayManageApps: false }), { kind: website });
  const admin = sitePreset(none, { mayManageApps: true });
  assert.equal(admin.kind, undefined);
  assert.match(admin.off?.message ?? '', /Website is off for this team/);
  assert.equal(admin.off?.action, 'turn_on');
  // A person who may not manage apps is told who to ask, and is offered nothing they would be refused.
  const member = sitePreset(none, { mayManageApps: false });
  assert.match(member.off?.message ?? '', /Website is off for this team/);
  assert.equal(member.off?.action, 'ask_admin');
});

test('From your apps lists only what the team’s apps offer, and links to Connected apps when none is on', () => {
  assert.deepEqual(appKinds([...none, website, articles]), { kinds: [website, articles] });
  const empty = appKinds(none);
  assert.deepEqual(empty.kinds, []);
  assert.equal(empty.empty?.href, '/data/connectors');
});

test('a source added to a base keeps the base’s split steps, with the AI steps switched on added to them', () => {
  const fixed: BaseSourceDefaults = { strategies: ['fixed'], size: 200, overlap: 20, childSize: 120 };
  const p = { kind: website, name: 'Rate pages', values: { start: ['https://help.example.com'] }, schedule: { kind: 'manual' } as const, fileIds: [] };
  assert.deepEqual(createInput({ ...p, ai: { questions: false, drafts: false, cards: false }, base: fixed }).ingest?.strategies, ['fixed']);
  assert.deepEqual(createInput({ ...p, ai: { questions: true, drafts: true, cards: false }, base: fixed }).ingest?.strategies, ['fixed', 'faq', 'faq_pairs']);
});
