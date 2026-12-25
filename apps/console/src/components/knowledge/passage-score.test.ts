import assert from 'node:assert/strict';
import { test } from 'node:test';

import { passageScore } from './passage-score.ts';

// The fused score only orders passages (about 0.016 for a first place), so it is never shown as a match out of 1.
test('a passage shows the score that decided its place with a label, never the fused score', () => {
  const lanes = { keyword: 0.83, meaning: 0.61 };
  const reranked = passageScore({ reranked: 8.5, lanes, score: 0.01639 }, 1);
  assert.deepEqual([reranked.value, reranked.label], ['8.5', 'Rerank score of 10']);

  const ranked = passageScore({ reranked: null, lanes, score: 0.01639 }, 3);
  assert.deepEqual([ranked.value, ranked.label], ['#3', 'Rank']);
  assert.match(ranked.detail, /Keyword 0\.83/);
  assert.match(ranked.detail, /Meaning 0\.61/);
  assert.equal(passageScore({ lanes, score: 0.01639 }, 3).value, '#3', 'a passage with no rerank score shows its rank');

  for (const shown of [reranked, ranked]) {
    for (const text of [shown.value, shown.label, shown.detail]) {
      assert.doesNotMatch(text, /0\.016|0\.02/, `the fused score is shown in "${text}"`);
    }
  }
});
