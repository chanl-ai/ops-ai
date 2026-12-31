/** The rules of the team's brand page: what it shows, what a save sends, and what a refusal marks. */
import type { Brand, BrandSave, Zone } from '../types/written.ts';
import { hexOf } from './theme-form.ts';

const emptyZone = (): Zone => ({ left: [], center: [], right: [] });
const isEmpty = (z: Zone) => !z.left.length && !z.center.length && !z.right.length;

export type BrandForm = Pick<Brand, 'name' | 'chart' | 'headingFont' | 'textFont' | 'textSize' | 'logoFileId' | 'logoOnBrandFileId'> & { brand: string; accent: string; text: string; header: Zone; footer: Zone };

/** The page's state: what the form was filled from, what is typed, and a colleague's save that got in first. */
export interface HeldBrand {
  from: Brand;
  form: BrandForm;
  theirs: Brand | null;
}

function formOf(b: Brand): BrandForm {
  const { name, colors, chart, headingFont, textFont, textSize, logoFileId, logoOnBrandFileId } = b;
  return { name, ...colors, chart: [...chart], headingFont, textFont, textSize, logoFileId, logoOnBrandFileId, header: b.header ?? emptyZone(), footer: b.footer ?? emptyZone() };
}

export const heldOf = (brand: Brand): HeldBrand => ({ from: brand, form: formOf(brand), theirs: null });
export const edited = (held: HeldBrand, part: Partial<BrandForm>): HeldBrand => ({ ...held, form: { ...held.form, ...part } });
export const isChanged = (held: HeldBrand) => JSON.stringify(held.form) !== JSON.stringify(formOf(held.from));

/** A later read refills a page left alone. What is being typed keeps its base, so a save of it is checked against that. */
export const arrived = (held: HeldBrand, brand: Brand): HeldBrand => (brand.version !== held.from.version && !held.theirs && !isChanged(held) ? heldOf(brand) : held);

/** The save was refused as stale: `theirs` is the brand as it is now. */
export const refused = (held: HeldBrand, theirs: Brand): HeldBrand => ({ ...held, theirs });

/**
 * What a save sends, or null when nothing may be: no right, a colour not six digits, or a colleague's save not yet
 * answered. Only `overTheirs` takes their version as the base.
 */
export function sendOf({ from, form, theirs }: HeldBrand, { overTheirs = false } = {}): BrandSave | null {
  if (!from.can.edit || (theirs && !overTheirs)) return null;
  const { brand, accent, text, chart, header, footer, ...rest } = form;
  const colours = [brand, accent, text, ...chart].map(hexOf);
  if (colours.some((c) => c === null)) return null;
  const [b, a, t, ...series] = colours as string[];
  return {
    ...rest,
    baseVersion: theirs ? theirs.version : from.version,
    colors: { brand: b!, accent: a!, text: t! },
    chart: series,
    header: isEmpty(header) ? null : header,
    footer: isEmpty(footer) ? null : footer,
  };
}

/** The form's fields by the names a refusal may give them. */
const FIELDS: Record<string, keyof BrandForm> = { 'colors.brand': 'brand', 'colors.accent': 'accent', 'colors.text': 'text', logoFileId: 'logoFileId', logoOnBrandFileId: 'logoOnBrandFileId', headingFont: 'headingFont', textFont: 'textFont', textSize: 'textSize', header: 'header', footer: 'footer', chart: 'chart' };

export function brandNotSaved(error: unknown): { why?: string; field?: keyof BrandForm; conflict?: true } {
  const { status, code, details } = error as { status?: number; code?: string; details?: { field?: string } };
  if (code === 'stale_revision') return { conflict: true };
  if (status === 422) {
    const field = details?.field ? FIELDS[details.field] : undefined;
    const why = code === 'bad_picture' ? (field ? 'This file is not a picture we can use. Choose a PNG or JPEG.' : 'A logo file is not a picture we can use. Choose a PNG or JPEG.') : field ? 'This value can’t be used.' : 'Something in the brand can’t be saved.';
    return field ? { field, why } : { why };
  }
  if (status === 403) return { why: 'Your role can’t change the team’s brand.' };
  return { why: 'Couldn’t save. Check the connection and try again.' };
}
