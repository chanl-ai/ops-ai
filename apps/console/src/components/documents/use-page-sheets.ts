'use client';

/**
 * Shows an open document on sheets of its paper size. A narrower pane gets the same sheets drawn smaller: the text is
 * laid out at full size whatever the scale, so the page breaks never change with the width. Below the smallest scale
 * there are no sheets.
 */
import * as React from 'react';
import type { Editor } from '@tiptap/core';

import { useFilePreviewUrl } from '@/hooks/extraction-queries';
import type { PageZones, WrittenItem } from '@/lib/types/written';
import { factsOf } from '@/lib/written/facts';
import { band, showPages, type PageSetup } from '@/lib/written/pages';
import { savedDay, emptyZone, imagesOf, isEmptyZone, paperOf, roomFor, zonesOf, type Paper, type ZoneHeights } from '@/lib/written/zones';

/** Smaller than this the text is too small to read or to aim at. */
const SMALLEST = 0.6;

const useImage = (id: string | undefined) => useFilePreviewUrl(id ?? '', !!id).url;

const nothing = (): PageZones => ({ header: emptyZone(), footer: emptyZone(), firstHeader: emptyZone(), firstFooter: emptyZone(), differentFirstPage: false });

const FLAT: ZoneHeights = { header: 0, footer: 0, firstHeader: 0, firstFooter: 0 };

/**
 * How tall each header and footer stands at the paper's width, wrapped lines and pictures counted. Each is drawn once,
 * unseen, on the sheet's own element for its fonts and colours, and again only when one changes.
 */
function useZoneHeights(card: HTMLElement | null, paper: Paper | null, zones: PageZones | null, images: Record<string, string>, values: PageSetup['values'], facts: PageSetup['facts'], look: WrittenItem['theme']): ZoneHeights {
  const [heights, setHeights] = React.useState(FLAT);
  // A picture or a font that arrives later changes a height.
  const [arrived, setArrived] = React.useState(0);
  React.useEffect(() => {
    void document.fonts.ready.then(() => setArrived((n) => n + 1));
  }, []);
  const signature = JSON.stringify({ paper, zones, images, values, facts, look });
  React.useLayoutEffect(() => {
    if (!card || !paper || !zones) return;
    const host = document.createElement('div');
    host.style.cssText = `position:absolute;visibility:hidden;left:0;top:0;width:${paper.width}px`;
    card.append(host);
    const next = { ...FLAT };
    for (const name of Object.keys(FLAT) as (keyof ZoneHeights)[]) {
      const zone = zones[name];
      if (isEmptyZone(zone)) continue;
      const drawn = band({ paper, zones: { ...zones, header: zone, differentFirstPage: false }, images, values, facts, typing: false }, 'header', 2, 88);
      Object.assign(drawn.style, { height: '', gridTemplateRows: '', paddingTop: '0', paddingBottom: '0' });
      host.append(drawn);
      next[name] = drawn.offsetHeight;
      for (const img of drawn.querySelectorAll('img')) if (!img.complete) img.addEventListener('load', () => setArrived((n) => n + 1), { once: true });
    }
    host.remove();
    setHeights((held) => (JSON.stringify(held) === JSON.stringify(next) ? held : next));
    // The signature stands for the paper, zones, pictures and values.
  }, [card, signature, arrived]);
  return heights;
}

export function usePageSheets(editor: Editor | null, item: WrittenItem, { version, savedAt, offered, typing, typed, changed, smallest = SMALLEST }: { /** A preview draws smaller sheets than an open page. */ smallest?: number; version: number | undefined; /** The newest save the open document has heard of. */ savedAt: string | undefined; changed?: PageSetup['changed'];/** Header and footer are read and written here. Where not, the sheets draw none. */ offered: boolean; typing: boolean; /** Zones typed and not yet stored. */ typed: Partial<PageZones> | null }) {
  const [frame, setFrame] = React.useState<HTMLDivElement | null>(null);
  const [room, setRoom] = React.useState(0);
  React.useEffect(() => {
    if (!frame) return;
    const sizes = new ResizeObserver(([entry]) => setRoom(entry.contentRect.width));
    sizes.observe(frame);
    return () => sizes.disconnect();
  }, [frame]);

  const stored = item.page;
  const zones = !stored ? null : offered ? { ...zonesOf(stored), ...typed } : nothing();
  const sheetOf = stored ? paperOf(stored) : null;
  // A sheet and its border.
  const across = sheetOf ? sheetOf.width + 2 : 0;
  const scale = sheetOf ? Math.min(1, room / across) : 1;
  const fits = !!sheetOf && scale >= smallest;
  // A scaled box still takes its full size in the layout, so what it no longer covers is taken back as margin.
  const [card, setCard] = React.useState<HTMLDivElement | null>(null);
  const [tall, setTall] = React.useState(0);
  React.useEffect(() => {
    if (!card) return;
    const sizes = new ResizeObserver(() => setTall(card.offsetHeight));
    sizes.observe(card);
    return () => sizes.disconnect();
  }, [card]);
  const drawn: React.CSSProperties | undefined = !fits ? undefined : scale === 1 ? { maxWidth: across } : { width: across, maxWidth: across, margin: 0, marginRight: across * (scale - 1), marginBottom: tall * (scale - 1), transform: `scale(${scale})`, transformOrigin: 'top left' };
  // A zone holds one picture, and there are four zones.
  const ids = zones ? imagesOf(zones) : [];
  const urls = [useImage(ids[0]), useImage(ids[1]), useImage(ids[2]), useImage(ids[3])];

  const images = Object.fromEntries(ids.flatMap((id, i) => (urls[i] ? [[id, urls[i] as string]] : [])));
  const values = { date: savedDay(savedAt ?? item.updatedAt,stored?.size ?? 'A4'), title: item.title, version: version ? `Version ${version}` : '' };
  const facts = factsOf(item);
  const heights = useZoneHeights(card, fits ? sheetOf : null, zones, images, values, facts, item.theme);
  const paper =sheetOf && zones ? roomFor(sheetOf, heights, zones.differentFirstPage) : null;
  const notes = item.toFill?.items.flatMap((i) => (i.kind === 'note' ? (i.pieceIds ?? []) : []));
  const setup = fits && zones ? { paper: paper!, zones, typing, values, facts, images, changed, notes } : null;
  // Drawn again, and the page breaks measured again, only when something in it reads differently or the look changed.
  const signature = JSON.stringify([setup, item.theme]);
  const latest = React.useRef(setup);
  latest.current = setup;
  React.useEffect(() => {
    if (editor && !editor.isDestroyed) showPages(editor.view, latest.current);
  }, [editor, signature]);

  // What a header's picture may take: the width of the text and a third of the page's height.
  const mm = (pixels: number) => (pixels * 25.4) / 96;
  const pictureRoom = sheetOf ? { textMm: mm(sheetOf.width - sheetOf.left - sheetOf.right), tallMm: mm(sheetOf.height / 3) } : undefined;

  return { ref: setFrame, card, cardRef: setCard, style: drawn, scale: fits ? scale : 1, paper: fits ? paper : null, zones, images, values, facts, pictureRoom };
}
