// For the runner's own tests: runs one ui script in a process of its own, to its end.
import { spawnSync } from 'node:child_process';

// The longest one script may take: a browser start and one page.
export const SCRIPT_LIMIT_MS = 60_000;

/**
 * A script that did not reach its end is not a result: a browser stopped while it starts exits 1 and prints nothing,
 * which reads as a failed check with an empty message. So it is thrown as what it is: stopped at the limit, ended by a
 * signal (a crashed node), or never started.
 */
export function runToItsEnd(file: string, { limitMs = SCRIPT_LIMIT_MS, env = process.env } = {}): { code: number; out: string } {
  const r = spawnSync(process.execPath, [file], { encoding: 'utf8', timeout: limitMs, env });
  const out = `${r.stdout ?? ''}${r.stderr ?? ''}`;
  const failed = r.error as NodeJS.ErrnoException | undefined;
  let why = '';
  if (failed?.code === 'ETIMEDOUT') why = `was stopped at its limit of ${limitMs} ms: no check failed, the browser or the machine was too slow`;
  else if (failed) why = `did not run (${failed.message})`;
  else if (r.status === null) why = `was ended by ${r.signal}: no check failed`;
  if (why || r.status === null) throw new Error(`the script ${why}; output: ${out.trim() || 'none'}`);
  return { code: r.status, out };
}
