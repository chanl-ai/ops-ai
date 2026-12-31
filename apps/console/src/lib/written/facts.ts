/**
 * What a `{name}` in a document's words reads as. A value is plain text; without one the fact's label, or its name,
 * stands in square brackets, as the Word file writes it. Stored words are never changed.
 */
export interface Facts {
  values: Record<string, string>;
  info: Record<string, { label?: string | null }>;
}

export const NO_FACTS: Facts = { values: {}, info: {} };

export const factsOf = (item: { fields?: Record<string, string> | null; fieldInfo?: Facts['info'] | null }): Facts => ({ values: item.fields ?? {}, info: item.fieldInfo ?? {} });

export function shownFact(name: string, { values, info }: Facts) {
  const label = (Object.hasOwn(info, name) && info[name].label) || name;
  const value = Object.hasOwn(values, name) ? values[name] : '';
  return value ? { text: value, label, missing: false } : { text: `[${label}]`, label, missing: true };
}

/** Names the document fills by itself, which the service refuses as a fact's. */
const OWN = new Set(['pageNumber', 'pageCount', 'date', 'title', 'version']);

const sameLabel = (a: string, b: string) => a.replace(/\s+/g, ' ').trim().toLowerCase() === b.replace(/\s+/g, ' ').trim().toLowerCase();

/**
 * The name a new fact gets from its label, so that nobody has to know the rule for names; or why there cannot be one.
 * `have` is every fact of the document, by name, with its label.
 */
export function newFact(label: string, have: Record<string, string>): { name: string } | { why: string } {
  const words = label.normalize('NFKD').replace(/\p{M}/gu, '').match(/[A-Za-z0-9]+/g) ?? [];
  let name = words.map((word, i) => (i ? word[0].toUpperCase() + word.slice(1).toLowerCase() : word.toLowerCase())).join('');
  if (/^[0-9]/.test(name)) name = `fact${name}`;
  name = name.slice(0, 40);
  if (OWN.has(name)) return { why: `“${label}” is filled by the document itself. Use another label.` };
  if (Object.hasOwn(have, name) || Object.values(have).some((one) => sameLabel(one, label))) return { why: 'This document already has that fact. Choose it below.' };
  // A label in letters a name cannot hold.
  for (let n = 1; !name; n++) if (!Object.hasOwn(have, `fact${n}`)) name = `fact${n}`;
  return { name };
}

/** A backslash and the character after it stay as typed: the service reads a header's words the same way. */
const NAMED = /\\.|\{([a-z][A-Za-z0-9_]{0,39})\}/gs;

export interface FactPiece {
  text: string;
  fact?: string;
  missing?: true;
}

/** A header's or footer's words with each fact filled, in pieces so that each can be marked. */
export function factPieces(text: string, facts: Facts): FactPiece[] {
  const out: FactPiece[] = [];
  let after = 0;
  for (const found of text.matchAll(NAMED)) {
    const name = found[1];
    if (!name) continue;
    const { text: shown, missing } = shownFact(name, facts);
    out.push({ text: text.slice(after, found.index) }, { text: shown, fact: name, ...(missing ? { missing: true as const } : {}) });
    after = found.index + found[0].length;
  }
  out.push({ text: text.slice(after) });
  return out.filter((piece) => piece.text);
}
