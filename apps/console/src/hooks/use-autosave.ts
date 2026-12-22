'use client';

import * as React from 'react';

import { type AutosaveState, canSend } from '@/lib/autosave';
import type { SaveStatus } from '@/lib/save-state-gate';

/** What to do with a refused save: send the change again on the newest copy, stop with a note, or neither. */
export type Refusal = { resend: true } | { stale: string } | null;

/** How one save ended: `again` means the newest copy was read and the same change may be sent once more. */
type Ended = 'stored' | 'again' | 'refused';

export interface AutosaveOptions<R> {
  /** The change waiting to be saved, as a string that differs whenever the change does; null when nothing waits. */
  waiting: string | null;
  /** The person may edit and every field is valid. */
  enabled: boolean;
  /** The page is reading a newer copy, so a save now would name the old one. */
  paused?: boolean;
  /** Sends the change. Rejects when the save fails. */
  send: () => Promise<R>;
  /** Runs once a save went through, with what `waiting` was when it was sent. */
  onSaved?: (result: R, sent: string) => void;
  /** Classifies a failed save; anything not named here is a plain failure. */
  refusal?: (e: unknown) => Refusal;
  /** Runs for a failure that is neither a resend nor stale, so a page can say which field it was. */
  onError?: (e: unknown) => void;
  /** Reads the newest copy after the person's own write made the save stale; needed for `{ resend: true }`. */
  readNewest?: () => Promise<unknown>;
  /** Anything else that should re-arm the save once it moves, such as the saved copy the patch is read from. */
  settledOn?: unknown;
  delayMs?: number;
}

/** The controls a person types in; leaving one saves what they typed. */
const FIELD = 'input, textarea, select, [contenteditable="true"]';

/** The longest a save waits for the page to draw the copy the last one stored (`settledOn`), which it must name. */
const REDRAW_MAX_MS = 2000;
/** After a save that stored nothing, how long the page gets to draw how it ended. */
const ENDED_MS = 50;

/**
 * The one autosave: when the person leaves a field or the tab, else after 3 seconds with no change, with no dialog and
 * no note per save. A save that fails is not sent
 * again until the change differs or `retry` is pressed. One refused because the page holds an old copy is handled by
 * the page's `refusal`: `{ resend: true }` reads the newest copy once and sends again (the person's own write); `{ stale }`
 * says who saved first and sends nothing until `clearStale`, once the page has reloaded onto their copy.
 */
export function useAutosave<R>(o: AutosaveOptions<R>) {
  const [saving, setSaving] = React.useState(false);
  const [failed, setFailed] = React.useState<{ key: string; message: string } | null>(null);
  const [stale, setStale] = React.useState<string | null>(null);
  const [rereading, setRereading] = React.useState(false);
  // What was last sent again after the person's own write, so one change is sent again once.
  const resent = React.useRef<string | null>(null);
  const latest = React.useRef(o);
  latest.current = o;
  // One save at a time: a second one would name the copy the first is replacing.
  const flight = React.useRef<Promise<Ended> | null>(null);
  // Set from a save that landed until the page draws its copy: what `settledOn` was when it was sent.
  const landed = React.useRef<{ on: unknown } | null>(null);
  const redrawn = React.useRef<(() => void)[]>([]);
  React.useEffect(() => {
    landed.current = null;
    redrawn.current.splice(0).forEach((go) => go());
  }, [o.settledOn]);

  const sendWaiting = React.useCallback(async (): Promise<Ended> => {
    const { waiting: sent, send, onSaved, refusal, readNewest, settledOn } = latest.current;
    if (!sent) return 'stored';
    setSaving(true);
    try {
      const result = await send();
      // The page may have drawn the stored copy before this line, and then there is nothing to wait for.
      if (latest.current.settledOn === settledOn) landed.current = { on: settledOn };
      setFailed(null);
      resent.current = null;
      onSaved?.(result, sent);
      return 'stored';
    } catch (e) {
      const refused = refusal?.(e) ?? null;
      if (refused && 'resend' in refused && readNewest && resent.current !== sent) {
        resent.current = sent;
        setRereading(true);
        await readNewest().catch(() => undefined);
        setRereading(false);
        // Sending again before the page draws the copy just read would name the old one.
        if (latest.current.settledOn === settledOn) landed.current = { on: settledOn };
        return 'again';
      }
      if (refused && 'stale' in refused) {
        setStale(refused.stale);
      } else {
        latest.current.onError?.(e);
        setFailed({ key: sent, message: e instanceof Error ? e.message : 'The change was not saved' });
      }
      return 'refused';
    } finally {
      setSaving(false);
    }
  }, []);

  const gate: AutosaveState = { waiting: o.waiting, enabled: o.enabled, paused: !!o.paused || rereading, saving, stale, failed: failed?.key ?? null };
  const open = canSend(gate);
  const openNow = React.useRef(open);
  openNow.current = open;

  const drawn = React.useCallback(
    () =>
      new Promise<void>((go) => {
        const waited = landed.current;
        const late = setTimeout(() => {
          if (landed.current === waited) landed.current = null;
          go();
        }, waited ? REDRAW_MAX_MS : ENDED_MS);
        if (waited) redrawn.current.push(() => (clearTimeout(late), go()));
      }),
    [],
  );

  // Settles once everything waiting has been sent: a page that leaves after it (a run started) loses no later change.
  const saveNow = React.useCallback(
    async function save(): Promise<Ended> {
      const running = flight.current;
      if (running) {
        const ended = await running;
        await drawn();
        return openNow.current || flight.current ? save() : ended;
      }
      flight.current = (landed.current ? drawn().then(sendWaiting) : sendWaiting()).finally(() => (flight.current = null));
      return flight.current;
    },
    [drawn, sendWaiting],
  );

  /** Sends until nothing waits. True once the service holds everything that was waiting, false when a save was refused. */
  const storeAll = React.useCallback(async (): Promise<boolean> => {
    setFailed(null);
    for (;;) {
      const sent = latest.current.waiting;
      const ended = await saveNow();
      await drawn();
      if (ended === 'refused') return false;
      // A page may still show a stored change as waiting, when the service keeps it in another form.
      if (ended === 'stored' && latest.current.waiting === sent) return true;
      if (!openNow.current && !flight.current) return ended === 'stored';
    }
  }, [drawn, saveNow]);

  React.useEffect(() => {
    if (!open) return;
    const t = setTimeout(() => void saveNow(), o.delayMs ?? 3000);
    return () => clearTimeout(t);
    // Re-armed by a change, and once the last save, a read or a stale notice has settled.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, o.waiting, o.settledOn, saveNow]);

  React.useEffect(() => {
    // A change made while a save is in flight is sent after it.
    const flush = () => {
      if (openNow.current || (flight.current && latest.current.waiting)) void saveNow();
    };
    // After this event's own changes are drawn, so a value the field sets as it is left is in the save.
    const left = (e: FocusEvent) => e.target instanceof Element && e.target.closest(FIELD) && window.setTimeout(flush);
    const hidden = () => document.visibilityState === 'hidden' && flush();
    document.addEventListener('focusout', left);
    document.addEventListener('visibilitychange', hidden);
    return () => {
      document.removeEventListener('focusout', left);
      document.removeEventListener('visibilitychange', hidden);
    };
  }, [saveNow]);

  const failedNow = failed && failed.key === o.waiting ? failed : null;
  const status: SaveStatus = stale ? 'stale' : saving ? 'saving' : failedNow ? 'failed' : o.waiting ? 'unsaved' : 'saved';
  return {
    saveNow,
    status,
    saving,
    /** What the last failed save said, while that change is still the one waiting. */
    error: failedNow?.message ?? null,
    stale,
    /** The page has moved onto the newest copy: saving may start again. */
    clearStale: () => (setStale(null), setFailed(null)),
    retry: () => (setFailed(null), void saveNow()),
    reading: rereading,
    /** What `LeaveGuard` needs to store the change before the person leaves by a link. */
    leave: {
      save: storeAll,
      canSave: o.enabled && (!!o.waiting || saving) && !o.paused && !stale,
      failed: !!failedNow,
    },
  };
}
