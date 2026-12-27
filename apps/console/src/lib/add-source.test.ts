import assert from 'node:assert/strict';
import { test } from 'node:test';

import { aiDefaults, createInput, firstSyncCalls, strategiesWith } from './add-source.ts';
import type { SourceKindOption } from './types/knowledge.ts';

const defaults = (strategies: string[]) =>
  ({
    parsing: { ocr: 'auto', tables: true, vision: false },
    cleaning: { furniture: true, mainContent: true, siteRepeats: true, duplicates: 'flag' },
    ingest: { preset: 'help_centre', strategies, size: 400, overlap: 40, childSize: 120, questionsPerSection: 3, columns: [], model: 'bank-standard', approval: { status: 'not_needed', approvedSteps: [] } },
    rules: [],
    metadataMapping: [],
    schedule: { kind: 'daily', time: '02:00', tz: 'UTC' },
  }) as unknown as SourceKindOption['defaults'];

const website: SourceKindOption = { type: 'tool', kind: 'web', group: 'apps', title: 'Website', plugin: 'web', source: 'site', site: true, files: false, previews: true, canCreate: true, connected: true, needsConnection: false, pickers: false, inputs: { start: { type: 'string' } }, defaults: defaults(['structure', 'context_headers', 'faq']) };
const files: SourceKindOption = { type: 'file', kind: 'file', group: 'built_in', title: 'Files', canCreate: true, connected: true, needsConnection: false, pickers: false, previews: false, site: false, files: false, defaults: defaults(['structure', 'context_headers']) };

test('switching the AI steps keeps the kind’s other steps and never repeats one', () => {
  assert.deepEqual(strategiesWith(['structure', 'faq', 'context_headers'], { questions: false, drafts: true, cards: false }), ['structure', 'context_headers', 'faq_pairs']);
  assert.deepEqual(strategiesWith(['structure', 'faq'], { questions: true, drafts: false, cards: false }), ['structure', 'faq']);
});

test('a website source sends its plugin, source and values; a file source sends its file ids and no plugin', () => {
  const web = createInput({ kind: website, name: ' Claims help ', values: { start: 'https://help.example.com' }, schedule: { kind: 'manual' }, ai: { questions: true, drafts: false, cards: false }, fileIds: ['f1'] });
  assert.deepEqual(web.config, { plugin: 'web', source: 'site', values: { start: 'https://help.example.com' } });
  assert.equal(web.name, 'Claims help');
  assert.equal(web.fileIds, undefined);
  const file = createInput({ kind: files, name: 'Rate sheets', values: {}, schedule: { kind: 'manual' }, ai: { questions: false, drafts: false, cards: false }, fileIds: ['f1', 'f2'] });
  assert.deepEqual(file.config, {});
  assert.deepEqual(file.fileIds, ['f1', 'f2']);
  assert.deepEqual(file.ingest?.strategies, ['structure', 'context_headers']);
});

test('the first sync’s calls are a range per step turned on, and none when no step is on', () => {
  assert.equal(firstSyncCalls(141, { questions: false, drafts: false, cards: false }), null);
  assert.deepEqual(firstSyncCalls(141, { questions: true, drafts: false, cards: false }), { low: 141, high: 705, cards: 0 });
  assert.deepEqual(firstSyncCalls(10, { questions: true, drafts: true, cards: false }), { low: 20, high: 100, cards: 0 });
});


test('the cards step is added when its switch is on and removed when off, though the kind starts with it', () => {
  assert.deepEqual(strategiesWith(['structure'], { questions: false, drafts: false, cards: true }), ['structure', 'card']);
  assert.deepEqual(strategiesWith(['structure', 'card', 'faq'], { questions: true, drafts: false, cards: false }), ['structure', 'faq']);
  assert.deepEqual(strategiesWith(['card', 'structure'], { questions: false, drafts: false, cards: true }), ['structure', 'card']);
});

test('the cards switch starts on when the kind’s own steps have cards', () => {
  const kind = (strategies: string[]) => ({ ...website, defaults: { ...website.defaults, ingest: { ...website.defaults.ingest, strategies } } }) as SourceKindOption;
  assert.deepEqual(aiDefaults(kind(['structure', 'card'])), { questions: false, drafts: false, cards: true });
  assert.deepEqual(aiDefaults(kind(['structure', 'faq'])), { questions: true, drafts: false, cards: false });
});

test('cards cost one call for each page or file, with no range, beside the calls of the other steps', () => {
  assert.deepEqual(firstSyncCalls(310, { questions: false, drafts: false, cards: true }), { low: 0, high: 0, cards: 310 });
  assert.deepEqual(firstSyncCalls(10, { questions: true, drafts: false, cards: true }), { low: 10, high: 50, cards: 10 });
  assert.equal(firstSyncCalls(0, { questions: false, drafts: false, cards: true }), null);
});
