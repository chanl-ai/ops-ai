import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { TEST_FAILED_WORDS, testFailureWords } from '../../lib/document-test-failure.ts';

const panel = readFileSync(new URL('./tests-panel.tsx', import.meta.url), 'utf8');

/** The source of `TestResult`, the part of the panel that reads a run. */
const testResult = panel.slice(panel.indexOf('function TestResult('), panel.indexOf('/** Shows what the test spends'));

test('a failed test run says the service words, else one fixed sentence, never the code', () => {
  assert.equal(testFailureWords({ errorMessage: 'The test run did not finish. Try it again.' }), 'The test run did not finish. Try it again.');
  for (const run of [{}, { errorMessage: null }, { errorMessage: '  ' }]) assert.equal(testFailureWords(run), TEST_FAILED_WORDS);
  assert.doesNotMatch(TEST_FAILED_WORDS, /\bfailed\b/);
});

// The code in `run.error` read as "failed Run it again." when the panel printed it; the panel reads a run's words from the one helper.
test('the test panel never prints a run’s error code', () => {
  assert.ok(testResult.includes('function TestResult('), 'tests-panel.tsx no longer has TestResult');
  assert.ok(!/\brun\.error\b/.test(testResult), 'TestResult prints run.error, which is a code');
  assert.ok(/testFailureWords\(run\)/.test(testResult), 'TestResult does not take a failed run’s words from testFailureWords');
});
