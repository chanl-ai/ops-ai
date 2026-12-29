// A ui script on a deployed app that is stopped (Ctrl-C, a cancelled job) still ends through its own `finally` blocks,
// so it puts back what it changed and sweeps what it made. Nothing else would: no stack or database is dropped there.
import { execFileSync, type ExecFileSyncOptionsWithStringEncoding } from 'node:child_process';

import { outliveLostOutput } from './watch.ts';

const SIGNALS = ['SIGINT', 'SIGHUP', 'SIGTERM'] as const;

let stoppedBy: NodeJS.Signals | undefined;
const browsers = new Set<{ close(): Promise<void> }>();

/** Remembers a browser the script opened, to close when the run is stopped; none is opened after that. */
export function closeOnStop<B extends { close(): Promise<void> }>(browser: B): B {
  browsers.add(browser);
  if (stoppedBy) void browser.close().catch(() => undefined);
  return browser;
}

/**
 * Runs the script's body and, when a signal arrives, closes its browsers, so whatever it waits for on a page throws and
 * the body runs to its end; then throws, so a stopped run is never a pass. The handlers stay for the script's own
 * clean-up after the body: a second Ctrl-C does not cut it short.
 */
export async function unwindingOnStop<T>(run: () => Promise<T>): Promise<T> {
  for (const signal of SIGNALS) {
    process.on(signal, () => {
      if (stoppedBy) return;
      stoppedBy = signal;
      outliveLostOutput();
      console.log(`stopped by ${signal}: putting back what the run changed and deleting what it made`);
      for (const browser of browsers) void browser.close().catch(() => undefined);
    });
  }
  try {
    return await run();
  } finally {
    if (stoppedBy) throw new Error(`the run was stopped by ${stoppedBy}`);
  }
}

/** Runs a clean-up command to its end, in a session of its own: a Ctrl-C or a cancelled job signals the whole group. */
export function runShielded(argv: string[], cwd: string): string {
  // Node's types leave `detached` out of the sync calls, which take it as spawn does.
  const options: ExecFileSyncOptionsWithStringEncoding & { detached: boolean } = { cwd, env: process.env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'inherit'], detached: true };
  return execFileSync(argv[0]!, argv.slice(1), options);
}
