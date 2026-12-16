import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

import { DEFAULT_SOURCE_STEPS } from '../../../split-steps.ts';
import { FILE_SOURCE_PRESET, FILE_SOURCE_STEPS } from './file-source-defaults.ts';

// The mock stands in for kb-service, so a screen walked on it shows what the service would. The steps a new file
// source starts with are read from ops_ingest itself, the one place that names them, so the mock cannot drift from it.
const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, '..', '..', '..', '..', '..', '..', '..');
const split = readFileSync(join(root, 'packages', 'ops_ingest', 'src', 'ops_ingest', 'split.py'), 'utf8');

/** The strings of the Python list assigned to `name` at the top of split.py. */
function listOf(name: string): string[] {
  const m = new RegExp(`^${name}[^=\\n]*=\\s*\\[([^\\]]*)\\]`, 'm').exec(split);
  return m ? [...m[1]!.matchAll(/"([a-z_]+)"/g)].map((x) => x[1]!) : [];
}

test('the mock and the base fallback start a file source on the steps ops_ingest names its default', () => {
  const documents = listOf('DOCUMENTS_SPLIT');
  assert.deepEqual(FILE_SOURCE_STEPS, documents);
  assert.deepEqual(DEFAULT_SOURCE_STEPS, documents);
  assert.match(split, /"documents": list\(DOCUMENTS_SPLIT\)/);
  assert.equal(FILE_SOURCE_PRESET, 'documents');
});
