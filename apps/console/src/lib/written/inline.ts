/**
 * Bold, italic, links and `{name}` fields as a stored string holds them, and as the editor holds them. Everything else
 * in a string is plain text: HTML shows as its characters, and an address that is not http, https or mailto stays as it
 * was written. `\{` is a typed brace, never the start of a field. The service's reader runs the same cases
 * (packages/contracts/field-cases.json).
 *
 * `writeInline(readInline(s)) === s` for every string with no field: one this reader could not write back the same is
 * shown as plain text with its characters as they are. A string with a field is always read as the service reads it,
 * and may be written back with fewer escapes; the saver compares both sides read this way, so it never looks changed.
 */
import type { JSONContent } from '@tiptap/core';

interface Run {
  text: string;
  bold?: string;
  italic?: string;
  href?: string;
  /** The run is one field, and `text` is it as written: `{name}`. */
  field?: string;
}

const ESCAPED = /[\\*_[\]{}]/;
const FIELD = /^\{([a-z][A-Za-z0-9_]{0,39})\}/;
const fieldAt = (s: string, i: number) => (s[i] === '{' ? FIELD.exec(s.slice(i, i + 42)) : null);
/** A link's address, an escape, or a brace that starts no field. */
const BARE = /\]\((?:[^\s()]|\([^\s()]*\))+\)|\\[^]|\{(?![a-z][A-Za-z0-9_]{0,39}\})/g;
/** The string as `write` would have it: it escapes every typed `{`, and a `}` never needs it. */
const canonical = (s: string) => s.replace(BARE, (m) => (m === '{' ? '\\{' : m === '\\}' ? '}' : m));
const WORD = /[\p{L}\p{N}]/u;
const LINK_END = /^\]\(((?:[^\s()]|\([^\s()]*\))+)\)/;

/** An address a link may open, with the characters that would end it in the stored text encoded; undefined otherwise. */
export function linkAddress(raw: string): string | undefined {
  const href = raw.trim();
  if (!/^(https?:\/\/[^\s/]|mailto:[^\s])/i.test(href) || /[\u0000-\u001f\u007f]/.test(href)) return undefined;
  return href.replace(/\s/g, '%20').replace(/\(/g, '%28').replace(/\)/g, '%29');
}
const opens = (href: string) => /^(https?:\/\/[^\s/]|mailto:[^\s])/i.test(href);

/** Where the emphasis opened by `mark` just before `from` closes, or -1. */
function closing(s: string, from: number, mark: string): number {
  const c = mark[0];
  const other = 3 - mark.length;
  // Whether the other emphasis is open inside this one: it closes first when both end together.
  let inner = false;
  for (let i = from; i < s.length; i++) {
    if (s[i] === '\\') {
      i++;
      continue;
    }
    // A name's `_` closes nothing.
    const field = fieldAt(s, i);
    if (field) {
      i += field[0].length - 1;
      continue;
    }
    if (s[i] !== c) continue;
    let run = 1;
    while (s[i + run] === c) run++;
    const at = i + (inner ? other : 0);
    if ((inner || run !== other) && run >= at - i + mark.length && i > from && !/\s/.test(s[i - 1]) && (c !== '_' || !WORD.test(s[at + mark.length] ?? ''))) return at;
    if (run === other) inner = !inner;
    i += run - 1;
  }
  return -1;
}

/** Where the `]` of a link opened just before `from` is, or -1. */
function bracket(s: string, from: number): number {
  for (let i = from; i < s.length; i++) {
    if (s[i] === '\\') i++;
    else if (s[i] === '[') return -1;
    else if (s[i] === ']') return i;
  }
  return -1;
}

function rich(s: string, on: Omit<Run, 'text'> = {}): Run[] {
  const out: Run[] = [];
  let plain = '';
  const flush = () => {
    if (plain) out.push({ ...on, text: plain });
    plain = '';
  };
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === '\\' && ESCAPED.test(s[i + 1] ?? '')) {
      plain += s[++i];
      continue;
    }
    const field = fieldAt(s, i);
    if (field) {
      flush();
      out.push({ ...on, text: field[0], field: field[1] });
      i += field[0].length - 1;
      continue;
    }
    if (c === '[' && !on.href) {
      const end = bracket(s, i + 1);
      const link = end > i + 1 ? LINK_END.exec(s.slice(end)) : null;
      if (link && opens(link[1])) {
        flush();
        out.push(...rich(s.slice(i + 1, end), { ...on, href: link[1] }));
        i = end + link[0].length - 1;
        continue;
      }
    }
    if (c === '*' || c === '_') {
      const mark = s[i + 1] === c && !on.bold ? c + c : !on.italic ? c : '';
      const starts = mark && !/\s/.test(s[i + mark.length] ?? ' ') && (c !== '_' || !WORD.test(s[i - 1] ?? ''));
      const end = starts ? closing(s, i + mark.length, mark) : -1;
      if (end > 0) {
        flush();
        out.push(...rich(s.slice(i + mark.length, end), { ...on, [mark.length === 2 ? 'bold' : 'italic']: mark }));
        i = end + mark.length - 1;
        continue;
      }
    }
    plain += c;
  }
  flush();
  return out;
}

function join(runs: Run[]): Run[] {
  const out: Run[] = [];
  for (const r of runs) {
    const last = out[out.length - 1];
    if (last && !last.field && !r.field && !!last.bold === !!r.bold && !!last.italic === !!r.italic && last.href === r.href) last.text += r.text;
    else out.push({ ...r });
  }
  return out;
}

/** Runs with equal marks joined, and spaces at the edge of an emphasis moved out of it: Markdown cannot hold them in. */
function tidy(runs: Run[]): Run[] {
  const parts = join(runs)
    .flatMap((r) => (r.text.trim() ? /^(\s*)([^]*?)(\s*)$/.exec(r.text)!.slice(1) : [r.text]).map((text): Run => ({ ...r, text })))
    .filter((r) => r.text);
  return join(
    parts.map((r, i) => {
      if (r.text.trim()) return r;
      const keeps = (key: 'bold' | 'italic') => [parts[i - 1], parts[i + 1]].every((n) => n?.[key] && n.text.trim() && n.href === r.href);
      return { ...r, bold: keeps('bold') ? r.bold : undefined, italic: keeps('italic') ? r.italic : undefined };
    }),
  );
}

const looks = (runs: Run[]) => JSON.stringify(tidy(runs).map((r) => [r.text, !!r.bold, !!r.italic, r.href ?? '', r.field ?? '']));

type MarkKey = 'href' | 'bold' | 'italic';
function render(runs: Run[], { escape, italic, inner }: { escape: boolean; italic?: string; inner: 'bold' | 'italic' }): string {
  const order: MarkKey[] = inner === 'italic' ? ['href', 'bold', 'italic'] : ['href', 'italic', 'bold'];
  const open: { key: MarkKey; value: string }[] = [];
  let out = '';
  const close = () => {
    const m = open.pop()!;
    out += m.key === 'href' ? `](${m.value})` : m.value;
  };
  for (const r of [...runs, { text: '' }] as Run[]) {
    const want = order.filter((k) => r[k]).map((key) => ({ key, value: key === 'italic' && italic ? italic : r[key]! }));
    let same = 0;
    while (same < open.length && open[same].key === want[same]?.key && (open[same].key !== 'href' || open[same].value === want[same].value)) same++;
    while (open.length > same) close();
    for (const m of want.slice(same)) {
      out += m.key === 'href' ? '[' : m.value;
      open.push(m);
    }
    // A typed `{` is stored escaped, so it is never read as a field.
    out += r.field ? r.text : (escape ? r.text.replace(/[\\*_[\]]/g, '\\$&') : r.text).replace(/\{/g, '\\{');
  }
  return out;
}

/** The first way of writing the runs that reads back as `want`, or null when none does. */
function written(runs: Run[], want: string, marked: boolean): string | null {
  for (const escape of [false, true])
    for (const inner of ['italic', 'bold'] as const)
      for (const italic of [undefined, '_', '*']) {
        const made = render(runs, { escape, italic, inner });
        const back = rich(made);
        // `canonical` too, as `read` checks it: `\\{` shows the same but would be taken for a brace still to escape.
        if (looks(back) === want && canonical(made) === made) return made;
        // Text this reader shows as it is written needs no escape.
        if (!escape && !marked && write(back) !== canonical(made)) return made;
      }
  return null;
}

/** The runs with the spaces each one starts with left bare. */
const apart = (runs: Run[]): Run[] =>
  runs.flatMap((r) => {
    const [, lead, rest] = /^(\s*)([^]*)$/.exec(r.text)!;
    return lead && !r.field ? [{ ...r, text: lead, bold: undefined, italic: undefined }, { ...r, text: rest }] : [r];
  });

function write(given: Run[]): string {
  const runs = tidy(given);
  const want = looks(runs);
  const marked = runs.some((r) => r.bold || r.italic || r.href || r.field || r.text.includes('{'));
  const made = written(runs, want, marked);
  if (made !== null) return made;
  // A space between two formatted words loses its own marks, which no reader can see.
  const spaced = runs.some((r) => !r.text.trim() && (r.bold || r.italic));
  if (spaced) return write(runs.map((r) => (r.text.trim() ? r : { ...r, bold: undefined, italic: undefined })));
  // So does a space where one emphasis runs on past the end of the other, which closes and opens the first again.
  const bare = apart(runs);
  const cut = written(bare, looks(bare), marked);
  if (cut !== null) return cut;
  // No way holds these marks. An emphasis is given up, never the words: a string that reads back as other characters
  // would put `*` and `\` into what the person wrote.
  for (const key of ['italic', 'bold'] as const) {
    if (runs.some((r) => r[key])) return write(runs.map((r) => ({ ...r, [key]: undefined })));
  }
  return render(runs, { escape: true, inner: 'italic' });
}

function read(stored: string): Run[] {
  if (!stored) return [];
  const runs = rich(stored);
  // One with a field is never shown as typed: the screen would show `{name}` where the Word file prints the value.
  return runs.some((r) => r.field) || write(runs) === canonical(stored) ? runs : [{ text: stored }];
}

export const isFieldName = (name: string): boolean => FIELD.test(`{${name}}`);

export interface ShownRun {
  text: string;
  bold?: true;
  italic?: true;
  link?: string;
  field?: string;
  /** The document has no value for the field, so `text` is it as written. */
  missing?: true;
}

/** A stored string as it is shown, each field with its value. A value is plain text: no mark or field in it is read. */
export function fieldRuns(text: string, fields: Record<string, string> = {}): ShownRun[] {
  return read(text).map((r) => {
    const value = r.field === undefined ? undefined : fields[r.field];
    return {
      text: value ?? r.text,
      ...(r.bold ? { bold: true } : {}),
      ...(r.italic ? { italic: true } : {}),
      ...(r.href ? { link: r.href } : {}),
      ...(r.field ? { field: r.field, ...(value === undefined ? { missing: true } : {}) } : {}),
    };
  });
}

/** A stored string as the editor's inline content; a line break in it is a line break on the page. */
export function readInline(text: string): JSONContent[] {
  return read(text).flatMap((r) => {
    const marks = [
      ...(r.href ? [{ type: 'link', attrs: { href: r.href } }] : []),
      ...(r.bold ? [{ type: 'bold', attrs: { written: r.bold } }] : []),
      ...(r.italic ? [{ type: 'italic', attrs: { written: r.italic } }] : []),
    ];
    if (r.field) return [{ type: 'field', attrs: { name: r.field }, ...(marks.length ? { marks } : {}) }];
    return r.text.split('\n').flatMap((line, i): JSONContent[] => [
      ...(i ? [{ type: 'hardBreak', ...(marks.length ? { marks } : {}) }] : []),
      ...(line ? [{ type: 'text', text: line, ...(marks.length ? { marks } : {}) }] : []),
    ]);
  });
}

/** Each character that is no space, with its marks. */
const seen = (content: JSONContent[]) =>
  JSON.stringify(
    content.flatMap((n) => {
      const marks = (n.marks ?? []).map((m) => `${m.type}${m.type === 'link' ? m.attrs?.href : ''}`).sort();
      const text = n.type === 'field' ? `{${n.attrs?.name}}` : n.type === 'hardBreak' ? '' : (n.text ?? '');
      // A field is told from the same characters typed or shown as they are.
      return [...text.replace(/\s/g, '')].map((c) => [c, ...marks, ...(n.type === 'field' ? ['field'] : [])]);
    }),
  );

/**
 * The lines of a list item or a table cell as the one string to store. Written line by line, unless the string would then
 * read back as something else: marks typed on two lines can pair up across them.
 */
export function writeLines(lines: (JSONContent[] | undefined)[]): string {
  const alone = lines.map(writeInline).join('\n');
  const whole = lines.flatMap((line, i): JSONContent[] => [...(i ? [{ type: 'hardBreak' }] : []), ...(line ?? [])]);
  return seen(readInline(alone)) === seen(whole) ? alone : writeInline(whole);
}

/** The editor's inline content as the string to store. */
export function writeInline(content: JSONContent[] | undefined): string {
  return write(
    (content ?? []).map((n) => {
      const mark = (type: string) => n.marks?.find((m) => m.type === type);
      const href = mark('link')?.attrs?.href as string | undefined;
      const field = n.type === 'field' ? (n.attrs?.name as string) : undefined;
      return {
        ...(field ? { field } : {}),
        text: field ? `{${field}}` : n.type === 'hardBreak' ? '\n' : (n.text ?? ''),
        ...(mark('bold') ? { bold: (mark('bold')!.attrs?.written as string | null) ?? '**' } : {}),
        ...(mark('italic') ? { italic: (mark('italic')!.attrs?.written as string | null) ?? '*' } : {}),
        ...(href && linkAddress(href) ? { href: LINK_END.exec(`](${href})`)?.[1] === href ? href : linkAddress(href) } : {}),
      };
    }),
  );
}
