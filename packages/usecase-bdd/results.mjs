// How run.mjs reads one layer's Playwright result and turns the stories into an exit code.
import { closeSync, fstatSync, openSync, readFileSync } from 'node:fs';

/** The layer's result, or null when it is missing or older than this run (a run that crashed leaves the last one).
 * The age and the content come from one open file, so the file cannot change between the two. */
export function readFresh(raw, startedAt) {
  let fd;
  try {
    fd = openSync(raw, 'r');
    if (fstatSync(fd).mtimeMs < startedAt) return null;
    return JSON.parse(readFileSync(fd, 'utf8'));
  } catch {
    return null;
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

const clean = (s) => s?.replace(/\u001b\[[0-9;]*m/g, '').split('\n')[0];

/** One row per story in a layer's Playwright JSON. */
export function storiesFrom(json, { layer, url }) {
  const stories = [];
  const walk = (suite, feature) => {
    for (const s of suite.suites ?? []) walk(s, feature ?? (suite.file ? s.title : undefined));
    for (const spec of suite.specs ?? []) {
      const res = spec.tests[0]?.results.at(-1) ?? {};
      const steps = (res.steps ?? []).filter((s) => /^(Given|When|Then|And|But) /.test(s.title));
      const broken = steps.findIndex((s) => s.error);
      const skip = spec.tests[0]?.annotations?.find((a) => a.type === 'skip')?.description;
      // Only a last result of "passed" works: spec.ok is also true for a test with no result or an interrupted one.
      const status = res.status === 'skipped' ? (skip?.startsWith('not available') ? 'not available' : 'not run')
        : res.status === 'passed' ? 'works' : 'broken';
      const failure = clean(res.errors?.[0]?.message) ?? (res.status ? `the story ended ${res.status}` : 'the story never ran');
      stories.push({
        feature: feature ?? suite.title, story: spec.title, layer, url, status,
        ...(status === 'broken' ? { at: broken >= 0 ? `step ${broken + 1}: ${steps[broken].title}` : 'setup', failure } : {}),
        ...(skip ? { why: skip } : {}),
      });
    }
  };
  for (const s of json.suites ?? []) walk(s);
  return stories;
}

/** The stories no layer of this run could drive: they passed nothing, so the run names them. */
export function neverRan(stories) {
  const ran = new Set(stories.filter((s) => s.status === 'works' || s.status === 'broken').map((s) => `${s.feature} / ${s.story}`));
  return [...new Set(stories.map((s) => `${s.feature} / ${s.story}`))].filter((name) => !ran.has(name));
}

/** 1 when a story broke; 2 when no story worked or broke, since a run that proved nothing must not read as a pass. */
export function exitCode(stories) {
  if (stories.some((s) => s.status === 'broken')) return 1;
  return stories.some((s) => s.status === 'works') ? 0 : 2;
}
