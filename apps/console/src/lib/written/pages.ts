/**
 * Sheets of paper drawn over a document with decorations; the document is never changed and nothing drawn here is saved.
 * Text splits between lines because every page boundary is a full-width float that lines must flow past. A box that
 * cannot flow past it (a table row, a chart, a picture) has to be one line box, so it moves whole to the next page: a
 * formatting context of its own would squeeze in beside the boundary. Only the page count, manual breaks and the rows
 * that start a page are measured.
 */
import { Extension } from '@tiptap/core';
import type { Node as PmNode } from '@tiptap/pm/model';
import { type EditorState, Plugin, PluginKey } from '@tiptap/pm/state';
import { Decoration, DecorationSet, type EditorView } from '@tiptap/pm/view';

import type { PageZones, Run, Zone, ZoneField } from '../types/written.ts';
import { picturePlace, zonePictureStyle, type Printed, type ZoneRoomMm } from './zone-picture.ts';
import { factPieces, NO_FACTS, type Facts } from './facts.ts';
import { TINT_MS, type ZoneMarks } from './fresh.ts';
import { settingsOf } from './drawn.ts';
import { FROM_PAPER, FROM_TEXT,isEmptyZone, marginsOf, px, THIRDS, type Paper, type ZoneName } from './zones.ts';

/**
 * How far to move a block down so that its first `need` pixels stand on one page: 0 where they fit under `top`, or where
 * no page could hold them.
 */
export function downTo(top: number, need: number, paper: Pick<Paper, 'height' | 'top' | 'bottom' | 'first'>): number {
  const step = paper.height + GAP;
  const page = Math.floor(top / step);
  const next = marginsOf(paper, page + 1);
  if (need > paper.height - next.top - next.bottom || top + need <= page * step + paper.height - marginsOf(paper, page).bottom) return 0;
  return Math.ceil((page + 1) * step + next.top - top);
}

/**
 * The sheets a document takes whose last thing ends at `end`. Past the foot of its page it needs one more, which is the
 * boundary that moves it on: without it a paragraph after a page break stays in the bottom margin.
 */
export function sheets(end: number, paper: Pick<Paper, 'height' | 'bottom' | 'first'> & { top?: number }): number {
  const step = paper.height + GAP;
  const page = Math.floor(end / step);
  const { bottom } = (page === 0 && paper.first) || paper;
  return page + (end > page * step + paper.height - bottom + 0.5 ? 2 : 1);
}

/** The space between two sheets. */
const GAP = 24;
/** Passes allowed without reaching further down: a layout that goes to and fro is left as it is. */
const PASSES = 40;

export interface PageSetup {
  paper: Paper;
  zones: PageZones;
  /** What a field reads as, the two page numbers aside. */
  values: Record<Exclude<ZoneField, 'pageNumber' | 'pageCount'>, string>;
  /** The document's own facts, for a `{name}` in the words. */
  facts?: Facts;
  /** The text's width and a third of the page, for a screen with no sheets. */
  room?: ZoneRoomMm;
  /** File id to an address the browser can draw. */
  images: Record<string, string>;
  /** A click on a header or footer opens it for typing. */
  typing: boolean;
  /** The headers and footers a newer version from elsewhere changed, marked as the text is (fresh.ts). */
  changed?: ZoneMarks;
  /** The ids of the parts that are a template's note, as the server names them. */
  notes?: string[];
}

/** The shaded note parts that follow a cover without a gap. They stand on the cover's page, as in the Word file. */
export function coverNotes(doc: PmNode, notes: string[] | undefined): { pos: number; node: PmNode }[] {
  const found: { pos: number; node: PmNode }[] = [];
  if (!notes?.length || doc.firstChild?.type.name !== 'cover') return found;
  let pos = doc.firstChild.nodeSize;
  for (let i = 1; i < doc.childCount; i++) {
    const node = doc.child(i);
    if (node.type.name !== 'paragraph' || !notes.includes(node.attrs.key) || settingsOf<{ style: string }>(node).style !== 'callout') break;
    found.push({ pos, node });
    pos += node.nodeSize;
  }
  return found;
}

interface Layout {
  pages: number;
  /** Position of a manual break or of a table title, and the height that takes what follows to the next page. */
  breaks: [number, number][];
  /** Position of a table row that starts a page, and the position of its table. */
  heads: [number, number][];
  /** Position of a line's start inside a paragraph, and the height that takes it and the rest to the next page. */
  splits: [number, number][];
  /** Position of columns longer than a page, and the height they run for. */
  long?: [number, number][];
  /** What the cover's words and rows were measured to need. */
  cover?: CoverHeld;
}

/** What a cover's words, figures and facts need; 0 for a row it has not. */
export interface CoverHeld {
  words: number;
  figures: number;
  facts: number;
  /** The height of the note under the cover, which the cover gives up. */
  note?: number;
}

/**
 * A paragraph of `lines` lines whose page still holds `fit` of them. Returns the line that must go over, counted from 0,
 * so that neither page is left with one line alone: 0 for the whole paragraph, null where the lines may flow as they are.
 */
export function breakAt(lines: number, fit: number): number | null {
  if (lines < 2 || fit <= 0 || fit >= lines) return null;
  if (fit === 1 || lines <= 3) return 0;
  return lines - fit === 1 ? lines - 2 : null;
}

/** As `breakAt`, where the lines do not flow past a page's foot by themselves: the first that does not fit goes over. */
export const boxedBreak = (lines: number, fit: number): number | null => breakAt(lines, fit) ?? (fit > 0 && fit < lines ? fit : null);

/** The first place two layouts differ; -1 where no break does, whatever the page count. */
export function firstChange(was: Layout, now: Layout): number {
  const places = (layout: Layout) => (['breaks', 'heads', 'splits', 'long'] as const).flatMap((kind) => (layout[kind] ?? []).map(([pos, by]) => `${kind}:${pos}:${by}`));
  const [a, b] = [places(was), places(now)];
  const differ = [...a.filter((entry) => !b.includes(entry)), ...b.filter((entry) => !a.includes(entry))].map((entry) => Number(entry.split(':')[1]));
  return differ.length ? differ.reduce((least, pos) => Math.min(least, pos)) : -1;
}

interface Held extends Layout {
  setup: PageSetup | null;
  /** Counts setups, so the drawn frame is made again for a new one. */
  drawn: number;
}

type Meta = { setup: PageSetup | null } | { layout: Layout };

const key = new PluginKey<Held>('pages');
const FLAT: Layout = { pages: 1, breaks: [], heads: [], splits: [] };

/** Turns the sheets on with their settings, or off with null. */
export const showPages = (view: EditorView, setup: PageSetup | null) => view.dispatch(view.state.tr.setMeta(key, { setup } satisfies Meta).setMeta('addToHistory', false));

const el = (className: string, style = '', text = '') => {
  const d = document.createElement('div');
  d.className = className;
  d.style.cssText = style;
  d.textContent = text;
  return d;
};

export type Edge = 'header' | 'footer';

/** Which zone a page shows at its top or foot. */
export const zoneFor = (edge: Edge, page: number, differentFirstPage: boolean): ZoneName => (page === 1 && differentFirstPage ? (edge === 'header' ? 'firstHeader' : 'firstFooter') : edge);

/** A tab or a line break inside a header's or footer's line reads as a space, as the Word file writes it. */
const oneLine = (text: string) => text.replace(/\r\n|[\t\r\n]/g, ' ');

/** What a run of words or a value reads as on one page. */
export const readsAs = (run: Exclude<Run, { kind: 'image' }>, page: number, pages: number, values: PageSetup['values']) =>
  run.kind === 'text' ? oneLine(run.text) : run.field === 'pageNumber' ? String(page) : run.field === 'pageCount' ? String(pages) : oneLine(values[run.field]);

/** A run's words as they print, for the widths beside a header's picture. */
export const printedAs = (values: PageSetup['values'], facts: Facts = NO_FACTS): Printed => (run) =>
  run.kind === 'text' ? factPieces(oneLine(run.text), facts).map((piece) => piece.text).join('') : run.field === 'pageNumber' || run.field === 'pageCount' ? '000' : oneLine(values[run.field]);

/** How a header or footer with a picture lies: the Word file's three widths, and how tall the picture may be. Null without one. */
export function picturedBand(zone: Zone, room: ZoneRoomMm, printed: Printed) {
  const place = picturePlace(zone, room, printed);
  if (!place) return null;
  return { gridTemplateColumns: place.columnsMm.map((mm) => `minmax(0, ${mm}fr)`).join(' '), tall: Math.floor(px(place.tallMm)) };
}

/** Word starts a header 12.7 mm from the top of the paper, and a footer as far from its foot; the sheet does too. */
const FROM_EDGE = px(12.7);

/**
 * How a header or footer lies; the one being typed in lies the same way. An empty middle gives its room to the sides,
 * and words too long for their place wrap, as in Word. Without sheets it keeps the page's side padding all round.
 */
export const bandClass = (edge: Edge, sheet: boolean, zone: Zone) =>
  [
    'grid gap-x-2 overflow-hidden text-xs leading-4 wrap-break-word text-muted-foreground',
    zone.center.some((line) => line.length) ? 'grid-cols-[1fr_auto_1fr]' : 'grid-cols-[repeat(3,auto)] justify-between',
    sheet ? (edge === 'header' ? 'content-start' : 'content-end') : 'content-start p-4',
  ].join(' ');

/** The row the three places stand in on a sheet: under the room to the paper's edge in a header, under the line in a footer. */
export const rowClass = (sheet: boolean) => (sheet ? 'row-start-2' : '');

/** The thin line under a header or over a footer. It lies in the room kept to the text, so it takes none of its own. */
export const RULE_CLASS: Record<Edge, string> = {
  header: 'col-span-3 row-start-3 -mb-1.5 mt-[5px] h-px bg-(--doc-line)',
  footer: 'col-span-3 row-start-1 -mt-1.5 h-px self-start bg-(--doc-line)',
};

export function bandStyle(edge: Edge, paper: Paper) {
  const header = edge === 'header';
  const height = header ? paper.top : paper.bottom;
  // A tall one starts nearer the edge to keep its distance from the text, but never nearer than a printer prints.
  const room = `minmax(${FROM_PAPER}px, ${Math.min(FROM_EDGE, height / 2)}px)`;
  return {
    boxSizing: 'border-box' as const,
    height: `${height}px`,
    paddingLeft: `${paper.left}px`,
    paddingRight: `${paper.right}px`,
    ...(header ? { paddingBottom: `${FROM_TEXT}px`, gridTemplateRows: `${room} auto` } : { paddingTop: `${FROM_TEXT}px`, gridTemplateRows: `0px auto ${room}` }),
  };
}

const rule = (edge: Edge) => {
  const line = el(RULE_CLASS[edge]);
  line.dataset.rule = '';
  return line;
};

/** One header or footer of one page. Without paper (a screen too narrow for sheets) it is as tall as what it holds. */
export function band(setup: Omit<PageSetup, 'paper'> & { paper: Paper | null }, edge: Edge, page: number, pages: number) {
  const { paper, zones } = setup;
  const name = zoneFor(edge, page, zones.differentFirstPage);
  const zone: Zone = zones[name];
  const margins = paper && marginsOf(paper, page - 1);
  const root = el([bandClass(edge, !!paper, zone), setup.typing ? 'group/band cursor-text outline-hidden hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset' : '', paper ? '' : 'min-h-9'].join(' '));
  if (paper) Object.assign(root.style, bandStyle(edge, { ...paper, ...margins! }));
  const room = paper ? { textMm: ((paper.width - paper.left - paper.right) * 25.4) / 96, tallMm: (paper.height * 25.4) / 96 / 3 } : setup.room;
  const pictured = room && picturedBand(zone, room, printedAs(setup.values, setup.facts));
  if (pictured) Object.assign(root.style, { gridTemplateColumns: pictured.gridTemplateColumns, columnGap: '0px' });
  root.dataset.zone = name;
  root.dataset.page = String(page);
  root.dataset.pages = String(pages);
  root.dataset.edge = edge;
  root.dataset.testid = `document-${edge}`;
  const changed = setup.changed?.[name];
  if (changed !== undefined) {
    root.dataset.changed = '';
    // A band cuts what reaches past it, so its mark stands inside it: beside the words, not off the paper.
    if (paper) for (const side of ['left', 'right'] as const) root.style.setProperty(`--mark-${side}`, `${paper[side]}px`);
    // Tinted once: a sheet drawn again later keeps the label and does not flash again.
    if (Date.now() - changed < TINT_MS) root.classList.add('written-tint');
  }
  if (setup.typing) {
    root.setAttribute('role', 'button');
    root.setAttribute('aria-label', `Edit the ${edge === 'header' ? 'header' : 'footer'} of page ${page}`);
    // One header and one footer are in the tab order, not one a page.
    root.tabIndex = page === (edge === 'header' ? 1 : pages) ? 0 : -1;
  }
  for (const third of THIRDS) {
    const column = el(`min-w-0 ${rowClass(!!paper)} ${third === 'center' ? 'text-center' : third === 'right' ? 'text-right' : 'text-left'}`);
    column.dataset.third = third;
    for (const line of zone[third]) {
      const row = el('');
      for (const run of line) {
        if (run.kind === 'image') {
          const url = setup.images[run.fileId];
          if (!url) continue;
          const img = document.createElement('img');
          img.src = url;
          img.alt = run.alt;
          img.className = 'inline-block align-bottom';
          img.style.cssText = zonePictureStyle(run.widthMm, third, `${paper ? (pictured?.tall ?? Math.floor(paper.height / 3)) : 40}px`);
          row.append(img);
          continue;
        }
        const span = document.createElement('span');
        span.className = run.kind === 'text' ? `whitespace-pre-wrap${run.bold ? ' font-semibold' : ''}${run.italic ? ' italic' : ''}` : 'tabular-nums';
        if (run.kind === 'field') span.textContent = readsAs(run, page, pages, setup.values);
        else {
          for (const piece of factPieces(oneLine(run.text), setup.facts ?? NO_FACTS)) {
            const words = document.createElement(piece.missing ? 'mark' : 'span');
            words.textContent = piece.text;
            if (piece.fact && !piece.missing) words.className = 'rounded-sm bg-primary/10 print:bg-transparent';
            span.append(words);
          }
        }
        row.append(span);
      }
      column.append(row);
    }
    root.append(column);
  }
  if (paper && !isEmptyZone(zone)) root.append(rule(edge));
  // An empty one says what it is, to a pointer resting on it or a keyboard on it.
  if (setup.typing && isEmptyZone(zone)) root.append(el(`col-span-3 ${rowClass(!!paper)} text-center opacity-0 group-hover/band:opacity-100 group-focus-visible/band:opacity-100`, '', edge === 'header' ? 'Header' : 'Footer'));
  return root;
}

/** Everything above the text: the first header, then per boundary a spacer float and the float that lines flow past. */
function frame(setup: PageSetup, pages: number, covered: boolean) {
  const { paper } = setup;
  /** What a page, counted from 0, holds between its margins. */
  const content = (page: number) => paper.height - marginsOf(paper, page).top - marginsOf(paper, page).bottom;
  const out = `margin:0 -${paper.right}px 0 -${paper.left}px`;
  const root = el('cursor-default select-none whitespace-normal');
  root.contentEditable = 'false';
  /**
   * A header or footer. A cover's first page shows none, so there it keeps its room and is not seen or reached, unless the
   * first page has its own, which are drawn over the cover.
   */
  const running = (edge: Edge, page: number) => {
    const drawn = band(setup, edge, page, pages);
    if (!covered) return drawn;
    if (page === 1 && !setup.zones.differentFirstPage) drawn.style.visibility = 'hidden';
    else if (page === 1) {
      Object.assign(drawn.style, { position: 'relative', zIndex: '2' });
      // The header lies on the cover's colour or picture, so its words take the cover's own; the footer lies on paper.
      if (edge === 'header') {
        drawn.style.color = 'var(--doc-onBrand)';
        drawn.querySelector('[data-rule]')?.remove();
        drawn.classList.replace('hover:bg-muted/50', 'hover:bg-black/10');
      }
    }
    else if (page === 2 && edge === 'header' && !setup.zones.differentFirstPage && setup.typing) drawn.tabIndex = 0;
    return drawn;
  };
  const top = el('', out);
  top.append(running('header', 1));
  root.append(top);
  // Each sheet stands behind the text by itself, so whatever the document lies on shows between two of them.
  for (let page = 0; page < pages; page++) {
    root.append(el('pointer-events-none absolute inset-x-0 -z-10 bg-(--doc-paper) shadow-sm ring-1 ring-border', `top:${page * (paper.height + GAP)}px;height:${paper.height}px`));
  }
  for (let page = 1; page < pages; page++) {
    root.append(el('', `float:left;clear:both;width:1px;margin-left:-1px;height:0;margin-top:${content(page - 1)}px`));
    const boundary = el('', `float:left;clear:both;width:calc(100% + ${paper.left + paper.right}px);${out}`);
    boundary.append(running('footer', page), el('', `height:${GAP}px`), running('header', page + 1));
    root.append(boundary);
  }
  // The last page has no boundary under it, so its footer sits at the foot of the sheet.
  const last = el('', 'position:absolute;left:0;right:0;bottom:0');
  last.append(running('footer', pages));
  root.append(last);
  return root;
}

/**
 * What a cover's words and the rows under them need, none of which depends on how high the colour is drawn: the words
 * with 10pt under the last, the figures with the 20pt over them, and the facts.
 */
function coverHeld(cover: HTMLElement, box: (d: Element) => { top: number; bottom: number }): CoverHeld | null {
  const words = cover.querySelector<HTMLElement>('[data-cover-words]');
  if (!words?.lastElementChild) return null;
  const high = (kind: string) => Math.max(0, ...[...cover.querySelectorAll(`[data-cover-${kind}]`)].map((cell) => box(cell).bottom - box(cell).top));
  const figures = high('figure');
  return {
    words: Math.ceil(box(words.lastElementChild).bottom - box(words).top - parseFloat(getComputedStyle(words).paddingTop) + 13.333),
    figures: figures && Math.ceil(figures + 26.667),
    facts: Math.ceil(high('fact')),
  };
}

function measure(view: EditorView, { paper, notes }: PageSetup): Layout {
  const noted = coverNotes(view.state.doc, notes);
  const lastNote = noted.at(-1)?.node;
  const step = paper.height + GAP;
  const whole = view.dom.getBoundingClientRect();
  const origin = whole.top;
  // Read at full size: the sheets may be drawn smaller than they are laid out.
  const scale = view.dom.offsetWidth ? whole.width / view.dom.offsetWidth : 1;
  const box = (d: Element) => {
    const r = d.getBoundingClientRect();
    return { top: (r.top - origin) / scale, bottom: (r.bottom - origin) / scale };
  };
  const pageOf = (y: number) => Math.floor(y / step);
  const breaks: Layout['breaks'] = [];
  const heads: Layout['heads'] = [];
  const splits: Layout['splits'] = [];
  /**
   * Keeps the lines over a drawing or a first row on its page; `under` is the height of what they stay with. A line
   * counts as the browser laid it out, with its line spacing and margin, and without the padding that may have moved it
   * here, so the answer does not change once it has moved.
   */
  const tallWith = (lines: [number, Element][], under: number) =>
    lines.reduce((sum, [, line]) => {
      const { paddingTop, marginBottom } = getComputedStyle(line);
      const { top, bottom } = box(line);
      return sum + bottom - top - parseFloat(paddingTop) + parseFloat(marginBottom);
    }, under);
  const keep = (lines: [number, Element][], under: number) => {
    if (!lines.length) return;
    const need = tallWith(lines, under);
    const [at, first] = lines[0];
    const down = downTo(box(first).top, need, paper);
    if (down) breaks.push([at, down]);
  };
  /**
   * Keeps a paragraph from leaving one line alone at a page's foot or carrying one over. Only the one that crosses a foot
   * is read line by line, and from where it would stand unmoved, so the answer does not change once it has moved.
   */
  const flow = (pos: number, dom: HTMLElement, boxed = false) => {
    const { top, bottom } = box(dom);
    const lh = parseFloat(getComputedStyle(dom).lineHeight);
    let page = pageOf(top);
    const footOf = () => page * step + paper.height - marginsOf(paper, page).bottom;
    const headOf = () => page * step + marginsOf(paper, page).top;
    let y = boxed ? Math.max(top, headOf()) : top;
    // No room for its first line: the lines start on the next page of their own accord.
    if (y + lh > footOf() + 0.5) {
      page++;
      y = headOf();
    }
    // In a row longer than a page no float stands in the way of a line, so whatever goes over is moved by hand.
    if (boxed && y > top + 0.5) return void breaks.push([pos, y - top]);
    if (bottom <= footOf() + 0.5) return;
    const range = document.createRange();
    range.selectNodeContents(dom);
    // One top for each line, as the screen has it; the gap over a moved line is taller than any line.
    const tops: number[] = [];
    for (const r of [...range.getClientRects()].sort((a, b) => a.top - b.top)) if (r.height <= lh * scale * 1.5 && (!tops.length || r.top - tops[tops.length - 1] > (lh * scale) / 2)) tops.push(r.top);
    const fit = Math.floor((footOf() - y) / lh + 0.05);
    const index = boxed ? boxedBreak(tops.length, fit) : breakAt(tops.length, fit);
    const next = marginsOf(paper, page + 1);
    if (index === null || tops.length * lh > paper.height - next.top - next.bottom) return;
    const down = (page + 1) * step + next.top - (index ? y + index * lh : top);
    if (!index) return void breaks.push([pos, down]);
    let from = pos + 1;
    let to = pos + view.state.doc.nodeAt(pos)!.nodeSize - 1;
    while (from < to) {
      const mid = (from + to) >> 1;
      if (view.coordsAtPos(mid, 1).top < tops[index] - (lh * scale) / 2) from = mid + 1;
      else to = mid;
    }
    splits.push([from, down]);
  };
  let end = 0;
  const long: [number, number][] = [];
  /** A chart's title and unit, and how tall its drawing is under them, 0 before there is one. */
  const chartHeld = (pos: number, node: PmNode) => {
    const lines: [number, HTMLElement][] = [];
    let drawing: Element | null = null;
    node.forEach((child, offset) => {
      const at = pos + 1 + offset;
      const own = view.nodeDOM(at) as HTMLElement | null;
      if (child.type.name === 'chart') drawing = own?.querySelector('[data-sheet-box]') ?? null;
      else if (child.type.name !== 'chartNote' && child.content.size && own) lines.push([at, own]);
    });
    const drawn = drawing as Element | null;
    // The drawing's own frame stands off the lines by its margin.
    return { lines, under: drawn ? box(drawn).bottom - box(drawn).top + parseFloat(getComputedStyle(drawn.parentElement!).marginTop) : 0 };
  };
  /** The title and unit stay with the drawing under them, by the same rule as a table's title. */
  const keepChart = (pos: number, node: PmNode) => {
    const { lines, under } = chartHeld(pos, node);
    if (under) keep(lines, under);
  };
  /** The row's height as it would be with no gaps of ours in it. */
  const unbroken = (row: HTMLElement) => {
    const gaps = [...row.querySelectorAll('[data-column]')].map((column) => {
      const padded = [...column.querySelectorAll<HTMLElement>('[style*="padding-top"]')].reduce((sum, e) => sum + (parseFloat(e.style.paddingTop) || 0), 0);
      return [...column.querySelectorAll<HTMLElement>('[data-split]')].reduce((sum, e) => sum + e.offsetHeight, padded);
    });
    return box(row).bottom - box(row).top - Math.max(0, ...gaps);
  };
  // Headings not yet followed: they stay on the page with the start of what comes after them, as in Word.
  let headings: [number, Element][] = [];
  view.state.doc.forEach((node, pos) => {
    const dom = view.nodeDOM(pos) as HTMLElement | null;
    if (!dom) return;
    // A row of columns is one box, which the sheets move inside its own element.
    const row = node.type.name === 'columns' ? dom.querySelector<HTMLElement>(':scope > [data-sheet-box]') : null;
    const next = marginsOf(paper, pageOf(box(dom).top) + 1);
    const tooLong = row ? unbroken(row) > paper.height - next.top - next.bottom : false;
    // The box a picture, a row of figures or a signature block moves in. The part around it starts where it would have
    // stood, so once the box has moved the part's own height counts the gap too.
    const sheetBox = ['picture', 'figures', 'signature'].includes(node.type.name) ? dom.querySelector('[data-sheet-box]') : null;
    if (node.type.name === 'heading') headings.push([pos, dom]);
    else if (headings.length) {
      // All of what moves whole (those boxes, a styled paragraph, a chart with its title); two lines of a paragraph, or
      // all of one of up to three, which is not split; anything else as far as a short table's start.
      const chart = node.type.name === 'chartBlock' ? chartHeld(pos, node) : null;
      const moved = sheetBox ?? (node.type.name === 'paragraph' && node.attrs.style ? dom : null);
      const whole = moved ? box(moved).bottom - box(moved).top : chart?.under ? tallWith(chart.lines, chart.under) : 0;
      const own = box(dom);
      const { marginTop, paddingTop, lineHeight } = getComputedStyle(dom);
      const tall = own.bottom - own.top - (node.type.name === 'paragraph' ? parseFloat(paddingTop) : 0);
      const lh = parseFloat(lineHeight);
      // A row that fits a page stays with the heading as a whole.
      const start = whole || (row && !tooLong ? unbroken(row) + parseFloat(paddingTop) : node.type.name !== 'paragraph' ? Math.min(tall, 120) : tall <= 3 * lh + 1 ? tall : 2 * lh);
      if (node.type.name !== 'pageBreak') keep(headings, parseFloat(marginTop) + start);
      headings = [];
    }
    if (node.type.name === 'chartBlock') {
      keepChart(pos, node);
      end = Math.max(end, box(dom).bottom);
      return;
    }
    if (row) {
      // Longer than a page, it starts where it stands and breaks between lines, column by column.
      if (tooLong) {
        node.descendants((child, offset) => {
          const at = pos + 1 + offset;
          if (child.type.name === 'chartBlock') return void keepChart(at, child);
          const own = child.type.name === 'paragraph' || child.type.name === 'heading' ? (view.nodeDOM(at) as HTMLElement | null) : null;
          if (own) flow(at, own, true);
          return undefined;
        });
        long.push([pos, Math.ceil(box(row).bottom - box(row).top)]);
      }
      end = Math.max(end, box(row).bottom);
      return;
    }
    if (node.type.name === 'tableBlock') {
      let before = -1;
      let tablePos = pos + 1;
      let table = node.firstChild!;
      node.forEach((child, offset) => {
        if (child.type.name === 'table') [table, tablePos] = [child, pos + 1 + offset];
      });
      const title = node.firstChild!;
      const line = title.type.name === 'tableTitle' && title.content.size ? (view.nodeDOM(pos + 1) as HTMLElement | null) : null;
      const rowsAt: number[] = [];
      table.forEach((_row, offset) => rowsAt.push(tablePos + 1 + offset));
      /**
       * A row's height without a heading repeated on it. Its cells are read, as its own box does not move with them, and
       * its borders are added to theirs.
       */
      const rowHeight = (at: number) => {
        const cell = (view.nodeDOM(at) as HTMLElement | null)?.firstElementChild as HTMLElement | null | undefined;
        if (!cell) return 0;
        const head = cell.hasAttribute('data-head') ? getComputedStyle(cell, '::before') : null;
        const repeated = head ? parseFloat(head.height) + parseFloat(head.marginBottom) + parseFloat(head.marginTop) : 0;
        return box(cell).bottom - box(cell).top - (repeated || 0) + parseFloat(getComputedStyle(cell).borderTopWidth);
      };
      const together = (rows: number[]) => rows.reduce((sum, at) => sum + rowHeight(at), 0);
      /** Keeps these rows on one page. Measured from the gap over them where there is one, so it does not come and go. */
      const keepRows = (rows: number[]) => {
        const tr = view.nodeDOM(rows[0]) as HTMLElement | null;
        if (!tr?.firstElementChild) return;
        const over = tr.previousElementSibling;
        const down = downTo(box(over?.hasAttribute('data-keep') ? over : tr.firstElementChild).top, together(rows), paper);
        if (down) breaks.push([rows[0], down]);
      };
      // The heading row stays with the first row under it, and the title with both. The last two rows stay together, so a
      // total is never alone; a table of up to two rows under its heading is therefore not split.
      const short = rowsAt.length <= 3;
      const start = short ? rowsAt : rowsAt.slice(0, 2);
      if (line) keep([[pos + 1, line]], together(start));
      else keepRows(start);
      if (!short) keepRows(rowsAt.slice(-2));
      table.forEach((_row, offset, i) => {
        const tr = view.nodeDOM(tablePos + 1 + offset) as HTMLElement | null;
        if (!tr) return;
        // The row's own box starts above the boundary its cells moved past, so a cell is read.
        const at = box(tr.firstElementChild ?? tr);
        if (i > 0 && pageOf(at.top) !== before) heads.push([tablePos + 1 + offset, tablePos]);
        before = pageOf(at.top);
        end = Math.max(end, at.bottom);
      });
      // The source note stands under the last row.
      end = Math.max(end, box(dom).bottom);
      return;
    }
    // A styled paragraph is one box on the sheets and moves whole.
    if (node.type.name === 'paragraph' && !node.attrs.style) flow(pos, dom);
    else if (node.type.name === 'bulletList' || node.type.name === 'orderedList') {
      node.descendants((child, offset) => {
        const own = child.type.name === 'paragraph' ? (view.nodeDOM(pos + 1 + offset) as HTMLElement | null) : null;
        if (own) flow(pos + 1 + offset, own);
      });
    }
    const at = box(sheetBox ?? dom);
    if (node.type.name === 'pageBreak') {
      // A cover ends its page by itself, so a break right under it, or under its note, takes no room.
      const before = view.state.doc.resolve(pos).nodeBefore;
      if (before?.type.name === 'cover' || (before && before === lastNote)) return;
      const foot = pageOf(at.top) * step + paper.height - marginsOf(paper, pageOf(at.top)).bottom;
      // A hair is added so that a scaled reading of a whole number is not rounded down a pixel.
      breaks.push([pos, Math.max(1, Math.floor(foot - at.top + 0.05))]);
      end = Math.max(end, foot + 1);
      return;
    }
    end = Math.max(end, at.bottom);
  });
  const first = view.state.doc.firstChild?.type.name === 'cover' ? (view.nodeDOM(0) as HTMLElement | null) : null;
  const held = first && coverHeld(first, box);
  const noteHigh = noted.reduce((sum, { pos }) => {
    const dom = view.nodeDOM(pos) as HTMLElement | null;
    if (!dom) return sum;
    const { marginTop, marginBottom } = getComputedStyle(dom);
    return sum + box(dom).bottom - box(dom).top + parseFloat(marginTop) + parseFloat(marginBottom);
  }, 0);
  const cover = held && noteHigh ? { ...held, note: Math.ceil(noteHigh) } : held;
  return { pages: sheets(end, paper), breaks, heads, splits, ...(long.length ? { long } : {}), ...(cover ? { cover } : {}) };
}

/** The one size every figure of a cover takes, by the widest: 22pt down to 12pt, so each stays on one line. */
function figurePx(paper: Paper, widest: number): number {
  const column = ((paper.width - paper.left - paper.right) * 0.75) / 4 - 8;
  return (Math.max(12, Math.min(22, Math.floor(column / (Math.max(widest, 1) * 0.55)))) * 4) / 3;
}

/**
 * A cover's sizes on its sheet, by the Word file's shares (documents-service word.py, `_cover`): 12 mm are left under it,
 * its words take 73% of what is left of the text's height and start 30% down that, and the colour runs from the paper's
 * top edge to the foot of them. Figures and facts keep at least 14% and 13%; where they need more, the colour gives way,
 * down to the height of its own words. A longer title is set smaller.
 */
export function coverStyle(paper: Paper, titled: number, widest = 0, held: CoverHeld = { words: 0, figures: 0, facts: 0 }): string {
  const { top, bottom } = marginsOf(paper, 0);
  const text = paper.height - top - bottom - (held.note ?? 0);
  const room = text - px(12);
  const under = (needed: number, share: number) => (needed ? Math.max(room * share, needed) : 0);
  const words = Math.max(held.words, Math.min(room * 0.73, room - under(held.figures, 0.14) - under(held.facts, 0.13)));
  const start = top + Math.max(0, Math.min(words * 0.3, words - held.words));
  const sizes = { height: text, top, left: paper.left, right: paper.right, block: top + words, start, title: titled <= 30 ? 48 : titled <= 50 ? 40 : 32, figure: figurePx(paper, widest), row: room * 0.14 };
  return Object.entries(sizes).map(([name, size]) => `--cover-${name}:${Math.floor(size)}px`).join(';');
}

/**
 * A repeated table heading is drawn inside the first cells of its page, so the row and its heading move as one and the
 * heading can never be left at the foot of the page before.
 */
function decorations(state: EditorState) {
  const at = key.getState(state)!;
  const setup = at.setup;
  if (!setup) return DecorationSet.empty;
  const first = state.doc.firstChild;
  const covered = first?.type.name === 'cover';
  const out = [Decoration.widget(0, () => frame(setup, at.pages, covered), { side: -10, key: `pages-${at.drawn}-${at.pages}-${covered}`, ignoreSelection: true, stopEvent: () => true })];
  if (covered) {
    let widest = 0;
    first!.forEach((child) => void (child.type.name === 'coverFigure' && (widest = Math.max(widest, child.firstChild!.textContent.length))));
    out.push(Decoration.node(0, first!.nodeSize, { style: coverStyle(setup.paper, first!.firstChild!.child(1).textContent.length, widest, at.cover) }));
    for (const { pos, node } of coverNotes(state.doc, setup.notes)) out.push(Decoration.node(pos, pos + node.nodeSize, { 'data-cover-note': '' }));
  }
  for (const [pos, height] of at.breaks) {
    const node = state.doc.nodeAt(pos);
    if (node?.type.name === 'pageBreak') {
      // The sheet's edge already shows the break, so its own line is drawn only with the cursor beside it.
      const beside = state.selection.from >= pos - 1 && state.selection.from <= pos + node.nodeSize + 1;
      out.push(Decoration.node(pos, pos + node.nodeSize, { style: `height:${height}px;margin:0;overflow:visible`, ...(beside ? { 'data-beside': '' } : {}) }));
    }
    if (node && ['paragraph', 'heading', 'tableTitle', 'chartTitle', 'chartUnit'].includes(node.type.name)) out.push(Decoration.node(pos, pos + node.nodeSize, { style: `padding-top:${height}px` }));
    // A row cannot be padded without growing its cells, so the gap stands over it.
    if (node?.type.name === 'tableRow') {
      const gap = () => {
        const space = el('', `height:${height}px`);
        space.dataset.keep = '';
        return space;
      };
      out.push(Decoration.widget(pos, gap, { side: -1, key: `keep-${height}`, ignoreSelection: true }));
    }
  }
  for (const [pos, height] of at.long ?? []) {
    const node = state.doc.nodeAt(pos);
    // Its height holds its place, so what follows stands under it; the row itself runs over the page's edge (sheet.css).
    if (node?.type.name === 'columns') out.push(Decoration.node(pos, pos + node.nodeSize, { 'data-long': '', style: `height:${height}px` }));
  }
  // A break inside a paragraph is drawing only: it is not in the document, so never saved or copied.
  for (const [pos, height] of at.splits) {
    const gap = () => {
      const space = document.createElement('span');
      space.style.cssText = `display:block;height:${height}px;user-select:none`;
      space.dataset.split = '';
      return space;
    };
    out.push(Decoration.widget(pos, gap, { side: -1, key: `split-${height}`, ignoreSelection: true }));
  }
  for (const [rowPos, tablePos] of at.heads) {
    const table = state.doc.nodeAt(tablePos);
    const row = state.doc.nodeAt(rowPos);
    if (table?.type.name !== 'table' || row?.type.name !== 'tableRow') continue;
    row.forEach((cell, offset, i) => {
      const name = table.firstChild?.maybeChild(i)?.textContent ?? '';
      out.push(Decoration.node(rowPos + 1 + offset, rowPos + 1 + offset + cell.nodeSize, { 'data-head': name || ' ' }));
    });
  }
  return DecorationSet.create(state.doc, out);
}

export const Pages = Extension.create({
  name: 'pages',
  addProseMirrorPlugins() {
    return [
      new Plugin<Held>({
        key,
        state: {
          init: () => ({ ...FLAT, setup: null, drawn: 0 }),
          apply: (tr, held) => {
            const meta = tr.getMeta(key) as Meta | undefined;
            if (meta && 'layout' in meta) return { ...held, long: undefined, cover: undefined, ...meta.layout };
            if (meta) return meta.setup ? { ...held, setup: meta.setup, drawn: held.drawn + 1 } : { ...FLAT, setup: null, drawn: held.drawn + 1 };
            if (!tr.docChanged || !held.setup) return held;
            return {
              ...held,
              breaks: held.breaks.map(([pos, height]) => [tr.mapping.map(pos), height] as [number, number]),
              heads: held.heads.map(([row, table]) => [tr.mapping.map(row), tr.mapping.map(table)] as [number, number]),
              splits: held.splits.map(([pos, height]) => [tr.mapping.map(pos), height] as [number, number]),
              long: held.long?.map(([pos, height]) => [tr.mapping.map(pos), height] as [number, number]),
            };
          },
        },
        props: { decorations },
        view(view) {
          let waiting = 0;
          let passes = 0;
          let reached = -1;
          let watched: PageSetup | null = null;
          const later = () => {
            waiting ||= requestAnimationFrame(run);
          };
          const again = () => {
            passes = 0;
            reached = -1;
            later();
          };
          // A picture, chart or font that arrives late makes a block taller: every top block and row is watched. The passes
          // are not counted again here, because a repeated heading resizes its own row.
          const sizes = new ResizeObserver(later);
          const watch = () => {
            sizes.disconnect();
            if (!watched) return;
            view.state.doc.forEach((node, pos) => {
              const dom = view.nodeDOM(pos) as HTMLElement | null;
              if (!dom) return;
              if (node.type.name === 'tableBlock') dom.querySelectorAll('tr, [data-table-note]').forEach((part) => sizes.observe(part));
              // Columns longer than a page have a set height, so the row in them is what grows.
              else if (node.type.name === 'columns') [dom, dom.firstElementChild].forEach((part) => part && sizes.observe(part));
              else sizes.observe(dom);
            });
          };
          const run = () => {
            waiting = 0;
            const held = key.getState(view.state)!;
            if (!held.setup) return;
            if (view.composing) return later();
            const next = measure(view, held.setup);
            view.dom.style.minHeight = `${next.pages * (held.setup.paper.height + GAP) - GAP}px`;
            const now: Layout = { pages: held.pages, breaks: held.breaks, heads: held.heads, splits: held.splits, ...(held.long?.length ? { long: held.long } : {}), ...(held.cover ? { cover: held.cover } : {}) };
            if (JSON.stringify(next) === JSON.stringify(now)) {
              // Settled: what moves it next, a picture that arrives late, may be anywhere.
              [passes, reached] = [0, -1];
              return;
            }
            // A page settles a pass, so a long document takes many: only passes that get no further are counted.
            const from = firstChange(now, next);
            if (from > reached) [reached, passes] = [from, 0];
            if (++passes > PASSES) return;
            view.dispatch(view.state.tr.setMeta(key, { layout: next } satisfies Meta).setMeta('addToHistory', false));
            later();
          };
          /** The sheet's width and margins, on the element the text is typed in. */
          const sheet = (setup: PageSetup | null) => {
            const paper = setup?.paper;
            view.dom.toggleAttribute('data-paged', !!paper);
            view.dom.style.width = paper ? `${paper.width}px` : '';
            view.dom.style.padding = paper ? `0 ${paper.right}px 0 ${paper.left}px` : '';
            // No picture is drawn taller than a page holds.
            view.dom.style.setProperty('--page-content', paper ? `${paper.height - paper.top - paper.bottom}px` : '');
            if (!paper) view.dom.style.minHeight = '';
          };
          return {
            update: (_view, previous) => {
              const setup = key.getState(view.state)!.setup;
              if (setup !== watched) {
                watched = setup;
                sheet(setup);
                watch();
                again();
              } else if (previous.doc !== view.state.doc) {
                watch();
                again();
              }
            },
            destroy: () => {
              sizes.disconnect();
              cancelAnimationFrame(waiting);
            },
          };
        },
      }),
    ];
  },
});
