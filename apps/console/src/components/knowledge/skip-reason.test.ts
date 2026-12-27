import assert from 'node:assert/strict';
import { test } from 'node:test';

import { skipReason } from './skip-reason.ts';

// Every reason kb-service sends for a search lane or a model step it skipped.
const REASONS = [
  'no_full_text',
  'words_not_ready',
  'no_candidates',
  'no_vectors',
  'no_embedding_model',
  'no_vector_store',
  'embedding_unavailable: timeout',
  'embedding_unavailable: provider_down',
  'no_query_model',
  'timeout',
  'unreadable_answer',
  'model_unavailable: provider_unreachable',
  'model_unavailable: provider_timeout',
];

test('a skipped search step reads as a sentence, never as the code the service sent', () => {
  for (const reason of REASONS) {
    const said = skipReason(reason);
    assert.notEqual(said, reason, `${reason} is shown as it came`);
    assert.doesNotMatch(said, /_/, `${reason} reads "${said}"`);
    assert.match(said, /\S \S/, `${reason} reads "${said}", which is no sentence`);
  }
  assert.match(skipReason('no_full_text'), /keyword/i);
  assert.match(skipReason('no_candidates'), /meaning/i);
  assert.doesNotMatch(skipReason('something_new'), /_/, 'a reason with no wording yet still shows its code');
});
