/**
 * Amounts of money as a person types them, read as the server reads a document's (packages/contracts
 * `ops_contracts/amounts.py`): every mark must be understood, and a text that can be read two ways gives no amount.
 * A scale counts only when the whole text has one of the plain forms in SHORT_FORMS.
 * packages/contracts/amount-cases.json holds both to the same lists and cases.
 */

/** What an amount written short is multiplied by, as a power of ten. */
export const SCALES: Record<string, number> = { k: 3, thousand: 3, m: 6, mm: 6, mn: 6, million: 6, b: 9, bn: 9, billion: 9 };
/** The words that name a currency: ISO 4217 codes, some no longer in use, and the names and marks documents print. */
export const CURRENCY_WORDS = new Set(
  `aed afn all amd ang aoa ars aud awg azn bam bbd bdt bgn bhd bif bmd bnd bob brl bsd btn bwp byn bzd cad cdf chf
   clp cny cop crc cuc cup cve czk djf dkk dop dzd egp ern etb eur fjd fkp gbp gel ghs gip gmd gnf gtq gyd hkd hnl
   hrk htg huf idr ils inr iqd irr isk jmd jod jpy kes kgs khr kmf kpw krw kwd kyd kzt lak lbp lkr lrd lsl lyd mad
   mdl mga mkd mmk mnt mop mru mur mvr mwk mxn myr mzn nad ngn nio nok npr nzd omr pab pen pgk php pkr pln pyg
   qar ron rsd rub rwf sar sbd scr sdg sek sgd shp sle sll sos srd ssp stn svc syp szl thb tjs tmt tnd top try ttd
   twd tzs uah ugx usd uyu uzs ves vnd vuv wst xaf xcd xcg xdr xof xpf xsu yer zar zmw zwg zwl dollar dollars euro
   euros pound pounds sterling yen rand rupee rupees peso pesos franc francs us rs kr ksh dhs zł`.split(/\s+/),
);
/** Marks that name a currency only in front of its amount: R 500, RM 500. */
export const BEFORE_WORDS = new Set(['r', 'rm']);
export const CURRENCY_SIGNS = '$€£¥₹₦₱₩₽₺฿₫₴₵₪₡₲₭₮₸₼₾₨৳៛';
/** Currencies counted in thousandths: "12,500 TND" may be twelve and a half dinars. */
export const THOUSANDTHS = new Set(['bhd', 'iqd', 'jod', 'kwd', 'lyd', 'omr', 'tnd']);
/** A country's letters beside the dollar sign: US$, C$, HK$. One that may be a scale ("5 M$") is not here. */
export const DOLLAR_COUNTRIES = new Set('a ar au bz c ca cl co ec fj hk j jm mx n na nt nz r rd s sg sr tt us'.split(' '));
/** Abbreviations whose dot is not a decimal point: "Rs. 500". */
const DOTTED = new Set(['rs', 'kr', 'dhs']);
/** Currencies counted in crore: "₹1,250.00 Cr" may be ten million times more. */
const CRORE = new Set(['rs', 'inr', 'rupee', 'rupees', '₹', '₨', 'bdt', '৳', 'pkr', 'npr', 'lkr', 'btn']);
/** Every way an amount is written short: the number, a space or none, and its scale; ¤ in front when the text names a currency. */
export const SHORT_FORMS = [
  String.raw`¤?(?:0|[1-9]\d{0,2})(?:[.,]\d\d?)? ?(?:thousand|million|billion|bn|Bn|BN)`,
  String.raw`¤?(?:0|[1-9]\d{0,2})(?:[.,]\d[1-9]?)? ?(?:mm|MM)`,
  String.raw`¤?(?:0|[1-9]\d{0,2})(?:[.,]\d)? ?(?:mn|Mn)`,
  String.raw`(?:0|[1-9]\d{0,2})[kKmMb]`,
  String.raw`(?:0|[1-9]\d{0,2})[.,]\d ?[kKmMbB]`,
  String.raw`(?:0|[1-9]\d{0,2})[.,]\d[1-9][mb]`,
  String.raw`¤(?:0|[1-9]\d{0,2})(?:[.,]\d)? ?[kKmMbB]`,
  String.raw`¤(?:0|[1-9]\d{0,2})[.,]\d[1-9][mMb]`,
];
const SHORT = new RegExp(`^(?:${SHORT_FORMS.join('|')})$`, 'u');
const MAX_TEXT = 100;
const MAX_NUMBER = 24;

/** The value of a decimal digit of any script: each script's ten stand in a row, so it is the place within them. */
function digit(c: string): string {
  const at = c.codePointAt(0) ?? 0;
  let first = at;
  while (/\p{Nd}/u.test(String.fromCodePoint(first - 1))) first -= 1;
  return String((at - first) % 10);
}

/** Letters and spaces that Python and the console do not match alike: a Turkish i, a byte order mark, control characters. */
const ODD = /[\u0130\u0131\ufeff\x1c-\x1f\x85]/;

/** Digits, marks and spaces printed in another script or width, as their plain ones. A CR beside digits of another
 *  script may be a crore, which "Cr" stands for. */
function plain(text: string): string {
  return text
    .replace(/[\uFF01-\uFF5E]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 0xfee0))
    .replace(/٫/g, '.')
    .replace(/٬/g, ',')
    .replace(/￡/g, '£')
    .replace(/￥/g, '¥')
    .replace(/\p{Zs}/gu, ' ')
    .replace(/CR/g, (cr, _at, now: string) => (/(?![0-9])\p{Nd}/u.test(now) ? 'Cr' : cr))
    .replace(/\p{Nd}/gu, digit);
}

const anyOf = (words: Iterable<string>) => [...words].sort((a, b) => b.length - a.length).join('|');
/** No letter before a word, and none after it. */
const [OPEN, SHUT] = [String.raw`(?<!\p{L})`, String.raw`(?!\p{L})`];
/** A currency: a dollar with a country beside it, a sign, a word; and in front of an amount R and RM too. */
const CURRENCY =
  `(?:${OPEN}(?:${anyOf(DOLLAR_COUNTRIES)})\\s?\\$|\\$\\s?(?:${anyOf(DOLLAR_COUNTRIES)})${SHUT}|[${CURRENCY_SIGNS}]` +
  `|${OPEN}(?:${anyOf(CURRENCY_WORDS)})${SHUT}|${OPEN}(?:${anyOf(DOTTED)})\\.)`;
const LEADING = `(?:(?:${CURRENCY}|${OPEN}(?:${anyOf(BEFORE_WORDS)})${SHUT})\\s*)*`;
/** A whole text: a minus at its start or at its number, currencies on either side, and one scale or CR. */
const TEXT = new RegExp(
  `^(?:([-+])\\s*)?(${LEADING})([-+]?)(${LEADING})(${OPEN}\\.\\d+|\\d[\\d.,]*(?: [.,]?\\d[\\d.,]*)*)` +
    `(?:(\\s*)(${anyOf([...Object.keys(SCALES), 'cr'])})${SHUT})?((?:\\s*${CURRENCY})*)[.,]?$`,
  'iu',
);
const MARK = new RegExp(`\\p{L}+|[${CURRENCY_SIGNS}]`, 'gu');
const CENTS = /[.,]\d\d$/;
/** A number as each country groups it, and which mark is its decimal point ('last': the only one it has). */
const GROUPED: [RegExp, '' | '.' | ',' | 'last'][] = [
  [/^\d+$/, ''],
  [/^[1-9]\d{0,2}(?: \d{3})+(?:[.,]\d{1,2})?$/, 'last'],
  [/^[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?$/, '.'],
  [/^[1-9]\d?(?:,\d{2})+,\d{3}(?:\.\d+)?$/, '.'],
  [/^[1-9]\d{0,2}(?:\.\d{3})+,\d+$/, ','],
  [/^[1-9]\d{0,2}(?:\.\d{3}){2,}$/, ''],
  [/^\d+,\d{1,2}$/, ','],
  // One dot before exactly three digits may group them, unless no group starts as this number does.
  [/^(?![1-9]\d{0,2}\.\d{3}$)\d*\.\d+$/, '.'],
];

/** The number a run of digits, dots, commas and spaces prints, as plain digits; null when it may be two or is none. */
function figure(number: string): string | null {
  const found = number.length > MAX_NUMBER ? undefined : GROUPED.find(([shape]) => shape.test(number));
  if (!found) return null;
  const point = found[1] === 'last' ? (number.includes(',') ? ',' : '.') : found[1];
  const at = point ? number.lastIndexOf(point) : -1;
  const whole = (at < 0 ? number : number.slice(0, at)).replace(/[ .,]/g, '');
  return `${whole || 0}.${at < 0 ? 0 : number.slice(at + 1)}`;
}

/** Plain digits times a power of ten, to the cent, half a cent up. The exponent moves the point, so 1.15m is exact. */
function cents(digits: string, power: number): number {
  const all = Number(`${digits}e${power + 2}`);
  return all < Number.MAX_SAFE_INTEGER ? Math.round(all) / 100 : Number(`${digits}e${power}`);
}

/** The amount a typed text is, or null when it holds anything else or can be read two ways. */
export function amountOf(raw: string): number | null {
  const text = plain(raw).trim();
  const found = text.length > MAX_TEXT || ODD.test(raw) ? null : TEXT.exec(text);
  if (!found || (found[1] && found[3])) return null;
  const around = `${found[2]} ${found[4]} ${found[8]}`.toLowerCase();
  const marks = around.match(MARK) ?? [];
  const number = found[5].replace(/[.,]+$/, '');
  const [gap, word] = [found[6], found[7] ?? ''];
  let power = 0;
  if (word === 'CR') {
    // A statement's credit on an amount with cents, not one grouped as crores are.
    if (marks.some((m) => CRORE.has(m)) || /,\d\d,/.test(number) || !CENTS.test(number)) return null;
  } else if (word) {
    const spelt = word.length > 2 ? word.toLowerCase() : word;
    if (!SHORT.test(`${marks.length ? '¤' : ''}${found[5]}${gap ? ' ' : ''}${spelt}`)) return null;
    power = SCALES[word.toLowerCase()];
  } else if (marks.some((m) => THOUSANDTHS.has(m)) && /^\d{1,3},\d{3}$/.test(number)) return null;
  const digits = figure(number);
  if (digits === null) return null;
  const amount = cents(digits, power);
  return found[1] === '-' || found[3] === '-' ? -amount : amount;
}
