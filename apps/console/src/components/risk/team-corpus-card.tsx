'use client';

import * as React from 'react';
import Link from 'next/link';
import { toast } from 'sonner';

import { LoadingButton } from '@/components/shared/loading-button';
import { QueryError } from '@/components/shared/query-states';
import { SettingCard } from '@/components/shared/setting/setting-card';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Skeleton } from '@/components/ui/skeleton';
import { useCan } from '@/hooks/me-queries';
import { useCreateRiskCorpus, useRiskCorpus } from '@/hooks/risk-queries';
import { plural } from '@/lib/format';
import { idSpent } from '@/lib/risk-new-project';

const TITLE = 'Policy library';
const DESCRIPTION = 'The team’s own policies and standards. Ask reads it on every project and from the Portfolio.';

/** 20 lowercase letters and digits, the shape the create route takes. */
const newRequestId = () => Array.from(crypto.getRandomValues(new Uint8Array(20)), (b) => (b % 36).toString(36)).join('');

/**
 * The one way to make the team's Policy library, used by its own page and by Settings, AI Risk. The request id is kept
 * until a create succeeds, so a second press after a failure finishes the first one's base instead of making another.
 */
export function useMakePolicyLibrary() {
  const create = useCreateRiskCorpus();
  const canCreateBase = useCan('knowledge', 'create');
  // The route also needs team.manage (the library is the team's setting); either missing means the person cannot make it.
  const canManage = useCan('team', 'manage');
  const canMake = canCreateBase === false || canManage === false ? false : canCreateBase === true && canManage === true ? true : undefined;
  const requestId = React.useRef<string | null>(null);
  const make = async () => {
    requestId.current ??= newRequestId();
    try {
      await create.mutateAsync(requestId.current);
      requestId.current = null;
      toast.success('Made the Policy library', { description: 'Add the team’s policies to it, then Ask reads them.' });
    } catch (e) {
      if (idSpent(e)) requestId.current = null;
      toast.error('Couldn’t make the Policy library', { description: (e as Error).message });
    }
  };
  return { make, isPending: create.isPending, canCreateBase, canMake };
}

/** The team's Policy library in Settings, AI Risk: makes it, and links to it once it exists. */
export function TeamCorpusCard() {
  const corpus = useRiskCorpus();
  const { make, isPending, canCreateBase } = useMakePolicyLibrary();

  if (corpus.isError) return <QueryError what="the Policy library" error={corpus.error} onRetry={() => void corpus.refetch()} retrying={corpus.isFetching} />;
  if (corpus.isPending)
    return (
      <SettingCard id="team-corpus" title={TITLE} description={DESCRIPTION}>
        <Skeleton className="h-9 w-full" />
      </SettingCard>
    );

  const c = corpus.data;
  const button = (label: string) => (
    <LoadingButton type="button" size="sm" isLoading={isPending} loadingText="Making…" disabled={canCreateBase !== true} onClick={() => void make()} data-testid="team-corpus-create">
      {label}
    </LoadingButton>
  );

  return (
    <SettingCard
      id="team-corpus"
      title={TITLE}
      description={DESCRIPTION}
      footerEnd={c.source === 'sample' || c.state === 'ready' ? undefined : button(c.state === 'missing' ? 'Make it again' : 'Make the Policy library')}
    >
      <div className="space-y-3 text-sm" data-testid={`team-corpus-${c.state}`}>
        {c.source === 'sample' && <p className="text-muted-foreground">The Policy library is made on an install that saves projects. This one shows sample data.</p>}
        {c.source === 'stored' && c.state === 'none' && <p className="text-muted-foreground">No Policy library yet. Until there is one, Ask reads only the project’s own documents.</p>}
        {c.source === 'stored' && c.state === 'missing' && (
          <Alert variant="destructive">
            <AlertDescription>
              The Policy library could not be read: it was deleted in Knowledge, or your role cannot see it. If it was deleted, make it again, then add the team’s documents to it.
            </AlertDescription>
          </Alert>
        )}
        {c.state === 'ready' && c.kbId && (
          <p>
            <Link href="/risk/library" className="font-medium underline underline-offset-4" data-testid="team-corpus-link">
              Policy library
            </Link>{' '}
            <span className="text-muted-foreground tabular-nums">· {plural(c.documents ?? 0, 'document')}</span>
          </p>
        )}
        {c.state !== 'ready' && canCreateBase === false && <p className="text-xs text-muted-foreground">Making it needs permission to create knowledge bases in this team. Ask a team admin.</p>}
      </div>
    </SettingCard>
  );
}
