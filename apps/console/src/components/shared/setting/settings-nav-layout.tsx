'use client';

import * as React from 'react';
import { AlertCircle } from 'lucide-react';
import { useSearchParams } from 'next/navigation';

import { Sidebar, SidebarMenu, SidebarMenuButton, SidebarMenuItem } from '@/components/ui/sidebar';

export interface SettingsGroup {
  /** The `id` of the group's SettingsSection. */
  id: string;
  title: string;
  /** A change not saved yet. */
  unsaved?: boolean;
  /** A value a save would refuse. */
  invalid?: boolean;
}

/** The element that scrolls `el`: the console scrolls its content column, not the window. */
function scrollerOf(el: HTMLElement) {
  for (let up = el.parentElement; up; up = up.parentElement) if (/(auto|scroll)/.test(getComputedStyle(up).overflowY)) return up;
  return document.documentElement;
}

/**
 * A settings page (UI8): its groups listed on the left, the settings scrolling on the right. Below 1024px the groups
 * are a row above the settings that scrolls sideways. The group in view is marked; a dot marks a group with a change not
 * saved, an alert one with a value to correct. The groups are links because a read-only page draws its settings in a
 * disabled fieldset, which turns every button in it off. `?section=<id>` in the address opens the page at that group.
 */
export function SettingsNavLayout({ groups, children, testId }: { groups: SettingsGroup[]; children: React.ReactNode; testId?: string }) {
  const nav = React.useRef<HTMLDivElement>(null);
  const strip = React.useRef<HTMLDivElement>(null);
  const body = React.useRef<HTMLDivElement>(null);
  const asked = useSearchParams().get('section');
  const [active, setActive] = React.useState(groups[0]?.id);
  // A group near the end cannot reach the top of the page, so the one a person chose stays marked until they scroll.
  const chosen = React.useRef<string | null>(null);
  const ids = groups.map((g) => g.id).join(' ');

  React.useEffect(() => {
    const box = nav.current;
    if (!box) return;
    const scroller = scrollerOf(box);
    const mark = () => {
      if (chosen.current) return setActive(chosen.current);
      const list = ids.split(' ');
      const row = box.offsetWidth > box.parentElement!.clientWidth / 2;
      const line = scroller.getBoundingClientRect().top + (row ? box.offsetHeight : 0) + 96;
      const atEnd = scroller.scrollTop > 0 && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2;
      const passed = list.filter((id) => (document.getElementById(id)?.getBoundingClientRect().top ?? Infinity) <= line);
      setActive((atEnd ? list.at(-1) : passed.at(-1)) ?? list[0]);
    };
    const release = () => (chosen.current = null);
    scroller.addEventListener('scroll', mark, { passive: true });
    const byHand = ['wheel', 'touchmove', 'keydown', 'pointerdown'] as const;
    byHand.forEach((name) => scroller.addEventListener(name, release, { passive: true }));
    return () => {
      scroller.removeEventListener('scroll', mark);
      byHand.forEach((name) => scroller.removeEventListener(name, release));
    };
  }, [ids]);

  // The marked group is brought into view in the row, without moving the page.
  React.useEffect(() => {
    const row = strip.current;
    const item = row?.querySelector<HTMLElement>('[aria-current=true]');
    if (row && item && row.scrollWidth > row.clientWidth) row.scrollBy({ left: item.getBoundingClientRect().left - row.getBoundingClientRect().left - (row.clientWidth - item.offsetWidth) / 2 });
  }, [active]);

  const show = React.useCallback((id: string, smooth: boolean) => {
    const section = document.getElementById(id);
    if (!section || !nav.current) return;
    const scroller = scrollerOf(nav.current);
    chosen.current = id;
    setActive(id);
    // Not scrollIntoView: it also scrolls the console's clipped outer frame, which a person cannot scroll back.
    scroller.scrollBy({
      top: section.getBoundingClientRect().top - scroller.getBoundingClientRect().top - parseFloat(getComputedStyle(section).scrollMarginTop),
      behavior: smooth && !window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'auto',
    });
    section.focus({ preventScroll: true });
  }, []);

  // A query and not a hash: the router answers a hash with scrollIntoView, which moves the clipped outer frame.
  React.useEffect(() => {
    if (!asked || !body.current) return;
    show(asked, false);
    // A group above still loading grows and pushes this one down: it is put back until the person moves the page.
    const grown = new ResizeObserver(() => chosen.current === asked && show(asked, false));
    grown.observe(body.current);
    return () => grown.disconnect();
  }, [asked, show]);

  return (
    <div className="grid min-w-0 gap-4 lg:grid-cols-[14rem_minmax(0,1fr)] lg:gap-6" data-testid={testId}>
      <Sidebar
        ref={nav}
        collapsible="none"
        role="navigation"
        aria-label="Settings groups"
        className="sticky top-0 z-10 h-auto w-full min-w-0 self-start bg-background lg:top-4 lg:w-56"
        data-testid="settings-groups"
      >
        {/* The fade at the ends of a scrolling row draws its own background, so the row stands on a solid one. */}
        <div ref={strip} className="scroll-edge-x overflow-x-auto py-2 lg:overflow-visible lg:py-0">
          <SidebarMenu className="w-max flex-row lg:w-full lg:flex-col">
            {groups.map((g) => (
              <SidebarMenuItem key={g.id}>
                <SidebarMenuButton asChild isActive={active === g.id} className="w-auto whitespace-nowrap lg:w-full">
                  <a href={`#${g.id}`} aria-current={active === g.id ? 'true' : undefined} onClick={(e) => { e.preventDefault(); show(g.id, true); }}>
                    {g.title}
                    {g.invalid ? (
                      <>
                        <AlertCircle className="ml-auto text-destructive" aria-hidden />
                        <span className="sr-only">has a value to correct</span>
                      </>
                    ) : (
                      g.unsaved && (
                        <>
                          <i className="ml-auto size-2 shrink-0 rounded-full bg-primary" aria-hidden />
                          <span className="sr-only">has unsaved changes</span>
                        </>
                      )
                    )}
                  </a>
                </SidebarMenuButton>
              </SidebarMenuItem>
            ))}
          </SidebarMenu>
        </div>
      </Sidebar>
      <div ref={body} className="flex min-w-0 max-w-4xl flex-col gap-4">{children}</div>
    </div>
  );
}
