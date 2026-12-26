// A watched run (`make usecase-watch`): one ui use case whose own stack listens on the standing stack's ports, in a
// Chrome that is already running, so a person on another machine watches it through the port mapping they already
// have. This file holds what the run checks before it starts anything, and how a kept run (KEEP=1) waits and ends.
import { execFileSync } from 'node:child_process';
import { mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createConnection } from 'node:net';
import { basename, dirname, join } from 'node:path';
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
  /** Whether a stack that `make up` started is running: only that one is stopped with `make down`. */
  stack: (env: NodeJS.ProcessEnv) => boolean;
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

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

/** Whether a service `make up` started still runs: the stack records each one's process id in `<run folder>/<service>.pid`. */
export function stackStarted(run: string, lock = 'usecase-watch.pid'): boolean {
  try {
    return readdirSync(run).some((name) => {
      if (!name.endsWith('.pid') || name === lock) return false;
      const pid = Number(readFileSync(join(run, name), 'utf8').trim());
      return Number.isInteger(pid) && pid > 0 && alive(pid);
    });
  } catch {
    return false;
  }
}

function stackUp(env: NodeJS.ProcessEnv): boolean {
  const lock = env[LOCK_VAR];
  return lock ? stackStarted(dirname(lock), basename(lock)) : false;
}

export const WATCH_DEPS: WatchDeps = { busy: portBusy, holder: holderOf, stack: stackUp, chrome: chromeAnswers, watching: goingWatch };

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
    const first = ['refused: the ports a watched run listens on are in use, so nothing was started:', ...held];
    if (!deps.stack(env)) return [...first, 'No stack that make up started is running here: stop the process named above yourself (the run never stops it).'].join('\n');
    return [...first, 'This command stops the stack that holds them and leaves its database running (the run never stops it itself):', `  make down KEEP_DB=1${offset}`].join('\n');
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

function lockHolder(lock: string): number | undefined {
  try {
    const pid = Number(readFileSync(lock, 'utf8').trim());
    if (!Number.isInteger(pid) || pid <= 0) return undefined;
    process.kill(pid, 0);
    return pid;
  } catch {
    return undefined;
  }
}

/**
 * Makes the lock for `pid`, only when no file is there (`wx`), so of two runs starting at the same moment one fails.
 * Returns the process id of the live run that holds it, or undefined when `pid` now does. A lock a dead run left is
 * removed once and taken.
 */
export function takeLock(lock: string, pid: number): number | undefined {
  mkdirSync(dirname(lock), { recursive: true });
  for (let i = 0; i < 2; i++) {
    try {
      writeFileSync(lock, `${pid}\n`, { flag: 'wx' });
      return undefined;
    } catch (e) {
      if ((e as NodeJS.ErrnoException).code !== 'EEXIST') throw e;
      const holder = lockHolder(lock);
      if (holder !== undefined && holder !== pid) return holder;
      if (holder === pid) return undefined;
      rmSync(lock, { force: true });
    }
  }
  return lockHolder(lock);
}

/** Removes the lock only while it names `pid`: a run never removes another run's. */
export function releaseLock(lock: string, pid: number): void {
  try {
    if (Number(readFileSync(lock, 'utf8').trim()) === pid) rmSync(lock, { force: true });
  } catch {
    // no lock
  }
}

/** A terminal that went away fails every later write (EIO, EPIPE); a kept run still has its clean-up to do. */
export function outliveLostOutput(): void {
  for (const stream of [process.stdout, process.stderr]) if (!stream.listenerCount('error')) stream.on('error', () => undefined);
}

/** The checks, then the run; the lock names this process while the run goes and is removed when it ends. */
export async function watch(env: NodeJS.ProcessEnv, deps: WatchDeps, run: () => Promise<number>, say: (line: string) => void = console.error): Promise<number> {
  outliveLostOutput();
  const refusal = await watchRefusal(env, deps);
  if (refusal) {
    say(refusal);
    return EXIT.usage;
  }
  const lock = env[LOCK_VAR];
  const unlock = () => {
    if (lock) releaseLock(lock, process.pid);
  };
  if (lock) {
    let holder: number | undefined;
    try {
      holder = takeLock(lock, process.pid);
    } catch (e) {
      say(`refused: the run folder ${dirname(lock)} cannot be written (${(e as NodeJS.ErrnoException).code ?? 'error'}), so a watched run cannot mark itself as going; nothing was started`);
      return EXIT.usage;
    }
    if (holder !== undefined) {
      say([`refused: a watched run is going (pid ${holder}) on these ports. This command stops it:`, `  kill -INT ${holder}`].join('\n'));
      return EXIT.usage;
    }
    process.once('exit', unlock);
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
  /** What to print when the hold starts: the links a person opens and the command line for this stack. */
  links?: () => string[];
}

let holding = false;
let heldUntil = 0;
let stoppedBy: NodeJS.Signals | undefined;
let limitReached = false;
const SIGNAL_EXIT: Record<string, number> = { SIGHUP: 129, SIGINT: 130, SIGTERM: 143 };
/** What a script exits with when its kept run reached the limit (as `timeout` does). */
const LIMIT_EXIT = 124;

/** The signal that ended a kept run's hold, when one did. */
export function stopped(): NodeJS.Signals | undefined {
  return stoppedBy;
}

/**
 * Runs a stack with its own clean-up (`run` ends only when that is done), then exits when a stop or the limit ended
 * its hold: a script with several stacks must not start the next one after a person stopped the run, nor hold each
 * of them for the limit in turn. A run the limit ended is not a pass, whatever its checks said so far: what the
 * script had still to do never ran.
 */
export async function endingOnStop<T>(run: () => Promise<T>): Promise<T> {
  try {
    return await run();
  } finally {
    if (stoppedBy) process.exit(SIGNAL_EXIT[stoppedBy] ?? 143);
    if (limitReached) {
      console.log('the time limit ended this kept run: what the script had still to do did not run, so it does not count as a pass');
      process.exit(LIMIT_EXIT);
    }
  }
}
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
  // What a person reads; a terminal that is gone fails the write, and the clean-up below still has to run.
  const say = (line: string) => {
    try {
      how.say(line);
    } catch {
      // nobody is reading
    }
  };
  if (how.keep) {
    outliveLostOutput();
    // A stop or the limit ends the process before Node would print what the script threw.
    if ('error' in result) say(result.error instanceof Error ? (result.error.stack ?? String(result.error)) : String(result.error));
    for (const line of how.links?.() ?? []) say(line);
    say(`kept: the stack, its database and the page stay for ${Math.round(how.limitMs / 60_000)} minutes at most; Ctrl-C ends it sooner`);
    holding = true;
    const ended = await new Promise<string>((done) => {
      const timer = setTimeout(() => finish('the limit'), how.limitMs);
      const handlers = END_SIGNALS.map((signal) => [signal, () => finish(signal)] as const);
      function finish(why: string): void {
        clearTimeout(timer);
        for (const [signal, handler] of handlers) how.signals.off(signal, handler);
        done(why);
      }
      // The same stop arrives more than once (the terminal, the runner passing it on, the slot wrapper). These stay
      // for the rest of the process: taking the last listener of a signal away gives it back its default action
      // for a moment, and a second copy landing then ended the script in the middle of its clean-up.
      for (const signal of END_SIGNALS) how.signals.on(signal, () => undefined);
      for (const [signal, handler] of handlers) how.signals.on(signal, handler);
    });
    holding = false;
    if (ended === 'the limit') limitReached = true;
    else {
      heldUntil = Date.now();
      stoppedBy = ended as NodeJS.Signals;
    }
    say(`ended by ${ended}: closing the kept page and stopping its stack`);
  }
  await release();
  if ('error' in result) throw result.error;
  return result.value;
}
