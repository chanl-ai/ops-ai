import assert from 'node:assert/strict';
import { test } from 'node:test';

import { folderNames } from './added-files.ts';
import { createInput } from './add-source.ts';
import type { SourceKindOption } from './types/knowledge.ts';

const files = {
  type: 'file',
  kind: 'file',
  group: 'built_in',
  title: 'Files',
  canCreate: true,
  connected: true,
  needsConnection: false,
  pickers: false,
  previews: false,
  site: false,
  files: true,
  defaults: {
    parsing: { ocr: 'auto', tables: true, vision: false },
    cleaning: { furniture: true, mainContent: true, siteRepeats: true, duplicates: 'flag', leaveOut: [] },
    ingest: { preset: 'help_centre', strategies: ['structure', 'context_headers'], size: 400, overlap: 40, childSize: 120, questionsPerSection: 3, columns: [], model: 'bank-standard', approval: { status: 'not_needed', approvedSteps: [] } },
    rules: [],
    metadataMapping: [],
    schedule: { kind: 'manual' },
  },
} as unknown as SourceKindOption;

test('Add source sends the folder path of each uploaded file, so two files of one name stay two documents', () => {
  // What the upload control holds after a folder with east/fees.pdf and west/fees.pdf, and one loose file.
  const uploads = [
    { fileId: 'fil_1', name: 'fees.pdf', path: 'branches/east/fees.pdf' },
    { fileId: 'fil_2', name: 'fees.pdf', path: 'branches/west/fees.pdf' },
    { fileId: 'fil_3', name: 'opening-hours.pdf' },
  ];
  const input = createInput({
    kind: files,
    name: 'Branch fee sheets',
    values: {},
    schedule: { kind: 'manual' },
    ai: { questions: false, drafts: false, cards: false },
    fileIds: uploads.map((u) => u.fileId),
    names: folderNames(uploads),
  });
  assert.deepEqual(input.fileIds, ['fil_1', 'fil_2', 'fil_3']);
  assert.deepEqual(input.names, { fil_1: 'branches/east/fees.pdf', fil_2: 'branches/west/fees.pdf' });
});
