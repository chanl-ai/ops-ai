'use client';

import * as React from 'react';
import { useRouter } from 'next/navigation';

import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from '@/components/ui/alert-dialog';
import { buttonVariants } from '@/components/ui/button';
import { useLeaveGuard } from '@/hooks/use-leave-guard';
import { holdLeaving, leaves, type LeaveSave } from '@/lib/leave';

export type { LeaveSave };

const inside = (within: string | undefined, path: string) => !!within && (path === within || path.startsWith(`${within}/`));

/**
 * Holds a person on a page while it has text a save has not stored. With `autosave`, a link to another console page or
 * Back stores the change first and then leaves, with no question; the dialog opens only when that cannot be done.
 * Without it the dialog asks at once. Closing or reloading the tab gets the browser's own question (`useLeaveGuard`).
 * `failed` says the last save did not go through, which the dialog names.
 *
 * The router has no way to hold a navigation, so the link's click is caught before the router sees it. The browser's
 * Back is held with one extra history entry, pushed the first time the page has unsaved text: Back lands on the page's
 * own entry, asks, and either steps on to the page before (saved or discarded) or puts the entry back (keep editing).
 * A move made in code is held only when it asks first (`heldByPage`). `within` names a path whose sub-pages share the
 * form (a record's tabs, drawn by one layout), so moving between them keeps the text and is not held. Each tab is a
 * history entry, so Discard after Back steps past every one of them: stopping on a tab would keep the text the person
 * chose to drop. `param` names the query parameter that says what is being edited, so a link that drops it is held.
 */
export function LeaveGuard({ unsaved, failed, within, param, uploading, autosave }: { unsaved: boolean; failed?: boolean; within?: string; param?: string; /** What is still uploading ("picture"), which staying lets finish. */ uploading?: string; autosave?: LeaveSave }) {
  const router = useRouter();
  const [to, setTo] = React.useState<string | null>(null);
  const [backAsked, setBackAsked] = React.useState(false);
  // Where the person is going once the change is stored; `null` as `to` is the browser's Back. The last place asked for
  // wins, and a page that has gone by another way sends them nowhere.
  const going = React.useRef<{ to: string | null } | null>(null);
  React.useEffect(() => {
    return () => {
      going.current = null;
    };
  }, []);
  // What the last move asked for in place of going to its address, such as signing out.
  const instead = React.useRef<(() => void) | null>(null);
  // Set as the dialog closes because the person is leaving, so Back's extra history entry is not put back.
  const leaving = React.useRef(false);
  useLeaveGuard(unsaved);

  const unsavedNow = React.useRef(unsaved);
  unsavedNow.current = unsaved;
  const entry = React.useRef(false);
  // Set by Discard after Back until the page before the record is reached.
  const dropping = React.useRef(false);
  const auto = React.useRef(autosave);
  auto.current = autosave;

  const ask = React.useCallback((target: string | null) => (target === null ? setBackAsked(true) : setTo(target)), []);
  const go = React.useCallback(
    (target: string | null) => {
      if (target !== null) return instead.current ? instead.current() : router.push(target);
      entry.current = false;
      window.history.back();
    },
    [router],
  );
  const saveThenGo = React.useCallback(
    async (target: string | null, save: LeaveSave['save']) => {
      const asked = going.current;
      going.current = { to: target };
      if (asked) return;
      const stored = await save();
      const next = going.current as { to: string | null } | null;
      going.current = null;
      if (!next) return;
      // Text typed during the save that cannot be sent, such as an emptied required field, is still only on this page.
      if (stored && !(unsavedNow.current && !auto.current?.canSave)) go(next.to);
      else ask(next.to);
    },
    [ask, go],
  );
  const leave = React.useCallback(
    (target: string | null) => {
      const a = auto.current;
      if (!a?.canSave || a.failed) return ask(target);
      void saveThenGo(target, a.save);
    },
    [ask, saveThenGo],
  );
  React.useEffect(() => {
    if (!unsaved || entry.current) return;
    entry.current = true;
    window.history.pushState(window.history.state, '', window.location.href);
  }, [unsaved]);
  React.useEffect(() => {
    const onBack = () => {
      if (dropping.current && inside(within, window.location.pathname)) return window.history.back();
      dropping.current = false;
      if (!entry.current) return;
      if (unsavedNow.current) return leave(null);
      entry.current = false;
      window.history.back();
    };
    window.addEventListener('popstate', onBack);
    return () => window.removeEventListener('popstate', onBack);
  }, [leave, within]);

  React.useEffect(() => {
    if (!unsaved) return;
    const holding = (href: string, then?: () => void) => {
      const url = new URL(href, window.location.href);
      // Another site is the browser's question; the same page (a tab, an anchor) keeps this form mounted.
      if (!leaves(new URL(window.location.href), url, { within, param })) return false;
      instead.current = then ?? null;
      leave(`${url.pathname}${url.search}${url.hash}`);
      return true;
    };
    const hold = (e: MouseEvent) => {
      // A click that opens a new tab or window leaves this page as it is.
      if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const link = e.target instanceof Element ? e.target.closest<HTMLAnchorElement>('a[href]') : null;
      if (!link || (link.target && link.target !== '_self') || link.hasAttribute('download')) return;
      if (!holding(link.href)) return;
      e.preventDefault();
      e.stopPropagation();
    };
    window.addEventListener('click', hold, true);
    const release = holdLeaving(holding);
    return () => {
      window.removeEventListener('click', hold, true);
      release();
    };
  }, [unsaved, within, param, leave]);

  return (
    <AlertDialog
      open={to !== null || backAsked}
      onOpenChange={(open) => {
        if (open) return;
        // Keep editing after Back: the page's extra entry is put back so the next Back asks again.
        if (backAsked && !leaving.current) window.history.pushState(window.history.state, '', window.location.href);
        leaving.current = false;
        setTo(null);
        setBackAsked(false);
      }}
    >
      <AlertDialogContent data-testid="leave-guard">
        <AlertDialogHeader>
          <AlertDialogTitle className="text-base">{uploading ? `The ${uploading} is still uploading` : 'Discard changes?'}</AlertDialogTitle>
          <AlertDialogDescription>{uploading ? `Leaving now loses it. Wait until the ${uploading} is in, then leave.` : failed ? 'Your last change couldn’t be saved. Leaving now loses it.' : 'Your changes are not saved. Leaving now loses them.'}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          {autosave?.canSave && (
            <AlertDialogAction
              data-testid="leave-guard-save"
              onClick={() => {
                leaving.current = true;
                void saveThenGo(backAsked ? null : to, autosave.save);
              }}
            >
              Save and leave
            </AlertDialogAction>
          )}
          <AlertDialogAction
            className={buttonVariants({ variant: 'destructive' })}
            data-testid="leave-guard-discard"
            onClick={() => {
              leaving.current = true;
              dropping.current = backAsked;
              go(backAsked ? null : to);
            }}
          >
            Discard changes
          </AlertDialogAction>
          {/* The dialog opens with this button in focus, so Enter stays on the page. */}
          <AlertDialogCancel data-testid="leave-guard-keep">{uploading ? 'Wait' : 'Keep editing'}</AlertDialogCancel>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
