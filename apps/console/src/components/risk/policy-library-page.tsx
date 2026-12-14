'use client';

import * as React from 'react';
import Link from 'next/link';
import { Library, LockKeyhole, MessageCircleQuestion } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { TabsList, TabsTrigger } from '@/components/ui/tabs';
import { PageLayout } from '@/components/page-layout';
import { DisabledReason } from '@/components/shared/disabled-reason';
import { EmptyState } from '@/components/shared/empty-state';
import { LoadingButton } from '@/components/shared/loading-button';
import { PageTabPanel, PageTabs } from '@/components/shared/page-tabs';
import { QueryError } from '@/components/shared/query-states';
import { RecordSkeleton } from '@/components/shared/record-skeleton';
import { Note } from '@/components/shared/setting/note';
import { useKnowledgeBase } from '@/hooks/knowledge-queries';
import { useCanBuild, useHolders } from '@/hooks/me-queries';
import { useAskRiskCorpus, useRiskCorpus } from '@/hooks/risk-queries';
import { useTabParam } from '@/hooks/use-tab-param';
import { count } from '@/lib/format';

import { ProjectBase } from './project-hub-page';
import { LIBRARY_CLOSES, RiskAskSheet, useReopenAsk } from './risk-ask-sheet';
import { useMakePolicyLibrary } from './team-corpus-card';

const TITLE = 'Policy library';
const DESCRIPTION = 'The team’s own policies and standards. Ask reads them.';
const SETTINGS = '/settings/team/risk';
const TABS = ['documents', 'sources'] as const;
type Tab = (typeof TABS)[number];
const TAB_WORDS: Record<Tab, string> = { documents: 'Documents', sources: 'Sources' };

/**
 * The team's Policy library (the risk corpus base): its documents and sources, as the Knowledge page shows them, and the
 * Ask that reads it alone. Before it exists the page makes it.
 */
export function PolicyLibraryPage() {
  const corpus = useRiskCorpus();
  const kbId = corpus.data?.state === 'ready' ? (corpus.data.kbId ?? null) : null;
  const kb = useKnowledgeBase(kbId ?? '', kbId !== null);
  const teamCanBuild = useCanBuild();
  const [tab, setTab] = useTabParam(TABS, 'documents');
  const [asking, setAsking] = React.useState(false);
  const ask = useAskRiskCorpus();
  useReopenAsk(() => setAsking(true));

  if (corpus.isPending)
    return (
      <PageLayout icon={Library} title={TITLE} description={DESCRIPTION}>
        <RecordSkeleton />
      </PageLayout>
    );
  if (corpus.isError)
    return (
      <PageLayout icon={Library} title={TITLE} description={DESCRIPTION}>
        <QueryError what="the Policy library" error={corpus.error} onRetry={() => void corpus.refetch()} retrying={corpus.isFetching} testId="risk-library-error" />
      </PageLayout>
    );
  const c = corpus.data;
  if (c.source === 'sample' || kbId === null)
    return (
      <PageLayout icon={Library} title={TITLE} description={DESCRIPTION}>
        {c.source === 'sample' ? (
          <EmptyState icon={Library} title="Shows sample data" description="The Policy library is made on an install that saves projects." testId="risk-library-empty" />
        ) : (
          <MakeLibrary missing={c.state === 'missing'} />
        )}
      </PageLayout>
    );

  // The base's own edit flag decides who can add documents; the team's permission stands in until the base loads.
  const canBuild = kb.data?.canEdit ?? teamCanBuild;
  const empty = (kb.data?.stats.documents ?? c.documents) === 0;
  return (
    <PageTabs value={tab} onValueChange={(t) => setTab(t as Tab)}>
      <RiskAskSheet
        open={asking}
        onOpenChange={setAsking}
        title="Ask the Policy library"
        description="Answers from the team’s own policies and standards, across every project. Nothing is saved."
        ask={ask}
        memoryKey="library"
        testId="risk-ask-library-sheet"
        closes={LIBRARY_CLOSES}
      />
      <PageLayout
        icon={Library}
        title={TITLE}
        description={
          <>
            {DESCRIPTION} Business lines are kept in <Link href={SETTINGS} className="underline underline-offset-4">Settings, AI Risk</Link>.
          </>
        }
        actions={
          // Off, with its reason, until the library holds a document: an Ask before then can only say there is nothing to read.
          <DisabledReason reason={empty ? 'Add a policy first.' : undefined}>
            <Button onClick={() => setAsking(true)} disabled={empty} title={empty ? undefined : 'Ask the Policy library'} data-testid="risk-ask-library">
              <MessageCircleQuestion className="size-4" aria-hidden /> Ask library
            </Button>
          </DisabledReason>
        }
        tabs={
          <TabsList>
            {TABS.map((t) => (
              <TabsTrigger key={t} value={t}>
                {TAB_WORDS[t]}
                {t === 'documents' && kb.data && <span className="ml-1 text-muted-foreground tabular-nums">{count(kb.data.stats.documents)}</span>}
                {t === 'sources' && kb.data && <span className="ml-1 text-muted-foreground tabular-nums">{count(kb.data.sources.length)}</span>}
              </TabsTrigger>
            ))}
          </TabsList>
        }
      >
        <PageTabPanel value={tab}>
          <ProjectBase tab={tab} kb={kb} canBuild={canBuild} />
        </PageTabPanel>
      </PageLayout>
    </PageTabs>
  );
}

/**
 * Before the team has a library (mock-v2 4c), or once its base was deleted in Knowledge (4f): it is made here, where the
 * Portfolio's first step sends the person; Settings, AI Risk keeps the same action. A person who cannot make it is told
 * who can (4d), with no action and no permission code.
 */
function MakeLibrary({ missing }: { missing: boolean }) {
  const { make, isPending, canMake } = useMakePolicyLibrary();
  const holders = useHolders('team', 'manage', canMake === false);
  if (canMake === undefined) return <RecordSkeleton />;
  if (canMake === false) {
    const people = (holders.data?.holders ?? []).map((h) => h.name);
    return (
      <EmptyState
        icon={LockKeyhole}
        title="Only a team admin makes the Policy library"
        description={`${people.length ? `Ask ${listed(people)} to make it.` : 'Ask a team admin to make it.'} You can read it here once it exists.`}
        testId="risk-library-empty"
      />
    );
  }
  const button = (label: string) => (
    <LoadingButton type="button" isLoading={isPending} loadingText="Making…" onClick={() => void make()} data-testid="risk-library-make">
      <Library className="size-4" aria-hidden /> {label}
    </LoadingButton>
  );
  if (missing)
    return (
      <div className="space-y-4">
        <Note tone="warning" title="The Policy library was deleted in Knowledge.">
          Projects keep their own documents, but Ask cannot read the policies until it is made again.
        </Note>
        {button('Make the Policy library again')}
      </div>
    );
  return (
    <EmptyState icon={Library} title="No Policy library yet" description="Make it once, then add the team’s policies and standards. Ask reads them." testId="risk-library-empty">
      {button('Make the Policy library')}
    </EmptyState>
  );
}

/** "a", "a or b", "a, b or c". */
const listed = (names: string[]) => (names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} or ${names[names.length - 1]}`);
