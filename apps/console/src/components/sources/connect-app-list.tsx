'use client';

import * as React from 'react';
import Link from 'next/link';
import { Globe, Plug, SearchX, Send } from 'lucide-react';

import { AddAuthConfigButton, TurnOnButton } from '@/components/connections/app-actions';
import { AppStateBadge } from '@/components/connections/app-state-badge';
import { AskAnAdmin } from '@/components/connections/ask-an-admin';
import { ConnectSystemDialog, targetOf } from '@/components/connections/connect-system-dialog';
import { ConnectWindow, connectsInWindow } from '@/components/connections/connect-window';
import { EmptyState } from '@/components/shared/empty-state';
import { QueryError } from '@/components/shared/query-states';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from '@/components/ui/item';
import { Skeleton } from '@/components/ui/skeleton';
import { useKnowledgeOffers } from '@/hooks/connect-app-queries';
import { useSourceKinds } from '@/hooks/knowledge-queries';
import { type SystemCard, useConnectionKinds, useSystems } from '@/hooks/systems-queries';
import { useDebounced } from '@/hooks/use-debounced';
import { appPageHref } from '@/lib/app-links';
import { advanceTo, appListRequest, type AppRow, appRows, listState } from '@/lib/connect-app';
import type { Kinds } from '@/lib/connect-plan';
import { plural } from '@/lib/format';
import { CONNECTED_APPS } from '@/lib/nav';
import type { SourceKindOption } from '@/lib/types/knowledge';

/** Where the team's apps are managed. */
const APPS_HREF = '/data/connectors';
/** The one row that is not an app: nothing signs in, so it has no state. */
const PUSH = { title: 'Pushed by API', text: 'Items your own systems send. No sign-in needed.' };

type Row = AppRow<SystemCard, SourceKindOption>;

const initials = (name: string) =>
  name
    .split(/\s+/)
    .map((w) => w[0] ?? '')
    .join('')
    .slice(0, 2)
    .toUpperCase();

/**
 * Step 1 of Connect an app: every app that offers knowledge, with its state and its one next step, then Pushed by
 * API. The apps are searched on the server (GET /v1/apps?offers=knowledge). A step that is the
 * person's own (Turn on, Set up sign-in, Sign in) is done in place through the dialogs of Connected apps; once the
 * app can be chosen, `onChoose` is called with it and the dialog moves on. Anyone who may not take a step is told
 * whom to ask.
 */
export function ConnectAppList({ open, onChoose }: { open: boolean; onChoose: (kind: SourceKindOption) => void }) {
  const [search, setSearch] = React.useState('');
  const [page, setPage] = React.useState(1);
  const asked = useDebounced(search.trim(), 250);
  const offers = useKnowledgeOffers(open);
  const kinds = useSourceKinds(open);
  const connectionKinds = useConnectionKinds();
  const ids = React.useMemo(() => [...new Set((offers.data ?? []).map((o) => o.source))], [offers.data]);
  const cards = useSystems({ ...appListRequest(asked, page), enabled: open && ids.length > 0 });
  // The app whose next step was started here: when its state lets it be chosen, the dialog moves on with it.
  const [doing, setDoing] = React.useState<string | null>(null);
  const [connecting, setConnecting] = React.useState<SystemCard | null>(null);

  const rows = React.useMemo(() => appRows(offers.data ?? [], cards.data?.data ?? [], kinds.data ?? []), [offers.data, cards.data, kinds.data]);
  // An app with two sources is two rows and one app.
  const apps = cards.data?.pagination?.total ?? 0;
  const pages = cards.data?.pagination?.totalPages ?? 1;
  const push = (kinds.data ?? []).find((k) => k.type === 'push');
  const pushShown = !!push && (!asked || PUSH.title.toLowerCase().includes(asked.toLowerCase()));

  // An app's card changed after a step taken here: what the team may add is read again.
  const refetchKinds = kinds.refetch;
  React.useEffect(() => {
    if (doing) void refetchKinds();
  }, [doing, cards.dataUpdatedAt, refetchKinds]);
  React.useEffect(() => {
    // Not under an open form: moving on would close it before its keys are tested.
    const next = doing && !connecting ? advanceTo(rows, doing) : null;
    if (!next) return;
    setDoing(null);
    onChoose(next);
  }, [doing, connecting, rows, onChoose]);

  const pending = offers.isPending || kinds.isPending || (ids.length > 0 && cards.isPending);
  const failed = offers.isError ? offers : kinds.isError ? kinds : cards.isError ? cards : null;
  const state = listState({ pending, failed: !!failed, offering: ids.length, rows: rows.length, pushShown, search: asked });
  const target = connecting ? targetOf(connecting) : null;
  const find = (text: string) => {
    setSearch(text);
    setPage(1);
  };
  const retry = () => void Promise.all([offers.refetch(), kinds.refetch(), ids.length ? cards.refetch() : null]);

  const action = (r: Row) => {
    if (r.action === 'choose' && r.kind) {
      const kind = r.kind;
      return (
        <Button type="button" size="sm" variant="outline" onClick={() => onChoose(kind)} data-testid={`connect-app-choose-${r.key}`}>
          Choose
        </Button>
      );
    }
    if (r.action === 'ask_admin') return <AskAnAdmin testId={`connect-app-ask-${r.key}`} />;
    if (r.action === 'turn_on')
      return (
        // The button turns an app that asks nothing on by itself; the capture marks which app to move on with.
        <span onClickCapture={() => setDoing(r.card.id)}>
          <TurnOnButton card={r.card} onFirstTurnOn={() => setConnecting(r.card)} testId={`connect-app-turn-on-${r.key}`} />
        </span>
      );
    if (r.action === 'add_auth_config')
      return (
        <span onClickCapture={() => setDoing(r.card.id)}>
          <AddAuthConfigButton appId={r.card.id} variant="default" testId={`connect-app-auth-config-${r.key}`} />
        </span>
      );
    if (r.action === 'fix_auth_config')
      return (
        <Button size="sm" variant="outline" asChild data-testid={`connect-app-fix-${r.key}`}>
          <Link href={appPageHref(r.card.id, 'auth')}>Fix sign-in</Link>
        </Button>
      );
    if (r.action === 'sign_in')
      return (
        <Button type="button" size="sm" onClick={() => (setDoing(r.card.id), setConnecting(r.card))} data-testid={`connect-app-sign-in-${r.key}`}>
          Sign in
        </Button>
      );
    return null;
  };

  const closeConnect = (o: boolean) => {
    if (o) return;
    // Read again first, so a cancelled set-up is not taken for a finished one.
    void Promise.all([cards.refetch(), kinds.refetch()]).then(() => setConnecting(null));
  };
  const all = connectionKinds.data as Kinds | undefined;

  return (
    <div className="flex flex-col gap-3" data-testid="connect-app-list">
      <Input value={search} onChange={(e) => find(e.target.value)} placeholder="Search apps…" aria-label="Search apps" data-testid="connect-app-search" />
      {state === 'loading' ? (
        <div className="flex flex-col gap-2" aria-busy="true" aria-label="Loading the apps" data-testid="connect-app-loading">
          {[0, 1, 2, 3, 4].map((n) => (
            <Skeleton key={n} className="h-14 w-full" />
          ))}
        </div>
      ) : state === 'error' && failed ? (
        <QueryError what="the apps" onRetry={retry} retrying={failed.isFetching} error={failed.error} testId="connect-app-error" />
      ) : state === 'no_match' ? (
        <EmptyState icon={SearchX} title={`No app matches “${asked}”`} description="Try another word, or clear the search to see every app." action={{ label: 'Clear search', onClick: () => find('') }} testId="connect-app-no-match" />
      ) : (
        <>
          {state === 'empty' && (
            <EmptyState icon={Plug} title="No apps offer knowledge yet" description={`An app your team turns on in ${CONNECTED_APPS} shows here with the knowledge it offers.`} action={{ label: `Go to ${CONNECTED_APPS}`, href: APPS_HREF }} testId="connect-app-empty" />
          )}
          <ItemGroup role="list" className="rounded-md border">
            {rows.map((r) => (
              <Item key={r.key} role="listitem" size="sm" className="flex-wrap" data-testid={`connect-app-row-${r.key}`}>
                <ItemMedia variant="icon" aria-hidden>
                  {r.site ? <Globe /> : <span className="text-xs font-medium">{initials(r.title)}</span>}
                </ItemMedia>
                <ItemContent>
                  <ItemTitle className="flex flex-wrap items-center gap-2">
                    {r.title}
                    <AppStateBadge card={r.card} manages={Boolean(r.card.mayManage)} testId={`connect-app-state-${r.key}`} />
                  </ItemTitle>
                  <ItemDescription>{[r.offers, r.why].filter(Boolean).map((t) => `${t.replace(/\.$/, '')}.`).join(' ')}</ItemDescription>
                </ItemContent>
                <ItemActions>{action(r)}</ItemActions>
              </Item>
            ))}
            {pushShown && push && (
              <Item role="listitem" size="sm" className="flex-wrap" data-testid="connect-app-row-push">
                <ItemMedia variant="icon" aria-hidden>
                  <Send />
                </ItemMedia>
                <ItemContent>
                  <ItemTitle>{PUSH.title}</ItemTitle>
                  <ItemDescription>{PUSH.text}</ItemDescription>
                </ItemContent>
                <ItemActions>
                  <Button type="button" size="sm" variant="outline" onClick={() => onChoose(push)} data-testid="connect-app-choose-push">
                    Choose
                  </Button>
                </ItemActions>
              </Item>
            )}
          </ItemGroup>
          {pages > 1 && (
            <div className="flex items-center justify-end gap-2" data-testid="connect-app-pages">
              <span className="mr-auto text-xs text-muted-foreground tabular-nums">
                Page {page} of {pages}
              </span>
              <Button type="button" size="sm" variant="outline" disabled={page <= 1 || cards.isFetching} onClick={() => setPage(page - 1)}>
                Previous
              </Button>
              <Button type="button" size="sm" variant="outline" disabled={page >= pages || cards.isFetching} onClick={() => setPage(page + 1)}>
                Next
              </Button>
            </div>
          )}
          {state !== 'empty' && (
            <p className="text-xs text-muted-foreground" data-testid="connect-app-count">
              {asked ? `${plural(apps, 'app')} found.` : `${plural(apps, 'app')} ${apps === 1 ? 'offers' : 'offer'} knowledge.`}{' '}
              <Link href={APPS_HREF} className="underline underline-offset-2">
                Open {CONNECTED_APPS}
              </Link>
            </p>
          )}
        </>
      )}
      {connecting &&
        (connectsInWindow(connecting, all) && all ? (
          <ConnectWindow card={connecting} kinds={all} stay open onOpenChange={closeConnect} />
        ) : (
          target && <ConnectSystemDialog target={target} mode="connect" open onOpenChange={closeConnect} />
        ))}
    </div>
  );
}
