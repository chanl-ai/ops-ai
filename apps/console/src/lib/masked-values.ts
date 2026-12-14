// What the services write in place of personal data a reader may not see (ops_pii.mask), and the words shown for it.
// The tokens stay as they are on the wire: the services read them to know a value was masked. People read words: a
// card field or a tool input that is wholly masked reads "Hidden", and one inside a sentence reads "(phone hidden)".
// The four dots after "card ending" are left; they already read as a hidden number.
const TOKENS: Record<string, string> = {
  '[email]': 'email',
  '[SSN]': 'SSN',
  '[card]': 'card number',
  '[phone]': 'phone',
  '[account]': 'account number',
  '[tax ID]': 'tax ID',
};
const INLINE = /\[(?:email|SSN|card|phone|account|tax ID)\]/g;

function shownText(text: string): string {
  // Own keys only: `in` also finds "constructor" and "toString" on the prototype.
  if (Object.hasOwn(TOKENS, text)) return 'Hidden';
  return text.includes('[') ? text.replace(INLINE, (t) => `(${TOKENS[t]} hidden)`) : text;
}

/** `value` as a person reads it: every masking token in its texts, at any depth, worded as hidden. */
export function shownMasked<T>(value: T): T {
  if (typeof value === 'string') return shownText(value) as T;
  if (Array.isArray(value)) return value.map(shownMasked) as T;
  if (value !== null && typeof value === 'object') {
    let changed = false;
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value)) {
      out[k] = shownMasked(v);
      changed ||= out[k] !== v;
    }
    // An object with nothing masked is returned as it is, so a memoised view keeps its identity.
    return (changed ? out : value) as T;
  }
  return value;
}
