#!/usr/bin/env node
// The changelog the console shows under What's new and the roadmap under Coming next (roadmap.json), and the gate that keeps
// them current. While work is unreleased each change is a fragment, changelog/<topic>.json with its date inside, so parallel
// pull requests never touch one file; `make release-start` folds the fragments into changelog/releases/<version>.json
// (scripts/changelog-fold.mjs). Fragments are held to the caps below; folded release files are history and are not.
//
//   --entries                 every entry and roadmap item is written for a person using the console (make verify)
//   --commit <msgfile>        the commit-msg hook: a feat or fix that changes apps/ or services/ names its entry in a
//                             `Changelog: <topic>` trailer, and changelog/<topic>.json is staged
//   --shas <sha>...           the same rule over these commits, read against the changelog of the last one
//   --range <a>..<b>          the same over a range, merges skipped, against the changelog at <b> (repo.sh snapshot)
//   --repo <dir>              the repository to read (default: this one)
//   --self-test               the rules' own red and green cases, and the hook on a scratch repository
//
// Entries are written by people, never derived from commits: commit subjects are for reviewers and name internals.
import { execFileSync, spawnSync } from 'node:child_process';
import { chmodSync, cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const opt = (name) => {
  const i = args.indexOf(name);
  return i < 0 ? null : args[i + 1];
};
const repo = opt('--repo') ?? join(HERE, '..');
const git = (argv, cwd = repo) => execFileSync('git', argv, { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
const tryGit = (argv, cwd = repo) => {
  try {
    return git(argv, cwd);
  } catch {
    return null;
  }
};

// ---------------------------------------------------------------------------------------------------------------------
// Wording: what a person using the console reads. Refused are internals and narration, nothing else, so honest words
// ("10,000,000 rows", "used to sign in", "contact us") pass.

const TAGS = new Set(['new', 'improved', 'fix']);
// The console's release switches (apps/console/src/lib/api/index.ts releaseSwitches): an entry for a feature behind one
// names it, and What's new shows the entry only while it is on. A name the console does not read would hide the entry for
// good. Empty: a shipped feature has no switch, so an entry naming any switch is refused.
const SWITCHES = new Set([]);
const REFUSED = [
  [/(^|\s)(apps|services|packages|src|docs|scripts)\/\S*/i, 'names a file path'],
  [/\S+\/\S*\.[a-z]{1,5}\b/i, 'names a file path'],
  [/\b[\w-]+\.(tsx?|jsx?|mjs|py|json|md|sql|ya?ml|sh|css|toml)\b/i, 'names a file'],
  [/\b(?:c|uc)-\d+\b/i, 'names a tracker or use case id'],
  [/\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b/, 'names a commit hash'],
  [/\b(I|we|We|my|My|our|Our)\b/, 'speaks in the first person'],
  [/\b(turned out|it turns out|the bug where|previously|was broken|we found|I found|root cause)\b/i, 'narrates the debugging'],
];
// A fragment is read in a list of many: a short title and one or two short sentences. A fix is worth one only when a person
// using the console would notice it.
const MAX_TITLE_WORDS = 10;
const MAX_DESCRIPTION_WORDS = 25;
const words = (text) => text.trim().split(/\s+/).filter(Boolean).length;
const sentences = (text) => (text.trim().match(/[^.!?]+[.!?]+(\s|$)/g) ?? []).length;
const endsAsSentence = (text) => /[.!?]$/.test(text.trim());

function wordingProblems(texts) {
  const out = [];
  for (const [field, text] of texts) for (const [re, why] of REFUSED) if (re.test(text)) out.push(`${field} ${why}`);
  return out;
}

/** What is wrong with one changelog entry, as `rule` strings; empty when it is fine. */
export function entryProblems(entry) {
  const out = [];
  if (!/^\d{4}-\d{2}-\d{2}$/.test(entry?.date ?? '')) out.push('date is not YYYY-MM-DD');
  if (!TAGS.has(entry?.tag)) out.push('tag is not new, improved or fix');
  const title = String(entry?.title ?? '');
  const description = String(entry?.description ?? '');
  if (!title.trim() || title.length > 60) out.push('title is not 1 to 60 characters');
  const n = sentences(description);
  if (!endsAsSentence(description) || n < 1 || n > 2) out.push('description is not one or two sentences');
  if (words(title) > MAX_TITLE_WORDS) out.push(`title is over ${MAX_TITLE_WORDS} words`);
  if (words(description) > MAX_DESCRIPTION_WORDS) out.push(`description is over ${MAX_DESCRIPTION_WORDS} words`);
  if (entry?.audience !== undefined && entry.audience !== 'developer') out.push('audience is not developer (leave it out of a note for everyone)');
  if (entry?.cards !== undefined) out.push('cards is not a field: a commit names its entry in a Changelog: trailer');
  if (entry?.switch !== undefined && !SWITCHES.has(entry.switch)) out.push(`switch is not one the console reads: ${[...SWITCHES].join(', ')}`);
  return [...out, ...wordingProblems([['title', title], ['description', description]])];
}

/** What is wrong with one Coming next item. */
export function roadmapProblems(item) {
  const out = [];
  const title = String(item?.title ?? '');
  const line = String(item?.line ?? '');
  if (!title.trim() || title.length > 60) out.push('title is not 1 to 60 characters');
  if (!endsAsSentence(line) || sentences(line) !== 1) out.push('line is not one sentence');
  return [...out, ...wordingProblems([['title', title], ['line', line]])];
}

// ---------------------------------------------------------------------------------------------------------------------
// Reading the changelog from the working tree, the index (':') or a commit.

function readChangelog(ref) {
  const entries = [];
  if (ref === null) {
    const dir = join(repo, 'changelog');
    for (const f of existsSync(dir) ? readdirSync(dir).filter((x) => x.endsWith('.json')).sort() : []) entries.push([f, readFileSync(join(dir, f), 'utf8')]);
  } else {
    const listing = ref === ':' ? tryGit(['ls-files', '--', 'changelog/']) : tryGit(['ls-tree', '-r', '--name-only', ref, '--', 'changelog/']);
    // Fragments only: changelog/releases/ holds the folded history.
    for (const p of (listing ?? '').split('\n').filter((x) => x.endsWith('.json') && x.split('/').length === 2))
      entries.push([p.slice('changelog/'.length), git(['show', ref === ':' ? `:${p}` : `${ref}:${p}`])]);
  }
  return entries.map(([id, text]) => {
    try {
      return { id, entry: JSON.parse(text) };
    } catch {
      return { id, entry: null };
    }
  });
}

/** What is wrong with a folded release file: its shape only, the wording stays as it was written. */
export function releaseProblems(file, name) {
  const out = [];
  if (file?.version !== name) out.push('version is not the file name');
  if (!/^\d{4}-\d{2}-\d{2}$/.test(file?.date ?? '')) out.push('date is not YYYY-MM-DD');
  if (!Array.isArray(file?.entries)) return [...out, 'entries is not a list'];
  file.entries.forEach((e, i) => {
    if (!TAGS.has(e?.tag) || typeof e?.title !== 'string' || typeof e?.description !== 'string') out.push(`entry ${i + 1} needs a title, a description and a tag of new, improved or fix`);
  });
  return out;
}

/** Titles that appear in more than one release file, or in a fragment and a release: an entry is shipped once. */
export function repeatedTitles(releases, fragmentTitles = []) {
  const first = new Map();
  const out = [];
  for (const { name, titles } of releases) {
    for (const t of titles) {
      if (first.has(t) && first.get(t) !== name) out.push(`"${t}" is in releases ${first.get(t)} and ${name}`);
      else first.set(t, name);
    }
  }
  for (const t of fragmentTitles) if (first.has(t)) out.push(`fragment "${t}" is already in release ${first.get(t)}`);
  return out;
}

function readRoadmap() {
  const p = join(repo, 'roadmap.json');
  return existsSync(p) ? JSON.parse(readFileSync(p, 'utf8')) : [];
}

function checkEntries() {
  const bad = [];
  for (const { id, entry } of readChangelog(null)) {
    if (!entry) bad.push(`changelog/${id}: not valid JSON`);
    else for (const p of entryProblems(entry)) bad.push(`changelog/${id}: ${p}`);
    if (!/^[a-z0-9-]+\.json$/.test(id)) bad.push(`changelog/${id}: name is not <topic>.json in lower case`);
  }
  const releases = join(repo, 'changelog', 'releases');
  const shipped = [];
  for (const f of existsSync(releases) ? readdirSync(releases).filter((x) => x.endsWith('.json')).sort() : []) {
    let file = null;
    try {
      file = JSON.parse(readFileSync(join(releases, f), 'utf8'));
    } catch {
      bad.push(`changelog/releases/${f}: not valid JSON`);
      continue;
    }
    for (const p of releaseProblems(file, f.slice(0, -5))) bad.push(`changelog/releases/${f}: ${p}`);
    shipped.push({ name: f.slice(0, -5), titles: (file.entries ?? []).map((e) => e?.title) });
  }
  for (const p of repeatedTitles(shipped, readChangelog(null).map(({ entry }) => entry?.title).filter(Boolean))) bad.push(`changelog: ${p}`);
  readRoadmap().forEach((item, i) => roadmapProblems(item).forEach((p) => bad.push(`roadmap.json item ${i + 1}: ${p}`)));
  return bad;
}

// ---------------------------------------------------------------------------------------------------------------------
// The gate.

// A feat or a fix that changes apps/ or services/ owes an entry (CLAUDE.md, "Commits"). The range check also reads
// changelog-exempt.json for commits already made.
const NEEDS_ENTRY = /^(feat|fix)(\([^)]*\))?!?:/;
const USER_PATHS = /^(apps|services)\//;
// A commit names the entries it adds to or relies on: `Changelog: <topic>` for changelog/<topic>.json.
const CHANGELOG_TRAILER = /^Changelog:\s*([a-z0-9-]+)\s*$/gm;
const trailerIds = (message) => [...message.matchAll(CHANGELOG_TRAILER)].map((m) => m[1]);
const subjectOf = (message) => message.split('\n').find((l) => l.trim() && !l.startsWith('#')) ?? '';

/** The commit that began matching entries by the Changelog: trailer; commits before it are not gated. */
function gateStart() {
  const out = tryGit(['log', '--format=%H', '-S', 'CHANGELOG_TRAILER', '--', 'scripts/changelog-check.mjs']);
  return out?.trim().split('\n').filter(Boolean).at(-1) ?? null;
}
const topics = (ref) => new Set(readChangelog(ref).map(({ id }) => id.replace(/\.json$/, '')));

const howToAdd = (topic) =>
  `add changelog/${topic}.json with {"date","title" (10 words at most),"description" (one or two sentences, 25 words at most),"tag":"new|improved|fix"}, written for a person using the console, and stage it`;

function checkCommit(msgFile) {
  const message = readFileSync(msgFile, 'utf8');
  const gitDir = git(['rev-parse', '--git-dir']).trim();
  if (existsSync(join(repo, gitDir, 'MERGE_HEAD'))) return [];
  const subject = subjectOf(message);
  if (!NEEDS_ENTRY.test(subject)) return [];
  const staged = git(['diff', '--cached', '--name-only']).split('\n').filter(Boolean);
  if (!staged.some((p) => USER_PATHS.test(p))) return [];
  const ids = trailerIds(message);
  if (!ids.length) return ['a feat or fix that changes apps/ or services/ names its entry: add a Changelog: <topic> trailer'];
  const has = topics(':');
  const bad = [];
  for (const id of ids) if (!has.has(id)) bad.push(`changelog/${id}.json is not staged: ${howToAdd(id)}`);
  // Staged entries are checked as they will be published.
  for (const { id, entry } of readChangelog(':')) for (const p of entry ? entryProblems(entry) : ['not valid JSON']) bad.push(`changelog/${id}: ${p}`);
  return bad;
}

/** Commits that owe no entry because nothing they did reaches a person (changelog-exempt.json at `ref`): each row
 * names a commit by at least 7 characters of its sha and the reason, which a reviewer reads in the diff that adds it.
 * Rows without a reason are ignored. */
function readExempt(ref) {
  const text = tryGit(['show', `${ref}:changelog-exempt.json`]);
  if (!text) return [];
  try {
    const rows = JSON.parse(text);
    return Array.isArray(rows) ? rows.filter((r) => String(r?.commit ?? '').length >= 7 && String(r?.reason ?? '').trim()) : [];
  } catch {
    return [];
  }
}

/** The rule over commits already made, read against the changelog at `at`. */
function checkShas(shas, at) {
  const start = gateStart();
  const has = topics(at);
  // A commit with no trailer is covered by an entry that names it in `commits`: its message cannot change once made.
  const covered = readChangelog(at).flatMap(({ entry }) => (Array.isArray(entry?.commits) ? entry.commits : []));
  const exempt = readExempt(at).map((r) => String(r.commit));
  const bad = [];
  for (const sha of shas) {
    if (exempt.some((c) => sha.startsWith(c))) continue;
    // Commits made before the gate landed are not held to it.
    if (start && tryGit(['merge-base', '--is-ancestor', start, sha]) === null) continue;
    const parents = git(['rev-list', '--parents', '-n', '1', sha]).trim().split(' ').length - 1;
    if (parents > 1) continue;
    const message = git(['show', '-s', '--format=%B', sha]);
    if (!NEEDS_ENTRY.test(subjectOf(message))) continue;
    const paths = git(['diff-tree', '--no-commit-id', '--name-only', '-r', sha]).split('\n').filter(Boolean);
    if (!paths.some((p) => USER_PATHS.test(p))) continue;
    // A change a later commit undid (a git revert, or the files put back by hand) never reaches anyone: every app or
    // service file it touched reads at `at` as it did before it. A file changed again
    // since still counts, so its entry is still owed.
    if (tryGit(['diff', '--quiet', `${sha}^`, at, '--', ...paths.filter((p) => USER_PATHS.test(p))]) !== null) continue;
    const ids = trailerIds(message);
    if (!ids.length && !covered.some((c) => String(c).length >= 7 && sha.startsWith(String(c)))) bad.push(`${sha.slice(0, 8)} ${subjectOf(message)}: a feat or fix that changes apps/ or services/ names no Changelog: entry`);
    for (const id of ids) if (!has.has(id)) bad.push(`${sha.slice(0, 8)}: changelog/${id}.json does not exist; ${howToAdd(id)}`);
  }
  for (const { id, entry } of readChangelog(at)) for (const p of entry ? entryProblems(entry) : ['not valid JSON']) bad.push(`changelog/${id}: ${p}`);
  return [...new Set(bad)];
}

// ---------------------------------------------------------------------------------------------------------------------
// Self-test.

function selfTest() {
  const results = [];
  const expect = (name, ok) => results.push([name, ok]);
  const clean = { date: '2026-10-22', title: 'Pages wait for your team', description: 'A record in another team says so and offers a switch.', tag: 'fix' };
  expect('a clean entry passes', entryProblems(clean).length === 0);
  expect('an entry for developers passes', entryProblems({ ...clean, audience: 'developer' }).length === 0);
  expect('refused: an entry that still lists cards', entryProblems({ ...clean, cards: ['x-1'] }).length > 0);
  const red = {
    'a file path': { description: 'The page in apps/console/src/app/page.tsx loads faster.' },
    'a bare path with an extension': { description: 'The layout in case-page.tsx loads faster.' },
    // Joined so the public-view and leak scans do not read this fixture as a real tracker id.
    'a tracker id': { description: 'Built for ' + 'c' + '-505 so pages wait.' },
    'a commit hash': { description: 'Since 23cad692 pages wait for your team.' },
    'first person': { description: 'We made pages wait for your team.' },
    'debugging narration': { description: 'It turned out pages loaded too early.' },
    'a 61-character title': { title: 'x'.repeat(61) },
    'an 11-word title': { title: 'one two three four five six seven eight nine ten eleven' },
    'a 26-word description': { description: `${'word '.repeat(25)}more.` },
    'three sentences': { description: 'One. Two. Three.' },
    'no full stop': { description: 'Pages wait for your team' },
    'a switch the console does not know': { switch: 'NEXT_PUBLIC_OPS_UNKNOWN' },
    'an audience other than developer': { audience: 'developers' },
  };
  for (const [what, change] of Object.entries(red)) expect(`refused: ${what}`, entryProblems({ ...clean, ...change }).length > 0);
  const green = ['Imports 10,000,000 rows.', 'People who used to sign in with a password keep their access.', 'If it fails, contact us.', 'Search shows what it found.', 'A form can be used to start a case.'];
  for (const d of green) expect(`passes: "${d}"`, entryProblems({ ...clean, description: d }).length === 0);
  expect('a 25-word description passes', entryProblems({ ...clean, description: `${'word '.repeat(24)}more.` }).length === 0);
  expect('a folded release passes whatever its wording', releaseProblems({ version: '1.0.0', date: '2026-11-19', entries: [{ title: 'We fixed apps/x.ts', description: 'Long. '.repeat(40), tag: 'fix' }] }, '1.0.0').length === 0);
  expect('refused: a release file that is not named for its version', releaseProblems({ version: '1.0.1', date: '2026-11-19', entries: [] }, '1.0.0').length > 0);
  expect('refused: a title already in an earlier release', repeatedTitles([{ name: '1.2.0', titles: ['A'] }, { name: '1.3.0', titles: ['A'] }]).length > 0);
  expect('refused: a fragment whose title is already released', repeatedTitles([{ name: '1.2.0', titles: ['A'] }], ['A']).length > 0);
  expect('distinct titles pass', repeatedTitles([{ name: '1.2.0', titles: ['A'] }, { name: '1.3.0', titles: ['B'] }], ['C']).length === 0);
  expect('a roadmap item passes', roadmapProblems({ title: 'Cases from chat', line: 'Start a case from any conversation.' }).length === 0);
  expect('refused: a roadmap line with a path', roadmapProblems({ title: 'Cases', line: 'Edits in services/agents-service land.' }).length > 0);

  // The hook on a scratch repository refuses or passes.
  const dir = mkdtempSync(join(tmpdir(), 'changelog-gate-'));
  const sh = (cmd, env = {}) => spawnSync('sh', ['-c', cmd], { cwd: dir, encoding: 'utf8', env: { ...process.env, ...env } });
  try {
    sh('git init -q -b feat/thing && git config user.email t@example.test && git config user.name t');
    mkdirSync(join(dir, '.githooks'));
    mkdirSync(join(dir, 'scripts'));
    cpSync(join(HERE, 'changelog-check.mjs'), join(dir, 'scripts/changelog-check.mjs'));
    cpSync(join(HERE, 'install-hooks.sh'), join(dir, 'scripts/install-hooks.sh'));
    // The commit-msg hook also runs the message and QA fix checks (commit-message-check.mjs, qa-fix-check.mjs); without them every commit is refused.
    cpSync(join(HERE, 'commit-message-check.mjs'), join(dir, 'scripts/commit-message-check.mjs'));
    cpSync(join(HERE, 'qa-fix-check.mjs'), join(dir, 'scripts/qa-fix-check.mjs'));
    cpSync(join(HERE, '../.githooks/commit-msg'), join(dir, '.githooks/commit-msg'));
    writeFileSync(join(dir, '.githooks/pre-commit'), '#!/bin/sh\nexit 0\n');
    // Work committed before the gate lands is not held to it.
    mkdirSync(join(dir, 'apps'));
    writeFileSync(join(dir, 'apps/a.ts'), '1\n');
    sh('git add apps && git commit -q -m "feat(x): older work"');
    const older = sh('git rev-parse HEAD').stdout.trim();
    sh('sh scripts/install-hooks.sh');
    sh('git add .githooks scripts && git commit -q -m "chore: the changelog gate"');
    // A fix on apps/ also needs a Siblings trailer (commit-message-check), so each fix here carries one and is
    // refused or passed for its changelog alone.
    const commit = (subject, trailer = '') => {
      writeFileSync(join(dir, 'apps/a.ts'), `${Math.random()}\n`);
      sh('git add apps');
      const siblings = subject.startsWith('fix(') ? ' -m "Siblings: none, searched the self-test"' : '';
      return sh(`git commit -q -m "${subject}"${trailer ? ` -m "${trailer}"` : ''}${siblings}`).status === 0;
    };
    sh('git checkout -q -b plain');
    expect('refused: feat with no trailer at all', !commit('feat(x): a thing'));
    expect('passes: docs with no entry', commit('docs(x): a note'));
    expect('refused: fix on apps/ with no trailer', !commit('fix(x): a small fix'));
    expect('refused: a trailer naming an entry that is not staged', !commit('fix(x): more', 'Changelog: not-there'));
    mkdirSync(join(dir, 'changelog'));
    writeFileSync(join(dir, 'changelog/a-thing.json'), JSON.stringify(clean));
    sh('git add changelog');
    expect('passes: feat with its entry staged', commit('feat(x): a thing', 'Changelog: a-thing'));
    expect('passes: fix with its entry', commit('fix(x): a thing again', 'Changelog: a-thing'));
    writeFileSync(join(dir, 'changelog/b-thing.json'), JSON.stringify({ ...clean, description: 'We fixed it.' }));
    sh('git add changelog');
    expect('refused: feat whose staged entry is in the first person', !commit('feat(x): b thing', 'Changelog: b-thing'));
    // repo.sh's check over commits already made: one that skipped the hook is refused, one with its entry passes.
    sh('git reset -q -- changelog/b-thing.json && rm changelog/b-thing.json');
    writeFileSync(join(dir, 'apps/a.ts'), 'skipped\n');
    sh('git add apps && git commit -q --no-verify -m "feat(x): skipped the hook" -m "Changelog: c-thing"');
    const skipped = sh('git rev-parse HEAD').stdout.trim();
    const withEntry = sh('git log -1 --format=%H --grep="^Changelog: a-thing$"').stdout.trim();
    const shas = (...s) => spawnSync('node', [join(dir, 'scripts/changelog-check.mjs'), '--repo', dir, '--shas', ...s], { encoding: 'utf8' }).status;
    expect('repo.sh check refuses a commit that skipped the hook', shas(skipped) === 1);
    expect('repo.sh check passes a commit with its entry', shas(withEntry) === 0);
    expect('repo.sh check passes a commit made before the gate', shas(older) === 0);
    writeFileSync(join(dir, 'apps/a.ts'), 'unnamed\n');
    sh('git add apps && git commit -q --no-verify -m "feat(x): unnamed"');
    const unnamed = sh('git rev-parse HEAD').stdout.trim();
    expect('repo.sh check refuses a feat on apps/ with no trailer', shas(unnamed) === 1);
    writeFileSync(join(dir, 'changelog/unnamed.json'), JSON.stringify({ ...clean, commits: [unnamed.slice(0, 8)] }));
    sh('git add changelog && git commit -q --no-verify -m "chore: cover unnamed"');
    expect('repo.sh check passes such a feat once its sha is listed in commits', shas(unnamed, sh('git rev-parse HEAD').stdout.trim()) === 0);
    // A feat a later commit took back, file for file, owes no entry; one changed again afterwards still does.
    writeFileSync(join(dir, 'apps/mock.ts'), 'a mock\n');
    sh('git add apps && git commit -q --no-verify -m "feat(x): a mock page" -m "Changelog: mock"');
    const mock = sh('git rev-parse HEAD').stdout.trim();
    sh('git rm -q apps/mock.ts && git commit -q --no-verify -m "revert(x): drop the mock"');
    expect('repo.sh check passes a feat a later commit undid', shas(mock, sh('git rev-parse HEAD').stdout.trim()) === 0);
    writeFileSync(join(dir, 'apps/kept.ts'), 'first\n');
    sh('git add apps && git commit -q --no-verify -m "feat(x): kept" -m "Changelog: kept"');
    const kept = sh('git rev-parse HEAD').stdout.trim();
    writeFileSync(join(dir, 'apps/kept.ts'), 'second\n');
    sh('git add apps && git commit -q --no-verify -m "docs(x): touch kept"');
    expect('repo.sh check refuses a feat whose files moved on, not back', shas(kept, sh('git rev-parse HEAD').stdout.trim()) === 1);
    // A listed commit with a reason owes no entry; a row with no reason excuses nothing.
    writeFileSync(join(dir, 'changelog-exempt.json'), JSON.stringify([{ commit: kept.slice(0, 8) }]));
    sh('git add changelog-exempt.json && git commit -q --no-verify -m "chore: exempt without a reason"');
    expect('repo.sh check refuses a commit listed without a reason', shas(kept, sh('git rev-parse HEAD').stdout.trim()) === 1);
    writeFileSync(join(dir, 'changelog-exempt.json'), JSON.stringify([{ commit: kept.slice(0, 8), reason: 'a mock page, deleted' }]));
    sh('git add changelog-exempt.json && git commit -q --no-verify -m "chore: exempt with a reason"');
    expect('repo.sh check passes a commit listed with a reason', shas(kept, sh('git rev-parse HEAD').stdout.trim()) === 0);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
  for (const [name, ok] of results) console.log(`${ok ? 'PASS' : 'FAIL'} ${name}`);
  return results.every(([, ok]) => ok);
}

// ---------------------------------------------------------------------------------------------------------------------

const fail = (lines, what) => {
  if (!lines.length) return 0;
  console.error(`changelog: ${what}\n${lines.map((l) => `  ${l}`).join('\n')}`);
  return 1;
};
let code = 0;
if (args.includes('--self-test')) code = selfTest() ? 0 : 1;
else if (args.includes('--entries')) code = fail(checkEntries(), 'entries are written for a person using the console');
else if (opt('--commit')) code = fail(checkCommit(opt('--commit')), 'this commit needs a changelog entry');
else if (args.includes('--shas')) {
  const shas = args.slice(args.indexOf('--shas') + 1).filter((a) => !a.startsWith('--') && a !== opt('--repo'));
  code = fail(checkShas(shas, shas.at(-1)), 'these commits need changelog entries');
} else if (opt('--range')) {
  const [, b] = opt('--range').split('..');
  const shas = git(['rev-list', '--reverse', '--no-merges', opt('--range')]).split('\n').filter(Boolean);
  code = fail(checkShas(shas, b), 'this range needs changelog entries');
} else {
  console.error('usage: changelog-check.mjs --entries | --commit <msgfile> | --shas <sha>... | --range <a>..<b> | --self-test [--repo <dir>]');
  code = 2;
}
process.exit(code);
