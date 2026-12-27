// The contract between a use case script and the runner. A script prints one line per check, `PASS <name>` or
// `FAIL <name>: <detail>`, and exits 0 only when every check passed. The runner trusts neither half alone: a zero exit
// with a FAIL line fails, and so does a script that printed no check at all, because a script whose assertions never
// ran would otherwise pass. A script that dies without a FAIL line (a browser that will not launch, a crash, a signal)
// is counted as one failed check, so every count the run shows agrees with its verdict.
//
// Two more kinds of line never count as a check of the script. `HOUSE <name>` is a check the harness makes for itself
// (the console's tsconfig is as the run found it, the scratch data was deleted): a failing one still prints FAIL, but a
// passing one proves nothing about the use case. `SKIP <step>: <reason>` is a step that did not run, from a page's
// skip() or a script's own line; it fails the run unless the use case's doc names the layer in a `Skippable layers` row,
// so a run that skipped most of its steps is not reported as a pass.

export const EXIT = { ok: 0, failed: 1, usage: 2, unavailable: 3 } as const;

export interface Checks {
  passed: string[];
  failed: string[];
  /** Steps that did not run, each `<step>: <reason>`. Absent in a run saved before skips were counted. */
  skipped?: string[];
}

export function parseChecks(output: string): Checks {
  const passed: string[] = [];
  const failed: string[] = [];
  const skipped: string[] = [];
  for (const raw of output.split('\n')) {
    const line = raw.trimEnd();
    if (line.startsWith('PASS ')) passed.push(line.slice(5));
    else if (line.startsWith('FAIL ')) failed.push(line.slice(5));
    else if (line.startsWith('SKIP ')) skipped.push(line.slice(5));
  }
  return { passed, failed, skipped };
}

export type Verdict = { pass: true } | { pass: false; reason: string };

/** A use case that needs what a run may lack (a real model, a second team's account) marks its layer skippable; its skips then do not fail the run. */
export interface VerdictOptions {
  skippable?: boolean;
}

/** The layers a use case's doc marks skippable: the `| Skippable layers | api, ui |` row of any table in it, as in a page's. */
export function skippableLayers(markdown: string): string[] {
  for (const line of markdown.split('\n')) {
    const cells = line.startsWith('|') ? line.split('|').slice(1, -1).map((c) => c.trim()) : [];
    if (cells[0] === 'Skippable layers') return (cells[1] ?? '').split(',').map((c) => c.replace(/`/g, '').trim()).filter(Boolean);
  }
  return [];
}

/** Why a run failed although no check said so: a non-zero exit, no PASS line at all, or steps that did not run. */
function silentFailure(exitCode: number | null, checks: Checks, options: VerdictOptions): string | undefined {
  if (exitCode !== 0) return `script exited ${exitCode ?? 'by signal'}`;
  if (!checks.passed.length) return 'script printed no PASS line, so nothing was checked';
  const skipped = checks.skipped?.length ?? 0;
  if (skipped && !options.skippable) return `${skipped} step${skipped === 1 ? '' : 's'} skipped, not checked`;
  return undefined;
}

export function verdict(exitCode: number | null, checks: Checks, options: VerdictOptions = {}): Verdict {
  if (checks.failed.length) return { pass: false, reason: `${checks.failed.length} check(s) failed` };
  const silent = silentFailure(exitCode, checks, options);
  return silent ? { pass: false, reason: silent } : { pass: true };
}

/**
 * The checks of a run with its silent failure counted as one failed check. A script that printed a FAIL line already
 * carries its failure (and so does a page run, which adds its own), so only a run with no failed check gets one.
 * The name starts with a letter: a leading number would match a story step and hide the line from the stories block.
 */
export function countSilentFailure(exitCode: number | null, checks: Checks, options: VerdictOptions = {}): Checks {
  const silent = checks.failed.length ? undefined : silentFailure(exitCode, checks, options);
  return silent ? { ...checks, failed: [silent] } : checks;
}

export interface Outcome {
  id: string;
  layer: string;
  status: 'PASS' | 'FAIL' | 'UNAVAILABLE';
  detail: string;
}

/** Exit code for a whole invocation: any failure wins; a layer that was unavailable means part of the ask did not run. */
export function exitFor(outcomes: Outcome[]): number {
  if (outcomes.some((o) => o.status === 'FAIL')) return EXIT.failed;
  if (!outcomes.length || outcomes.some((o) => o.status === 'UNAVAILABLE')) return EXIT.unavailable;
  return EXIT.ok;
}

export function summary(outcomes: Outcome[]): string {
  const w = Math.max(6, ...outcomes.map((o) => o.id.length));
  return outcomes.map((o) => `${o.status.padEnd(11)} ${o.id.padEnd(w)} ${o.layer.padEnd(4)} ${o.detail}`).join('\n');
}
