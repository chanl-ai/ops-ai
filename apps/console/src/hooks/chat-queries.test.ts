// What a screen holds while a reply streams and words are taken back. The chat hooks as they ship, mounted by react-dom
// and reading through the console's own client; only `fetch` answers from here.
import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';

import '../lib/test-loader.ts';

// react-dom asks whether it runs in a browser, and the toast library adds its styles to the head as it loads; a component
// that draws nothing needs no more of a page than this.
const node = () => ({ style: {}, appendChild: () => undefined, setAttribute: () => undefined });
const page = { nodeType: 9, head: node(), createElement: node, createTextNode: node, addEventListener: () => undefined, removeEventListener: () => undefined };
Object.assign(globalThis, { window: globalThis, document: page, HTMLIFrameElement: class {} });
// Set before the client loads: it names the service it calls, which the fake `fetch` stands in for.
process.env.NEXT_PUBLIC_OPS_CHAT_API_URL = 'https://ops.example.com';

const React = await import('react');
const { flushSync } = await import('react-dom');
const { createRoot } = await import('react-dom/client');
const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query');
const chat = await import('./chat-queries');
const { teamKey } = await import('./team-query');

const AT = '2026-01-01T00:00:00Z';
const turn = () => new Promise<void>((done) => setImmediate(done));
/** Lets what has arrived be read and drawn. */
const settle = async () => {
  for (let n = 0; n < 20; n += 1) await turn();
};

/** A screen opened on a conversation whose reply has got as far as `running`; `frame` sends the next event of that reply
 *  and `text` is what the screen holds. */
async function screen(t: TestContext, threadId: string, running: string) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let stream!: ReadableStreamDefaultController<Uint8Array>;
  let seq = 0;
  // The conversation as the service holds it, with a reply still being written.
  const stored = { id: threadId, messages: [{ id: 'msg_1', role: 'assistant', content: running, at: AT, running: true, runId: 'run_1' }] };
  globalThis.fetch = async (url) => {
    if (!/\/runs\/(stream$|[^/]+\/events\?)/.test(String(url))) return Response.json({ success: true, data: stored });
    return new Response(new ReadableStream<Uint8Array>({ start: (c) => void (stream = c) }), { headers: { 'Content-Type': 'text/event-stream' } });
  };
  const client = new QueryClient();
  // Read on opening the page.
  client.setQueryData(teamKey(chat.ck.thread(threadId)), stored);
  let text = '';
  function Screen() {
    chat.useRejoinReply(threadId);
    text = chat.useLiveTurn(threadId)?.assistant.content ?? '';
    return null;
  }
  const root = createRoot({ nodeType: 1, tagName: 'DIV', nodeName: 'DIV', ownerDocument: page, addEventListener: () => undefined } as unknown as HTMLElement);
  t.after(async () => {
    chat.abortAllReplies();
    root.unmount();
    await settle();
    client.clear();
  });
  flushSync(() => root.render(React.createElement(QueryClientProvider, { client }, React.createElement(Screen))));
  await settle();
  return {
    frame: async (data: Record<string, unknown>) => {
      stream.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({ event: `chat.${String(data.type)}`, seq: ++seq, data })}\n\n`));
      await settle();
    },
    text: () => text,
  };
}

const START = { type: 'start', messageId: 'msg_1', runId: 'run_1' };

test('words taken back leave a page that joined the reply part-way, though what replaces them is shorter', async (t) => {
  const page = await screen(t, 'th_joined', 'The limit is 500 dollars a day for every card.');
  await page.frame(START);
  await page.frame({ type: 'text', delta: 'The limit is' });
  // Still catching up: the stored words stay.
  assert.equal(page.text(), 'The limit is 500 dollars a day for every card.');
  await page.frame({ type: 'replace', text: 'I cannot say.' });
  assert.equal(page.text(), 'I cannot say.');
  await page.frame({ type: 'done', message: { id: 'msg_1', role: 'assistant', content: 'No.', at: AT } });
  assert.equal(page.text(), 'No.');
});
