'use client';

import * as React from 'react';

import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import type { Cell, WidgetPart } from '@/lib/types/widgets';
import { cn } from '@/lib/utils';
import { toKind } from '@/lib/widgets/kinds';
import { inWords } from '@/lib/widgets/table-columns';

import { pickRenderer, renderersFor } from './widget-registry';
import { FinishedLine } from './finished-line';
import { KindView, PlanLine } from './widgets/kind-view';

/** What the thread lets a shaped widget do; both undefined when the conversation is read-only. */
export interface WidgetActions {
  /** Decides a decision widget's hold; the thread asks for a step-up first when the hold needs one. */
  onDecide?: (holdId: string, approved: boolean, reason?: string) => Promise<unknown>;
  onSubmit?: (values: Record<string, Cell>) => Promise<unknown>;
}

/**
 * One shaped tool result in a message: the registry picks how to draw it, the choice becomes a kind
 * (lib/widgets/kinds.ts), and the kind renderers draw it like any other widget. When the shape has more than one way
 * to draw it (chart or table), a switch between them; the choice lasts as long as the message is on screen. A plan is
 * one small line. So is a table or chart that only backs up the reply (`aside`), as when the reply asks a question or
 * writes a document: it opens to the drawing alone.
 */
export function WidgetView({ part, actions = {}, aside }: { part: WidgetPart; actions?: WidgetActions; aside?: boolean }) {
  const [chosen, setChosen] = React.useState<string>();
  const options = renderersFor(part);
  const resolved = pickRenderer(part, chosen);
  const node = toKind(resolved, part.hint ?? undefined);
  const framed = node.type === 'table' || node.type === 'chart';
  const holdId = part.shape === 'decision' ? part.data.holdId : undefined;
  const title = part.hint?.title && inWords(part.hint.title);
  const attrs = { 'aria-label': title ?? resolved.label, 'data-testid': 'widget', 'data-shape': part.shape, 'data-renderer': resolved.id };
  if (node.type === 'tracker')
    return (
      <section {...attrs}>
        <PlanLine kind="tracker" title={node.title} steps={node.steps} />
      </section>
    );
  if (aside && framed)
    return (
      <section {...attrs}>
        <FinishedLine line={title ?? resolved.label} testId="widget-open">
          <KindView node={node} truncatedFrom={part.hint?.truncatedFrom} />
        </FinishedLine>
      </section>
    );
  return (
    <section className={cn('flex flex-col', framed ? 'overflow-hidden rounded-lg border bg-card' : 'gap-1.5')} {...attrs}>
      {(title || options.length > 1) && node.type !== 'entity' && node.type !== 'form' && (
        <header className={cn('flex items-center gap-2', framed && 'border-b px-3 py-1.5')}>
          <span className="min-w-0 flex-1 truncate text-sm font-medium">{title}</span>
          {options.length > 1 && (
            <ToggleGroup type="single" size="sm" value={resolved.id} onValueChange={(v) => v && setChosen(v)} aria-label="Show as">
              {options.map((o) => (
                <ToggleGroupItem key={o.id} value={o.id} className="flex-none px-2 text-xs">
                  {o.label}
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
          )}
        </header>
      )}
      {/* The frame is this one, so the table inside draws none of its own. */}
      <div className={cn(framed && '[&_[data-testid=table-view]]:rounded-none [&_[data-testid=table-view]]:border-0')}>
        <KindView
          node={node}
          truncatedFrom={part.hint?.truncatedFrom}
          actions={{
            onSubmit: actions.onSubmit,
            onAnswer: holdId && actions.onDecide ? (yes) => actions.onDecide!(holdId, yes) : undefined,
          }}
        />
      </div>
    </section>
  );
}
