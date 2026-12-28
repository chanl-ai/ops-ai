#!/usr/bin/env node
// Keeps the trap notes of a folder in the TRAPS.md beside its guide (CLAUDE.md), short and usable. A guide holds what
// stays true; the notes change often. Agents read them before the first edit in a folder; a long list stops being read,
// and a line that names a trap without its fix gives the reader nothing to do.
//
// Format of a TRAPS.md: one title line (`# ...`), then the notes.
//   - at most 12 notes (more is a warning that names the file, not a failure);
//   - every line is one list item, `- <trigger> => <fix>`: the separator is the three characters ` => ` (a space, an
//     equals sign, a greater-than sign, a space), with text before and after it. Wrap nothing: one trap, one line.
// A guide (CLAUDE.md or AGENTS.md) holds no "Known traps" heading and no list item with a bare ` => `; an arrow in a
// sentence, in backticks or in a code block is no trap. The CLAUDE.md beside a TRAPS.md links it.
// Exit 1 lists every miss; run from the repo root (`make checks`, name `known-traps`). `--self-test` plants each fault
// and fails unless it is found.
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { basename, dirname, join } from 'node:path';

export const MAX_LINES = 12;
const SEPARATOR = ' => ';
const NOTES = 'TRAPS.md';
const GUIDES = ['CLAUDE.md', 'AGENTS.md'];
const ITEM = /^\s*([-*+]|\d+[.)])\s/;

// The lines under the title.
function notes(text) {
  const lines = text.split('\n').filter((l) => l.trim() !== '');
  return /^# /.test(lines[0] ?? '') ? lines.slice(1) : lines;
}

function checkNotes(text) {
  const misses = [];
  const body = notes(text);
  if (body.length === 0) misses.push('no trap in it: delete the file and the line that links it');
  for (const line of body) {
    if (!line.startsWith('- ')) { misses.push(`not a list item: ${line.slice(0, 60)}`); continue; }
    const at = line.indexOf(SEPARATOR);
    const trigger = at < 0 ? '' : line.slice(2, at).trim();
    const fix = at < 0 ? '' : line.slice(at + SEPARATOR.length).trim();
    if (!trigger || !fix) misses.push(`no fix part (write "<trigger>${SEPARATOR}<fix>"): ${line.slice(0, 60)}`);
  }
  return misses;
}

// A guide's lines with code blocks dropped, a wrapped list item joined to one line, and code in backticks blanked.
function prose(text) {
  const out = [];
  let fence = '';
  let item = false;
  for (const line of text.split('\n')) {
    const mark = /^\s*(?:(`{3,})[^`]*|(~{3,}).*)$/.exec(line);
    const kind = mark?.[1] ?? mark?.[2];
    if (kind && (!fence || fence === kind)) fence = fence ? '' : kind;
    else if (fence) continue;
    else if (item && /^\s+\S/.test(line) && !ITEM.test(line)) out[out.length - 1] += ` ${line.trim()}`;
    else {
      out.push(line);
      item = ITEM.test(line);
    }
  }
  return out.map((line) => line.replace(/`[^`]*`/g, '`code`'));
}

function checkGuide(text) {
  const misses = [];
  for (const line of prose(text)) {
    if (/^#{1,6}\s+known traps\b/i.test(line)) misses.push(`a trap section: move its notes to the ${NOTES} beside the guide`);
    if (ITEM.test(line) && /\S => \S/.test(line)) misses.push(`a trap line: move it to the ${NOTES} beside the guide, or put the arrow in backticks if it is no trap: ${line.trim().slice(0, 60)}`);
  }
  return misses;
}

const linksNotes = (guide) => prose(guide).some((line) => /\]\((\.\/)?TRAPS\.md\)/.test(line));

// `files` maps a path to its text: every guide and every TRAPS.md.
export function check(files) {
  const misses = [];
  for (const [file, text] of files) {
    const isNotes = basename(file) === NOTES;
    for (const miss of isNotes ? checkNotes(text) : checkGuide(text)) misses.push(`${file}: ${miss}`);
    if (!isNotes) continue;
    const guide = join(dirname(file), 'CLAUDE.md');
    if (!files.has(guide)) misses.push(`${file}: no ${guide} beside it, so nobody is sent to it`);
    else if (!linksNotes(files.get(guide))) misses.push(`${guide}: does not link its ${NOTES}: write [${NOTES}](${NOTES}) in it`);
  }
  return misses;
}

// A long list is a warning: a fix is never held back for the length of a list.
export const long = (text) => (notes(text).length > MAX_LINES ? notes(text).length : 0);

function selfTest() {
  const trap = (n) => `- Trigger ${n} => fix ${n}`;
  const many = (n) => Array.from({ length: n }, (_, i) => trap(i));
  const file = (lines) => `# Known traps: x\n\n${lines.join('\n')}\n`;
  const guide = '# Guide\n\nRead [TRAPS.md](TRAPS.md).\n';
  const folder = (traps, text = guide) => new Map([['x/CLAUDE.md', text], ['x/TRAPS.md', traps]]);
  const alone = (text) => new Map([['x/CLAUDE.md', text]]);
  const cases = [
    ['twelve notes pass', folder(file(many(12))), ''],
    ['thirteen notes warn and pass', folder(file(many(13))), ''],
    ['a line with no fix fails', folder(file([trap(1), '- A trap with no fix part'])), 'no fix part'],
    ['an empty fix fails', folder(file(['- A trap => '])), 'no fix part'],
    ['prose among the notes fails', folder(file([trap(1), 'Some prose.'])), 'not a list item'],
    ['a TRAPS.md with no note fails', folder('# Known traps: x\n'), 'no trap in it'],
    ['a guide without traps passes', alone('# Guide\n\n- anything\n'), ''],
    ['a trap section in a guide fails', folder(file([trap(1)]), `${guide}\n## Known traps\n`), 'a trap section'],
    ['a trap line in a guide fails', folder(file([trap(1)]), `${guide}\n## Gotchas\n\n${trap(2)}\n`), 'a trap line'],
    ['a trap line wrapped over two lines in a guide fails', folder(file([trap(1)]), `${guide}\n- A trigger\n  goes on => its fix\n`), 'a trap line'],
    ['an arrow in a sentence, in backticks or in a code block passes', alone('# Guide\n\nA leads to => B.\n\n- Write `(a) => b` or `sdk((a) =>\n  b)`.\n\n```\n- a => b\n```\n\n````md\n- a => b\n```\n- c => d\n````\n'), ''],
    ['a TRAPS.md its guide does not link fails', folder(file([trap(1)]), '# Guide\n\nSee `TRAPS.md` and [up](../TRAPS.md).\n'), 'does not link'],
    ['a TRAPS.md with no guide beside it fails', new Map([['x/TRAPS.md', file([trap(1)])]]), 'beside it'],
  ];
  const wrong = cases.filter(([, files, expect]) => {
    const found = check(files);
    return expect ? found.length !== 1 || !found[0].includes(expect) : found.length > 0;
  }).map(([name]) => name);
  if (long(file(many(13))) !== 13 || long(file(many(12))) !== 0) wrong.push('only the 13-line list is warned');
  if (wrong.length) {
    console.error('check-known-traps self-test failed:', wrong);
    process.exit(1);
  }
  console.log(`check-known-traps self-test: ${cases.length} cases, each planted fault is found and the 13-line list warns`);
}

if (process.argv.includes('--self-test')) selfTest();
else {
  const paths = execFileSync('git', ['ls-files', '--cached', '--others', '--exclude-standard', ...[NOTES, ...GUIDES].map((n) => `*${n}`)], { encoding: 'utf8' })
    .split('\n').filter((f) => [NOTES, ...GUIDES].includes(basename(f)) && existsSync(f));
  const files = new Map(paths.map((f) => [f, readFileSync(f, 'utf8')]));
  const misses = check(files);
  for (const miss of misses) console.error(miss);
  const lists = paths.filter((f) => basename(f) === NOTES);
  for (const f of lists) if (long(files.get(f))) console.error(`WARNING ${f}: ${long(files.get(f))} lines, aim for ${MAX_LINES}; merge two or drop one a check now covers`);
  console.log(`check-known-traps: ${files.size - lists.length} guides, ${lists.length} ${NOTES} files, ${misses.length} misses`);
  process.exit(misses.length ? 1 : 0);
}
