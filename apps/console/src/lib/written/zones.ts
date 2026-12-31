/** Paper and the header and footer drawn on it. Free of React so `node --test` can load it. */
import type { Line, PageZones, Zone, ZoneField, WrittenRecord } from '../types/written.ts';

type PageSettings = WrittenRecord['page'];

export const ZONE_NAMES = ['header', 'footer', 'firstHeader', 'firstFooter'] as const;
export type ZoneName = (typeof ZONE_NAMES)[number];
export const THIRDS = ['left', 'center', 'right'] as const;
export const ZONE_LINES = 3;

export const FIELD_NAMES: Record<ZoneField, string> = { pageNumber: 'Page number', pageCount: 'Page count', date: 'Date last edited', title: 'Title', version: 'Version' };

/** The date a header or footer shows: the day of the last save where the reader is, written as the paper's country does. */
export const savedDay = (at: string | null | undefined, size: string, timeZone?: string) => (at ? new Date(at).toLocaleDateString(size === 'A4' ? 'en-GB' : 'en-US', { day: 'numeric', month: 'long', year: 'numeric', timeZone }) : '');

/** CSS pixels, at the 96 an inch that a sheet is drawn at. */
export const px = (mm: number) => Math.round((mm * 96) / 25.4);

const PAPER: Record<string, [number, number]> = { A4: [210, 297], Letter: [215.9, 279.4], Legal: [215.9, 355.6] };

export interface Paper {
  width: number;
  height: number;
  top: number;
  right: number;
  bottom: number;
  left: number;
  /** The first page's own margins, where its header or footer differs. */
  first?: { top: number; bottom: number };
}

export function paperOf({ size, orientation, margins }: Pick<PageSettings, 'size' | 'orientation' | 'margins'>): Paper {
  const [short, long] = PAPER[size] ?? PAPER.A4;
  const [w, h] = orientation === 'landscape' ? [long, short] : [short, long];
  return { width: px(w), height: px(h), top: px(margins.top), right: px(margins.right), bottom: px(margins.bottom), left: px(margins.left) };
}

export const emptyZone = (): Zone => ({ left: [], center: [], right: [] });

/** The least left between a header or footer and the edge of the paper: printers cannot print closer. */
export const FROM_PAPER = px(5);
/** The least left between a header or footer and the text. */
export const FROM_TEXT = 12;
/** The height in pixels of each header and footer as drawn; 0 for one that says nothing. */
export type ZoneHeights = Record<ZoneName, number>;

/** The top and bottom margin of one page, the first counted from 0. */
export const marginsOf = (paper: Pick<Paper, 'top' | 'bottom' | 'first'>, page: number): Pick<Paper, 'top' | 'bottom'> => (page === 0 && paper.first) || paper;

/**
 * The paper with margins its headers and footers fit in: one too tall for its margin moves the text, as in Word. One for
 * the first page alone moves only that page.
 */
export function roomFor(paper: Paper, heights: ZoneHeights, differentFirstPage: boolean): Paper {
  const tall = (margin: number, height: number) => (height ? Math.max(margin, FROM_PAPER + height + FROM_TEXT) : margin);
  const usual = { top: tall(paper.top, heights.header), bottom: tall(paper.bottom, heights.footer) };
  return { ...paper, ...usual, ...(differentFirstPage ? { first: { top: tall(paper.top, heights.firstHeader), bottom: tall(paper.bottom, heights.firstFooter) } } : {}) };
}

/** The stored page's header and footer, ready to draw: a first page's zone that was never set is empty. */
export function zonesOf({ header, footer, firstHeader, firstFooter, differentFirstPage }: PageSettings): PageZones {
  return { header, footer, firstHeader: firstHeader ?? emptyZone(), firstFooter: firstFooter ?? emptyZone(), differentFirstPage };
}

export const isEmptyZone = (zone: Zone) => THIRDS.every((third) => !zone[third].some((line) => line.some((run) => run.kind !== 'text' || run.text)));

const plain = (zone: Zone) => JSON.stringify(THIRDS.map((third) => zone[third].map((line) => line.map((run) => (run.kind === 'text' ? [run.text, !!run.bold, !!run.italic] : run.kind === 'field' ? run.field : [run.fileId, run.widthMm, run.alt])))));

/** The service writes out what is off (`bold: false`) and the editor leaves it out, so zones are compared by what they show. */
export const sameZone = <K extends keyof PageZones>(a: PageZones[K], b: PageZones[K]) => (typeof a === 'boolean' || typeof b === 'boolean' ? a === b : plain(a) === plain(b));

/** A zone as a reader sees it: empty words, lines under the last and where a run of one style is cut all aside. */
function reading(zone: Zone): string {
  return JSON.stringify(
    THIRDS.map((third) => {
      const lines = zone[third].map((line) => {
        const runs: [string, ...unknown[]][] = [];
        for (const run of line) {
          if (run.kind === 'field') runs.push(['field', run.field]);
          else if (run.kind === 'image') runs.push(['image', run.fileId, run.widthMm]);
          else if (run.text) {
            const last = runs.at(-1);
            if (last?.[0] === 'text' && last[2] === !!run.bold && last[3] === !!run.italic) last[1] = `${last[1]}${run.text}`;
            else runs.push(['text', run.text, !!run.bold, !!run.italic]);
          }
        }
        return runs;
      });
      while (lines.length && !lines.at(-1)!.length) lines.pop();
      return lines;
    }),
  );
}

/**
 * The zones a reader now sees differently, `before` and `after` both as the service gave them. One the person has typed
 * in (`typed`) shows their words and is left out, as is one that says nothing now.
 */
export function changedZones(before: PageZones, after: PageZones, typed: readonly ZoneName[] = []): ZoneName[] {
  return ZONE_NAMES.filter((name) => {
    const first = name === 'firstHeader' || name === 'firstFooter';
    if (typed.includes(name) || (first && !after.differentFirstPage) || isEmptyZone(after[name])) return false;
    // Before the first page had its own, it showed the usual one.
    const was = first && !before.differentFirstPage ? before[name === 'firstHeader' ? 'header' : 'footer'] : before[name];
    return reading(was) !== reading(after[name]);
  });
}

/** The zone with a page number at the end of its right third; itself where it shows one already. */
export function withPageNumber(zone: Zone): Zone {
  if (zone.right.some((line) => line.some((run) => run.kind === 'field' && run.field === 'pageNumber'))) return zone;
  const last = zone.right.at(-1) ?? [];
  const space: Line = last.length ? [{ kind: 'text', text: ' ' }] : [];
  return { ...zone, right: [...zone.right.slice(0, -1), [...last, ...space, { kind: 'field', field: 'pageNumber' }]] };
}

/** The files a set of zones shows, so their addresses can be asked for before the page is drawn. */
export function imagesOf(zones: PageZones): string[] {
  return ZONE_NAMES.flatMap((name) => THIRDS.flatMap((third) => zones[name][third].flatMap((line) => line.flatMap((run) => (run.kind === 'image' ? [run.fileId] : [])))));
}
