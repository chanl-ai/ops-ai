import * as React from 'react';

import { Separator } from '@/components/ui/separator';
import { SidebarTrigger } from '@/components/ui/sidebar';

/**
 * The chat page's one 48px row: the title on the left, the conversation's controls on the right. `shell` is the header's
 * search, What's new and notifications; passing it means the page has no site header, so the sidebar's trigger is drawn
 * here too. The bar is a container, so a control can drop its words by the column's width rather than the window's.
 */
export function ChatBar({ ref, shell, controls, children }: { ref?: React.Ref<HTMLElement>; shell?: React.ReactNode; controls?: React.ReactNode; children: React.ReactNode }) {
  return (
    <header ref={ref} className="@container/chat-bar flex h-12 shrink-0 items-center gap-1 border-b px-1 sm:gap-2 sm:px-3" data-testid="chat-bar">
      {shell && <SidebarTrigger />}
      <div className="flex min-w-0 flex-1 items-center gap-2">{children}</div>
      {shell && (
        <div className="flex shrink-0 items-center">
          {shell}
          {controls && <Separator orientation="vertical" className="ml-1 data-[orientation=vertical]:h-4 max-sm:hidden" />}
        </div>
      )}
      {controls}
    </header>
  );
}
