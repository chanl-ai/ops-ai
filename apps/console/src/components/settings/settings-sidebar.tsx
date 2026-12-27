'use client';

import * as React from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { ArrowLeft, ChevronRight, Search } from 'lucide-react';

import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';

import { Kbd } from '@/components/ui/kbd';
import { Sidebar, SidebarContent, SidebarGroup, SidebarGroupContent, SidebarGroupLabel, SidebarHeader, SidebarMenu, SidebarMenuButton, SidebarInput, SidebarMenuItem, SidebarMenuSub, SidebarMenuSubButton, SidebarMenuSubItem, useSidebar } from '@/components/ui/sidebar';
import { ClosesOnLink } from '@/components/shared/closes-on-link';
import { SidebarRowAction } from '@/components/shared/sidebar-row-action';
import { useFlagOffers } from '@/hooks/flag-queries';
import { useNavAllows } from '@/hooks/me-queries';
import { litSetting, offeredGroups, type SidebarTree } from '@/lib/settings-tree';

/**
 * Folded off-canvas, this sidebar leaves settings with no Back, Find or sections on screen, and the app sidebar starts
 * folded. So it opens while settings is shown, and the app sidebar is folded again on the way out if it was before.
 */
function useOpenWhileShown() {
  const { open, setOpen, isMobile } = useSidebar();
  const wasOpen = React.useRef(open);
  React.useEffect(() => {
    if (isMobile) return;
    const before = wasOpen.current;
    if (!before) setOpen(true);
    return () => {
      if (!before) setOpen(false);
    };
    // Runs on entering and leaving settings only: a person who folds it inside settings keeps it folded there.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isMobile]);
}

/**
 * Replaces the app sidebar while a person is in settings: a back arrow, a Find box (press F) that searches every
 * setting, a flat list of sections, and the person's own items at the bottom.
 */
export function SettingsSidebar({ tree, ...props }: React.ComponentProps<typeof Sidebar> & { tree: SidebarTree }) {
  const pathname = usePathname();
  useOpenWhileShown();
  const [query, setQuery] = React.useState('');
  const find = React.useRef<HTMLInputElement>(null);
  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (e.key.toLowerCase() !== 'f' || e.metaKey || e.ctrlKey || e.altKey) return;
      if (t && (t.isContentEditable || /^(input|textarea|select)$/i.test(t.tagName))) return;
      e.preventDefault();
      find.current?.focus();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, []);
  // A page the person's roles do not open, or whose install flag is off, is not offered, in the tree or in Find
  // (lib/settings-tree.ts `needs` and `flag`).
  const allows = useNavAllows();
  const flagOn = useFlagOffers();
  const hits = tree.find(query).filter((h) => allows(h.needs) === true && flagOn(h.flag));
  const groups = offeredGroups(tree, allows, flagOn);
  // A page this person is not offered lights the Settings title rather than a row (lib/settings-tree.ts `litSetting`).
  const current = litSetting(tree, pathname, groups);
  const link = (href: string) => (href.includes('#') ? href.split('#')[0] : href);

  return (
    <Sidebar collapsible="offcanvas" {...props}>
      <ClosesOnLink>
        <SidebarHeader className="gap-3">
          <div className="flex items-center gap-2 px-1">
            <Link href="/" aria-label="Back to the console" className="flex size-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground">
              <ArrowLeft className="size-4" />
            </Link>
            <Link
              href={tree.home}
              data-active={current === tree.home}
              aria-current={current === tree.home ? 'location' : undefined}
              className="rounded-md px-1 text-sm font-semibold data-[active=true]:bg-sidebar-accent data-[active=true]:text-sidebar-accent-foreground"
            >
              Settings
            </Link>
          </div>
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
            <SidebarInput
              ref={find}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === 'Escape' && (setQuery(''), find.current?.blur())}
              placeholder="Find a setting"
              aria-label="Find a setting"
              data-testid="settings-find"
              className="h-9 bg-card pr-9 pl-8"
            />
            <Kbd className="pointer-events-none absolute top-1/2 right-2 -translate-y-1/2">F</Kbd>
          </div>
        </SidebarHeader>
        <SidebarContent>
          {query.trim() ? (
            <SidebarGroup>
              <SidebarGroupLabel>{hits.length ? `${hits.length} found` : 'Nothing found'}</SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu data-testid="settings-find-results">
                  {hits.map((h) => (
                    <SidebarMenuItem key={`${h.label}-${h.href}`}>
                      <SidebarMenuButton asChild className="h-auto flex-col items-start gap-0 py-1.5">
                        <Link href={h.href} onClick={() => setQuery('')}>
                          <span className="text-sm">{h.label}</span>
                          <span className="text-xs text-muted-foreground">{h.where}</span>
                        </Link>
                      </SidebarMenuButton>
                    </SidebarMenuItem>
                  ))}
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
          ) : (
            groups.map((g) => (
              <SidebarGroup key={g.label}>
                <SidebarGroupLabel>{g.label}</SidebarGroupLabel>
                <SidebarGroupContent>
                  <SidebarMenu>
                    {g.items.map((s) => {
                      const within = (href: string) => href === current;
                      const active = s.children ? s.children.some((c) => within(c.href)) : within(s.href);
                      if (!s.children)
                        return (
                          <SidebarMenuItem key={s.id}>
                            <SidebarMenuButton asChild isActive={active}>
                              <Link href={s.href}>
                                <s.icon />
                                <span>{s.label}</span>
                              </Link>
                            </SidebarMenuButton>
                          </SidebarMenuItem>
                        );
                      // A section folds, open to start with.
                      return (
                        <Collapsible key={s.id} asChild defaultOpen>
                          <SidebarMenuItem>
                            <CollapsibleTrigger asChild>
                              <SidebarMenuButton>
                                <s.icon />
                                <span>{s.label}</span>
                              </SidebarMenuButton>
                            </CollapsibleTrigger>
                            <CollapsibleTrigger asChild>
                              <SidebarRowAction className="data-[state=open]:rotate-90" aria-label={`Show or hide ${s.label}`}>
                                <ChevronRight />
                              </SidebarRowAction>
                            </CollapsibleTrigger>
                            <CollapsibleContent>
                              <SidebarMenuSub>
                                {s.children.map((c) => (
                                  <SidebarMenuSubItem key={c.id}>
                                    <SidebarMenuSubButton asChild isActive={within(c.href)} className="h-auto min-h-7 py-1">
                                      <Link href={c.href}>
                                        <c.icon />
                                        {/* A long name wraps rather than cut off: the sub-row is indented and holds an icon. */}
                                        <span className="overflow-visible! whitespace-normal!">{c.label}</span>
                                      </Link>
                                    </SidebarMenuSubButton>
                                  </SidebarMenuSubItem>
                                ))}
                              </SidebarMenuSub>
                            </CollapsibleContent>
                          </SidebarMenuItem>
                        </Collapsible>
                      );
                    })}
                  </SidebarMenu>
                </SidebarGroupContent>
              </SidebarGroup>
            ))
          )}
          {/* The person's own pages close the one scrolling list rather than sit in a fixed footer, which covered the
              list's last rows until it was scrolled. */}
          {!query.trim() && (
            <SidebarGroup>
              <SidebarGroupLabel>You</SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu>
                  {tree.personal.filter((s) => flagOn(s.flag)).map((s) => (
                    <SidebarMenuItem key={s.id}>
                      <SidebarMenuButton asChild isActive={pathname === link(s.href)}>
                        <Link href={s.href}>
                          <s.icon />
                          <span>{s.label}</span>
                        </Link>
                      </SidebarMenuButton>
                    </SidebarMenuItem>
                  ))}
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
          )}
        </SidebarContent>
      </ClosesOnLink>
    </Sidebar>
  );
}
