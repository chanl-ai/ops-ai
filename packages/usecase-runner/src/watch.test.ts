// A watched run (make usecase-watch) starts its stack on the standing stack's ports and drives a Chrome that is already
// running. By failure mode: it starts over a stack that holds those ports, a second watched run starts beside the first,
// it starts with no Chrome to show the run in, and a kept run (KEEP=1) that reaches its limit or is interrupted leaves
// its page or its stack behind.
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { test } from 'node:test';
import { keeping, passSignalsTo, watch, watchRefusal, type WatchDeps } from './watch.ts';

const ENV = {
  OPS_PORT_OFFSET: '2700',
  OPS_USECASE_CONSOLE_PORT: '5716',
  OPS_USECASE_AGENTS_PORT: '11400',
  OPS_USECASE_CHROME_URL: 'http://127.0.0.1:5722',
  OPS_USECASE_WATCH_LOCK: '/nowhere/usecase-watch.pid',
};

function deps(over: Partial<WatchDeps> = {}): WatchDeps {
  return { busy: async () => false, holder: () => undefined, chrome: async () => true, watching: () => undefined, ...over };
}

test('a stack that holds the ports is named with the one command that stops it, and nothing starts', async () => {
  const started: string[] = [];
  const said: string[] = [];
  const held = deps({ busy: async (port) => port === 5716, holder: (port) => (port === 5716 ? 'next-server (pid 4242)' : undefined) });
  const code = await watch(ENV, held, async () => (started.push('run'), 0), (line) => said.push(line));
  assert.equal(code, 2);
  assert.deepEqual(started, [], 'the run started over a held port');
  const text = said.join('\n');
  assert.match(text, /port 5716 \(OPS_USECASE_CONSOLE_PORT\) is held by next-server \(pid 4242\)/);
  assert.match(text, /^ {2}make down OPS_PORT_OFFSET=2700$/m);
  assert.doesNotMatch(text, /11400/, 'a free port was named as held');
});

test('the default stack is stopped by plain make down', async () => {
  const refusal = await watchRefusal({ ...ENV, OPS_PORT_OFFSET: '0' }, deps({ busy: async () => true }));
  assert.match(refusal ?? '', /^ {2}make down$/m);
});

test('a second watched run is refused while one goes, with the command that ends the first', async () => {
  const started: string[] = [];
  const said: string[] = [];
  const code = await watch(ENV, deps({ watching: () => 777 }), async () => (started.push('run'), 0), (line) => said.push(line));
  assert.equal(code, 2);
  assert.deepEqual(started, []);
  assert.match(said.join('\n'), /a watched run is going \(pid 777\)[\s\S]*^ {2}kill -INT 777$/m);
});

test('a Chrome that does not answer is said, with how to start one', async () => {
  const refusal = await watchRefusal(ENV, deps({ chrome: async () => false }));
  assert.match(refusal ?? '', /the Chrome at http:\/\/127\.0\.0\.1:5722 does not answer/);
  assert.match(refusal ?? '', /--remote-debugging-port=5722/);
});

test('free ports and a live Chrome start the run and pass its exit code on', async () => {
  const code = await watch(ENV, deps(), async () => 1, () => undefined);
  assert.equal(code, 1);
});

/** A kept body with what ran, in order: the body, the page's deferred close, then the caller's own clean-up. */
async function kept(end: (signals: EventEmitter) => void, body: () => Promise<string> = async () => 'done'): Promise<{ order: string[]; result: string }> {
  const order: string[] = [];
  const signals = new EventEmitter();
  let result = '';
  try {
    const work = keeping(async (defer) => {
      defer(async () => void order.push('page closed'));
      order.push('body');
      return body();
    }, { keep: true, limitMs: 40, signals, say: (line) => order.push(line.startsWith('kept') ? 'said' : 'link') });
    end(signals);
    result = await work;
  } catch (e) {
    result = `threw ${(e as Error).message}`;
  } finally {
    order.push('stack stopped');
  }
  return { order: order.filter((o) => o !== 'link'), result };
}

test('a kept run that reaches its limit closes its page, then the stack is stopped', async () => {
  const t0 = Date.now();
  const { order, result } = await kept(() => undefined);
  assert.ok(Date.now() - t0 >= 35, 'the run was not held to its limit');
  assert.deepEqual(order, ['body', 'said', 'page closed', 'stack stopped']);
  assert.equal(result, 'done');
});

test('a kept run that is interrupted closes its page, then the stack is stopped', async () => {
  const t0 = Date.now();
  const { order } = await kept((signals) => setTimeout(() => signals.emit('SIGINT'), 5));
  assert.ok(Date.now() - t0 < 35, 'the interrupt did not end the hold');
  assert.deepEqual(order, ['body', 'said', 'page closed', 'stack stopped']);
});

test('a kept run that failed is held too, and still fails', async () => {
  const { order, result } = await kept(() => undefined, async () => Promise.reject(new Error('a check failed')));
  assert.deepEqual(order, ['body', 'said', 'page closed', 'stack stopped']);
  assert.equal(result, 'threw a check failed');
});

test('a run that is not kept closes its page at once and waits for nothing', async () => {
  const order: string[] = [];
  const t0 = Date.now();
  await keeping(async (defer) => (defer(async () => void order.push('page closed')), order.push('body')), { keep: false, limitMs: 5_000, signals: new EventEmitter(), say: () => undefined });
  assert.deepEqual(order, ['body', 'page closed']);
  assert.ok(Date.now() - t0 < 1_000);
});

test('a stop sent to the runner reaches the kept script, and no longer once the script has ended', () => {
  const got: string[] = [];
  const signals = new EventEmitter();
  const forget = passSignalsTo({ kill: (signal) => (got.push(signal), true) }, signals);
  signals.emit('SIGINT');
  signals.emit('SIGHUP');
  forget();
  signals.emit('SIGTERM');
  assert.deepEqual(got, ['SIGINT', 'SIGHUP']);
});
