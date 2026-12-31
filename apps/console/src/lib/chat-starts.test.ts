// Unit test because: a walk does not see what is offered while permissions load, or for every mix of permissions.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { homeWords, startsFor } from './chat-starts.ts';

const holding = (...cells: string[]) => (n: { area: string; action: string }) => cells.includes(`${n.area}.${n.action}`);

test('someone who may only chat is offered no start, and the words name nothing they cannot open', () => {
  assert.deepEqual(startsFor(holding('agents.chat')), []);
  assert.deepEqual(homeWords(holding('agents.chat')), { lede: 'anything.', placeholder: 'Ask anything…' });
});

test('someone who may view runs but not start one is offered the run start and not the workflow start', () => {
  const viewer = holding('reviews.view', 'cases.view', 'workflows.view');
  assert.deepEqual(startsFor(viewer).map((s) => s.id), ['needs', 'case', 'run']);
  assert.deepEqual(homeWords(viewer), { lede: 'anything or pick up a task.', placeholder: 'Ask or find a case or customer…' });
});

test('someone who may do it all gets the four starts, and nobody is offered one while permissions load', () => {
  const all = () => true;
  assert.equal(startsFor(all).length, 4);
  assert.deepEqual(homeWords(all), { lede: 'anything, start a workflow, or pick up a task.', placeholder: 'Ask, find a case or customer, or start a workflow…' });
  assert.deepEqual(startsFor(() => undefined), []);
});
