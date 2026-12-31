import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { Brand } from '../types/written.ts';
import { arrived, edited, heldOf, refused, sendOf } from './brand-form.ts';

const none: Brand = { version: null, name: '', colors: { brand: '1F2937', accent: '2563EB', text: '111827' }, chart: ['1F2937'], headingFont: 'Calibri', textFont: 'Calibri', textSize: 11, logoFileId: null, logoOnBrandFileId: null, header: null, footer: null, can: { edit: true } };
const saved: Brand = { ...none, version: 3, name: 'Harbor', colors: { ...none.colors, brand: '143F33' } };

test('after someone else saved, what was typed stays and only "save mine over it" writes over theirs', () => {
  const theirs = { ...saved, version: 4 };
  const held = refused(edited(heldOf(saved), { accent: 'B4530A' }), theirs);
  assert.equal(held.form.accent, 'B4530A');
  assert.equal(sendOf(held), null);
  assert.equal(sendOf(held, { overTheirs: true })!.baseVersion, 4);
  assert.equal(heldOf(held.theirs!).form.accent, theirs.colors.accent);
});

test('a newer brand that arrives refills a page left alone, and not one being typed in', () => {
  const newer = { ...saved, version: 4, name: 'Pine' };
  assert.equal(arrived(heldOf(saved), newer).form.name, 'Pine');
  const typing = arrived(edited(heldOf(saved), { accent: 'B4530A' }), newer);
  assert.equal(typing.form.accent, 'B4530A');
  assert.equal(sendOf(typing)!.baseVersion, 3);
});

test('nothing is sent without the right, or while a colour is not six digits', () => {
  assert.equal(sendOf(edited(heldOf({ ...saved, can: { edit: false } }), { accent: 'B4530A' })), null);
  assert.equal(sendOf(edited(heldOf(saved), { accent: 'C9841' })), null);
});
