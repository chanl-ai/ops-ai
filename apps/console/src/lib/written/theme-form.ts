/** The rules of the "Theme" dialog: what it shows, what a save sends, and what Undo puts back. */
import type { ThemeChange } from '../types/written.ts';
import { PLAIN, PLAIN_CHART, type Look } from './theme.ts';

/** The fonts and sizes the service takes (`setTheme`). */
export const FONTS = ['Calibri', 'Cambria', 'Arial', 'Georgia', 'Times New Roman'];
export const SIZES = [9, 10, 11, 12];
export const CHART_MOST = 6;

/** What a person can set; the other colours of a look are worked out by the server. */
export interface ThemeForm {
  headingFont: string;
  textFont: string;
  textSize: number;
  brand: string;
  accent: string;
  text: string;
  chart: string[];
}

export function formOf(look: Look | null | undefined): ThemeForm {
  const { headingFont, textFont, textSize, colors } = look ?? PLAIN;
  return { headingFont, textFont, textSize, brand: colors.brand, accent: colors.accent, text: colors.text, chart: [...(look?.chart ?? PLAIN_CHART)] };
}

/** Six hex digits, with or without `#`, or nothing. */
export function hexOf(typed: string): string | null {
  const hex = typed.trim().replace(/^#/, '').toUpperCase();
  return /^[0-9A-F]{6}$/.test(hex) ? hex : null;
}

/** Under 4.5 to 1 against the white page. */
export function hardToRead(hex: string): boolean {
  const [r, g, b] = [0, 2, 4].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 1.05 / (0.2126 * r! + 0.7152 * g! + 0.0722 * b! + 0.05) < 4.5;
}

const COLOURS = ['brand', 'accent', 'text'] as const;

/** The settings that differ, and no others; `null` when none does. */
export function changeOf(before: ThemeForm, now: ThemeForm): ThemeChange | null {
  const change: ThemeChange = {};
  if (now.headingFont !== before.headingFont) change.headingFont = now.headingFont;
  if (now.textFont !== before.textFont) change.textFont = now.textFont;
  if (now.textSize !== before.textSize) change.textSize = now.textSize;
  const colors = COLOURS.filter((name) => now[name] !== before[name]);
  if (colors.length) change.colors = Object.fromEntries(colors.map((name) => [name, now[name]]));
  if (now.chart.join() !== before.chart.join()) change.chart = now.chart;
  return Object.keys(change).length ? change : null;
}

/** What takes back `sent` (`null`: the look was removed) from a document that held `before` (`null`: no look). */
export function undoOf(before: Look | null, sent: ThemeChange | null): ThemeChange | null {
  if (!before) return null;
  const was = formOf(before);
  const keys = sent ? Object.keys(sent) : ['headingFont', 'textFont', 'textSize', 'colors', 'chart'];
  const colours = sent ? Object.keys(sent.colors ?? {}) : [...COLOURS];
  const full = { headingFont: was.headingFont, textFont: was.textFont, textSize: was.textSize, colors: Object.fromEntries(colours.map((name) => [name, was[name as (typeof COLOURS)[number]]])), chart: was.chart };
  return Object.fromEntries(keys.map((key) => [key, full[key as keyof typeof full]]));
}

/**
 * Sends `back` over the newest revision where the document still looks as it was `saved`; a look changed since is left
 * alone, and nothing is sent.
 */
export async function undoTheme(
  calls: { read: () => Promise<{ revision: number; theme?: Look | null }>; write: (theme: ThemeChange | null, seen: number) => Promise<unknown> },
  { saved, back }: { saved: Look | null; back: ThemeChange | null },
): Promise<boolean> {
  const now = await calls.read();
  if (JSON.stringify(formOf(now.theme)) !== JSON.stringify(formOf(saved)) || !now.theme !== !saved) return false;
  await calls.write(back, now.revision);
  return true;
}

/** Why a look was not saved, in the dialog's words; `seen` where saving again keeps the person's choice. */
export function themeNotSaved(error: unknown): { why: string; seen?: number } {
  const { status, code, details } = error as { status?: number; code?: string; details?: { revision?: number } };
  if (code === 'stale_piece' && details?.revision !== undefined) return { why: 'Someone else changed the theme meanwhile. Save again to keep yours.', seen: details.revision };
  if (status === 422) return { why: 'That theme can’t be saved.' };
  if (status === 403 || status === 404) return { why: 'You can no longer edit this document.' };
  return { why: 'Couldn’t save. Check the connection and try again.' };
}
