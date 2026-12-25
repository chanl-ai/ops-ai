// A watched run (`make usecase-watch`): one ui use case whose own stack listens on the standing stack's ports, in a
// Chrome that is already running, so a person on another machine watches it through the port mapping they already
// have. This file holds what the run checks before it starts anything, and how a kept run (KEEP=1) waits and ends.
import { execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createConnection } from 'node:net';
import { dirname } from 'node:path';
import { PORT_VARS } from './isolation.ts';
import { EXIT } from './report.ts';

export const CHROME_URL_VAR = 'OPS_USECASE_CHROME_URL';
/** `1` keeps a ui stack, its database and its page after the script ends, until an interrupt or the limit. */
export const KEEP_VAR = 'OPS_USECASE_KEEP';
/** A kept run's limit in seconds, for a run that needs a shorter one than KEEP_LIMIT_S. */
export const KEEP_LIMIT_VAR = 'OPS_USECASE_KEEP_LIMIT_S';
export const KEEP_LIMIT_S = 30 * 60;
/** The file that holds a going watched run's process id (under the stack's run folder). */
export const LOCK_VAR = 'OPS_USECASE_WATCH_LOCK';
const END_SIGNALS = ['SIGINT', 'SIGHUP', 'SIGTERM'] as const;

export interface WatchDeps {
  busy: (port: number) => Promise<boolean>;
  /** What listens on a port, in words (`next-server (pid 4242)`), when this user can see it. */
  holder: (port: number) => string | undefined;
  chrome: (url: string) => Promise<boolean>;
  /** The process id of a watched run that is still going on these ports. */
  watching: (env: NodeJS.ProcessEnv) => number | undefined;
}

export function portBusy(port: number): Promise<boolean> {
  return new Promise((done) => {
    const s = createConnection({ port, host: '127.0.0.1' });
    s.once('connect', () => (s.destroy(), done(true)));
    s.once('error', () => done(false));
  });
}

function holderOf(port: number): string | undefined {
  try {
    const out = execFileSync('lsof', ['-nP', `-iTCP:${port}`, '-sTCP:LISTEN', '-Fpc'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    const pid = /^p(\d+)$/m.exec(out)?.[1];
    const name = /^c(.+)$/m.exec(out)?.[1];
    if (pid) return `${name ?? 'a process'} (pid ${pid})`;
  } catch {
    // no lsof here, or nothing this user can see
  }
  try {
    const out = execFileSync('ss', ['-ltnpH', `sport = :${port}`], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    const found = /users:\(\("([^"]+)",pid=(\d+)/.exec(out);
    if (found) return `${found[1]} (pid ${found[2]})`;
  } catch {
    // no ss here
  }
  return undefined;
}

async function chromeAnswers(url: string): Promise<boolean> {
  try {
    return (await fetch(`${url.replace(/\/+$/, '')}/json/version`, { signal: AbortSignal.timeout(3_000) })).ok;
  } catch {
    return false;
  }
}

function goingWatch(env: NodeJS.ProcessEnv): number | undefined {
  const lock = env[LOCK_VAR];
  if (!lock) return undefined;
  try {
    const pid = Number(readFileSync(lock, 'utf8').trim());
    if (!Number.isInteger(pid) || pid <= 0 || pid === process.pid) return undefined;
    process.kill(pid, 0);
    return pid;
  } catch {
    return undefined;
  }
}

export const WATCH_DEPS: WatchDeps = { busy: portBusy, holder: holderOf, chrome: chromeAnswers, watching: goingWatch };

/** Why a watched run may not start, or undefined when its ports are free and its Chrome answers. */
export async function watchRefusal(env: NodeJS.ProcessEnv, deps: WatchDeps = WATCH_DEPS): Promise<string | undefined> {
  const going = deps.watching(env);
  if (going !== undefined) return [`refused: a watched run is going (pid ${going}) on these ports. This command stops it:`, `  kill -INT ${going}`].join('\n');
  const held: string[] = [];
  for (const name of PORT_VARS) {
    const port = Number(env[name]);
    if (!env[name] || !Number.isInteger(port) || !(await deps.busy(port))) continue;
    held.push(`  port ${port} (${name}) is held by ${deps.holder(port) ?? 'a process this user cannot see'}`);
  }
  if (held.length) {
    const offset = env.OPS_PORT_OFFSET && env.OPS_PORT_OFFSET !== '0' ? ` OPS_PORT_OFFSET=${env.OPS_PORT_OFFSET}` : '';
    return ['refused: the ports a watched run listens on are in use, so nothing was started:', ...held, 'This command stops the stack that holds them (the run never stops it itself):', `  make down${offset}`].join('\n');
  }
  const chrome = env[CHROME_URL_VAR];
  if (!chrome) return `refused: ${CHROME_URL_VAR} is not set; make usecase-watch sets it`;
  if (!(await deps.chrome(chrome))) {
    const port = new URL(chrome).port || '9222';
    return [
      `refused: the Chrome at ${chrome} does not answer. Start one that stays up, in a folder of its own:`,
      `  <chrome> --headless=new --remote-debugging-port=${port} --remote-debugging-address=127.0.0.1 --remote-allow-origins=http://localhost:${port} --user-data-dir=<a new folder>`,
    ].join('\n');
  }
  return undefined;
}

/** The checks, then the run; the lock names this process while the run goes and is removed when it ends. */
export async function watch(env: NodeJS.ProcessEnv, deps: WatchDeps, run: () => Promise<number>, say: (line: string) => void = console.error): Promise<number> {
  const refusal = await watchRefusal(env, deps);
  if (refusal) {
    say(refusal);
    return EXIT.usage;
  }
  const lock = env[LOCK_VAR];
  const unlock = () => {
    if (lock) rmSync(lock, { force: true });
  };
  if (lock) {
    try {
      mkdirSync(dirname(lock), { recursive: true });
      writeFileSync(lock, `${process.pid}\n`);
      process.once('exit', unlock);
    } catch {
      // a folder that cannot be written: the port check still refuses a second run once the first one listens
    }
  }
  try {
    return await run();
  } finally {
    unlock();
  }
}

export interface Keeping {
  keep: boolean;
  limitMs: number;
  /** Where the interrupt, a lost session and a stop arrive: the process. */
  signals: Pick<NodeJS.EventEmitter, 'on' | 'off'>;
  say: (line: string) => void;
  /** What to print when the hold starts: the links a person opens. */
  links?: string[];
}

let holding = false;
let heldUntil = 0;
/** A Ctrl-C reaches a kept script twice, from the terminal and passed on by the runner; the second is the same one. */
const SAME_SIGNAL_MS = 1_000;
/** Whether a kept run is waiting or has just been ended: the harness's own signal handling leaves that signal to it. */
export function isHolding(): boolean {
  return holding || Date.now() - heldUntil < SAME_SIGNAL_MS;
}

/**
 * Passes an interrupt, a lost session or a stop on to a kept run's script, which ends its hold and stops its stack
 * itself; the runner then drops the database as after any run. Returns the undo.
 */
export function passSignalsTo(child: { kill: (signal: NodeJS.Signals) => boolean }, signals: Pick<NodeJS.EventEmitter, 'on' | 'off'> = process): () => void {
  const handlers = END_SIGNALS.map((signal) => [signal, () => void child.kill(signal)] as const);
  for (const [signal, handler] of handlers) signals.on(signal, handler);
  return () => {
    for (const [signal, handler] of handlers) signals.off(signal, handler);
  };
}

export function keepFrom(env: NodeJS.ProcessEnv): { keep: boolean; limitMs: number } {
  const seconds = Number(env[KEEP_LIMIT_VAR]);
  return { keep: env[KEEP_VAR] === '1', limitMs: (Number.isFinite(seconds) && seconds > 0 ? Math.min(seconds, KEEP_LIMIT_S) : KEEP_LIMIT_S) * 1000 };
}

/**
 * Runs `body`, which hands over what closes its page (`defer`). A kept run then waits, whether the body passed or
 * threw, until a signal or the limit, and only then closes the page; the caller stops its stack after this returns or
 * throws, so a kept run removes what any run removes. A run that is not kept closes the page as soon as the body ends.
 */
export async function keeping<T>(body: (defer: (close: () => Promise<void>) => void) => Promise<T>, how: Keeping): Promise<T> {
  const closers: (() => Promise<void>)[] = [];
  const release = async () => {
    for (const close of closers.splice(0)) await close().catch(() => undefined);
  };
  let result: { value: T } | { error: unknown };
  try {
    result = { value: await body((close) => void closers.push(close)) };
  } catch (error) {
    result = { error };
  }
  if (how.keep) {
    for (const line of how.links ?? []) how.say(line);
    how.say(`kept: the stack, its database and the page stay for ${Math.round(how.limitMs / 60_000)} minutes at most; Ctrl-C ends it sooner`);
    holding = true;
    const ended = await new Promise<string>((done) => {
      const timer = setTimeout(() => finish('the limit'), how.limitMs);
      const handlers = END_SIGNALS.map((signal) => [signal, () => finish(signal)] as const);
      function finish(why: string): void {
        clearTimeout(timer);
        for (const [signal, handler] of handlers) how.signals.off(signal, handler);
        done(why);
      }
      for (const [signal, handler] of handlers) how.signals.on(signal, handler);
    });
    holding = false;
    if (ended !== 'the limit') heldUntil = Date.now();
    how.say(`ended by ${ended}: closing the kept page and stopping its stack`);
  }
  await release();
  if ('error' in result) throw result.error;
  return result.value;
}
