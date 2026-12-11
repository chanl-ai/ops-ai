import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

// A base's `stats.documents` counts every document its Documents table lists, failed ones included, and the API holds
// no count of the indexed ones. Passages divided by it reads "0.0 per document" over a base whose only document
// failed and a diluted figure over one with a failure among its documents; a base with no passage says
// "Nothing indexed". No console test renders a component, so this reads the knowledge screens' own source, as
// src/app/settings/live-pages.test.ts reads the settings pages; the rendered Passages tile is a ui use case's step.

const here = dirname(fileURLToPath(import.meta.url));
const src = join(here, '..', '..');

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sources(path);
    return /\.tsx?$/.test(name) && !name.endsWith('.test.ts') ? [path] : [];
  });
}

test('no knowledge screen divides its passages by its documents, which count the failed ones', () => {
  const divides = /\bchunks\b\s*\/\s*(?:Math\.max\(\s*)?(?:[\w$.?]*\.)?documents\b/;
  const found = [...sources(here), ...sources(join(src, 'app', 'data', 'knowledge'))]
    .flatMap((file) => readFileSync(file, 'utf8').split('\n').map((line, i) => (divides.test(line) ? `${relative(src, file)}:${i + 1}` : '')))
    .filter(Boolean)
    .sort();
  assert.deepEqual(found, [], `passages divided by a document count that includes failed documents: ${found.join(', ')}`);
});
