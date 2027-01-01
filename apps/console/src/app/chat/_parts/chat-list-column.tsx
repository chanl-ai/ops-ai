'use client';

import * as React from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { PanelLeftClose, PanelLeftOpen, SquarePen } from 'lucide-react';

import { AllChatsLink, SidebarChats } from '@/components/shell/sidebar-chats';
import { Button } from '@/components/ui/button';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { Sidebar, SidebarContent, SidebarFooter, SidebarHeader, SidebarMenu, SidebarMenuItem } from '@/components/ui/sidebar';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { useIsMobile } from '@/hooks/use-mobile';

function IconAction({ label, children, ...props }: React.ComponentProps<typeof Button> & { label: string }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button variant="ghost" size="icon" className="size-8" aria-label={label} {...props}>
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent side="right">{label}</TooltipContent>
    </Tooltip>
  );
}

function NewChat({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <IconAction label="New chat" asChild>
      <Link href="/chat" onClick={onNavigate} data-testid="chat-list-new">
        <SquarePen className="size-4" />
      </Link>
    </IconAction>
  );
}

/** The column's own content: a heading with New chat and fold, then the chats with search and paging. */
function ChatList({ onNavigate, fold }: { onNavigate?: () => void; fold?: React.ReactNode }) {
  const pathname = usePathname();
  return (
    <>
      <SidebarHeader className="flex-row items-center gap-1 px-3 py-2">
        <h2 className="flex-1 text-sm font-semibold">Chats</h2>
        <NewChat onNavigate={onNavigate} />
        {fold}
      </SidebarHeader>
      <SidebarContent className="px-1">
        <SidebarChats onNavigate={onNavigate} searchable />
      </SidebarContent>
      <SidebarFooter className="border-t px-1 py-1">
        <SidebarMenu>
          <SidebarMenuItem>
            <AllChatsLink active={pathname === '/chat/conversations'} onNavigate={onNavigate} />
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarFooter>
    </>
  );
}

/**
 * The person's chats beside the open conversation, when the main sidebar lists only a Chat link (area tabs off). A
 * strip of two buttons opens the list, as a fixed-width column on desktop and a sheet on a phone. The list is for
 * finding a chat, so it closes once one is picked or started and is never remembered as open.
 * Built as a non-collapsing `Sidebar` inside the app's one sidebar provider (the registry's nested sidebar pattern), so
 * it has no second keyboard shortcut or stored state of the provider's.
 */
export function ChatListColumn() {
  const isMobile = useIsMobile();
  const pathname = usePathname();
  // The page the list was opened on, so it is closed on any other.
  const [openedOn, setOpenedOn] = React.useState<string | null>(null);
  const open = openedOn === pathname;
  const close = () => setOpenedOn(null);

  if (isMobile || !open) {
    return (
      <>
        <nav aria-label="Chats" className="flex w-11 shrink-0 flex-col items-center gap-1 border-r py-2" data-testid="chat-list-strip">
          <IconAction label="Show chats" onClick={() => setOpenedOn(pathname)} data-testid="chat-list-open">
            <PanelLeftOpen className="size-4" />
          </IconAction>
          <NewChat />
        </nav>
        {isMobile && (
          <Sheet open={open} onOpenChange={(next) => setOpenedOn(next ? pathname : null)}>
            <SheetContent side="left" className="w-72 gap-0 bg-sidebar p-0" data-testid="chat-list-sheet">
              <SheetHeader className="sr-only">
                <SheetTitle>Chats</SheetTitle>
                <SheetDescription>Your chats, with search.</SheetDescription>
              </SheetHeader>
              <ChatList onNavigate={close} />
            </SheetContent>
          </Sheet>
        )}
      </>
    );
  }
  return (
    // contain-size: a long list must not stretch the page, or the page scrolls and the list does not.
    <Sidebar collapsible="none" className="w-64 shrink-0 border-r contain-size" aria-label="Chats" data-testid="chat-list-column">
      <ChatList
        onNavigate={close}
        fold={
          <IconAction label="Hide chats" onClick={close} data-testid="chat-list-fold">
            <PanelLeftClose className="size-4" />
          </IconAction>
        }
      />
    </Sidebar>
  );
}
