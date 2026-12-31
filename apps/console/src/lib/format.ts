/**
 * An amount with its ISO code after it ("12,400.00 CAD"): operations staff handle several currencies, and "$" alone does
 * not say which. With `null` (a server that knows no currency) the bare amount, never an invented code.
 */
export const money = (n: number, currency: string | null = 'CAD', decimals = 2) => {
  const figure = n.toLocaleString('en-CA', { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
  return currency === null ? figure : `${figure} ${currency}`;
};

export const pct = (n: number) => `${Math.round(n * 100)}%`;

export const count = (n: number) => n.toLocaleString('en-CA');

export function relativeTime(iso?: string | null, now: number = Date.now()) {
  if (!iso) return '—';
  const ms = new Date(iso).getTime() - now;
  // A time ahead (a grant's end, a deadline) reads "in 3h"; one behind reads "3h ago". Past a day either way, the date.
  const mins = Math.round(Math.abs(ms) / 60_000);
  const ahead = ms > 0;
  if (mins < 1) return ahead ? 'in a moment' : 'just now';
  if (mins < 60) return ahead ? `in ${mins}m` : `${mins}m ago`;
  const h = Math.round(mins / 60);
  if (h < 24) return ahead ? `in ${h}h` : `${h}h ago`;
  return new Date(iso).toLocaleDateString('en-CA', { month: 'short', day: 'numeric', ...(Math.abs(ms) > 300 * 86_400_000 ? { year: 'numeric' } : {}) });
}

/** How long ago in whole words, days and up: "2 days ago", "yesterday". Under a day it reads as `relativeTime`. */
export function daysAgo(iso: string, now: number = Date.now()) {
  const days = Math.floor((now - new Date(iso).getTime()) / 86_400_000);
  if (days < 1) return relativeTime(iso, now);
  return new Intl.RelativeTimeFormat('en', { numeric: 'auto' }).format(-days, 'day');
}

/** Up to two initials of a name, or of an email's part before the @: "Priya Shah" → "PS", "GitHub · Operations" → "GO". */
export const initials = (name: string) =>
  name
    .replace(/@.*/, '')
    .split(/[^\p{L}\p{N}]+/u)
    .filter(Boolean)
    .map((w) => w[0])
    .slice(0, 2)
    .join('')
    .toUpperCase();

/** A record id shortened for display: the prefix dropped, last six characters, e.g. `evr_9f3a21c7` → `#3a21c7`. */
export const shortId = (id: string) => `#${id.replace(/^[a-z]+[_-]/i, '').slice(-6)}`;

/** `3 agents`, `1 agent`. */
export const plural = (n: number, word: string, many = `${word}s`) => `${n.toLocaleString('en-CA')} ${n === 1 ? word : many}`;

/** Words in a sentence: `A`, `A and B`, `A, B and C`. `comma` puts one before the last of three or more: `A, B, or C`. */
export const listed = (words: string[], join: 'and' | 'or', { comma = false } = {}) =>
  words.length < 3 ? words.join(` ${join} `) : `${words.slice(0, -1).join(', ')}${comma ? ',' : ''} ${join} ${words.at(-1)}`;

export function dateTime(iso?: string) {
  if (!iso) return '—';
  return new Date(iso).toLocaleString('en-CA', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false });
}

export function shortDate(iso?: string) {
  if (!iso) return '—';
  return new Date(iso).toLocaleDateString('en-CA', { day: 'numeric', month: 'short', year: 'numeric' });
}

/** A calendar date ("2026-10-01") as "1 Oct 2026". Read at local noon so the day does not shift by time zone. */
export function dateOnly(ymd?: string | null) {
  if (!ymd) return '—';
  return /^\d{4}-\d{2}-\d{2}$/.test(ymd) ? shortDate(`${ymd}T12:00:00`) : shortDate(ymd);
}

/** A free-text extracted value, with calendar dates formatted. */
export const fieldValue = (v: string | null) => (v && /^\d{4}-\d{2}-\d{2}$/.test(v) ? dateOnly(v) : v);

export function bytes(n: number) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(1)} GB`;
}

/** Milliseconds as `412 ms` or `1.9 s`. */
export const ms = (n: number) => (n < 1000 ? `${Math.round(n)} ms` : `${(n / 1000).toFixed(1)} s`);

/** Seconds as `under 1 s`, `45 s`, `6 min 52 s` or `1 h 4 min`. */
export function duration(sec: number) {
  if (sec < 1) return 'under 1 s';
  if (sec < 60) return `${sec} s`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  if (m < 60) return s ? `${m} min ${s} s` : `${m} min`;
  return `${Math.floor(m / 60)} h ${m % 60} min`;
}

export function mimeLabel(mime: string) {
  if (mime === 'application/pdf') return 'PDF';
  if (mime.includes('wordprocessingml')) return 'DOCX';
  if (mime.includes('spreadsheetml')) return 'XLSX';
  if (mime.includes('presentationml')) return 'PPTX';
  if (mime === 'text/csv') return 'CSV';
  if (mime === 'text/markdown') return 'MD';
  if (mime === 'text/html') return 'HTML';
  if (mime === 'text/plain') return 'TXT';
  return mime.split('/').pop()?.toUpperCase() ?? mime;
}

/** A section title without a trailing "(n)": the count shows once, in the badge beside it. */
export function titleWithoutCount(title: string) {
  return title.replace(/\s*\(\d+\)\s*$/, '').trim();
}

/** A time as it reads on the wall of `tz` (a time zone name), falling back to the browser's own for a name it cannot read. */
export function dateTimeIn(iso: string, tz?: string) {
  const at = new Date(iso);
  const opts: Intl.DateTimeFormatOptions = { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false };
  try {
    return at.toLocaleString('en-CA', { ...opts, timeZone: tz || undefined });
  } catch {
    return at.toLocaleString('en-CA', opts);
  }
}

/** The browser's time zone, where a new schedule opens; UTC when the browser will not say. */
export const localTimeZone = () => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
};

/** A number as a chart's axis has room for it: 260k, 1.2M. */
const SHORT = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 2 });
export const shortNumber = (n: number) => SHORT.format(n).replace('K', 'k');
