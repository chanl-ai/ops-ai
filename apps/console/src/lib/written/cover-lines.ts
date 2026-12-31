/**
 * The fine lines on a cover without a picture, in the document's own colours. The downloaded files draw the same lines
 * (packages/ops_office cover_lines.py); a test on each side holds both to the same points.
 */
import { PLAIN, type Look } from './theme.ts';

const WIDE = 2550;
const HIGH = 2280;
const LINES = 30;
/** The one line in the accent. */
const ACCENT = 11;
const STEP = 50;

/** How far down line `n` runs at `x`, on a drawing 2550 by 2280. */
export function lineAt(n: number, x: number): number {
  const t = n / (LINES - 1);
  const q = x / WIDE;
  const swell = Math.sin(q * 5.1 + n * 0.21) * (52 + 40 * t) + Math.sin(q * 11.3 - n * 0.33) * 20 * (1 - t * 0.5) - q ** 2 * 560 * (1 - t);
  return HIGH * (0.62 + 0.46 * t ** 1.2) + swell;
}

const made = new Map<string, string>();

/** The lines as a CSS picture. Kept by colour, since a page asks for them again on every change. */
export function coverLines(look?: Pick<Look, 'colors'> | null): string {
  const { accent, onBrand } = { ...PLAIN.colors, ...look?.colors };
  const held = made.get(accent + onBrand);
  if (held) return held;
  const paths = Array.from({ length: LINES }, (_, n) => {
    const points = Array.from({ length: WIDE / STEP + 1 }, (_, i) => `${i * STEP} ${Math.round(lineAt(n, i * STEP))}`).join(' ');
    const share = 0.1 + 0.16 * (1 - Math.abs(n / (LINES - 1) - 0.45));
    return n === ACCENT ? `<path d='M${points}' stroke='#${accent}' stroke-width='3.5'/>` : `<path d='M${points}' stroke='#${onBrand}' stroke-opacity='${share.toFixed(2)}' stroke-width='2'/>`;
  });
  const svg = `<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 ${WIDE} ${HIGH}' preserveAspectRatio='xMidYMid slice' fill='none'>${paths.join('')}</svg>`;
  const url = `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
  made.set(accent + onBrand, url);
  return url;
}
