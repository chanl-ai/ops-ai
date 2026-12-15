'use client';

import * as React from 'react';

import { readCappedText } from '@/lib/api/read-capped-text';

type Read = { text: string; complete: boolean };

/**
 * The start of the text behind a preview link, up to `cap` characters. Nothing is read while `url` is empty, so a viewer
 * that is not on screen asks for nothing. A read that settles after the link changed or the view closed is dropped.
 */
export function usePreviewText(url: string | undefined, cap: number): { read: Read | null; error: string | null } {
  const [state, setState] = React.useState<{ url: string; read: Read | null; error: string | null } | null>(null);
  React.useEffect(() => {
    if (!url) return;
    let live = true;
    readCappedText(url, cap).then(
      (read) => live && setState({ url, read, error: null }),
      (e: Error) => live && setState({ url, read: null, error: e.message }),
    );
    return () => {
      live = false;
    };
  }, [url, cap]);
  const mine = state && state.url === url ? state : null;
  return { read: mine?.read ?? null, error: mine?.error ?? null };
}
