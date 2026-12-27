// The embedded chat's thumbs, by failure mode: the embed's API refuses them itself, so nothing reaches the widget API
// and nobody hears an answer was wrong. The embed client is loaded as it ships; only the network is faked.
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

// The embed's `@/…` imports resolve into the console's sources, as its bundler resolves them.
const console_ = new URL('../../', import.meta.url);
registerHooks({
  resolve(specifier, context, next) {
    const base = specifier.startsWith('@/') ? new URL(specifier.slice(2), console_) : specifier.startsWith('.') ? new URL(specifier, context.parentURL) : null;
    if (!base) return next(specifier, context);
    const found = ['', '.ts', '.tsx', '/index.ts'].map((end) => new URL(`${base.href}${end}`)).find((url) => /\.tsx?$/.test(url.pathname) && existsSync(fileURLToPath(url)));
    return found ? next(found.href, context) : next(specifier, context);
  },
  // The API contract declares constructor properties, which stripping types alone cannot run.
  load(url, context, next) {
    if (!url.endsWith('.ts')) return next(url, context);
    return { format: 'module', source: ts.transpileModule(readFileSync(fileURLToPath(url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText, shortCircuit: true };
  },
});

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
