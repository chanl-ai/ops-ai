import '../../lib/testing/render-hooks.ts';

import assert from 'node:assert/strict';
import { test } from 'node:test';

import * as React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { useForm, type UseFormReturn } from 'react-hook-form';

// The floors of a test search, drawn through the real fields. A floor can only be raised for a test, but the box
// keeps what a person typed: a value below the saved one stays as typed, and the field says which value the run uses.

interface Saved {
  threshold: number;
  meaningThreshold: number;
}
interface Options {
  agentId: string | null;
  collection: string | null;
  threshold: number;
  meaningThreshold: number;
}
interface Floors {
  FloorFields?: (props: { form: UseFormReturn<Options>; saved: Saved }) => React.ReactElement;
}

// Read through a variable so the type check does not need what the module does not hold yet.
const SHEET = './test-sheet.tsx';

const SAVED: Saved = { threshold: 0.5, meaningThreshold: 0.38 };
/** The keyword floor typed below the saved 0.5; the meaning floor at its saved value. */
const TYPED: Options = { agentId: null, collection: null, threshold: 0.2, meaningThreshold: 0.38 };
const SAYS = 'A test can only raise this floor. This run uses the saved 50%.';

/** The opening tag of the input with this id. */
const input = (html: string, id: string) => (html.match(/<input\b[^>]*>/g) ?? []).find((tag) => tag.includes(`id="${id}"`));

test('a floor typed below the saved one is drawn as typed, and only that field says the run uses the saved one', async () => {
  const { FloorFields } = (await import(SHEET)) as Floors;
  assert.equal(typeof FloorFields, 'function', 'the test sheet shares the floor fields so they can be drawn alone');
  function Harness() {
    const form = useForm<Options>({ defaultValues: TYPED });
    return React.createElement(FloorFields!, { form, saved: SAVED });
  }
  const html = renderToStaticMarkup(React.createElement(Harness));

  const keyword = input(html, 'pg-keyword-floor');
  assert.ok(keyword?.includes('value="0.2"'), `the keyword floor holds what was typed, not the saved value: ${keyword ?? html}`);
  assert.ok(input(html, 'pg-meaning-floor')?.includes('value="0.38"'), html);
  assert.equal(html.split(SAYS).length - 1, 1, html);
  assert.equal(html.split('A test can only raise this floor.').length - 1, 1, 'the meaning floor, at its saved value, says nothing');
});
