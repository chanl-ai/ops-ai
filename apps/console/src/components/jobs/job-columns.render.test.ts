import '../../lib/testing/render-hooks.ts';

import assert from 'node:assert/strict';
import { test } from 'node:test';

import * as React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

// The Jobs table makes its name cell the row's link to the job's panel. A link of the cell's own sits above that one,
// so a click or Enter on the name would leave the page.

interface Columns {
  JOB_COLUMNS: { id?: string; cell?: unknown }[];
}
interface RowOpenModule {
  RowOpen: (props: { href?: string; children: React.ReactNode }) => React.ReactElement;
}

// Read through variables: node's test runner has no type check of the screen modules to do here.
const COLUMNS = './job-columns.tsx';
const ROW_OPEN = '../shared/row-open.tsx';

test("a job's name opens the job's panel, not the page of the file it works on", async () => {
  const { JOB_COLUMNS } = (await import(COLUMNS)) as Columns;
  const { RowOpen } = (await import(ROW_OPEN)) as RowOpenModule;
  const href = '/work/jobs?job=documents%3Areading%3A1';
  const row = { original: { kind: 'document_reading', subject: { kind: 'file', id: 'file_9', name: 'packet.pdf' }, href } };
  const cell = JOB_COLUMNS.find((c) => c.id === 'name')?.cell as (context: { row: typeof row }) => React.ReactNode;

  const html = renderToStaticMarkup(React.createElement(RowOpen, { href, children: cell({ row }) }));

  assert.match(html, /packet\.pdf/);
  assert.deepEqual([...html.matchAll(/href="([^"]*)"/g)].map((m) => m[1]), [href]);
});
