'use client';

import * as React from 'react';
import { useParams } from 'next/navigation';
import { FileText, SearchX, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { DeckPage, DocumentPage } from '@/components/documents/document-page';
import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { NoAccess, QueryError } from '@/components/shared/query-states';
import { useCan } from '@/hooks/me-queries';
import { isDeleted, isOffered, useUndelete, useWrittenItem } from '@/hooks/written-queries';
import { LIBRARY } from '@/lib/nav';
import { errorKind } from '@/lib/session-gate';
import { showsDeleted } from '@/lib/written/deleted';

const BACK = { label: 'Back to Library', href: '/work/library' };

export default function LibraryItemPage() {
  const { id } = useParams<{ id: string }>();
  const query = useWrittenItem(decodeURIComponent(id));
  const undelete = useUndelete();
  const [unsaved, setUnsaved] = React.useState(false);
  const item = query.data;
  const canView = useCan(LIBRARY.area, LIBRARY.action);
  if (canView === false)
    return (
      <PageLayout compact toolbar={null} title="Document">
        <NoAccess what="the library" needs={LIBRARY} />
      </PageLayout>
    );
  // Words not yet stored keep the document on screen, under a notice, so bringing it back stores them.
  if (showsDeleted(isDeleted(query.error), unsaved && !!item))
    return (
      <PageLayout compact toolbar={null} title="Deleted" backHref={BACK.href}>
        <EmptyState
          icon={Trash2}
          title="Deleted"
          description="This document was deleted."
          action={isOffered('undelete') ? { label: 'Bring back', onClick: () => undelete.mutate(decodeURIComponent(id), { onSuccess: () => void query.refetch(), onError: (e) => toast.error('Couldn’t bring it back', { description: e.message }) }) } : BACK}
          testId="document-deleted"
        />
      </PageLayout>
    );
  if (item?.kind === 'document') return <DocumentPage key={item.id} item={item} deleted={isDeleted(query.error)} onUnsaved={setUnsaved} />;
  if (item?.kind === 'deck') return <DeckPage key={item.id} item={item} deleted={isDeleted(query.error)} onUnsaved={setUnsaved} />;
  // A document is its maker's alone, so "not found" never offers another team to look in.
  const missing = !item && query.isError && errorKind(query.error) === 'not_found';
  return (
    <PageLayout compact toolbar={null} title={item?.title ?? 'Document'} backHref={BACK.href}>
      {item ? (
        <EmptyState icon={FileText} title="This can’t be opened here yet" description="Only documents and slides open in the Library today." action={BACK} />
      ) : missing ? (
        <EmptyState icon={SearchX} title="Not found" description="The link may be wrong, or the document is no longer there." action={BACK} testId="query-not-found" />
      ) : query.isError ? (
        <QueryError what="this document" onRetry={() => void query.refetch()} retrying={query.isFetching} error={query.error} back={BACK} />
      ) : (
        <PageSkeleton statCards={0} tableRows={6} />
      )}
    </PageLayout>
  );
}
