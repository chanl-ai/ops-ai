'use client';

import type { ReactElement, ReactNode } from 'react';

import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';

/** A header action's label that hides below 640px so a record's actions keep one row; screen readers still read it. */
export function PhoneLabel({ children }: { children: ReactNode }) {
  return <span className="max-sm:sr-only">{children}</span>;
}

/**
 * Names an action whose label hides at phone width (`PhoneLabel`) in the shared tooltip, which hover, keyboard focus and
 * touch all open, as `RecordActions` does for Save. `hint` adds a line at every width; without it the tooltip shows only
 * at phone width, where the label is hidden. The span lets a disabled button still open it.
 */
export function PhoneIconTip({ label, hint, children }: { label: string; hint?: string; children: ReactElement }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span>{children}</span>
      </TooltipTrigger>
      <TooltipContent className={hint ? undefined : 'sm:hidden'}>
        {hint ? (
          <>
            <span className="sm:hidden">{label}: </span>
            {hint}
          </>
        ) : (
          label
        )}
      </TooltipContent>
    </Tooltip>
  );
}
