import assert from 'node:assert/strict';
import { test } from 'node:test';

import { inviteAnswer, invitees, inviteFields } from './invite-answer.ts';

const LINK = 'Make the link on the Access page.';
const output = {
  role: 'Reviewer',
  invited: [
    { email: '[email]', memberId: 'mem_1' },
    { email: '[email]', memberId: 'mem_2' },
  ],
  notInvited: [
    { email: '[email]', memberId: 'mem_3', reason: 'is already a member' },
    { memberId: 'mem_4', reason: 'was not invited' },
  ],
  link: LINK,
};
const ADDRESSES = new Map([
  ['mem_1', 'sam@bank.test'],
  ['mem_3', 'ana@bank.test'],
]);
const read = (value: unknown, addresses = new Map<string, string>()) => {
  const answer = inviteAnswer({ name: 'invite_people', status: 'success', output: value });
  return answer && Object.fromEntries(inviteFields(answer, addresses).map((f) => [f.label, f.value]));
};

test('an invite names each person by the address the reader may read, and why the others were not invited', () => {
  assert.deepEqual(read(output, ADDRESSES), {
    Role: 'Reviewer',
    Invited: 'sam@bank.test, (email hidden)',
    'Not invited': 'ana@bank.test is already a member; (email hidden) was not invited',
    Link: LINK,
  });
});

test('without the addresses an invite says how many, and with nobody invited it says so', () => {
  assert.deepEqual(read(output), {
    Role: 'Reviewer',
    Invited: '2 people (emails hidden)',
    'Not invited': '(email hidden) is already a member; (email hidden) was not invited',
    Link: LINK,
  });
  assert.equal(read({ ...output, invited: [] })?.Invited, 'Nobody');
  assert.equal(read({ ...output, invited: output.invited.slice(1) })?.Invited, '1 person (email hidden)');
});

test('a reason that is a code reads as what is certain, and an address the answer itself holds is shown', () => {
  const said = read({ role: 'Viewer', invited: [], notInvited: [{ email: 'kim@bank.test', reason: 'on_hold' }] });
  assert.equal(said?.['Not invited'], 'kim@bank.test was not invited');
  // People given as texts, with the role's id: the same words, without a look-up.
  assert.deepEqual(read({ role: 'viewer', invited: ['[email]'], notInvited: [] }), { Role: 'Viewer', Invited: '1 person (email hidden)' });
});

test('only the person who asked looks the addresses up', () => {
  const answer = inviteAnswer({ name: 'invite_people', status: 'success', output })!;
  assert.deepEqual(invitees(answer, true), ['mem_1', 'mem_2', 'mem_3', 'mem_4']);
  assert.deepEqual(invitees(answer, false), []);
});

test('any other answer is not an invite, a refused one included', () => {
  for (const other of [null, 'done', { role: 'Viewer' }, { error: { code: 'admin_required' } }]) assert.equal(read(other), null);
  assert.equal(inviteAnswer({ name: 'add_guests', status: 'success', output }), null);
  assert.equal(inviteAnswer({ name: 'invite_people', status: 'failed', output }), null);
});
