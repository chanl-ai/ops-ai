import type { SourceInputField } from '../../lib/types/knowledge.ts';

/** Labels and hints for a website source's settings; any other input shows its own name and description. */
export const KNOWN: Record<string, { label: string; hint?: string; placeholder?: string }> = {
  start: { label: 'Start address', hint: 'A page, a list of pages, or a sitemap. A site’s sitemap is also found from robots.txt.', placeholder: 'e.g. https://help.example.com/sitemap.xml' },
  follow_links: { label: 'Follow links', hint: 'Same site only.' },
  depth: { label: 'Depth', hint: 'How many links deep to follow from the start. 3 when empty, at most 5.' },
  max_pages: { label: 'Max pages', hint: '1,000 when empty, at most 5,000.' },
  include: { label: 'Include', hint: 'Rules match the address of each page, starting with /.', placeholder: 'e.g. /claims/**' },
  exclude: { label: 'Exclude', hint: 'Exclude wins. Rules match where each page is kept, starting with /.', placeholder: 'e.g. /claims/archive/**' },
  rate: { label: 'Speed', hint: 'Pages per second for this site. robots.txt can only make it slower.' },
};
/** Inputs the website plugin still accepts and does nothing with: no page is loaded in a browser, so none is offered. */
export const NOT_OFFERED = new Set(['render']);
export const PATTERNS = new Set(['include', 'exclude']);
/** The crawler reads Depth only when it follows links, so the form shows it only then. */
export const unused = (name: string, inputs: Record<string, SourceInputField>, values: Record<string, unknown>) => name === 'depth' && 'follow_links' in inputs && !values.follow_links;

export const label = (name: string) => KNOWN[name]?.label ?? name.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());

/** Nothing entered: no value, or a list whose every row is still blank. */
export const isBlank = (v: unknown) => v === undefined || v === null || v === '' || (Array.isArray(v) && v.every((x) => !String(x).trim()));

/** The name a website source starts with: the host of its first start address, or nothing until one is entered. */
export function siteName(start: unknown): string {
  const first = String((Array.isArray(start) ? start[0] : start) ?? '').trim();
  return URL.canParse(first) ? new URL(first).hostname.replace(/^www\./, '') : '';
}

/** The sites a source's start addresses are on (`https://www.example.com`), without repeats, in name order. */
export function startSites(start: unknown): string[] {
  const all = (Array.isArray(start) ? start : [start]).map((s) => String(s ?? '').trim());
  return [...new Set(all.filter((s) => URL.canParse(s)).map((s) => new URL(s).origin))].sort();
}

/** A start address is a full https address; a rule pattern starts with `/`. Keyed by input name. */
export function valueErrors(inputs: Record<string, SourceInputField>, values: Record<string, unknown>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [name, field] of Object.entries(inputs)) {
    const v = values[name];
    if (isBlank(v)) {
      if (field.required !== false) out[name] = `Enter ${name === 'start' ? 'a ' : ''}${label(name).toLowerCase()}.`;
      continue;
    }
    if (name === 'start') {
      const list = Array.isArray(v) ? v.map(String) : [String(v)];
      if (list.filter((x) => x.trim()).some((x) => !/^https:\/\/[^\s/]+\.[^\s]+$/.test(x.trim())))
        out[name] = 'Enter a full address that starts with https://, such as https://help.example.com/sitemap.xml.';
    }
    if (PATTERNS.has(name) && Array.isArray(v) && v.some((x) => String(x).trim() && !String(x).trim().startsWith('/')))
      out[name] = 'A pattern starts with /, for example /claims/**.';
  }
  return out;
}

/**
 * The value an input starts with: what was saved, else the plugin's default, else empty for its type. A required list
 * that is typed in starts with one empty field; a picked list starts with nothing picked.
 */
export function initialValues(inputs: Record<string, SourceInputField>, saved: Record<string, unknown> = {}): Record<string, unknown> {
  const empty = (f: SourceInputField) => {
    if (f.type === 'array') return f.required !== false && !f.picker ? [''] : [];
    if (f.type === 'boolean') return false;
    return f.type === 'integer' || f.type === 'number' ? undefined : '';
  };
  return Object.fromEntries(Object.entries(inputs).map(([name, f]) => [name, saved[name] ?? f.default ?? empty(f)]));
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
/** A list input as it is saved: each row trimmed, and a row left blank dropped. */
const rows = (v: unknown) => (Array.isArray(v) ? v.map((x) => (typeof x === 'string' ? x.trim() : x)).filter((x) => x !== '') : v);

/**
 * The plugin source values a Settings save sends: only the inputs that differ from what is saved, with the blank rows
 * of a list (a cleared pattern) dropped first. Undefined when nothing differs, so a blank row alone saves nothing.
 */
export function changedValues(values: Record<string, unknown>, saved: Record<string, unknown>): Record<string, unknown> | undefined {
  const out = Object.fromEntries(
    Object.entries(values)
      .map(([k, v]) => [k, rows(v)] as const)
      .filter(([k, v]) => !same(v, rows(saved[k]))),
  );
  return Object.keys(out).length ? out : undefined;
}
