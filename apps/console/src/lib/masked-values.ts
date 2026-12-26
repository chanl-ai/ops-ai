// What the services write in place of personal data a reader may not see (ops_pii.mask), and the words shown for it.
// The tokens stay as they are on the wire: the services read them to know a value was masked, so anything a person's
// click sends back (a button's reply, a form's values) keeps them and only what is drawn is worded. A card field or a
// tool input that is wholly masked reads "Hidden", and one inside a sentence reads "(phone hidden)".
// A test reads `PLACEHOLDERS` from packages/ops_pii and fails on a token with no word here.
export const MASK_WORDS: Record<string, string> = {
  '[email]': 'email',
  '[SSN]': 'SSN',
  '[card]': 'card number',
  '[phone]': 'phone',
  '[account]': 'account number',
  '[tax ID]': 'tax ID',
  // A value with nothing left to show: the digits after "card ending" or "last 4", which inside a sentence already
  // read as a hidden number and stay, or a whole text (a quote, an anchor), which alone reads "Hidden".
  '••••': 'value',
};
/**
 * A pattern for any of `tokens` written as they are. A token followed by "(" is the text of a markdown link
 * ([account](url)), which the reply wrote itself; wording it would turn the link into "(account number hidden)(url)".
 */
export function inlinePattern(tokens: readonly string[]): RegExp {
  return new RegExp(`(?:${tokens.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})(?!\\()`, 'g');
}
const INLINE = inlinePattern(Object.keys(MASK_WORDS).filter((t) => t.startsWith('[')));

export const HIDDEN = 'Hidden';

function shownText(text: string): string {
  // Own keys only: `in` also finds "constructor" and "toString" on the prototype.
  if (Object.hasOwn(MASK_WORDS, text)) return HIDDEN;
  return text.includes('[') ? text.replace(INLINE, (t) => `(${MASK_WORDS[t]} hidden)`) : text;
}

/** A form's own state: its prefilled values and fields are what a submit sends, so they stay as the service wrote them. */
const isForm = (o: object) => {
  const { kind, type } = o as { kind?: unknown; type?: unknown };
  return kind === 'form' || type === 'form';
};
const SENT_BY_A_FORM = new Set(['fields', 'values']);
/** A button's reply is sent as the person's next message. */
const SENT_BY_A_BUTTON = 'reply';

/** `value` as a person reads it: every masking token in its texts, at any depth, worded as hidden, except what a click sends. */
export function shownMasked<T>(value: T): T {
  if (typeof value === 'string') return shownText(value) as T;
  if (Array.isArray(value)) return value.map(shownMasked) as T;
  if (value !== null && typeof value === 'object') {
    const form = isForm(value);
    let changed = false;
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value)) {
      out[k] = k === SENT_BY_A_BUTTON || (form && SENT_BY_A_FORM.has(k)) ? v : shownMasked(v);
      changed ||= out[k] !== v;
    }
    // An object with nothing masked is returned as it is, so a memoised view keeps its identity.
    return (changed ? out : value) as T;
  }
  return value;
}

/** A form input's text: a value that is wholly a mask token draws empty with "Hidden" as its placeholder, and the form keeps the token. */
export function inputShown(raw: string): { value: string; placeholder?: string } {
  return Object.hasOwn(MASK_WORDS, raw) ? { value: '', placeholder: HIDDEN } : { value: raw };
}

/** A text drawn where a person reads it (a hover title, a label made from a masked value). */
export const shown = shownText;
