'use client';

import { FileText, SearchX } from 'lucide-react';

import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { QueryError } from '@/components/shared/query-states';

/** The page of a document type that could not be read: missing from the team, or an error to try again. */
export function TypeNotShown({ query }: { query: { error: unknown; isFetching: boolean; refetch: () => unknown } }) {
  return (
    <PageLayout icon={FileText} title="Document type" backHref="/data/document-types">
      {(query.error as { status?: number } | null)?.status === 404 ? (
        <EmptyState icon={SearchX} title="Document type not found" description="It may belong to another team, or the link is wrong." action={{ label: 'Back to document types', href: '/data/document-types' }} />
      ) : (
        <QueryError what="this document type" onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error as Error} />
      )}
    </PageLayout>
  );
}
