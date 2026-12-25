import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

// A share from 0 to 1 can be typed into the box beside its slider. What the typed text means is decided once, by one
// module, after typing is over: an empty box is empty, never 0, and a half-typed number is not rewritten under the
// person's hands. The parsing does not judge the range; the form's own rule does.

interface Api {
  typedShare(text: string): number | null;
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
  assert.match(slider, /typedShare\(/);
});
