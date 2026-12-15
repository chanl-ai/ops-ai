import assert from 'node:assert/strict';
import { test } from 'node:test';

import { openPages, pagesToFree, type DrawnPage, type PageSize } from './document-pages.ts';

const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

// Page 150 is a landscape sheet in a document of portrait pages.
const sizeOf = (n: number): PageSize => (n === 150 ? { width: 1584, height: 1224 } : { width: 1224, height: 1584 });

// A document of `pages` pages where each page takes `cost` ms to draw; `painted` lists the pages drawn, in order.
function sample(pages: number, cost = 0) {
  const painted: number[] = [];
  const doc = { numPages: pages, getPage: async (n: number) => n };
  const paint = async (n: number): Promise<DrawnPage> => {
    await wait(cost);
    painted.push(n);
    return { src: `page-${n}`, ...sizeOf(n) };
  };
  return { doc, paint, painted, size: sizeOf };
}

// The viewer waited for every page before it showed any, so a long document showed a spinner for minutes.
test('a 300-page document draws page 1 and nothing else before it first shows', async () => {
  const { doc, paint, painted, size } = sample(300);
  const set = await openPages(doc, paint, size);
  assert.equal(set.count, 300);
  assert.equal(set.first.src, 'page-1');
  assert.deepEqual(painted, [1]);
});

// A page that fails must reach the viewer as a rejection (so its place can offer "Try again"), leave the pages behind it
// to draw, and draw when asked again.
test('a page that fails to draw rejects, does not stop the next page, and draws when asked again', async () => {
  const { doc, painted } = sample(300);
  let broken = true;
  const paint = async (n: number): Promise<DrawnPage> => {
    if (n === 2 && broken) throw new Error('page 2 is damaged');
    painted.push(n);
    return { src: `page-${n}`, ...sizeOf(n) };
  };
  const set = await openPages(doc, paint, sizeOf);
  const second = set.draw(2);
  const third = set.draw(3);
  await assert.rejects(second, /page 2 is damaged/);
  assert.equal((await third)?.src, 'page-3');
  broken = false;
  assert.equal((await set.draw(2))?.src, 'page-2');
  assert.deepEqual(painted, [1, 3, 2]);
});

test('a page scrolled into view is drawn once, however many times it is asked for', async () => {
  const { doc, paint, painted, size } = sample(300);
  const set = await openPages(doc, paint, size);
  const [a, b] = await Promise.all([set.draw(250), set.draw(250)]);
  assert.equal(a?.src, 'page-250');
  assert.equal(b, a);
  assert.deepEqual(painted, [1, 250]);
});

test('a page that left the screen before its turn is not drawn, and is drawn when it comes back', async () => {
  const { doc, paint, painted, size } = sample(300, 5);
  const set = await openPages(doc, paint, size);
  const asked = [set.draw(10), set.draw(11), set.draw(12)];
  set.cancel(11);
  assert.deepEqual((await Promise.all(asked)).map((p) => p?.src ?? null), ['page-10', null, 'page-12']);
  assert.deepEqual(painted, [1, 10, 12]);
  assert.equal((await set.draw(11))?.src, 'page-11');
});

// Places sized like page 1 until their page drew made a field's scroll land short on a document with a landscape sheet.
test('every page size is read without drawing a page, so a mixed-size document lays out true before it is scrolled', async () => {
  const { doc, paint, painted, size } = sample(300);
  const set = await openPages(doc, paint, size);
  const found: Record<number, PageSize> = {};
  await set.measure((batch) => Object.assign(found, batch), () => false);
  assert.equal(Object.keys(found).length, 299);
  assert.deepEqual(found[150], { width: 1584, height: 1224 });
  assert.deepEqual(found[2], { width: 1224, height: 1584 });
  assert.deepEqual(painted, [1]);
});

test('a page whose size cannot be read is left out and the others still arrive', async () => {
  const { paint, size } = sample(60);
  const doc = {
    numPages: 60,
    getPage: async (n: number) => {
      if (n === 5) throw new Error('page 5 is damaged');
      return n;
    },
  };
  const set = await openPages(doc, paint, size);
  const found: Record<number, PageSize> = {};
  await set.measure((batch) => Object.assign(found, batch), () => false);
  assert.equal(found[5], undefined);
  assert.equal(Object.keys(found).length, 58);
});

test('reading sizes stops when the document is closed, so a closed 300-page document is not read to the end', async () => {
  const { paint, size } = sample(300);
  let asked = 0;
  const doc = { numPages: 300, getPage: async (n: number) => (asked++, n) };
  const set = await openPages(doc, paint, size);
  let closed = false;
  await set.measure(() => (closed = true), () => closed);
  assert.ok(asked < 100, `asked for ${asked} pages after the document was closed`);
});

// Every page scrolled through stayed in memory twice (the viewer's state and the scheduler), so a long read held them all.
test('a released page is forgotten and is drawn again when it comes back; page 1 stays', async () => {
  const { doc, paint, painted, size } = sample(300);
  const set = await openPages(doc, paint, size);
  const first = await set.draw(10);
  set.release(10);
  set.release(1);
  const again = await set.draw(10);
  assert.notEqual(again, first);
  assert.equal(again?.src, 'page-10');
  assert.equal((await set.draw(1))?.src, 'page-1');
  assert.deepEqual(painted, [1, 10, 10]);
});

test('when too many pages are held, the ones farthest from the page in view are freed, the earlier of two as far first', () => {
  assert.deepEqual(pagesToFree([1, 2, 3, 150, 151, 152, 300], 151, 4), [1, 2, 300]);
  assert.deepEqual(pagesToFree([150, 151, 152], 151, 4), []);
});
