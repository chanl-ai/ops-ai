#!/usr/bin/env node
// Enforces where documentation lives (CONTRIBUTING.md, "Where docs live"). Full docs live only under docs/, in a
// folder that maps to a part of the repo. Code folders carry a short README that points into docs/.
// Exit 1 lists every violation; run from the repo root. Files given as arguments are the only ones checked one by one
// (scripts/verify-staged.sh passes a commit's staged files); the index's entries are checked either way.
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, statSync } from 'node:fs';

// media holds the README's screenshots and clips (docs/usecases/lib/capture_demo.mjs writes them); diagrams holds the
// architecture diagrams' data files and their exported SVGs (apps/docs draws them).
const DOC_FOLDERS = ['background', 'architecture', 'design', 'console', 'services', 'packages', 'deploy', 'guide', 'plan', 'artifacts', 'usecases', 'media', 'diagrams', 'sdk', 'security', 'reference', 'contributing'];
// Use case scripts and their shared harness live beside the use case docs; only the docs follow the naming rules.
// Fixture plugins the use cases install (lib/plugins/<package>/) are Python packages with a plugin.yaml.
const USECASE_CODE = /^docs\/usecases\/(lib|lib\/plugins\/[a-z0-9_]+|[a-z0-9-]+\/scripts)\/[^/]+\.(py|mjs|yaml)$/;
// Mapped folders: docs/services/<x> needs services/<x>, docs/packages/<x> needs packages/<x>.
const MAPPED = ['services', 'packages'];
// SECURITY.md is the security policy GitHub and OpenSSF Scorecard look for at the root.
const ROOT_FILES = new Set(['README.md', 'CLAUDE.md', 'AGENTS.md', 'CONTRIBUTING.md', 'CHANGELOG.md', 'SECURITY.md']);
// TRAPS.md holds the trap notes a folder's CLAUDE.md links (scripts/check-known-traps.mjs).
const BRIEF_NAMES = new Set(['README.md', 'CLAUDE.md', 'AGENTS.md', 'TRAPS.md']);
// Agent working state, not documentation.
const IGNORED = /^(\.claude|\.cursor|shape|specs|evidence|triage|services\/[^/]+\/seed|scripts\/sample-team\/library\/|examples\/.+\/resources\/)/; // working records and demo data (a knowledge base's documents), not documentation
// Copilot's files, generated from docs/guide/skills/ by scripts/agent_skills.py; their source is the doc.
const GENERATED = /^\.github\/(prompts\/[^/]+\.prompt\.md|copilot-instructions\.md)$/;
const BRIEF_MAX_LINES = 40;

const DATED = /(^|\/)\d{4}-\d{2}-\d{2}[-_.]/;
// Topic names only: a number or sequence prefix (01-, ADR-0001-, E2-) fails; ids live in the title.
const KEBAB = /^[a-z][a-z0-9]*(-[a-z0-9]+)*\.(md|html|pdf|png|svg|gif|yaml|mp4|webm)$/;

// A sample must hand the client its credential: the SDKs read no OPS_* variable and no saved login unless the sample
// asks (`OpsAI.from_login()`, `OpsAI.fromLogin()`), so a bare `OpsAI()` raises MissingCredential and `profile` is not an
// option. The upgrade notes and the changelogs show the old forms on purpose. In TypeScript a custom `fetch` counts as a
// credential, because the constructor accepts it as one.
const SAMPLE_FILE = /^(docs\/.+\.(md|mdx|html)|examples\/.+\.(md|py|ts|mjs)|sdk\/(python|typescript)\/(README\.md|examples\/.+))$/;
const OLD_FORMS_ON_PURPOSE = /^(docs\/sdk\/(upgrading|changelog)\.md|(.+\/)?CHANGELOG\.md)$/;
const CREDENTIAL = /api_key|access_token|apiKey|accessToken|\bsession\b|\bfetch\b/;

// A use case page quarantined as a whole (config/quarantine.json, an id with no layer) is skipped by the sample check:
// it does not pass while it sits there, and its owner rewrites its samples when it leaves. $OPS_QUARANTINE_FILE points
// the check at another list, for its test.
const QUARANTINE_FILE = process.env.OPS_QUARANTINE_FILE || 'config/quarantine.json';
const QUARANTINED = new Set(
  existsSync(QUARANTINE_FILE)
    ? (JSON.parse(readFileSync(QUARANTINE_FILE, 'utf8')).entries ?? []).map((e) => String(e.id)).filter((id) => !id.includes(':'))
    : [],
);
const pageId = (text) => text.match(/^\|\s*Id\s*\|\s*`(uc-[a-z0-9-]+)`/m)?.[1];

function staleClientSamples(text) {
  if (QUARANTINED.has(pageId(text))) return [];
  const found = [];
  const lineOf = (index) => text.slice(0, index).split('\n').length;
  for (const m of text.matchAll(/(?<!\w)(?:Async)?OpsAI\(/g)) {
    let i = m.index + m[0].length;
    let depth = 1;
    while (i < text.length && depth > 0 && i - m.index < 2000) depth += { '(': 1, ')': -1 }[text[i++]] ?? 0;
    if (depth > 0) continue; // prose that opens a parenthesis and never closes it
    const args = text.slice(m.index + m[0].length, i - 1);
    if (/\bprofile\b/.test(args)) found.push(`line ${lineOf(m.index)}: OpsAI(profile) no longer exists; use OpsAI.from_login(name) or OpsAI.fromLogin(name)`);
    else if (!CREDENTIAL.test(args) && !/\.\.\.|\*\*/.test(args)) {
      found.push(`line ${lineOf(m.index)}: OpsAI(${args.trim().slice(0, 30)}) passes no credential; pass api_key= (apiKey) or use OpsAI.from_login() (OpsAI.fromLogin())`);
    }
  }
  // A comment on the constructor line that names an OPS_* variable says the SDK reads it, which it does not.
  for (const m of text.matchAll(/OpsAI[^\n]*(?:\s#|\s\/\/)\s[^\n]*\bOPS_[A-Z_]+/g)) {
    found.push(`line ${lineOf(m.index)}: the comment says the SDK reads an OPS_* variable; the SDKs read none, so read it in the sample and pass it`);
  }
  return found;
}

const named = process.argv.slice(2);
const files = (named.length ? named : execFileSync('git', ['ls-files', '--cached'], { encoding: 'utf8' }).split('\n'))
  .filter((f) => f && !IGNORED.test(f) && !GENERATED.test(f) && existsSync(f));

const problems = [];
const fail = (file, why) => problems.push(`${file}: ${why}`);

const docsIndex = existsSync('docs/README.md') ? readFileSync('docs/README.md', 'utf8') : '';

for (const file of files) {
  const name = file.split('/').pop();
  const isMd = name.endsWith('.md');

  if (DATED.test(file)) fail(file, 'date in the name; name the topic and keep history in git');

  if (SAMPLE_FILE.test(file) && !OLD_FORMS_ON_PURPOSE.test(file)) {
    for (const why of staleClientSamples(readFileSync(file, 'utf8'))) fail(file, why);
  }

  if (file.startsWith('docs/')) {
    const parts = file.split('/');
    if (parts.length > 2) {
      const top = parts[1];
      if (!DOC_FOLDERS.includes(top)) fail(file, `docs/${top}/ is not a mapped folder (${DOC_FOLDERS.join(', ')})`);
      if (MAPPED.includes(top) && parts.length > 3 && !statSafe(`${top}/${parts[2]}`)) {
        fail(file, `docs/${top}/${parts[2]}/ has no matching ${top}/${parts[2]}/ in the repo`);
      }
    }
    if (top(file) === 'artifacts' || USECASE_CODE.test(file)) continue;
    if (name !== 'README.md' && !KEBAB.test(name)) fail(file, 'file name is not a kebab-case topic (no number, date or sequence prefix)');
    if (isMd) {
      const head = readFileSync(file, 'utf8').split('\n').slice(0, 15).join('\n');
      if (!/^Status:/m.test(head)) fail(file, 'no "Status:" line near the top');
      // Reader page titles are short plain names; the detail belongs in the opening sentence.
      const h1 = /^# (.+)$/m.exec(head)?.[1] ?? '';
      if (top(file) === 'guide' && (h1.split(/\s+/).length > 6 || /[:,]/.test(h1))) {
        fail(file, `title "${h1}" is over 6 words or has a colon or comma; name the page in plain words and move the rest to the first sentence`);
      }
      // Section headings are plain labels named for the task or thing; sentences and questions read as drama.
      if (top(file) === 'guide') {
        let fenced = false;
        for (const line of readFileSync(file, 'utf8').split('\n')) {
          if (/^\s*(```|~~~)/.test(line)) fenced = !fenced;
          const h = !fenced && /^#{2,3} (.+?)\s*$/.exec(line)?.[1];
          if (h && (h.split(/\s+/).length > 6 || /[:?]/.test(h) || h.endsWith('.'))) {
            fail(file, `heading "${h}" is over 6 words or has a colon, question mark or trailing period; use a plain label for the task or thing`);
          }
        }
      }
      const rel = file.slice('docs/'.length);
      if (file !== 'docs/README.md' && !docsIndex.includes(rel)) fail(file, 'not listed in docs/README.md');
    }
    continue;
  }

  if (!isMd) continue;
  if (!file.includes('/')) {
    if (!ROOT_FILES.has(name)) fail(file, 'only README, CLAUDE, AGENTS, CONTRIBUTING, CHANGELOG and SECURITY live at the root; move it under docs/');
    continue;
  }
  if (!BRIEF_NAMES.has(name)) {
    fail(file, 'documentation outside docs/; move it to the matching docs/ folder and link to it from the README');
    continue;
  }
  if (name === 'README.md') {
    const text = readFileSync(file, 'utf8');
    const lines = text.split('\n').length;
    if (lines > BRIEF_MAX_LINES) fail(file, `${lines} lines; a folder README is a brief (max ${BRIEF_MAX_LINES}) that links to docs/`);
    if (!/docs\//.test(text)) fail(file, 'does not link to its fuller docs under docs/');
  }
}

// Every entry the index names must exist.
for (const m of docsIndex.matchAll(/`([a-z0-9/._-]+\.(?:md|html))`/g)) {
  const target = m[1].startsWith('docs/') ? m[1] : `docs/${m[1]}`;
  if (!existsSync(target) && !existsSync(m[1])) fail('docs/README.md', `lists ${m[1]}, which does not exist`);
}

function top(file) {
  return file.split('/')[1];
}
function statSafe(path) {
  try {
    return statSync(path).isDirectory();
  } catch {
    return false;
  }
}

if (problems.length) {
  console.error(`check-docs: ${problems.length} problem(s)\n` + problems.map((p) => `  ${p}`).join('\n'));
  process.exit(1);
}
console.log(`check-docs: ${files.filter((f) => f.endsWith('.md')).length} markdown files in place`);
