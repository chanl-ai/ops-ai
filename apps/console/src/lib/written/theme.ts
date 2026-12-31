/**
 * The look of a document: its own colours, fonts and size, not the console's. This is the one place a look becomes the
 * page's values; the sheet and a card carry them as variables, and the text, header, footer and charts read them there.
 * Hex without `#`, as a theme is stored.
 */
import type { WrittenRecord } from '../types/written.ts';

/** A look as a read answers it: whole, with the default wherever nothing was set. */
export type Look = NonNullable<WrittenRecord['theme']>;

/** The series colours of a document without a look, as the Word file has them. */
export const PLAIN_CHART = ['05893E', '009A9B', '796EDA', 'DA950B', 'E6443D'];

/** What a document without a look is drawn with. */
export const PLAIN = {
  headingFont: 'Cambria',
  textFont: 'Calibri',
  textSize: 11,
  colors: { brand: '143F33', accent: 'C98412', text: '1F2925', muted: '5D6963', line: 'D3DAD6', tint: 'F1F5F3', paper: 'FFFFFF', onBrand: 'FFFFFF' },
};

/** What stands in on a computer without the font: the faces of the same widths first. */
const STAND_IN: Record<string, string> = {
  Cambria: 'Caladea, Georgia, serif',
  Calibri: 'Carlito, sans-serif',
  Arial: '"Liberation Sans", Helvetica, sans-serif',
  Georgia: 'Gelasio, serif',
  'Times New Roman': '"Liberation Serif", Times, serif',
};

/** How tall each font makes a line, in its own size. A sheet's line heights follow it, as the Word file's do. */
const LINE: Record<string, number> = { Calibri: 1.2207, Cambria: 1.1724, Arial: 1.1499, Georgia: 1.1362, 'Times New Roman': 1.1499 };

/** The reading sizes of a screen too narrow for sheets. The smallest stays: the Word file never scales it. */
const TEXT_REM = { sm: 0.875, base: 1, lg: 1.125, xl: 1.25, '2xl': 1.5 };
/** More series than a chart is read with. */
const SERIES = 24;

/** A card's or a row's one touch of the document's look: its brand colour and what reads on it. The rest stays the console's. */
export const brandTile = (look?: { colors: { brand?: string; onBrand?: string } } | null): Record<'--doc-brand' | '--doc-onBrand', string> => ({
  '--doc-brand': `#${look?.colors.brand ?? PLAIN.colors.brand}`,
  '--doc-onBrand': `#${look?.colors.onBrand ?? PLAIN.colors.onBrand}`,
});

export function themeVars(look?: Look | null): Record<`--${string}`, string> {
  const { headingFont, textFont, textSize, colors } = look ?? PLAIN;
  const vars: Record<`--${string}`, string> = {};
  for (const [name, hex] of Object.entries({ ...PLAIN.colors, ...colors })) vars[`--doc-${name}`] = `#${hex}`;
  for (const [name, font] of [['heading', headingFont], ['text', textFont]] as const) vars[`--doc-${name}-font`] = `"${font}", ${STAND_IN[font] ?? 'sans-serif'}`;
  if (!look) return vars;
  // A look also takes over what is otherwise the console's: the quiet text and the chart's colours.
  vars['--muted-foreground'] = `#${colors.muted}`;
  // The Word file underlines a link in the colour of the text.
  vars['--doc-link'] = `#${colors.text}`;
  for (let i = 0; i < SERIES && look.chart.length; i++) vars[`--doc-chart-${i}`] = `#${look.chart[i % look.chart.length]}`;
  vars['--doc-text-line'] = `${(LINE[textFont] ?? LINE[PLAIN.textFont]) / LINE[PLAIN.textFont]}`;
  vars['--doc-heading-line'] = `${(LINE[headingFont] ?? LINE[PLAIN.headingFont]) / LINE[PLAIN.headingFont]}`;
  // Sizes scale from the size a document has anyway.
  if (textSize !== PLAIN.textSize) {
    vars['--doc-scale'] = `${textSize / PLAIN.textSize}`;
    for (const [name, rem] of Object.entries(TEXT_REM)) vars[`--text-${name}`] = `${(rem * textSize) / PLAIN.textSize}rem`;
  }
  return vars;
}
