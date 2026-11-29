'use client';

import { Sparkles } from 'lucide-react';

import { Skeleton } from '@/components/ui/skeleton';
import { PageLayout } from '@/components/page-layout';
import { NoAccess } from '@/components/shared/query-states';
import { useCan } from '@/hooks/me-queries';

import { ChatBuilder } from './_parts/chat-builder';

/** Draft agent: describe the job, accept each part the chat drafts, try it, then create it (the chat builder). */
export default function DraftAgentPage() {
  const can = useCan('agents', 'create');
  if (can === false)
    return (
      <PageLayout icon={Sparkles} title="Draft agent">
        <NoAccess what="the page that creates agents" back={{ label: 'Back to agents', href: '/build/agents' }} needs={{ area: 'agents', action: 'create' }} />
      </PageLayout>
    );
  if (can === undefined)
    return (
      <PageLayout icon={Sparkles} title="Draft agent">
        <Skeleton className="h-40 w-full" />
      </PageLayout>
    );
  return <ChatBuilder />;
}
