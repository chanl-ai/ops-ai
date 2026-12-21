// How run.mjs reads one layer's Playwright result and turns the stories into an exit code.
import { readFileSync, statSync } from 'node:fs';

/** The layer's result, or null when it is missing or older than this run (a run that crashed leaves the last one). */
export function readFresh(raw, startedAt) {
  try {
    if (statSync(raw).mtimeMs < startedAt) return null;
    return JSON.parse(readFileSync(raw, 'utf8'));
  } catch {
    return null;
  }
}

/** 1 when a story broke; 2 when no story worked or broke, since a run that proved nothing must not read as a pass. */
export function exitCode(stories) {
  if (stories.some((s) => s.status === 'broken')) return 1;
  return stories.some((s) => s.status === 'works') ? 0 : 2;
}
