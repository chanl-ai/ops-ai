import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { Lookups, OpsApi } from './contract';
import { withoutUnservedRecords } from './unserved.ts';

const hit = { id: 'case_1', group: 'cases' as const, title: 'Levy on CHQ-2219', href: '/work/cases/case_1' };
const lookups: Lookups = {
  owners: ['Operations leads'],
  models: ['fast'],
  reviewerGroups: ['Reviewers'],
  reviewers: ['Maya Okafor'],
  slaOptions: ['4 hours'],
  collections: ['Policies'],
  systems: ['Core banking'],
  workflows: [{ id: 'wf_levy', name: 'Levy intake' }],
  currentUser: { name: 'James Richardson', email: 'j.richardson@harborpine.example' },
  workspace: { name: 'Harbor & Pine', environment: 'Demo' },
};
const sample: Pick<OpsApi, 'lookups' | 'search'> = {
  lookups: { get: async () => lookups },
  search: { query: async (query) => ({ query, groups: [{ group: 'cases', hits: [hit], total: 1 }] }), recent: async () => [hit], visit: async () => undefined },
};

test('an_all_sample_console_keeps_its_lookups_and_search', async () => {
  // Demo sign-in with no services, and platform sign-in behind one gateway whose own answers these are.
  for (const install of [{ platformSignIn: false, oneGateway: false }, { platformSignIn: true, oneGateway: true }]) {
    const api = withoutUnservedRecords(sample, install);
    assert.deepEqual(await api.lookups.get(), lookups);
    assert.equal((await api.search.query('levy')).groups.length, 1);
    assert.deepEqual(await api.search.recent(), [hit]);
  }
});

test('a_platform_install_gets_every_lookup_list_empty_and_no_search_rows', async () => {
  const api = withoutUnservedRecords(sample, { platformSignIn: true, oneGateway: false });
  const got = await api.lookups.get();
  assert.deepEqual(Object.keys(got).sort(), Object.keys(lookups).sort());
  for (const [name, value] of Object.entries(got)) assert.equal(Array.isArray(value) ? value.length : Object.values(value).join(''), Array.isArray(value) ? 0 : '', name);
  assert.deepEqual(await api.search.query('levy'), { query: 'levy', groups: [] });
  await api.search.visit(hit);
  assert.deepEqual(await api.search.recent(), []);
});
