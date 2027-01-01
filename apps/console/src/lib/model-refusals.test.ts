import assert from 'node:assert/strict';
import { test } from 'node:test';

import { MODEL_PROVIDERS_HREF, modelRefusal } from './model-refusals.ts';

const PROVIDER_CODES = ['provider_unreachable', 'provider_timeout', 'provider_auth_failed', 'provider_rate_limited', 'provider_bad_request', 'model_not_found', 'provider_error', 'provider_key_missing'];

test('every way a provider fails has its own sentence, never the generic refusal', () => {
  const said = PROVIDER_CODES.map((c) => modelRefusal(c, false)?.text);
  assert.ok(said.every(Boolean), `a code has no sentence: ${PROVIDER_CODES[said.findIndex((s) => !s)]}`);
  const unworded = PROVIDER_CODES.filter((c) => modelRefusal(c, false)?.code !== undefined);
  assert.deepEqual(unworded, [], 'these codes got the generic refusal');
  assert.equal(new Set(said).size, PROVIDER_CODES.length, 'two failures read the same');
});

test('a refused key tells an admin to fix it there and anyone else to ask an admin', () => {
  const admin = modelRefusal('provider_auth_failed', true);
  const member = modelRefusal('provider_auth_failed', false);
  assert.match(admin!.text, /^The model provider refused the account’?'?s key\. Check or replace the key on Settings > Model providers\.$/);
  assert.equal(admin!.fixAt, MODEL_PROVIDERS_HREF);
  assert.match(member!.text, /Ask an admin to check the key on Settings > Model providers\./);
  assert.equal(member!.fixAt, undefined, 'a member is not sent to a page they cannot change');
});

const KEY_CODES = ['key_budget_exhausted', 'key_revoked', 'key_expired', 'key_not_registered', 'invalid_key'];

test('every key refusal sends an admin to a page that exists, and never names a page the sidebar lacks', () => {
  for (const c of KEY_CODES) {
    const admin = modelRefusal(c, true)!;
    const member = modelRefusal(c, false)!;
    assert.equal(admin.fixAt, MODEL_PROVIDERS_HREF, `${c} offers no link`);
    assert.doesNotMatch(admin.text + member.text, /\bin Models\b/, `${c} names a page called Models`);
    assert.match(member.text, /ask an admin/i);
  }
});

test('a code the console does not word is answered in plain words, never the service message', () => {
  const r = modelRefusal('something_new', false)!;
  assert.equal(r.text, 'The model could not answer. Retry in a moment; if it keeps happening, ask an admin.');
  assert.equal(r.code, 'something_new');
  assert.equal(modelRefusal(undefined, false), undefined, 'an error with no code is not a refusal');
});

test('before permissions load, a refusal worded by role waits instead of telling an admin to ask an admin', () => {
  // useCan answers undefined until permissions load; the casts keep this test independent of the parameter's type.
  const unknownRole = undefined as unknown as boolean;
  const pending = (x: object) => (x as { pending?: boolean }).pending;
  const r = modelRefusal('provider_auth_failed', unknownRole)!;
  assert.equal(pending(r), true);
  assert.equal(r.fixAt, undefined);
  const same = modelRefusal('provider_timeout', unknownRole)!;
  assert.equal(pending(same), undefined, 'a sentence that reads the same for everyone does not wait');
  assert.equal(same.text, modelRefusal('provider_timeout', false)!.text);
});

test('when the permissions request fails, a refusal is worded for a member instead of waiting for ever', async () => {
  // Read through the module object so this test compiles before the function exists.
  const mod = (await import('./model-refusals.ts')) as unknown as Record<string, unknown>;
  const reader = mod.refusalReader as ((can: boolean | undefined, permissionsFailed: boolean) => boolean | undefined) | undefined;
  assert.equal(typeof reader, 'function', 'no refusalReader');
  assert.equal(reader!(undefined, true), false, 'a failed request reads as a member');
  assert.equal(reader!(undefined, false), undefined, 'a loading request still waits');
  assert.equal(reader!(true, true), true, 'a known answer wins');
  const r = modelRefusal('provider_auth_failed', reader!(undefined, true))!;
  assert.equal((r as { pending?: boolean }).pending, undefined);
  assert.match(r.text, /Ask an admin/);
});

test('a message under a code with no wording here is not shown', () => {
  assert.doesNotMatch(modelRefusal('something_new', false, 'key sk-test is over its limit')!.text, /sk-test|limit/);
});
