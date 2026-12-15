'use client';

import * as React from 'react';

import { readCappedText } from '@/lib/api/read-capped-text';

type Read = { text: string; complete: boolean };

/**
 * The start of the text behind a preview link, up to `cap` characters. Nothing is read while `url` is empty, so a viewer
 * that is not on screen asks for nothing. A read that settles after the link changed or the view closed is dropped.
 * `missing` says the bytes are gone (the read answered 404), which the view tells apart from a failure to try again.
 */
export function usePreviewText(url: string | undefined, cap: number): { read: Read | null; error: string | null; missing: boolean } {
  const [state, setState] = React.useState<{ url: string; read: Read | null; error: string | null; missing: boolean } | null>(null);
  React.useEffect(() => {
    if (!url) return;
    let live = true;
    readCappedText(url, cap).then(
      (read) => live && setState({ url, read, error: null, missing: false }),
      (e: Error & { status?: number }) => live && setState({ url, read: null, error: e.message, missing: e.status === 404 }),
    );
    return () => {
      live = false;
    };
  }, [url, cap]);
  const mine = state && state.url === url ? state : null;
  return { read: mine?.read ?? null, error: mine?.error ?? null, missing: mine?.missing ?? false };
}
