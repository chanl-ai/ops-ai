import assert from 'node:assert/strict';
import { test } from 'node:test';
import { changeOf, formOf, hexOf, themeNotSaved } from './theme-form.ts';

const look = {
  headingFont: 'Georgia',
  textFont: 'Arial',
  textSize: 10,
  colors: { brand: '7A1F1F', accent: '1F4E79', text: '222222', muted: '606060', line: 'E6D0D0', tint: 'F9F1F1', onBrand: 'FFFFFF' },
  chart: ['7A1F1F', '1F4E79'],
} as never;

test('only what the person changed is sent, and never a colour the server works out', () => {
  const before = formOf(look);
  assert.equal(changeOf(before, { ...before, chart: [...before.chart] }), null);
  assert.deepEqual(changeOf(before, { ...before, textSize: 12, brand: '000000' }), { textSize: 12, colors: { brand: '000000' } });
  // A document without a look shows the default values, and saving one of them sends that one alone.
  const plain = formOf(null);
  assert.deepEqual(changeOf(plain, { ...plain, textFont: 'Arial' }), { textFont: 'Arial' });
  assert.equal(hexOf(' #a1b2c3 '), 'A1B2C3');
  assert.equal(hexOf('a1b2c'), null);
});

test('a look changed by someone else can be saved again over theirs', () => {
  // The fields the client's `ApiError` carries.
  const clash = Object.assign(new Error('This changed since you opened it.'), { status: 409, code: 'stale_piece', details: { revision: 12 } });
  assert.equal(themeNotSaved(clash).seen, 12);
  assert.equal(themeNotSaved(Object.assign(new Error('No.'), { status: 422 })).seen, undefined);
});
