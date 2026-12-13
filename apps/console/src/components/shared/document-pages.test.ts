import assert from 'node:assert/strict';
import { test } from 'node:test';

import { openPages, type DrawnPage } from './document-pages.ts';

const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

// A document of `pages` pages where each page takes `cost` ms to draw; `painted` lists the pages drawn, in order.
function sample(pages: number, cost = 0) {
  const painted: number[] = [];
  const doc = { numPages: pages, getPage: async (n: number) => n };
  const paint = async (n: number): Promise<DrawnPage> => {
    await wait(cost);
    painted.push(n);
    return { src: `page-${n}`, width: 612, height: 792 };
  };
  return { doc, paint, painted };
}

// The viewer waited for every page before it showed any, so a long document showed a spinner for minutes.
test('a 300-page document draws page 1 and nothing else before it first shows', async () => {
  const { doc, paint, painted } = sample(300);
  const set = await openPages(doc, paint);
  assert.equal(set.count, 300);
  assert.equal(set.first.src, 'page-1');
  assert.deepEqual(painted, [1]);
});

test('page 1 of a 300-page document shows within 3 seconds when a page takes 15 ms to draw', async () => {
  const { doc, paint } = sample(300, 15);
  const shown = await Promise.race([openPages(doc, paint).then(() => 'shown'), wait(3000).then(() => 'after 3 seconds')]);
  assert.equal(shown, 'shown');
});

test('a page scrolled into view is drawn once, however many times it is asked for', async () => {
  const { doc, paint, painted } = sample(300);
  const set = await openPages(doc, paint);
  const [a, b] = await Promise.all([set.draw(250), set.draw(250)]);
  assert.equal(a?.src, 'page-250');
  assert.equal(b, a);
  assert.deepEqual(painted, [1, 250]);
});

test('a page that left the screen before its turn is not drawn, and is drawn when it comes back', async () => {
  const { doc, paint, painted } = sample(300, 5);
  const set = await openPages(doc, paint);
  const asked = [set.draw(10), set.draw(11), set.draw(12)];
  set.cancel(11);
  assert.deepEqual((await Promise.all(asked)).map((p) => p?.src ?? null), ['page-10', null, 'page-12']);
  assert.deepEqual(painted, [1, 10, 12]);
  assert.equal((await set.draw(11))?.src, 'page-11');
});
