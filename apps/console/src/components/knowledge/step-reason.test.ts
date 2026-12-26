import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

import { refusalClause } from '../../lib/model-refusals.ts';

// stepReason sits in a component file, which node cannot load (JSX and the `@/` paths), so the function's own source is
// read from it and run here with the real refusalClause.
const source = readFileSync(new URL('./search-trace.tsx', import.meta.url), 'utf8');
const start = source.indexOf('export function stepReason(');
assert.ok(start >= 0, 'search-trace.tsx no longer exports stepReason');
const body = source.slice(start, source.indexOf('\n}\n', start) + 2).replace('export ', '');
const stepReason = runInNewContext(`${stripTypeScriptTypes(body)}\nstepReason`, { refusalClause }) as (reason: string) => string;

test('a model step skipped because the provider could not be reached says so, and differs from one that was slow', () => {
  assert.equal(refusalClause('provider_unreachable'), 'the model provider could not be reached');
  assert.equal(stepReason('model_unavailable: provider_unreachable'), 'the model provider could not be reached');
  assert.notEqual(stepReason('model_unavailable: provider_timeout'), stepReason('model_unavailable: provider_unreachable'));
});

test('a code the console does not word keeps its code in brackets, so nothing the service said is hidden', () => {
  assert.equal(refusalClause('something_new'), undefined);
  assert.equal(stepReason('model_unavailable: something_new'), 'the model did not answer (something_new)');
  assert.equal(stepReason('model_unavailable'), 'the model did not answer (unavailable)');
});
