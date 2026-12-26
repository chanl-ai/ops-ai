// A watched run (make usecase-watch) starts its stack on the standing stack's ports and drives a Chrome that is already
// running. By failure mode: it starts over a stack that holds those ports, a second watched run starts beside the first,
// it starts with no Chrome to show the run in, and a kept run (KEEP=1) that reaches its limit or is interrupted leaves
// its page or its stack behind.
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { keeping, passSignalsTo, releaseLock, stackStarted, takeLock, watch, watchRefusal, type WatchDeps } from './watch.ts';

const ENV = {
  OPS_PORT_OFFSET: '2700',
  OPS_USECASE_CONSOLE_PORT: '5716',
  OPS_USECASE_AGENTS_PORT: '11400',
  OPS_USECASE_CHROME_URL: 'http://127.0.0.1:5722',
  OPS_USECASE_WATCH_LOCK: join(mkdtempSync(join(tmpdir(), 'uc-watch-run-')), 'usecase-watch.pid'),
};

function deps(over: Partial<WatchDeps> = {}): WatchDeps {
  return { busy: async () => false, holder: () => undefined, stack: () => true, chrome: async () => true, watching: () => undefined, ...over };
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
  assert.match(text, /^ {2}make down KEEP_DB=1 OPS_PORT_OFFSET=2700$/m);
  assert.doesNotMatch(text, /11400/, 'a free port was named as held');
});

test('the default stack is stopped with its database left running', async () => {
  const refusal = await watchRefusal({ ...ENV, OPS_PORT_OFFSET: '0' }, deps({ busy: async () => true }));
  assert.match(refusal ?? '', /^ {2}make down KEEP_DB=1$/m);
});

test('a port held by something make up did not start names that process and advises no make down', async () => {
  const held = deps({ busy: async (port) => port === 5716, holder: () => 'python3 (pid 99)', stack: () => false });
  const refusal = (await watchRefusal(ENV, held)) ?? '';
  assert.match(refusal, /port 5716 \(OPS_USECASE_CONSOLE_PORT\) is held by python3 \(pid 99\)/);
  assert.doesNotMatch(refusal, /make down/, 'make down was advised for a process no stack owns');
  assert.match(refusal, /stop the process named above/);
});

test('a stack counts as started only while one of its recorded processes lives', () => {
  const run = mkdtempSync(join(tmpdir(), 'uc-watch-stack-'));
  assert.equal(stackStarted(join(run, 'missing')), false);
  writeFileSync(join(run, 'agents.pid'), '2147483646\n');
  writeFileSync(join(run, 'usecase-watch.pid'), `${process.pid}\n`);
  assert.equal(stackStarted(run), false, 'a dead service or the watch lock counted as a stack');
  writeFileSync(join(run, 'tools.pid'), `${process.pid}\n`);
  assert.equal(stackStarted(run), true);
});

test('a run folder that cannot be written is one plain line, and nothing starts', async () => {
  const folder = mkdtempSync(join(tmpdir(), 'uc-watch-nowrite-'));
  writeFileSync(join(folder, 'run'), 'a file where the run folder should be');
  const started: string[] = [];
  const said: string[] = [];
  const env = { ...ENV, OPS_USECASE_WATCH_LOCK: join(folder, 'run', 'usecase-watch.pid') };
  const code = await watch(env, deps(), async () => (started.push('run'), 0), (line) => said.push(line));
  assert.equal(code, 2);
  assert.deepEqual(started, []);
  assert.equal(said.length, 1);
  assert.match(said[0] ?? '', /^refused: the run folder .*\/run cannot be written \(E[A-Z]+\)/);
  assert.doesNotMatch(said[0] ?? '', /\n|    at /, 'a stack trace was printed');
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
async function kept(end: (signals: EventEmitter) => void, body: () => Promise<string> = async () => 'done', limitMs = 40): Promise<{ order: string[]; result: string }> {
  const order: string[] = [];
  const signals = new EventEmitter();
  let result = '';
  try {
    const work = keeping(async (defer) => {
      defer(async () => void order.push('page closed'));
      order.push('body');
      return body();
    }, { keep: true, limitMs, signals, say: (line) => order.push(line.startsWith('kept') ? 'said' : 'link') });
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
  const { order } = await kept((signals) => setTimeout(() => signals.emit('SIGINT'), 5), undefined, 20_000);
  assert.ok(Date.now() - t0 < 5_000, 'the interrupt did not end the hold');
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

test('of two watched runs starting at the same moment only one takes the lock', () => {
  const lock = join(mkdtempSync(join(tmpdir(), 'uc-watch-lock-')), 'run', 'usecase-watch.pid');
  assert.equal(takeLock(lock, process.pid), undefined);
  assert.equal(takeLock(lock, process.ppid), process.pid, 'a second run took a lock that names a live run');
  assert.equal(readFileSync(lock, 'utf8').trim(), String(process.pid));
});

test('a lock a dead run left is taken, and a lock is removed only by the run it names', () => {
  const lock = join(mkdtempSync(join(tmpdir(), 'uc-watch-lock-')), 'usecase-watch.pid');
  writeFileSync(lock, '2147483646\n');
  assert.equal(takeLock(lock, process.pid), undefined, 'a dead run still held the lock');
  releaseLock(lock, process.ppid);
  assert.equal(existsSync(lock), true, "a run removed another run's lock");
  releaseLock(lock, process.pid);
  assert.equal(existsSync(lock), false);
});
