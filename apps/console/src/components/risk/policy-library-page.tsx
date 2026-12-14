'use client';

import * as React from 'react';
import Link from 'next/link';
import { Library, MessageCircleQuestion } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { TabsList, TabsTrigger } from '@/components/ui/tabs';
import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { PageTabPanel, PageTabs } from '@/components/shared/page-tabs';
import { QueryError } from '@/components/shared/query-states';
import { useKnowledgeBase } from '@/hooks/knowledge-queries';
import { useCanBuild } from '@/hooks/me-queries';
import { useAskRiskCorpus, useRiskCorpus } from '@/hooks/risk-queries';
import { useTabParam } from '@/hooks/use-tab-param';
import { count } from '@/lib/format';

import { ProjectBase } from './project-hub-page';
import { LIBRARY_CLOSES, RiskAskSheet, useReopenAsk } from './risk-ask-sheet';
import { useMakePolicyLibrary } from './team-corpus-card';

const TITLE = 'Policy library';
const DESCRIPTION = 'The team’s own policies and standards. Every Ask reads them.';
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
        <PageSkeleton statCards={0} tableRows={4} showToolbar={false} />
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
            {DESCRIPTION} Set up in <Link href={SETTINGS} className="underline underline-offset-4">Settings, AI Risk</Link>.
          </>
        }
        actions={
          <Button onClick={() => setAsking(true)} title="Ask the Policy library" data-testid="risk-ask-library">
            <MessageCircleQuestion className="size-4" aria-hidden /> Ask library
          </Button>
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
 * Before the team has a library, or once it cannot be read: it is made here, on its own page, where the Portfolio's
 * first step sends the person; Settings, AI Risk keeps the same action. Making it needs permission to create knowledge
 * bases.
 */
function MakeLibrary({ missing }: { missing: boolean }) {
  const { make, isPending, canCreateBase } = useMakePolicyLibrary();
  return (
    <EmptyState
      icon={Library}
      title={missing ? 'The Policy library could not be read' : 'Add your policies first'}
      description={
        missing
          ? 'It was deleted in Knowledge, or your role cannot see it. If it was deleted, make it again and add the team’s documents.'
          : 'Make the Policy library, then add the team’s policies and standards. Ask reads them on every project and from the Portfolio.'
      }
      action={canCreateBase === true ? { label: isPending ? 'Making…' : missing ? 'Make it again' : 'Make the Policy library', onClick: () => void make(), disabled: isPending } : undefined}
      testId="risk-library-empty"
    >
      {canCreateBase === false && <p className="text-xs text-muted-foreground">Making it needs permission to create knowledge bases in this team. Ask a team admin.</p>}
    </EmptyState>
  );
}
