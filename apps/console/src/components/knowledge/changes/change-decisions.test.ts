import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { KnowledgeChange } from '../../../lib/types/knowledge-changes.ts';
import { decidable, editable } from './change-decisions.ts';

// A change as kb-service answers it: `origin` says what made it, `canDecide` whether this person may decide it now.
const change = (over: Partial<KnowledgeChange>) => ({ id: 'chg_1', origin: 'source_sync', status: 'pending', canDecide: true, before: 'The rate is 4.89%.', after: 'The rate is 5.19%.', ...over }) as KnowledgeChange;

const draft = change({ origin: 'generated_faq', faq: { question: 'What is the rate?', answer: '5.19%.', quote: 'The rate is 5.19%.', sectionPath: ['Rates'] } });

test('a held document change the person may decide offers Approve and Reject, as an FAQ draft does', () => {
  assert.equal(decidable(change({})), true);
  assert.equal(decidable(change({ status: 'source_changed' })), true);
  assert.equal(decidable(draft), true);
  // One a sync applied is already searched, and one the service says this person may not decide stays read only.
  assert.equal(decidable(change({ status: 'approved', canDecide: false })), false);
  assert.equal(decidable(change({ canDecide: false })), false);
  assert.equal(decidable({ ...draft, canDecide: false }), false);
});

test('only an FAQ draft has a question and answer to edit; a held document change is decided as it stands', () => {
  assert.equal(editable(draft), true);
  assert.equal(editable(change({})), false);
  assert.equal(editable({ ...draft, canDecide: false }), false);
});
