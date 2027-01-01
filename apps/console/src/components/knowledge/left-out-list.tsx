'use client';

import type { ReactNode } from 'react';
import Link from 'next/link';
import { ChevronRight } from 'lucide-react';

import { documentHref } from '@/components/knowledge/document-sheet';
import { LANE_LABEL } from '@/components/knowledge/passage-score';
import { Row, Rows } from '@/components/shared/surface';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { SheetClose } from '@/components/ui/sheet';
import { pct } from '@/lib/format';
import type { LeftOutChunk } from '@/lib/types/knowledge';

/** The floors do not name their lane in the reply: one equal to the run's meaning floor is that lane's, else keyword's. */
function nearestLane(c: LeftOutChunk, meaningFloor: number): string {
  const meant = c.lanes.meaning !== undefined && Math.abs((c.floor ?? 0) - meaningFloor) < 0.001;
  return meant || c.lanes.keyword === undefined ? 'meaning' : 'keyword';
}

/** Why a chunk that matched was not returned, in a sentence, with the setting that decided it when there is one. */
function why(c: LeftOutChunk, meaningFloor: number, setting: (label: string) => ReactNode): ReactNode {
  const lane = nearestLane(c, meaningFloor);
  switch (c.reason) {
    case 'below_floor':
      return (
        <>
          {LANE_LABEL[lane]} score {pct(c.lanes[lane] ?? 0)}, under the {pct(c.floor ?? 0)} it needs. {setting(`${LANE_LABEL[lane]} floor`)}
        </>
      );
    case 'document_cap':
      return <>Its document already gave as many chunks as it may. {setting('Chunks from one document')}</>;
    case 'limit':
      return 'Past the number of chunks this test returns.';
    case 'reranked_out':
      return 'Re-ranking scored it too low.';
    case 'same_text':
      return 'Another document with the same text is used instead.';
  }
}

/**
 * The chunks that matched a test question and were not returned, best first, each with why. Closed until asked for, and
 * absent when nothing was left out. Only a person who may change the base gets the link to the setting that decided it.
 */
export function LeftOutList({ chunks, kbId, meaningFloor, canSave, onOpen }: { chunks: LeftOutChunk[]; kbId: string; meaningFloor: number; canSave: boolean; onOpen: () => void }) {
  if (!chunks.length) return null;
  const setting = (label: string) =>
    canSave ? (
      <SheetClose asChild>
        <Link href={`/data/knowledge/${kbId}?tab=settings&section=settings-search`} className="underline underline-offset-4" data-testid="pg-left-setting">
          Change {label}
        </Link>
      </SheetClose>
    ) : null;
  return (
    <Collapsible>
      <CollapsibleTrigger className="group flex items-center gap-1 text-sm font-medium focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" data-testid="pg-left-out">
        <ChevronRight className="size-4 transition-transform group-data-[state=open]:rotate-90" aria-hidden />
        Matched, not returned ({chunks.length})
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-2 rounded-md border">
        <Rows testId="pg-left-rows">
          {chunks.map((c, n) => (
            <Row
              key={`${c.itemId}-${c.location}-${n}`}
              wrap
              title={
                <Link href={documentHref(c.itemId, c.page ?? undefined)} onClick={onOpen} className="underline underline-offset-4" data-testid="pg-left-link">
                  {c.title} {c.location && <span className="text-muted-foreground">· {c.location}</span>}
                </Link>
              }
              description={why(c, meaningFloor, setting)}
            />
          ))}
        </Rows>
      </CollapsibleContent>
    </Collapsible>
  );
}
