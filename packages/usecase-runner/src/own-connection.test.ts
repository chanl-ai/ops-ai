import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { test } from 'node:test';
import { ownConnectionPerCall } from './own-connection.ts';

test('a call leaves no open connection behind, so a script that blocks node never reuses one the service has closed', async () => {
  const server = createServer((req, res) => {
    req.resume();
    req.on('end', () => res.end(`${req.method} ${req.headers['x-team-id']}`));
  });
  // Longer than the test, so only the caller can close a connection.
  server.keepAliveTimeout = 60_000;
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  const url = `http://127.0.0.1:${(server.address() as AddressInfo).port}/`;
  const undo = ownConnectionPerCall();
  try {
    const answers = [
      await (await fetch(url, { headers: { 'X-Team-Id': 'a' } })).text(),
      await (await fetch(new Request(url, { method: 'POST', headers: { 'X-Team-Id': 'b' }, body: '{}' }))).text(),
    ];
    await new Promise((r) => setTimeout(r, 200));
    const open = await new Promise<number>((r) => server.getConnections((_, n) => r(n)));
    assert.deepEqual({ answers, open }, { answers: ['GET a', 'POST b'], open: 0 });
  } finally {
    undo();
    server.closeAllConnections();
    server.close();
  }
});
