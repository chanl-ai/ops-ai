'use client';

import * as React from 'react';
import { Bell, MoreHorizontal, Search, Sparkles } from 'lucide-react';

import { WhatsNew } from '@/components/shared/whats-new';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuShortcut, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { useNotifications } from '@/hooks/notification-queries';
import { useChangelog } from '@/hooks/use-changelog';

import { HeaderNotifications } from './header-notifications';
import { HeaderSearch } from './header-search';

interface MenuProps {
  /** The more button, which panels opened from the menu give the focus back to. */
  button: React.RefObject<HTMLButtonElement | null>;
  children?: React.ReactNode;
}

function Menu({ button, news, onClosed, children }: MenuProps & { news?: string; onClosed?: (e: Event) => void }) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button ref={button} variant="ghost" size="icon" className="relative" aria-label="Chat actions" aria-description={news} data-testid="chat-actions">
          <MoreHorizontal aria-hidden />
          {news && <span className="absolute top-1.5 right-1.5 size-2 rounded-full bg-primary ring-2 ring-background" aria-hidden data-testid="chat-actions-dot" />}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-64" onCloseAutoFocus={onClosed}>
        {children}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

type Panel = 'search' | 'notifications' | 'news';

/** The menu with the app's own three items first, and what they open. */
function AppMenu({ button, children }: MenuProps) {
  const unread = useNotifications().data?.unread ?? 0;
  const { unseen, markSeen } = useChangelog();
  const [panel, setPanel] = React.useState<Panel | null>(null);
  const next = React.useRef<Panel | null>(null);
  const pick = (p: Panel) => () => {
    next.current = p;
    if (p === 'news') markSeen();
  };
  const of = (p: Panel) => ({ open: panel === p, onOpenChange: (open: boolean) => setPanel(open ? p : null), anchor: button });
  return (
    <>
      <Menu
        button={button}
        news={unread ? `${unread} unread` : unseen ? 'New changes' : undefined}
        onClosed={(e) => {
          // Opened once the menu has let go of the focus, or the panel would take its return for a press outside.
          if (!next.current) return;
          e.preventDefault();
          button.current?.focus();
          setPanel(next.current);
          next.current = null;
        }}
      >
        <DropdownMenuItem onSelect={pick('search')} data-testid="header-search">
          <Search aria-hidden /> Search
          <DropdownMenuShortcut>⌘K</DropdownMenuShortcut>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={pick('notifications')} data-testid="header-notifications">
          <Bell aria-hidden /> Notifications
          {unread > 0 && <span className="ml-auto text-xs text-muted-foreground tabular-nums">{unread} new</span>}
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={pick('news')} data-testid="whats-new-trigger">
          <Sparkles aria-hidden /> What’s new
          {unseen && <span className="ml-auto size-2 rounded-full bg-primary" role="img" aria-label="New changes" />}
        </DropdownMenuItem>
        {children && <DropdownMenuSeparator />}
        {children}
      </Menu>
      <HeaderSearch panel={of('search')} />
      <HeaderNotifications panel={of('notifications')} />
      <WhatsNew panel={of('news')} />
    </>
  );
}

/**
 * The chat bar's one more menu. `app`: the page has no site header, so search, notifications and What's new are in it
 * too; like HeaderActions that is drawn once per page, since a second copy would bind ⌘K twice and toast every
 * notification twice.
 */
export function HeaderMenu({ app, button, children }: { app?: boolean; button?: MenuProps['button']; children?: React.ReactNode }) {
  const own = React.useRef<HTMLButtonElement>(null);
  if (app) return <AppMenu button={button ?? own}>{children}</AppMenu>;
  return children ? <Menu button={button ?? own}>{children}</Menu> : null;
}
