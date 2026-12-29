'use client';

import * as React from 'react';
import { Paperclip } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { plural } from '@/lib/format';

/**
 * The files of a message, drawn by the caller as `children`. Up to two show as they are; three or more fold into one
 * count that opens to all of them, as the chat's knowledge bases do, so a folder's files never push the chat away.
 */
export function FileFold({ count, children, testId, align = 'start' }: { count: number; children: React.ReactNode; testId: string; align?: 'start' | 'end' }) {
  if (count < 3) return children;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button type="button" variant="outline" size="sm" className="font-normal tabular-nums" data-testid={testId}>
          <Paperclip className="size-3 shrink-0 text-muted-foreground" /> {plural(count, 'file')}
        </Button>
      </PopoverTrigger>
      <PopoverContent align={align} aria-label={plural(count, 'attached file')} className="flex max-h-[min(20rem,var(--radix-popover-content-available-height))] w-72 flex-col items-start gap-1.5 overflow-y-auto p-2">
        {children}
      </PopoverContent>
    </Popover>
  );
}
