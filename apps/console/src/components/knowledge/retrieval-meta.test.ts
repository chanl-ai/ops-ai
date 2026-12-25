import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const read = (rel: string) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8');

// The keyword search drops a passage on either of two rules: it holds too small a share of the question's words, or it
// shares fewer than two words with a question of two or more. A hint that states only the first leaves a person
// lowering the floor to zero and still seeing a passage that shares one word dropped. The share is taken over at most
// six of the question's words, so a long question's share is not what a person would count by hand.
test('the keyword floor hint states its rules: the share of the question’s words, two shared words, six counted', async () => {
  // A variable path, so the type check does not need the export to compile this file.
  const path = './retrieval-meta.ts';
  const mod = (await import(path)) as { KEYWORD_FLOOR_HINT?: string };
  const hint = mod.KEYWORD_FLOOR_HINT;
  assert.equal(typeof hint, 'string', 'retrieval-meta.ts exports KEYWORD_FLOOR_HINT');
  assert.match(hint!, /share of the question.s words/i);
  assert.match(hint!, /\btwo\b/i);
  assert.match(hint!.replace(/share of the question.s words/i, ''), /\bwords\b/i, 'the two-word rule names words of its own');
  assert.match(hint!, /\bsix\b/i, 'at most six of the question’s words are counted');
  assert.ok(hint!.length <= 160, `the hint fits under the field: ${hint!.length} characters`);
  assert.match(hint!, /\.$/);
});

// One source per sentence and one slider per pattern: the settings tab reads the hint and the control, it owns neither.
test('the settings tab reads the keyword floor hint and the slider from their shared homes, never its own copies', () => {
  const tab = read('../../app/data/knowledge/_parts/kb-settings-tab.tsx');
  const field = tab.split('\n').find((line) => line.includes('id="set-keyword-floor"')) ?? '';
  assert.match(field, /hint=\{KEYWORD_FLOOR_HINT\}/, 'the keyword floor field takes the shared hint');
  assert.match(tab, /import \{[^}]*\bKEYWORD_FLOOR_HINT\b[^}]*\} from '@\/components\/knowledge\/retrieval-meta'/);
  assert.doesNotMatch(tab, /Share of the question.s words a passage must hold\./);
  assert.doesNotMatch(tab, /function NumberSlider\(/);
  assert.match(tab, /import \{[^}]*\bNumberSlider\b[^}]*\} from '@\/components\/shared\/number-slider'/);
});
