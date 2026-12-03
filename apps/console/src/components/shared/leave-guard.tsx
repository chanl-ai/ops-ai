'use client';

import * as React from 'react';
import { useRouter } from 'next/navigation';

import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from '@/components/ui/alert-dialog';
import { buttonVariants } from '@/components/ui/button';
import { useLeaveGuard } from '@/hooks/use-leave-guard';

/**
 * Holds a person on a page while it has text a save has not stored. A link to another console page opens a dialog
 * that asks first; closing or reloading the tab gets the browser's own question (`useLeaveGuard`). `failed` says the
 * last save did not go through, which the dialog names.
 *
 * The router has no way to hold a navigation, so the link's click is caught before the router sees it. The browser's
 * Back is held with one extra history entry, pushed the first time the page has unsaved text: Back lands on the page's
 * own entry, asks, and either steps on to the page before (discard) or puts the entry back (keep editing). A button
 * that navigates in code is not held. `within` names a path whose sub-pages share the form (a record's tabs, drawn
 * by one layout), so moving between them keeps the text and is not held.
 */
export function LeaveGuard({ unsaved, failed, within }: { unsaved: boolean; failed?: boolean; within?: string }) {
  const router = useRouter();
  const [to, setTo] = React.useState<string | null>(null);
  const [backAsked, setBackAsked] = React.useState(false);
  useLeaveGuard(unsaved);

  const unsavedNow = React.useRef(unsaved);
  unsavedNow.current = unsaved;
  const entry = React.useRef(false);
  React.useEffect(() => {
    if (!unsaved || entry.current) return;
    entry.current = true;
    window.history.pushState(window.history.state, '', window.location.href);
  }, [unsaved]);
  React.useEffect(() => {
    const onBack = () => {
      if (!entry.current) return;
      if (unsavedNow.current) return setBackAsked(true);
      entry.current = false;
      window.history.back();
    };
    window.addEventListener('popstate', onBack);
    return () => window.removeEventListener('popstate', onBack);
  }, []);

  React.useEffect(() => {
    if (!unsaved) return;
    const hold = (e: MouseEvent) => {
      // A click that opens a new tab or window leaves this page as it is.
      if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const link = e.target instanceof Element ? e.target.closest<HTMLAnchorElement>('a[href]') : null;
      if (!link || (link.target && link.target !== '_self') || link.hasAttribute('download')) return;
      const url = new URL(link.href, window.location.href);
      // Another site is the browser's question; the same page (a tab, an anchor) keeps this form mounted.
      if (url.origin !== window.location.origin || url.pathname === window.location.pathname) return;
      if (within && (url.pathname === within || url.pathname.startsWith(`${within}/`))) return;
      e.preventDefault();
      e.stopPropagation();
      setTo(`${url.pathname}${url.search}${url.hash}`);
    };
    window.addEventListener('click', hold, true);
    return () => window.removeEventListener('click', hold, true);
  }, [unsaved, within]);

  return (
    <AlertDialog
      open={to !== null || backAsked}
      onOpenChange={(open) => {
        if (open) return;
        // Keep editing after Back: the page's extra entry is put back so the next Back asks again.
        if (backAsked) window.history.pushState(window.history.state, '', window.location.href);
        setTo(null);
        setBackAsked(false);
      }}
    >
      <AlertDialogContent data-testid="leave-guard">
        <AlertDialogHeader>
          <AlertDialogTitle>Discard changes?</AlertDialogTitle>
          <AlertDialogDescription>{failed ? 'Your last change couldn’t be saved. Leaving now loses it.' : 'Your changes are not saved. Leaving now loses them.'}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogAction
            className={buttonVariants({ variant: 'destructive' })}
            data-testid="leave-guard-discard"
            onClick={() => {
              if (backAsked) {
                entry.current = false;
                window.history.back();
              } else if (to !== null) router.push(to);
            }}
          >
            Discard changes
          </AlertDialogAction>
          {/* The dialog opens with this button in focus, so Enter stays on the page. */}
          <AlertDialogCancel data-testid="leave-guard-keep">Keep editing</AlertDialogCancel>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
