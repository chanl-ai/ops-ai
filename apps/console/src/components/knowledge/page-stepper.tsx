'use client';

import { ChevronLeft, ChevronRight } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';

// The button's own ring can come out as no outline and no shadow in a dark pane, so the stepper draws its own.
const RING = 'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring';

/**
 * Page N of M with Previous and Next, for a document shown as pages. `floating` is the phone layout: the bar is fixed in
 * the lower third of the screen, 34 px above its bottom edge, with buttons 44 px square and 8 px apart so one thumb
 * reaches both.
 */
export function PageStepper({ page, pages, onPage, floating = false }: { page: number; pages: number; onPage: (n: number) => void; floating?: boolean }) {
  return (
    <div
      className={cn('flex items-center justify-between gap-2', floating && 'fixed inset-x-4 bottom-[34px] z-20 mx-auto w-fit max-w-full gap-4 rounded-full border bg-background p-2 shadow-md')}
      data-testid={floating ? 'document-stepper-floating' : 'document-stepper'}
    >
      <span className="text-sm text-muted-foreground tabular-nums" data-testid="document-page-label">
        Page {page} of {pages}
      </span>
      <div className={cn('flex', floating ? 'gap-2' : 'gap-1')}>
        <Button size="icon" variant="outline" className={cn(RING, floating && 'size-11')} aria-label="Previous page" data-testid="document-page-previous" disabled={page <= 1} onClick={() => onPage(page - 1)}>
          <ChevronLeft className="size-4" />
        </Button>
        <Button size="icon" variant="outline" className={cn(RING, floating && 'size-11')} aria-label="Next page" data-testid="document-page-next" disabled={page >= pages} onClick={() => onPage(page + 1)}>
          <ChevronRight className="size-4" />
        </Button>
      </div>
    </div>
  );
}
