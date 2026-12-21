#!/usr/bin/env node
// Runs use cases on a stack that is already up, at one layer or all, and writes one result per story for CI:
//   node run.mjs --uc <uc-224 | @sanity | @knowledge> --target <url | branch | staging | local> --layer <api|sdk|ui|all>
//               [--out result.json] [--report <folder>]
// It never starts a stack. Exits 0 when no story failed, 1 when one failed, 2 when it could not run at all.
import { spawnSync } from 'node:child_process';
import { writeFileSync, mkdirSync, rmSync, existsSync } from 'node:fs';
import { readFresh, exitCode } from './results.mjs';
import { classify } from './targets.mjs';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';

const here = fileURLToPath(new URL('.', import.meta.url));
const root = join(here, '../..');
const argv = process.argv.slice(2);
const flag = (name, dflt) => { const i = argv.indexOf(`--${name}`); return i >= 0 && argv[i + 1] ? argv[i + 1] : dflt; };
const stop = (msg) => { console.error(`uc: ${msg}`); process.exit(2); };

const uc = flag('uc', '@sanity');
const targetArg = flag('target', 'local');
const layers = flag('layer', 'api') === 'all' ? ['api', 'sdk', 'ui'] : [flag('layer', 'api')];
for (const l of layers) if (!['api', 'sdk', 'ui'].includes(l)) stop(`LAYER=${l}: one of api, sdk, ui, all (cli has no adapter yet)`);

// The stack to run on: a URL as given, local is :3016, staging is the deployed app, anything else names a branch
// whose preview must already be running.
function stagingUrl() {
  const app = spawnSync('bash', ['-c', '. deploy/fly/stg_env.sh >/dev/null && printf %s "$STG_APP"'], { cwd: root, encoding: 'utf8' });
  return app.status === 0 && app.stdout ? `https://${app.stdout}.fly.dev` : undefined;
}

function resolve(t) {
  if (/^https?:\/\//.test(t)) {
    const url = t.replace(/\/$/, '');
    const known = classify(url, { stagingUrl: stagingUrl(), hasUsersFile: (f) => existsSync(join(root, f)) });
    if (known.refuse) stop(known.refuse);
    return { url, ...known };
  }
  if (t === 'local') return { url: 'http://localhost:3016', kind: 'local' };
  if (t === 'staging') {
    const url = stagingUrl();
    if (!url) stop('TARGET=staging: deploy/fly/stg_env.sh names no staging app on this machine');
    return { url, kind: 'staging' };
  }
  const list = spawnSync('make', ['-s', '-C', root, 'wt-list'], { encoding: 'utf8' }).stdout ?? '';
  const row = list.split('\n').map((l) => l.split('\t')).find(([b]) => b === t);
  if (!row || !/^https?:/.test(row[1] ?? '')) {
    stop(`TARGET=${t}: no running preview of that branch. Start one with make wt BRANCH=${t} (or make review BRANCH=${t}), then run this again.`);
  }
  return { url: row[1].replace(/\/$/, ''), kind: 'local' };
}

const target = resolve(targetArg);
// An id is a tag on its feature (@uc-224); a tag is passed through.
const grep = uc.startsWith('@') ? uc : `@${uc}`;
const env = { ...process.env, UC_URL: target.url, UC_TARGET: target.kind, UC_USERS: target.usersFile ? join(root, target.usersFile) : '' };
if (spawnSync('pnpm', ['exec', 'bddgen'], { cwd: here, stdio: 'inherit', env }).status !== 0) stop('bddgen failed: a phrase has no step');

const stories = [];
for (const layer of layers) {
  const raw = join(here, `test-results/raw-${layer}.json`);
  mkdirSync(join(here, 'test-results'), { recursive: true });
  const report = join(flag('report', join(here, 'report')), layer);
  rmSync(raw, { force: true });
  const startedAt = Date.now();
  spawnSync('pnpm', ['exec', 'playwright', 'test', `--project=${layer}`, '--grep', grep], {
    cwd: here, stdio: 'inherit', env: { ...env, PLAYWRIGHT_JSON_OUTPUT_NAME: raw, UC_REPORT: report },
  });
  const json = readFresh(raw, startedAt);
  if (!json) stop(`no result from this run for ${layer}`);
  const walk = (suite, feature) => {
    for (const s of suite.suites ?? []) walk(s, feature ?? (suite.file ? s.title : undefined));
    for (const spec of suite.specs ?? []) {
      const res = spec.tests[0]?.results.at(-1) ?? {};
      const steps = (res.steps ?? []).filter((s) => /^(Given|When|Then|And|But) /.test(s.title));
      const broken = steps.findIndex((s) => s.error);
      const skip = spec.tests[0]?.annotations?.find((a) => a.type === 'skip')?.description;
      const status = res.status === 'skipped' ? (skip?.startsWith('not available') ? 'not available' : 'not run') : spec.ok ? 'works' : 'broken';
      const clean = (s) => s?.replace(/\u001b\[[0-9;]*m/g, '').split('\n')[0];
      stories.push({
        feature: feature ?? suite.title, story: spec.title, layer, url: target.url, status,
        ...(status === 'broken' ? { at: broken >= 0 ? `step ${broken + 1}: ${steps[broken].title}` : 'setup', failure: clean(res.errors?.[0]?.message) } : {}),
        ...(skip ? { why: skip } : {}),
      });
    }
  };
  for (const s of json.suites ?? []) walk(s);
}
const out = flag('out', join(here, 'result.json'));
writeFileSync(out, JSON.stringify({ uc, target: targetArg, url: target.url, layers, stories }, null, 2));
for (const s of stories) {
  const tail = s.status === 'broken' ? ` at ${s.at} - ${s.failure}` : s.why ? ` (${s.why})` : '';
  console.log(`${s.status.toUpperCase().padEnd(13)} ${s.layer.padEnd(3)} ${s.feature} / ${s.story}${tail}`);
}
const count = (st) => stories.filter((s) => s.status === st).length;
console.log(`uc: ${count('works')} work, ${count('broken')} broken, ${count('not available')} not available, ${count('not run')} not run`);
process.exit(exitCode(stories));
