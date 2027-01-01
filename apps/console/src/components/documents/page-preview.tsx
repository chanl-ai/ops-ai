import * as React from 'react';
import { ImageIcon } from 'lucide-react';

import { ZoneBand } from '@/components/documents/zone-band';
import type { ChartPiece, Piece } from '@/lib/types/written';
import { factsOf, NO_FACTS, shownFact, type Facts } from '@/lib/written/facts';
import { readInline } from '@/lib/written/inline';
import { markers } from '@/lib/written/lists';
import type { PageSetup } from '@/lib/written/pages';
import { themeVars, type Look } from '@/lib/written/theme';
import { cn } from '@/lib/utils';

import { FACT_TINT } from './part-class';

const Values = React.createContext<Facts>(NO_FACTS);

/** Stored words as they read, each `{name}` as its value or its mark. */
function Words({ text }: { text: string }) {
  const facts = React.useContext(Values);
  return readInline(text).map((n, i) => {
    if (n.type === 'hardBreak') return <br key={i} />;
    const has = (type: string) => n.marks?.some((m) => m.type === type);
    const look = cn(has('bold') && 'font-semibold', has('italic') && 'italic', has('link') && 'text-(--doc-link,var(--primary)) underline');
    if (n.type !== 'field') return <span key={i} className={look}>{n.text}</span>;
    const name = n.attrs?.name as string;
    const { text: shown, missing } = shownFact(name, facts);
    const Tag = missing ? 'mark' : 'span';
    return <Tag key={i} data-field={name} className={cn(look, !missing && FACT_TINT)}>{shown}</Tag>;
  });
}

const words = (text: string) => <Words text={text} />;

/** The strings of one tile, row or party on a line, each field marked. */
const line = (key: number, parts: (string | null | undefined)[], between: string) => (
  <p key={key} className="truncate">
    {parts.filter((p): p is string => !!p).map((p, i) => (
      <React.Fragment key={i}>{i > 0 && between}{words(p)}</React.Fragment>
    ))}
  </p>
);

/** Each falls back to what a document without a look is drawn with. */
const BRAND = '[color:var(--doc-brand,inherit)]';
const HEADING = ['text-2xl font-semibold tracking-tight [font-family:var(--doc-heading-font,inherit)]', 'text-xl font-semibold tracking-tight', 'text-base font-semibold'].map((size) => `${size} ${BRAND}`);
const SERIES = ['--chart-1', '--chart-2', '--chart-4'];
/** A cover is in the brand colour on a document without a look too. */
const PLAIN_VARS = themeVars(null);

/** The shape of a chart: its bars, without axes or a tooltip, which nobody reads at this size. */
function ChartShape({ chart }: { chart: ChartPiece }) {
  const most = Math.max(1, ...chart.series.flatMap((s) => s.values.map(Math.abs)));
  return (
    <div className="flex h-28 items-end gap-3 border-b">
      {chart.categories.map((_, c) => (
        <div key={c} className="flex h-full flex-1 items-end gap-1">
          {chart.series.map((s, i) => (
            <span key={i} className="flex-1 rounded-t-sm" style={{ height: `${(Math.abs(s.values[c] ?? 0) / most) * 100}%`, backgroundColor: `var(--doc-chart-${i}, var(${SERIES[i % SERIES.length]}))` }} />
          ))}
        </div>
      ))}
    </div>
  );
}

function Drawn({ piece }: { piece: Piece }) {
  switch (piece.kind) {
    case 'cover':
      return (
        <div className="-mx-8 -mt-8 flex min-h-96 flex-col justify-center gap-2 px-8" style={{ backgroundColor: `var(--doc-brand, ${PLAIN_VARS['--doc-brand']})`, color: `var(--doc-onBrand, ${PLAIN_VARS['--doc-onBrand']})` }}>
          {piece.label && <p className="font-semibold">{words(piece.label)}</p>}
          <p className="text-3xl font-semibold tracking-tight [font-family:var(--doc-heading-font,inherit)]">{words(piece.title)}</p>
          {piece.subtitle && <p className="text-lg">{words(piece.subtitle)}</p>}
          {[...(piece.figures ?? []), ...(piece.facts ?? [])].map((row, i) => line(i, row, ' · '))}
        </div>
      );
    case 'heading':
      return <p className={HEADING[Math.min(piece.level, 3) - 1]}>{words(piece.text)}</p>;
    case 'text':
      return <p>{words(piece.text)}</p>;
    case 'list': {
      const levels = piece.items.map((_, i) => piece.attrs?.levels?.[i] ?? 0);
      const marks = markers(piece.ordered, levels);
      return (
        <ul className="list-none space-y-1 pl-6">
          {piece.items.map((item, i) => <li key={i} data-level={levels[i]} data-mark={marks[i]}>{words(item)}</li>)}
        </ul>
      );
    }
    case 'table':
      return (
        <div>
          {piece.title && <p className={`font-semibold ${BRAND}`}>{words(piece.title)}</p>}
          <div className="grid" style={{ gridTemplateColumns: `repeat(${piece.columns.length}, minmax(0, 1fr))` }}>
            {[piece.columns, ...piece.rows].flatMap((row, r) =>
              row.map((cell, c) => <span key={`${r}-${c}`} className={cn('truncate border-b border-(--doc-line,var(--border)) px-2 py-1', r === 0 && 'font-medium [background-color:var(--doc-brand,var(--muted))] [color:var(--doc-onBrand,inherit)]')}>{words(cell)}</span>),
            )}
          </div>
          {piece.sourceNote && <p className="text-xs text-muted-foreground">{words(piece.sourceNote)}</p>}
        </div>
      );
    case 'chart':
      return (
        <div>
          {piece.title && <p className={`font-semibold ${BRAND}`}>{words(piece.title)}</p>}
          {piece.unit && <p className="text-xs text-muted-foreground">{words(piece.unit)}</p>}
          <ChartShape chart={piece} />
          {piece.sourceNote && <p className="text-xs text-muted-foreground">{words(piece.sourceNote)}</p>}
        </div>
      );
    case 'image':
      return <div className="flex h-28 items-center justify-center rounded-md bg-muted"><ImageIcon className="size-8 text-muted-foreground" /></div>;
    case 'figures':
      return <div>{piece.items.map((t, i) => line(i, [t.label, t.value, t.note], ' · '))}</div>;
    case 'facts':
      return <div>{piece.rows.map((row, i) => line(i, row, ': '))}</div>;
    case 'signature':
      return <div>{piece.parties.map((p, i) => line(i, [p.for, p.name, p.role], ' · '))}</div>;
    default:
      return null;
  }
}

/** The top of a document's first page at half its size. A picture of the page: it is hidden from a screen reader. */
export function PagePreview({ title, pieces, fields, labels, theme, zones }: { title: string; pieces?: Piece[] | null; /** A header and footer to draw above and below, as a sheet draws them. */ zones?: Omit<PageSetup, 'paper'>;/** The values its words name, and their labels. */ fields?: Record<string, string> | null; labels?: Record<string, string> | null; /** The document's own look. With or without one, the page is white when the console is dark, as the document's page is. */ theme?: Look | null }) {
  const fieldInfo = Object.fromEntries(Object.entries(labels ?? {}).map(([name, label]) => [name, { label }]));
  return (
    <Values.Provider value={factsOf({ fields, fieldInfo })}>
    <div aria-hidden style={theme ? themeVars(theme) : undefined} className={cn('light-page h-full overflow-hidden rounded-t-md border border-b-0 shadow-sm', theme ? 'bg-(--doc-paper) font-(family-name:--doc-text-font) text-(--doc-text)' : 'bg-card text-foreground')}>
      <div className="flex w-[200%] origin-top-left scale-50 flex-col gap-3 p-8 text-sm break-words">
        {zones && <ZoneBand edge="header" setup={zones} />}
        {pieces?.length ? pieces.map((piece, i) => <Drawn key={i} piece={piece} />) : <p className={HEADING[0]}>{title}</p>}
        {zones && <ZoneBand edge="footer" setup={zones} />}
      </div>
    </div>
    </Values.Provider>
  );
}
