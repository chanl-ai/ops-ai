'use client';

import * as React from 'react';

import { Button } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';

/**
 * A page's name on one line, inside its h1. While it is cut off it is a button that opens the whole name, so touch and
 * keyboard can read it; while it fits it is plain text. Both forms keep one font weight: a lighter button would fit where
 * the text does not, and the two would swap without end.
 */
export function FullTitle({ text }: { text: string }) {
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
  return (
    <span ref={box} className="block min-w-0">
      {cut ? (
        <Popover>
          <PopoverTrigger asChild>
            <Button type="button" variant="ghost" title={text} className="h-auto w-full min-w-0 justify-start p-0 text-left text-lg font-semibold hover:bg-transparent">
              <span data-text className="block min-w-0 truncate">
                {text}
              </span>
            </Button>
          </PopoverTrigger>
          <PopoverContent align="start" aria-label="Full name" className="w-80 max-w-[calc(100vw-2rem)] p-3 text-sm break-words">
            {text}
          </PopoverContent>
        </Popover>
      ) : (
        <span data-text className="block truncate">
          {text}
        </span>
      )}
    </span>
  );
}
