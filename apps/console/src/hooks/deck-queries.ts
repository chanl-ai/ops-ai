'use client';

/** An open deck: its slides on the page, saved as they change, and the layouts a slide may have. */
import * as React from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { nanoid } from 'nanoid';

import { api } from '@/lib/api';
import type { Layout, WrittenItem } from '@/lib/types/written';
import { DeckSaver } from '@/lib/written/deck-saver';
import { holdOpen } from '@/lib/written/open-savers';

import { teamKey, useTeamQuery } from './team-query';

/** Kept with the service's code, so they stay the same for as long as the page is open. */
export const useLayouts = () => useTeamQuery({ queryKey: ['written', 'layouts'], queryFn: () => api.written.layouts(), staleTime: Infinity });

/** `opened` is the deck the page was filled with, `latest` the last one read. */
export function useDeck(opened: WrittenItem, latest: WrittenItem | undefined, layouts: Layout[]) {
  const qc = useQueryClient();
  const [saver] = React.useState(
    () =>
      new DeckSaver({
        item: opened,
        layouts,
        sittingId: nanoid(),
        send: (request) => api.written.edit(opened.id, request),
        read: async () => {
          const item = await api.written.get(opened.id);
          qc.setQueryData(teamKey(['written', 'item', opened.id]), item);
          return item;
        },
      }),
  );
  const state = React.useSyncExternalStore(saver.subscribe, saver.state, saver.state);

  React.useEffect(() => {
    const release = holdOpen(opened.id, () => saver.flush());
    const hidden = () => {
      if (document.visibilityState === 'hidden') void saver.flush();
    };
    document.addEventListener('visibilitychange', hidden);
    return () => {
      document.removeEventListener('visibilitychange', hidden);
      release();
      // A page left in code goes without the leave check, so what is still unsaved is sent here.
      void saver.flush().then(() => qc.invalidateQueries({ queryKey: ['written', 'list'] }));
    };
  }, [opened.id, qc, saver]);

  React.useEffect(() => {
    if (latest) saver.receive(latest);
  }, [latest, saver]);

  return { state, saver, save: React.useCallback(() => saver.flush(), [saver]) };
}
