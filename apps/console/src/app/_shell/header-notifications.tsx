'use client';

import * as React from 'react';
import { useRouter } from 'next/navigation';
import { toast } from 'sonner';

import { NotificationsBell } from '@/components/header/notifications-bell';
import { useFlag } from '@/hooks/flag-queries';
import type { MenuPanel } from '@/hooks/use-menu-panel';
import { useMarkNotificationsRead, useNotifications } from '@/hooks/notification-queries';
import { askFirst, heldByPage } from '@/lib/leave';
import { SAMPLE_SETTINGS } from '@/lib/settings-tree';
import type { OpsNotification } from '@/lib/types/notifications';

/** The bell, wired to the feed. A notification that arrives after the first load is also shown as a toast. */
export function HeaderNotifications({ panel }: { panel?: MenuPanel }) {
  const router = useRouter();
  const feed = useNotifications();
  const mark = useMarkNotificationsRead();
  // The notification settings page still draws sample data; the bell links to it only with the install flag on.
  const sampleSettings = useFlag(SAMPLE_SETTINGS);
  const seen = React.useRef<Set<string> | null>(null);

  React.useEffect(() => {
    if (!feed.data) return;
    const all = [...feed.data.today, ...feed.data.earlier];
    if (seen.current) {
      for (const n of all.filter((x) => !x.read && !seen.current!.has(x.id)))
        toast(n.title, { description: n.body, action: { label: 'Open', onClick: () => open(n) } });
    }
    seen.current = new Set(all.map((n) => n.id));
  }, [feed.data]);

  const fail = (e: Error) => toast.error('Couldn’t update notifications', { description: e.message });
  function open(n: OpsNotification) {
    // A person who stays has not opened it, so it stays unread.
    askFirst(n.href, (asked) => {
      if (!n.read) mark.mutate([n.id], { onError: fail });
      if (asked || !heldByPage(n.href)) router.push(n.href);
    });
  }

  return (
    <NotificationsBell
      panel={panel}
      feed={feed.data}
      loading={feed.isPending}
      error={feed.isError ? feed.error.message : undefined}
      onRetry={() => feed.refetch()}
      onOpen={open}
      onMarkRead={(id) => mark.mutate([id], { onError: fail })}
      onMarkAllRead={() => mark.mutate('all', { onError: fail })}
      settingsHref={sampleSettings ? '/settings/team/notifications' : undefined}
    />
  );
}
