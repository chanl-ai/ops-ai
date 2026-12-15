import assert from 'node:assert/strict';
import { test } from 'node:test';

import { clearKeptTurns, follow, isLive, keptKey, keptTurns, setKept } from './ask-turns.ts';

type Turn = { id: string; answer?: string };

test('turns are kept per person and team, written after the sheet is gone, and cleared on sign-out', async () => {
  const priya = keptKey('usr_priya', 'team_risk', 'portfolio');
  const ravi = keptKey('usr_ravi', 'team_risk', 'portfolio');
  const otherTeam = keptKey('usr_priya', 'team_ops', 'portfolio');
  setKept<Turn>(priya, (ts) => [...ts, { id: 'q_1' }]);
  assert.deepEqual([keptTurns(ravi), keptTurns(otherTeam)], [[], []], 'another person or team sees none of them');

  // The request outlives any sheet: its answer lands on the turn through the store, and it is live until then.
  let answer!: (a: string) => void;
  const pending = follow(priya, 'q_1', new Promise<string>((r) => (answer = r)));
  assert.equal(isLive(priya, 'q_1'), true);
  answer('Model Risk is told within five days.');
  const got = await pending;
  setKept<Turn>(priya, (ts) => ts.map((t) => (t.id === 'q_1' ? { ...t, answer: got } : t)));
  assert.equal(isLive(priya, 'q_1'), false);
  assert.deepEqual(keptTurns(priya), [{ id: 'q_1', answer: 'Model Risk is told within five days.' }]);

  clearKeptTurns();
  assert.deepEqual(keptTurns(priya), []);
});
