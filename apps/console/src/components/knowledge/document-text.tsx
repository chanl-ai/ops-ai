'use client';

import * as React from 'react';
import { EyeOff, Info, Sparkles, Undo2 } from 'lucide-react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/ui/switch';
import type { ViewerBox } from '@/components/shared/document-viewer';
import { plural } from '@/lib/format';
import type { ItemText, ItemTextBlock } from '@/lib/types/knowledge';
import { cn } from '@/lib/utils';

import type { LeaveOut } from './leave-out';

/** Why cleaning removes a part of the text, in words. */
const RULE_LABEL: Record<NonNullable<ItemTextBlock['rule']>, string> = {
  furniture: 'Page furniture',
  outside_main: 'Outside the main content',
  repeated_line: 'Repeated across the site',
  boilerplate: 'Boilerplate line',
  left_out: 'Left out by a person',
  sample_data: 'Sample data',
};

/** Shown while a heading or paragraph is pointed at or focused. A touch screen has no hover, so there a text is left out
 *  in the source's settings. */
function LeaveOutButton({ onClick }: { onClick: () => void }) {
  return (
    <Button variant="outline" size="sm" className="absolute top-0 right-0 opacity-0 transition-opacity group-hover/block:opacity-100 focus-visible:opacity-100 pointer-coarse:hidden" onClick={onClick} data-testid="leave-text-out">
      <EyeOff className="size-3.5" /> Leave out
    </Button>
  );
}

/** Shows what cleaning removed from the text below it; absent when it removed nothing. */
export function RemovedTextSwitch({ text, shown, onShown }: { text: ItemText; shown: boolean; onShown: (shown: boolean) => void }) {
  const id = React.useId();
  if (!text.removedCount) return null;
  return (
    <div className="flex items-center gap-2 text-sm">
      <Switch id={id} checked={shown} onCheckedChange={onShown} data-testid="show-removed-text" />
      <label htmlFor={id} className="font-medium">
        Show removed text <span className="font-normal text-muted-foreground tabular-nums">{plural(text.removedCount, 'part')}</span>
      </label>
    </div>
  );
}

/** A paragraph's opening words, for naming its highlight to a screen reader. */
function opening(text: string): string {
  const words = text.split(/\s+/).filter(Boolean);
  return words.slice(0, 6).join(' ') + (words.length > 6 ? '…' : '');
}

/** Every block's places on its page, keyed by the block's id, so selecting a paragraph lights all its lines. */
export function textBoxes(text: ItemText): ViewerBox[] {
  return text.sections.flatMap((s) => s.blocks.flatMap((b) => b.boxes.map((x) => ({ key: b.id, label: `Page ${x.page}: ${opening(b.text)}`, ...x }))));
}

/** The block with this id and the page it sits on, for selecting from a box on the page. */
export function blockById(text: ItemText, id: string): ItemTextBlock | undefined {
  for (const s of text.sections) for (const b of s.blocks) if (b.id === id) return b;
  return undefined;
}

/**
 * What was read from a document, section by section, beside the original. Each paragraph with a place on the page is a button: choosing it
 * selects it and the viewer highlights where it sits. A model's description of a picture is marked so it is not taken
 * for the author's words, and pages left unread say why at the end.
 */
/**
 * A table as it was read: one line per row, cells parted by " | ", the first row its headings. Drawn with spans in a
 * grid, not a table element, because a block is a button and a button holds no table.
 */
function ReadTable({ text }: { text: string }) {
  const rows = text.split('\n').map((row) => row.split(' | '));
  const columns = rows[0]?.length ?? 1;
  return (
    <span role="table" className="grid gap-x-4 text-sm" style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, auto))` }}>
      {rows.map((cells, r) => (
        <span key={r} role="row" className="contents">
          {cells.map((cell, c) => (
            <span
              key={c}
              role={r === 0 ? 'columnheader' : 'cell'}
              className={cn('border-b py-1.5 tabular-nums', r === 0 && 'font-medium text-muted-foreground', r === rows.length - 1 && 'border-b-0')}
            >
              {cell}
            </span>
          ))}
        </span>
      ))}
    </span>
  );
}

export function DocumentText({ text, selected, lit = [], onSelect, drawn = true, leaveOut }: { text: ItemText; selected: string | null; /** Paragraphs highlighted beside the selected one: the rest of a chunk. */ lit?: string[]; onSelect?: (block: ItemTextBlock) => void; drawn?: boolean; /** Offers to leave a block out of the source, or put one back. */ leaveOut?: LeaveOut | null }) {
  const holder = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (!selected) return;
    holder.current?.querySelector(`[data-block="${CSS.escape(selected)}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, [selected]);
  const byModel = text.pages.filter((p) => p.readBy === 'model').map((p) => p.number);
  const lines = text.sections.some((s) => s.blocks.some((b) => b.boxes.length > 1));

  return (
    <div ref={holder} className="flex flex-col gap-4" data-testid="document-text">
      {byModel.length > 0 && (
        <Alert>
          <Sparkles className="size-4" />
          <AlertTitle>{byModel.length === 1 ? `Page ${byModel[0]} has no text. A model read the picture.` : `${byModel.length} pages have no text. A model read their pictures.`}</AlertTitle>
          <AlertDescription>The words marked Read by a model were written by a model looking at the page. Check them against the page before you rely on them.</AlertDescription>
        </Alert>
      )}
      {text.sections.length === 0 && text.status === 'done' && <p className="text-sm text-muted-foreground">{text.paged ? `No text was read from page ${text.page}.` : 'No text was read from this document.'}</p>}
      {text.sections.map((s) => (
        <section key={s.id} className="flex flex-col gap-2" aria-label={s.headingPath.join(' > ') || 'Opening'}>
          <div className="group/block relative flex items-start justify-between gap-3">
            <h3 className="text-sm font-semibold">{s.headingPath.at(-1) ?? 'Opening'}</h3>
            {s.page != null && (
              <Badge variant="outline" className="shrink-0 font-normal tabular-nums">
                p. {s.page}
              </Badge>
            )}
            {leaveOut && s.headingPath.length > 0 && <LeaveOutButton onClick={() => leaveOut.ask(s.headingPath.at(-1)!)} />}
          </div>
          {s.blocks.map((b) => {
            if (b.removed)
              return (
                <div key={b.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 rounded-md border border-dashed bg-muted/40 px-3 py-2" data-testid="removed-text">
                  <del className="min-w-0 flex-1 text-sm wrap-break-word whitespace-pre-line text-muted-foreground">{b.text}</del>
                  {b.rule && (
                    <Badge variant="outline" className="font-normal">
                      {RULE_LABEL[b.rule]}
                      {b.added ? ' · new' : ''}
                    </Badge>
                  )}
                  {leaveOut && b.leftOut && (
                    <Button variant="ghost" size="sm" disabled={leaveOut.busy} onClick={() => leaveOut.putBack(b.leftOut!)} data-testid="put-text-back">
                      <Undo2 className="size-3.5" /> Put back
                    </Button>
                  )}
                </div>
              );
            const on = selected === b.id || lit.includes(b.id);
            const inner = (
              <>
                {b.readBy === 'model' && (
                  <Badge variant="outline" className="mb-1 gap-1 border-success/40 font-normal text-success-text">
                    <Sparkles className="size-3" /> Read by a model{b.page != null ? ` · page ${b.page}` : ''}
                  </Badge>
                )}
                {b.kind === 'table' ? <ReadTable text={b.text} /> : <span className="block">{b.text}</span>}
              </>
            );
            const shape = cn('rounded-md px-2 py-1 text-left text-sm whitespace-pre-line', b.kind === 'table' && 'w-full');
            // Beside the paragraph and not in it, since the paragraph is itself a button.
            const beside = (el: React.ReactElement) =>
              !leaveOut || b.canLeaveOut === false ? (
                el
              ) : (
                <div key={b.id} className="group/block relative flex flex-col">
                  {el}
                  <LeaveOutButton onClick={() => leaveOut.ask(b.text)} />
                </div>
              );
            // A paragraph with no place on a page has nothing to highlight, so it is plain text and not a button.
            if (b.boxes.length === 0 || !onSelect)
              return beside(
                <div key={b.id} data-block={b.id} data-selected={on} className={cn(shape, on && 'bg-primary/10 ring-1 ring-primary/40')}>
                  {inner}
                </div>,
              );
            return beside(
              <button
                key={b.id}
                type="button"
                data-block={b.id}
                aria-pressed={on}
                onClick={() => onSelect(b)}
                className={cn(
                  shape,
                  'transition-colors hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none',
                  on && 'bg-primary/10 ring-1 ring-primary/40 hover:bg-primary/10',
                )}
              >
                {inner}
              </button>,
            );
          })}
        </section>
      ))}
      {text.notes.map((n) => (
        <p key={n} className="flex items-start gap-2 text-xs text-muted-foreground">
          <Info className="mt-0.5 size-3.5 shrink-0" /> {n}
        </p>
      ))}
      {text.paged && drawn && text.sections.length > 0 && (
        <p className="flex items-start gap-2 text-xs text-muted-foreground">
          <Info className="mt-0.5 size-3.5 shrink-0" />
          {lines ? 'Choose a paragraph to highlight its lines on the page, or a highlight to find its paragraph.' : 'Choose a paragraph to highlight where it sits on the page.'}
        </p>
      )}
    </div>
  );
}
