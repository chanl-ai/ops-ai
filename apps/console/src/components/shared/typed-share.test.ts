import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

// A share from 0 to 1 can be typed into the box beside its slider. What the typed text means is decided once, by one
// module, after typing is over: an empty box is empty, never 0, and a half-typed number is not rewritten under the
// person's hands. The parsing does not judge the range; the form's own rule does.

interface Api {
  typedShare(text: string): number | null;
  heldShare(text: string, from: number): number;
  heldWhole(text: string, from: number | undefined, range?: { min?: number; max?: number }): number | undefined;
}

// A variable path, so the type check does not need the module to compile this file.
async function load(): Promise<Api> {
  const path = './typed-share.ts';
  return (await import(path)) as Api;
}

test('an empty box means nothing was typed, not 0', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare(''), null);
});

test('a typed 0 means 0', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare('0'), 0);
});

test('a 0 with its point and no digits yet means 0', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare('0.'), 0);
});

test('a typed 0.7 means 0.7', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare('0.7'), 0.7);
});

test('a share typed without its leading 0 means the same share', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare('.7'), 0.7);
});

test('a typed 1 means 1', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare('1'), 1);
});

test('a number above 1 is kept as typed, for the form to refuse', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare('1.5'), 1.5);
});

test('text that is not a number means nothing was typed', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare('abc'), null);
});

test('spaces around the text are ignored, and spaces alone mean nothing was typed', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare(' 0.7 '), 0.7);
  assert.equal(typedShare('  '), null);
});

test('the box beside the slider reads its number through the typed share, never by converting each keystroke', () => {
  const slider = readFileSync(fileURLToPath(new URL('./number-slider.tsx', import.meta.url)), 'utf8');
  assert.equal(slider.includes('Number(e.target.value)'), false);
  assert.match(slider, /heldShare\(/);
});

// A decimal may be typed with a comma for its point. One separator only: a second one, or a comma that groups
// thousands, is not a number.

test('a share typed with a comma for its point means the same share', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare('0,7'), 0.7);
});

test('a comma share typed without its leading 0 means the same share', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare(',7'), 0.7);
});

test('a 0 with its comma and no digits yet means 0', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare('0,'), 0);
});

test('text with more than one separator is not a number', async () => {
  const { typedShare } = await load();
  assert.equal(typedShare('0,7,1'), null);
  assert.equal(typedShare('0.7,1'), null);
  assert.equal(typedShare('1,000.5'), null);
});

// What the form holds while the box shows a text: the typed number, or with none, the number the box had when typing
// began. Emptying the box never writes 0 into the form.

test('an empty box leaves the form holding the number it had when typing began, not 0', async () => {
  const { heldShare } = await load();
  assert.equal(heldShare('', 0.5), 0.5);
});

test('text that is not a number leaves the form holding the number it had when typing began', async () => {
  const { heldShare } = await load();
  assert.equal(heldShare('abc', 0.5), 0.5);
});

test('a typed 0 is held by the form as 0, not as the number it had before', async () => {
  const { heldShare } = await load();
  assert.equal(heldShare('0', 0.5), 0);
});

test('a share typed with a comma is held by the form as that share', async () => {
  const { heldShare } = await load();
  assert.equal(heldShare('0,7', 0.5), 0.7);
});

test('the box beside the slider gives the form the held share only, with no fallback of its own', () => {
  const slider = readFileSync(fileURLToPath(new URL('./number-slider.tsx', import.meta.url)), 'utf8');
  assert.match(slider, /heldShare\(/);
  assert.doesNotMatch(slider, /typedShare\(/);
});

// A box for a whole number with a range (a size limit, a link's minutes, a count of tries, a step to go to) has no form
// rule to judge it, so the range is applied to what was typed. Text that is not a whole number leaves the form holding
// what it had, as it was: emptying the box never writes 0, and a limit that was never set stays unset.

const SIZE_LIMIT = { min: 1 };
const LINK_MINUTES = { min: 1, max: 60 };
const TIMES_TO_TRY_AGAIN = { min: 0, max: 3 };
const STEP_TO_GO_TO = { min: 1, max: 30 };

test('a size limit holds the typed megabytes, at least 1, and an emptied box leaves it as it was, unset when it was unset', async () => {
  const { heldWhole } = await load();
  assert.equal(heldWhole('250', 100, SIZE_LIMIT), 250);
  assert.equal(heldWhole('0', 100, SIZE_LIMIT), 1);
  assert.equal(heldWhole('', 100, SIZE_LIMIT), 100);
  assert.equal(heldWhole('', undefined, SIZE_LIMIT), undefined);
});

test('a link holds the typed minutes from 1 to 60, and an emptied box leaves the minutes it had', async () => {
  const { heldWhole } = await load();
  assert.equal(heldWhole('15', 30, LINK_MINUTES), 15);
  assert.equal(heldWhole('90', 30, LINK_MINUTES), 60);
  assert.equal(heldWhole('0', 30, LINK_MINUTES), 1);
  assert.equal(heldWhole('', 15, LINK_MINUTES), 15);
});

test('times to try again holds a typed 0 as 0, at most 3, and an emptied box leaves the times it had', async () => {
  const { heldWhole } = await load();
  assert.equal(heldWhole('0', 2, TIMES_TO_TRY_AGAIN), 0);
  assert.equal(heldWhole('7', 2, TIMES_TO_TRY_AGAIN), 3);
  assert.equal(heldWhole('', 1, TIMES_TO_TRY_AGAIN), 1);
});

test('the step to go to holds each number typed on the way to 12, at most 30, and an emptied box leaves the step it had', async () => {
  const { heldWhole } = await load();
  assert.equal(heldWhole('12', 4, STEP_TO_GO_TO), 12);
  const afterFirstKey = heldWhole('1', 4, STEP_TO_GO_TO);
  assert.equal(afterFirstKey, 1);
  assert.equal(heldWhole('12', afterFirstKey, STEP_TO_GO_TO), 12);
  assert.equal(heldWhole('45', 4, STEP_TO_GO_TO), 30);
  assert.equal(heldWhole('', 4, STEP_TO_GO_TO), 4);
});

test('a decimal, with a point or a comma, is not a whole number and leaves the number the box had', async () => {
  const { heldWhole } = await load();
  assert.equal(heldWhole('2.5', 3, STEP_TO_GO_TO), 3);
  assert.equal(heldWhole('2,5', 3, STEP_TO_GO_TO), 3);
});

test('a minus sign or letters leave the number the box had', async () => {
  const { heldWhole } = await load();
  assert.equal(heldWhole('-2', 3, STEP_TO_GO_TO), 3);
  assert.equal(heldWhole('abc', 3, STEP_TO_GO_TO), 3);
});

test('with no range a whole number is held as typed, and an emptied box leaves the number it had', async () => {
  const { heldWhole } = await load();
  assert.equal(heldWhole('400', 20), 400);
  assert.equal(heldWhole('', 400), 400);
});

test('a number already outside the range is left as it was when nothing was typed', async () => {
  const { heldWhole } = await load();
  assert.equal(heldWhole('', 99, LINK_MINUTES), 99);
});
