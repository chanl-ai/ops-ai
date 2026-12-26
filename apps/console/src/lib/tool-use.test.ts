import assert from 'node:assert/strict';
import test from 'node:test';

import type { AgentSpec } from '@chanl-ai/ops-ai';
import { specWithFields } from './agent-spec-fields.ts';
import { capReached, knowledgeReach, parseDiscoveryCap, pinsGranted, searchesKnowledge, toolUseDraftOf, toolUseProblems } from './tool-use.ts';

const read = {
  apiVersion: 'ops.ai/v2',
  id: 'ag_card_desk',
  name: 'Card desk',
  role: 'Answers card questions.',
  toolIds: ['lookup_card', 'freeze_card'],
  tools: { pinned: ['freeze_card'], discoveryCap: 3, knowledgeSearch: false },
} as unknown as AgentSpec;

test('saving rebuilds the spec tools from the page: a cleared cap leaves, off stays, the install default is never sent', () => {
  // The agent read carries the install's default beside the agent's own value; a draft made from it must not write it back.
  const view = { pinned: ['freeze_card'], discoveryCap: null, discoveryCapDefault: 6, knowledgeSearch: false };
  assert.deepEqual(specWithFields(read, { toolUse: toolUseDraftOf(view) }).tools, { pinned: ['freeze_card'], knowledgeSearch: false });
  // Nothing set, as an agent that was never changed reads: the key leaves the spec instead of saving empty values.
  const unset = { pinned: [], discoveryCap: null, discoveryCapDefault: 6, knowledgeSearch: null };
  assert.equal('tools' in specWithFields(read, { toolUse: toolUseDraftOf(unset) }), false);
});

test('a pin whose grant is gone leaves the draft, so no save is refused for it', () => {
  const draft = { pinned: ['lookup_card', 'freeze_card'], discoveryCap: 4, knowledgeSearch: null };
  assert.deepEqual(pinsGranted(draft, ['lookup_card']), { pinned: ['lookup_card'], discoveryCap: 4, knowledgeSearch: null });
  // Unchanged pins give back the same object, so the page does not draw again.
  assert.equal(pinsGranted(draft, ['lookup_card', 'freeze_card']), draft);
});

test('the cap takes 0 to 20, reads empty as the install default and refuses the rest', () => {
  assert.deepEqual(parseDiscoveryCap(''), { cap: null });
  assert.deepEqual(parseDiscoveryCap('  '), { cap: null });
  assert.deepEqual(parseDiscoveryCap('0'), { cap: 0 });
  assert.deepEqual(parseDiscoveryCap('20'), { cap: 20 });
  for (const bad of ['21', '-1', '2.5', 'six']) assert.ok('problem' in parseDiscoveryCap(bad), `${bad} was accepted`);
});

const refused = (problems: { path: string; code: string; message: string }[]) => Object.assign(new Error('The spec is not valid.'), { status: 422, code: 'spec_invalid', details: { problems } });

test('a refused save names the pin or the cap it is about in plain words, and ignores problems that are not the tools', () => {
  const got = toolUseProblems(
    refused([
      { path: '/tools/pinned/1', code: 'pin_not_granted', message: 'tool freeze_card is pinned but not in toolIds' },
      { path: '/tools/discoveryCap', code: 'discovery_cap_out_of_range', message: 'discoveryCap 40 is outside 0..20' },
      { path: '/name', code: 'too_long', message: 'name is too long' },
    ]),
    ['lookup_card', 'freeze_card'],
  );
  assert.deepEqual(Object.keys(got.pins), ['freeze_card']);
  assert.match(got.cap ?? '', /0 to 20/);
  assert.ok(got.summary);
  for (const line of [got.pins.freeze_card, got.cap, got.summary]) assert.doesNotMatch(line ?? '', /freeze_card|pin_not_granted|discoveryCap|toolIds/);
  // A failure that is not a refusal names nothing here; the page's own save note says it.
  assert.deepEqual(toolUseProblems(new Error('Failed to fetch'), []), { pins: {} });
});

test('a step shows the search limit note when its run hit the cap, a cap of 0 included', () => {
  assert.equal(capReached({ discoveryCapReached: 0 }), true);
  assert.equal(capReached({ discoveryCapReached: 6 }), true);
  assert.equal(capReached({}), false);
  assert.equal(capReached(null), false);
});

test('knowledge search reads on for an agent with bases or team-wide access unless turned off, and off when there is nothing to search', () => {
  const unset = toolUseDraftOf(null);
  const teamWide = { allTeamKnowledgeBases: true, collections: [] };
  assert.equal(knowledgeReach(teamWide), 'team');
  // Team-wide access with no bases of its own is still knowledge to search.
  assert.equal(searchesKnowledge(unset, teamWide), true);
  assert.equal(searchesKnowledge({ ...unset, knowledgeSearch: false }, teamWide), false);
  assert.equal(searchesKnowledge(unset, { allTeamKnowledgeBases: false, collections: ['kb_cards'] }), true);
  // Nothing to search reads off, even when a saved setting says on.
  assert.equal(searchesKnowledge({ ...unset, knowledgeSearch: true }, { allTeamKnowledgeBases: false, collections: [] }), false);
});
