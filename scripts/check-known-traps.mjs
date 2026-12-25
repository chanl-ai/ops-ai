#!/usr/bin/env node
// Keeps each folder guide's "## Known traps" section short and usable. Agents read it before the first edit in a
// folder; a long section stops being read, and a line that names a trap without its fix gives the reader nothing to do.
//
// Format of a section (it runs to the next heading or the end of the file):
//   - at most 12 non-blank lines (more is a warning that names the guide, not a failure);
//   - every line is one list item, `- <trigger> => <fix>`: the separator is the three characters ` => ` (a space, an
//     equals sign, a greater-than sign, a space), with text before and after it. Wrap nothing: one trap, one line.
// Exit 1 lists every miss; run from the repo root (`make checks`, name `known-traps`). `--self-test` plants a 13-line
// section and a line with no fix and fails unless the first warns and the second fails.
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';

export const MAX_LINES = 12;
const SEPARATOR = ' => ';

export function check(file, text) {
  const misses = [];
  const lines = text.split('\n');
  const start = lines.findIndex((l) => /^## Known traps\s*$/.test(l));
  if (start < 0) return misses;
  let end = lines.findIndex((l, i) => i > start && /^#{1,6}\s/.test(l));
  if (end < 0) end = lines.length;
  const body = lines.slice(start + 1, end).filter((l) => l.trim() !== '');
  if (body.length === 0) misses.push('Known traps is empty: delete the heading');
  for (const line of body) {
    if (!line.startsWith('- ')) { misses.push(`not a list item: ${line.slice(0, 60)}`); continue; }
    const at = line.indexOf(SEPARATOR);
    const trigger = at < 0 ? '' : line.slice(2, at).trim();
    const fix = at < 0 ? '' : line.slice(at + SEPARATOR.length).trim();
    if (!trigger || !fix) misses.push(`no fix part (write "<trigger>${SEPARATOR}<fix>"): ${line.slice(0, 60)}`);
  }
  return misses;
}

// A long section is a warning: a fix is never held back for the length of a list.
export function long(text) {
  const lines = text.split('\n');
  const start = lines.findIndex((l) => /^## Known traps\s*$/.test(l));
  if (start < 0) return 0;
  let end = lines.findIndex((l, i) => i > start && /^#{1,6}\s/.test(l));
  if (end < 0) end = lines.length;
  const n = lines.slice(start + 1, end).filter((l) => l.trim() !== '').length;
  return n > MAX_LINES ? n : 0;
}

function selfTest() {
  const trap = (n) => `- Trigger ${n} => fix ${n}`;
  const guide = (lines) => `# Guide\n\n## Known traps\n\n${lines.join('\n')}\n\n## Next\n\n- not counted\n`;
  const many = (n) => Array.from({ length: n }, (_, i) => trap(i));
  const cases = [
    ['twelve lines pass', guide(many(12)), 0],
    ['thirteen lines warn and pass', guide(many(13)), 0],
    ['a line with no fix fails', guide([trap(1), '- A trap with no fix part']), 1],
    ['an empty fix fails', guide(['- A trap => ']), 1],
    ['prose in the section fails', guide(['Some prose.']), 1],
    ['no section passes', '# Guide\n\n- anything\n', 0],
  ];
  const wrong = cases.filter(([, text, expect]) => (check('x', text).length > 0 ? 1 : 0) !== expect).map(([name]) => name);
  if (long(guide(many(13))) !== 13 || long(guide(many(12))) !== 0) wrong.push('only the 13-line section is warned');
  if (wrong.length) {
    console.error('check-known-traps self-test failed:', wrong);
    process.exit(1);
  }
  console.log(`check-known-traps self-test: ${cases.length} cases, the 13-line section warns, the line with no fix fails`);
}

if (process.argv.includes('--self-test')) selfTest();
else {
  const files = execFileSync('git', ['ls-files', '--cached', '--others', '--exclude-standard', '*CLAUDE.md'], { encoding: 'utf8' })
    .split('\n').filter((f) => f && existsSync(f));
  let n = 0;
  for (const f of files) {
    const text = readFileSync(f, 'utf8');
    for (const miss of check(f, text)) { console.error(`${f}: ${miss}`); n++; }
    if (long(text)) console.error(`WARNING ${f}: Known traps has ${long(text)} lines, aim for ${MAX_LINES}; merge two or drop one a check now covers`);
  }
  console.log(`check-known-traps: ${files.length} guides, ${n} misses`);
  process.exit(n ? 1 : 0);
}
