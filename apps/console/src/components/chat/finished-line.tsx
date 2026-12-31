'use client';

import * as React from 'react';
import { ChevronRight } from 'lucide-react';

import { ChatButton } from '@/components/shared/chat-button';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { cn } from '@/lib/utils';

/**
 * Something the reply finished, as one quiet line. With an icon the line that opens to its details is a small button;
 * without one the arrow before it says so. The details stay in the page while they are closed when `keep` is set, for a
 * reader that needs them without a press.
 */
export function FinishedLine({ icon, line, action, small, keep, testId, children }: { icon?: React.ReactNode; line: React.ReactNode; /** At the line's end, always in sight. */ action?: React.ReactNode; small?: boolean; keep?: boolean; testId?: string; children?: React.ReactNode }) {
  const [open, setOpen] = React.useState(false);
  const text = cn('min-w-0 flex-1 text-left text-muted-foreground [overflow-wrap:anywhere]', small ? 'text-xs' : 'text-sm');
  return (
    <Collapsible open={open} onOpenChange={setOpen}>
      <div className={cn('flex gap-x-2 gap-y-1', icon && children ? 'flex-wrap items-center' : 'items-start')}>
        {icon && children ? (
          <CollapsibleTrigger asChild>
            <ChatButton type="button" variant="outline" className="h-auto min-h-7 max-w-full gap-1.5 py-1 text-left whitespace-normal" data-testid={testId}>
              {icon}
              <span className="min-w-0 [overflow-wrap:anywhere]">{line}</span>
              <ChevronRight className={cn('transition-transform motion-reduce:transition-none', open && 'rotate-90')} aria-hidden />
            </ChatButton>
          </CollapsibleTrigger>
        ) : children ? (
          <CollapsibleTrigger className={cn(text, 'flex items-start gap-2 rounded-sm outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring')} data-testid={testId}>
            <ChevronRight className={cn('mt-0.5 size-4 shrink-0 transition-transform motion-reduce:transition-none', small && 'mt-0', open && 'rotate-90')} aria-hidden />
            <span className="min-w-0 flex-1">{line}</span>
          </CollapsibleTrigger>
        ) : (
          <p className={cn(text, 'flex items-start gap-2')} data-testid={testId}>
            {icon}
            <span className="min-w-0 flex-1">{line}</span>
          </p>
        )}
        {action}
      </div>
      {children && (
        <CollapsibleContent forceMount={keep || undefined} className="pt-2 data-[state=closed]:hidden">
          {keep || open ? children : null}
        </CollapsibleContent>
      )}
    </Collapsible>
  );
}
