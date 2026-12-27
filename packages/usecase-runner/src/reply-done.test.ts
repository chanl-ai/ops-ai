// replyDone waits for a chat reply to end. A page that stops waiting for its reply also takes the Stop button away, so
// the script goes on as if the reply had come, and its next check fails for another reason.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { chromium, type Response } from 'playwright';

import { replyDone } from './harness.ts';

// What the console says when no reply came in time (apps/console/src/hooks/chat-queries.ts).
const GAVE_UP = 'No reply after 2 minutes. The agent may be busy; send it again.';

test('a reply the page stopped waiting for is an error that says so, not a finished reply', async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    // As the console does it: Stop goes and the sentence comes in one change, while the script waits.
    await page.setContent(`<main><button>Stop</button></main>
<script>setTimeout(() => { document.querySelector('main').innerHTML = '<p>${GAVE_UP}</p>'; }, 300);</script>`);
    // The part of a message's response that replyDone reads: the page it was sent from.
    const res = { request: () => ({ frame: () => ({ page: () => page }) }) } as unknown as Response;
    const ended = await replyDone(res, 10_000).then(() => 'replyDone returned as if the reply had ended', (e: unknown) => String(e));
    assert.equal(await page.getByText(GAVE_UP).count(), 1, 'the page does not say that it stopped waiting');
    assert.ok(ended.includes('the page gave up') && ended.includes(GAVE_UP), `the page says "${GAVE_UP}" and ${ended}`);
  } finally {
    await browser.close();
  }
});
