'use client';

import * as React from 'react';

import { Button } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { cn } from '@/lib/utils';

/**
 * A name on one line: a page's inside its h1, or a chat's in its header. While it is cut off it is a button, and hover or
 * keyboard focus shows the whole name in a tooltip. Selecting it runs `onSelect` (rename) or, without one, opens the name
 * in a popover so touch can read it too. While it fits and has nothing to run it is plain text. `textClass` is shared by
 * both forms: a different weight or padding would fit where the other does not, and the two would swap without end.
 */
export function FullTitle({ text, onSelect, className, textClass = 'text-base font-semibold' }: { text: string; onSelect?: () => void; className?: string; textClass?: string }) {
  const box = React.useRef<HTMLSpanElement>(null);
  const [cut, setCut] = React.useState(false);
  React.useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const measure = () => {
      const line = el.querySelector<HTMLElement>('[data-text]');
      if (line) setCut(line.scrollWidth > line.clientWidth + 1);
    };
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(el);
    return () => watch.disconnect();
  }, [text]);
  const line = (
    <span data-text className="block min-w-0 truncate">
      {text}
    </span>
  );
  const button = (
    <Button
      type="button"
      variant="ghost"
      // A cut name has the tooltip; a native title beside it would show a second one.
      title={onSelect && !cut ? `${text} (select to rename)` : undefined}
      onClick={onSelect}
      className={cn('h-auto w-full min-w-0 justify-start p-0 text-left', !onSelect && 'hover:bg-transparent', textClass)}
    >
      {line}
    </Button>
  );
  const whole = (
    <TooltipContent className="max-w-80 break-words">
      {text}
      {onSelect && <span className="block">Select to rename</span>}
    </TooltipContent>
  );
  return (
    <span ref={box} className={cn('block min-w-0', className)}>
      {!cut ? (
        onSelect ? (
          button
        ) : (
          <span className={cn('flex items-center', textClass)}>{line}</span>
        )
      ) : onSelect ? (
        <Tooltip>
          <TooltipTrigger asChild>{button}</TooltipTrigger>
          {whole}
        </Tooltip>
      ) : (
        <Popover>
          <Tooltip>
            <PopoverTrigger asChild>
              <TooltipTrigger asChild>{button}</TooltipTrigger>
            </PopoverTrigger>
            {whole}
          </Tooltip>
          <PopoverContent align="start" aria-label="Full name" className="w-80 max-w-[calc(100vw-2rem)] p-3 text-sm break-words">
            {text}
          </PopoverContent>
        </Popover>
      )}
    </span>
  );
}
