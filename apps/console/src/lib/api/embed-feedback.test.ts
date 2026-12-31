// The embedded chat's thumbs, by failure mode: the embed's API refuses them itself, so nothing reaches the widget API
// and nobody hears an answer was wrong. The embed client is loaded as it ships; only the network is faked.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import '../test-loader.ts';

test('a thumbs-down in the embed goes to the widget feedback route with its reason', async () => {
  const sent: { url: string; method?: string; session?: string; body: unknown }[] = [];
  globalThis.fetch = async (url, init) => {
    sent.push({ url: String(url), method: init?.method, session: (init?.headers as Record<string, string>)['X-Widget-Session'], body: JSON.parse(String(init?.body)) });
    return new Response(JSON.stringify({ success: true, data: {} }), { status: 200 });
  };
  const embed = await import(new URL('../../../../embed/src/widget-api/index.ts', import.meta.url).href);
  embed.setDeployment('dep_1');
  embed.setSession('ws_1');
  await embed.api.chat.feedback('th_1', 'msg_1', { rating: 'down', reason: 'Old limit.' });
  assert.deepEqual(sent, [{ url: '/v1/widget/dep_1/threads/th_1/messages/msg_1', method: 'PATCH', session: 'ws_1', body: { feedback: { rating: 'down', reason: 'Old limit.' } } }]);
});
