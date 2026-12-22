#!/usr/bin/env node
// Holds the pages in the reader tabs (Docs, Deploy and operate, Security, Reference: the tabs SITE marks `public`) to the
// user-page rules in docs/guide/skills/ops-docs-write.md and ops-docs-review.md: they state behaviour, not where the
// code lives, and read as plain prose. In code spans and code blocks it counts repository paths, file:line references,
// local ports and make targets; in prose it counts those too, and a service name, a process phrase ("checked against",
// "tested end to end", "Decided 20xx"), a filler word, an "X is a Y, not a Z" inversion; it counts a Status line that has
// words after it and a Title Case heading. Local ports also count in links.
//
// public-pages-allowlist.json lists the pages that broke a rule when the rule arrived, with their counts. The list may
// only shrink: the check fails when a page has more offences than listed, an unlisted page has any, or a listed page is
// clean or no longer in a reader tab. `--shrink` lowers the counts to what the pages hold now; it never raises one.
// `--seed` raises them to what the pages hold now, once, in the change that adds a rule, so a backlog the rule finds is
// listed instead of failing the build; the rise shows in that change's diff of the file, and nothing else reads it.
// `--report` prints the offences per rule over every reader page and fails nothing; `--list` prints the reader pages.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { remark } from 'remark';
import remarkGfm from 'remark-gfm';
import { visit } from 'unist-util-visit';

import { publicPages } from '../src/lib/nav.mjs';
import { repoIndex } from '../src/lib/repo.mjs';

const ALLOWLIST = path.join(path.dirname(fileURLToPath(import.meta.url)), 'public-pages-allowlist.json');

const TOP_DIRS = 'services|packages|apps|scripts|sdk|deploy|make|docs|examples|plugins|builtin-plugins|config|changelog|\\.github';
const RULES = [
  { kind: 'repository path', re: new RegExp(`(?<![\\w./-])(?:\\./)?(?:${TOP_DIRS})/[\\w.-]`, 'g') },
  { kind: 'file:line', re: /[\w-]\.(?:py|pyi|ts|tsx|js|mjs|cjs|md|ya?ml|json|sql|sh|toml|css|html):\d+/g },
  { kind: 'local port', re: /(?:localhost|127\.0\.0\.1|0\.0\.0\.0):\d+/g },
  { kind: 'make target', re: /(?:^|[\s;&|(`$])make\s+(?:-C\s+\S+\s+)?[a-z][\w-]*/gm },
];

// Prose and Status lines: the writing rules in CONTRIBUTING.md ("Writing rules"), docs/guide/skills/ops-docs-write.md and
// ops-docs-review.md. A reader page names no service, says nothing about how the docs were made, and keeps one wording.
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const SERVICES = (() => {
  try {
    return fs.readdirSync(path.join(ROOT, 'services')).filter((n) => n.endsWith('-service'));
  } catch {
    return [];
  }
})();
const SERVICE_NAME = new RegExp(`(?<![\\w-])(?:${SERVICES.join('|') || '(?!)'})(?![\\w-])`, 'g');
const PROCESS_PHRASE = /checked against|tested end to end|\bDecided 20\d\d/gi;
const FILLER = /(?<![\w-])(?:simply|just|easy|obviously|of course)(?![\w-])/gi;
const INVERSION = /\b(?:is|are)\s+(?:a|an)\s+[^.!?;|\n]{1,80}?,\s*not\s+(?:a|an|the)\b/gi;
// In plain text only a hyphenated target is counted: `make sure` is English, and every Makefile target here has a hyphen
// or sits in a code span, which RULES counts.
const PROSE_MAKE = /(?:^|[\s(])make\s+[a-z]+-[a-z][\w-]*/g;
const STATUS_OK = /^Status: (?:current|draft for review|superseded by [^.]+)\.$/;
const PRODUCT_WORDS = new Set(['Ops']);

const plain = (node) => (node.value ?? '') + (node.children ?? []).map(plain).join('');
const textOnly = (node) => (node.type === 'text' ? node.value : (node.children ?? []).map(textOnly).join(''));

/** Whether a heading is Title Case: two or more words after the first start with a capital and a lower-case letter. */
function titleCase(heading) {
  const words = textOnly(heading).trim().split(/\s+/).slice(1);
  return words.filter((w) => /^[A-Z][a-z]/.test(w) && !PRODUCT_WORDS.has(w)).length >= 2;
}

/** Offences in one page's markdown, as { kind: count }. */
export function offencesOfText(text) {
  const tree = remark().use(remarkGfm).parse(text);
  const found = {};
  const count = (kind, value, re) => {
    const n = value.match(re)?.length ?? 0;
    if (n) found[kind] = (found[kind] ?? 0) + n;
  };
  const scan = (value, kinds) => {
    for (const { kind, re } of RULES) if (kinds.includes(kind)) count(kind, value, re);
  };
  const all = RULES.map((r) => r.kind);
  visit(tree, ['inlineCode', 'code'], (node) => {
    if (node.type === 'code' && node.lang === 'mermaid') return;
    scan(node.value, all);
    count('process phrase', node.value, PROCESS_PHRASE);
    count('service name', node.value, SERVICE_NAME);
  });
  visit(tree, 'link', (node) => scan(node.url, ['local port']));
  visit(tree, 'text', (node) => {
    scan(node.value, ['local port', 'repository path', 'file:line']);
    count('make target', node.value, PROSE_MAKE);
    count('process phrase', node.value, PROCESS_PHRASE);
    count('service name', node.value, SERVICE_NAME);
    count('filler word', node.value, FILLER);
    count('inversion', node.value, INVERSION);
  });
  visit(tree, 'paragraph', (node) => {
    const line = plain(node).trim();
    if (line.startsWith('Status:') && !STATUS_OK.test(line)) found['status line'] = (found['status line'] ?? 0) + 1;
  });
  visit(tree, 'heading', (node) => {
    if (titleCase(node)) found['title case heading'] = (found['title case heading'] ?? 0) + 1;
  });
  return found;
}

/** Offences on one page (path relative to docs/), as { kind: count }. */
export function offences(page) {
  return offencesOfText(fs.readFileSync(path.join(repoIndex().root, 'docs', page), 'utf8'));
}

const total = (o) => Object.values(o).reduce((a, b) => a + b, 0);

function main() {
  const idx = repoIndex();
  const pages = publicPages(Object.keys(idx.pages).map((p) => p.slice('docs/'.length))).sort();
  const allow = JSON.parse(fs.readFileSync(ALLOWLIST, 'utf8'));
  const counts = Object.fromEntries(pages.map((p) => [p, offences(p)]));

  // The reader pages, one repository path per line: scripts/check_docs_impact.py reads which pages a commit may not edit.
  if (process.argv.includes('--list')) {
    for (const p of pages) console.log(`docs/${p}`);
    return;
  }

  if (process.argv.includes('--report')) {
    const byRule = {};
    for (const o of Object.values(counts)) {
      for (const [kind, n] of Object.entries(o)) {
        byRule[kind] ??= { hits: 0, pages: 0 };
        byRule[kind].hits += n;
        byRule[kind].pages += 1;
      }
    }
    console.log(`check-public-pages: ${pages.length} reader pages`);
    for (const [kind, v] of Object.entries(byRule).sort()) console.log(`  ${kind}: ${v.hits} hits on ${v.pages} pages`);
    return;
  }

  if (process.argv.includes('--seed')) {
    const next = { ...allow };
    for (const page of pages) if (total(counts[page]) > (allow[page] ?? 0)) next[page] = total(counts[page]);
    fs.writeFileSync(ALLOWLIST, `${JSON.stringify(Object.fromEntries(Object.entries(next).sort()), null, 2)}\n`);
    console.log(`check-public-pages: allowlist now ${Object.keys(next).length} pages`);
    return;
  }

  if (process.argv.includes('--shrink')) {
    const next = {};
    for (const [page, listed] of Object.entries(allow)) {
      const now = counts[page] ? total(counts[page]) : 0;
      if (now) next[page] = Math.min(listed, now);
    }
    fs.writeFileSync(ALLOWLIST, `${JSON.stringify(next, null, 2)}\n`);
    console.log(`check-public-pages: allowlist now ${Object.keys(next).length} pages`);
  }

  const errors = [];
  const describe = (o) => Object.entries(o).map(([k, n]) => `${n} ${k}`).join(', ');
  for (const page of pages) {
    const n = total(counts[page]);
    const listed = allow[page] ?? 0;
    if (n > listed) {
      errors.push(`docs/${page}: ${describe(counts[page])} (allowed ${listed}); state the behaviour and the public surface instead`);
    }
  }
  for (const [page, listed] of Object.entries(allow)) {
    if (!pages.includes(page)) errors.push(`docs/${page}: listed in the allowlist but not in a user tab; remove it from the list`);
    else if (total(counts[page]) === 0) errors.push(`docs/${page}: clean now; remove it from the allowlist`);
    else if (total(counts[page]) < listed) console.log(`check-public-pages: docs/${page} has ${total(counts[page])}, listed ${listed}; run with --shrink`);
  }
  if (errors.length) {
    console.error(`check-public-pages: ${errors.length} problem(s), see apps/docs/scripts/check-public-pages.mjs\n  ${errors.join('\n  ')}`);
    process.exit(1);
  }
  const listed = Object.keys(allow);
  console.log(
    `check-public-pages: ${pages.length} user pages; ${listed.length} on the allowlist with ${listed.reduce((a, p) => a + allow[p], 0)} offences left`,
  );
}

if (process.argv[1] === fileURLToPath(import.meta.url)) main();
