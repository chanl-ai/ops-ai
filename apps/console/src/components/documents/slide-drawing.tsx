'use client';

/** One slide as the PowerPoint file draws it (app/slide.css), to type on or only to read. */
import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { Plus, X } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import type { Layout, Piece, Slot, WrittenItem } from '@/lib/types/written';
import { cn } from '@/lib/utils';
import { isBlank, type DeckSlide } from '@/lib/written/deck';
import type { Facts } from '@/lib/written/facts';
import { coverLines } from '@/lib/written/cover-lines';
import { themeVars } from '@/lib/written/theme';

import { ChartDialog } from './chart-dialog';
import { PictureDialog } from './picture-dialog';
import { SlidePart } from './slide-part';

/** A slide in points, as the PowerPoint file has it. */
const WIDE = 960;
const HIGH = 540;

const PLACES: Record<string, string> = { title: 'Title', label: 'Label', subtitle: 'Subtitle', details: 'Details', picture: 'Picture', points: 'Points', side: 'Side note', left: 'Left', right: 'Right', source: 'Source', figures: 'Figures', message: 'Message', chart: 'Chart', table: 'Table', caption: 'Caption', steps: 'Steps', contact: 'Contact' };
const nameOf = (slot: Slot) => PLACES[slot.id] ?? slot.id;
const KINDS: Record<string, string> = { heading: 'Title', text: 'Text', list: 'List', table: 'Table', chart: 'Chart', image: 'Picture', figures: 'Figures', facts: 'Facts' };
/** Places a slide does well without. Empty, they say what they are for only while the slide is pointed at or typed on. */
const QUIET = ['label', 'subtitle', 'details', 'side', 'source', 'caption', 'contact'];
/** Typed straight away; any other place is first given something to hold. */
const TYPED = ['text', 'heading', 'list'];

/** A slide keeps its own sizes, so only the colours and fonts of a look are taken. */
export const slideLook = (theme: WrittenItem['theme']) => ({ ...themeVars(theme ? { ...theme, textSize: 11 } : theme), '--cover-lines': coverLines(theme) }) as React.CSSProperties;

/** A new part of a kind that is filled where it stands. */
function newPart(kind: string, slot: Slot): Piece {
  if (kind === 'list') return { kind: 'list', ordered: false, items: [''] };
  if (kind === 'table') {
    const row = Array<string>(Math.min(3, slot.columns ?? 3)).fill('');
    return { kind: 'table', columns: row, rows: [row, row] };
  }
  if (kind === 'facts') return { kind: 'facts', rows: [['', ''], ['', '']] };
  if (kind === 'figures') return { kind: 'figures', items: [{ label: '', value: '', note: '' }, { label: '', value: '', note: '' }] };
  return { kind: 'text', text: '' };
}

interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}
const boxOf = (slot: Slot): Box => ({ x: (slot.x * WIDE) / 100, y: (slot.y * HIGH) / 100, w: (slot.w * WIDE) / 100, h: (slot.h * HIGH) / 100 });

/** The sizes the file gives a table's rows and letters, which follow from how many there are. */
function tableSizes(part: Piece | undefined, box: Box): Record<string, string> {
  if (part?.kind !== 'table' && part?.kind !== 'facts') return {};
  const table = part.kind === 'table' ? part : null;
  const rows = part.rows.length + (table ? 1 : 0);
  const across = table ? table.columns.length : 2;
  const room = box.h - (table?.title ? 28.8 : 0) - (table?.sourceNote ? 30 : 0);
  return { '--row': `${Math.min(40.3, room / rows)}px`, '--cell': `${rows <= 7 && across <= 4 ? 18 : across <= 5 ? 16 : 14}px` };
}

export interface SlideDrawingProps {
  slide: DeckSlide;
  layouts: Layout[];
  /** The deck's title and this slide's place in it, at the foot. */
  title: string;
  number: number;
  theme: WrittenItem['theme'];
  facts: Facts;
  editable?: boolean;
  onPart?: (slot: string, part: Piece | null, added?: boolean) => void;
  onEditor?: (editor: Editor, here: boolean) => void;
  onFact?: (name: string, anchor: HTMLElement) => void;
}

export function SlideDrawing({ slide, layouts, title, number, theme, facts, editable = false, onPart, onEditor, onFact }: SlideDrawingProps) {
  const [frame, setFrame] = React.useState<HTMLDivElement | null>(null);
  const [scale, setScale] = React.useState(0);
  React.useLayoutEffect(() => {
    if (!frame) return;
    const measure = () => setScale(frame.clientWidth / WIDE);
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(frame);
    return () => watch.disconnect();
  }, [frame]);
  const [adding, setAdding] = React.useState<{ slot: string; what: 'chart' | 'image' } | null>(null);
  // The place that was just given a part, which takes the cursor.
  const [fresh, setFresh] = React.useState<string | null>(null);
  const layout = layouts.find((l) => l.id === slide.layout);
  const add = (slot: Slot, kind: string) => {
    if (kind === 'chart' || kind === 'image') return setAdding({ slot: slot.id, what: kind });
    setFresh(slot.id);
    onPart?.(slot.id, newPart(kind, slot), true);
  };
  const put = (part: Piece) => adding && onPart?.(adding.slot, part, true);

  return (
    <div ref={setFrame} className="light-page group/slide relative aspect-video w-full overflow-hidden" style={slideLook(theme)} data-look={theme ? '' : undefined} data-testid="slide">
      <div data-slide="" data-dark={layout?.dark || undefined} data-lined={(layout?.id === 'title' && !slide.parts.picture) || undefined} style={{ transform: `scale(${scale})`, '--slide-scale': scale || 1, '--doc-scale': 1.2 } as React.CSSProperties}>
        {layout?.slots.map((slot) => {
          const part = slide.parts[slot.id];
          const has = !!part && !isBlank(part);
          const box = boxOf(slot);
          const behind = slot.w === 100 && slot.h === 100;
          // A place grows over the one beside it that holds nothing.
          if (slot.wideWithout && !slide.parts[slot.wideWithout]) box.w = WIDE - 2 * box.x;
          const beside = layout.slots.some((s) => s.wideWithout === slot.id);
          if (slot.id === 'title' && behind) return null;
          const typed = slot.kinds.length === 1 && TYPED.includes(slot.kinds[0]);
          if (!part && !typed) return editable ? <AddTo key={slot.id} slot={slot} box={box} corner={behind || beside} top={behind} onAdd={(kind) => add(slot, kind)} /> : null;
          if (!has && !editable) return null;
          const aside = !layout.dark && part?.kind === 'text' && (slot.id === 'side' || part.attrs?.style === 'callout');
          const steps = layout.id === 'timeline' && (part?.kind === 'table' || part?.kind === 'list');
          const at = slot.id === 'title' ? 'middle' : slot.id === 'contact' || slot.id === 'details' ? 'bottom' : undefined;
          return (
            <div
              key={slot.id}
              data-slide-place={slot.id}
              data-at={at}
              data-aside={aside || undefined}
              data-steps={steps || undefined}
              data-behind={behind || undefined}
              data-fills={part && ['chart', 'image', 'figures'].includes(part.kind) ? '' : undefined}
              data-stacked={(part?.kind === 'figures' && box.w < 2 * box.h) || undefined}
              className={cn(
                'group/place',
                !behind && 'z-1',
                editable && 'rounded-sm hover:outline-1 hover:outline-border focus-within:outline-1 focus-within:outline-ring',
                editable && !has && QUIET.includes(slot.id) && 'not-focus-within:opacity-0 group-hover/slide:opacity-100 group-focus-within/slide:opacity-100 pointer-coarse:opacity-100',
              )}
              style={{ left: box.x, top: box.y, width: box.w, height: aside ? Math.min(box.h, 172.8) : box.h, '--size': `${slot.size}px`, ...tableSizes(part, box) } as React.CSSProperties}
              // A press on the empty part of a place goes to its words.
              onMouseDown={(e) => {
                if (!editable || e.target !== e.currentTarget) return;
                e.preventDefault();
                e.currentTarget.querySelector<HTMLElement>('.ProseMirror')?.focus();
              }}
            >
              <SlidePart
                key={`${slide.key}-${slide.layout}-${slot.id}`}
                kinds={slot.kinds}
                part={part}
                editable={editable}
                facts={facts}
                label={nameOf(slot)}
                testId={`slide-text-${slot.id}`}
                autoFocus={fresh === slot.id}
                onChange={(next) => onPart?.(slot.id, next)}
                onEditor={onEditor}
                onFact={onFact}
              />
              {editable && !typed && part && (
                <span data-slide-tools="" className={cn('absolute z-10 flex opacity-0 transition-opacity group-focus-within/place:opacity-100 group-hover/place:opacity-100 pointer-coarse:opacity-100', behind ? 'bottom-3 left-3' : '-top-3 -right-3')}>
                  <Button type="button" variant="outline" size="sm" className="rounded-full" aria-label={`Remove ${(KINDS[part.kind] ?? 'part').toLowerCase()}`} title="Remove" onClick={() => onPart?.(slot.id, null)} data-testid={`slide-remove-${slot.id}`}>
                    <X aria-hidden />
                  </Button>
                </span>
              )}
            </div>
          );
        })}
        {layout?.dark && slide.parts.title && !isBlank(slide.parts.title) && <TitleRule slots={layout.slots} />}
        {layout && !layout.dark && (
          <div data-slide-footer="">
            <span className="truncate">{title}</span>
            <span className="tabular-nums">{number}</span>
          </div>
        )}
      </div>
      {editable && (
        <>
          <ChartDialog open={adding?.what === 'chart'} onOpenChange={(open) => !open && setAdding(null)} chart={null} onSave={(chart) => put({ kind: 'chart', ...chart } as Piece)} />
          <PictureDialog open={adding?.what === 'image'} onOpenChange={(open) => !open && setAdding(null)} picture={null} onSave={({ fileId, alt }) => put({ kind: 'image', fileId, alt } as Piece)} />
        </>
      )}
    </div>
  );
}

/** The short line in the accent colour under a title on the brand colour. */
function TitleRule({ slots }: { slots: Slot[] }) {
  const title = slots.find((s) => s.id === 'title');
  if (!title) return null;
  const box = boxOf(title);
  return <div data-slide-rule="" style={{ left: box.x, top: box.y + box.h + 10.8 }} />;
}

/** An empty place that holds more than words: what may stand there, to choose from. */
function AddTo({ slot, box, corner, top, onAdd }: { slot: Slot; box: Box; /** Another place stands over this one, so only a button over the slide offers it. */ corner: boolean; top: boolean; onAdd: (kind: string) => void }) {
  const kinds = slot.kinds.filter((k) => KINDS[k]);
  const name = corner ? nameOf(slot) : kinds.length === 1 ? KINDS[kinds[0]] : 'Add';
  const button = (
    <Button type="button" variant="outline" size="sm" aria-label={name === 'Add' ? `Add to ${nameOf(slot).toLowerCase()}` : `Add ${name.toLowerCase()}`} onClick={kinds.length === 1 ? () => onAdd(kinds[0]) : undefined} data-testid={`slide-add-${slot.id}`}>
      <Plus aria-hidden /> {name}
    </Button>
  );
  const offer =
    kinds.length === 1 ? (
      button
    ) : (
      <DropdownMenu>
        <DropdownMenuTrigger asChild>{button}</DropdownMenuTrigger>
        {/* The part that was chosen takes the cursor. */}
        <DropdownMenuContent onCloseAutoFocus={(e) => e.preventDefault()}>
          {kinds.map((kind) => (
            <DropdownMenuItem key={kind} onSelect={() => onAdd(kind)} data-testid={`slide-add-${slot.id}-${kind}`}>
              {KINDS[kind]}
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
    );
  if (corner)
    return (
      <span data-slide-tools="" className="absolute z-10 origin-top-right opacity-0 transition-opacity group-focus-within/slide:opacity-100 group-hover/slide:opacity-100 has-data-[state=open]:opacity-100 pointer-coarse:opacity-100" style={{ right: top ? 12 : WIDE - box.x - box.w, top: top ? 12 : box.y - 34 }}>
        {offer}
      </span>
    );
  return (
    <div className="absolute flex items-center justify-center rounded-md border border-dashed" style={{ left: box.x, top: box.y, width: box.w, height: box.h }}>
      <span data-slide-tools="">{offer}</span>
    </div>
  );
}
