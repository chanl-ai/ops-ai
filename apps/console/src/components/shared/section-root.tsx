'use client';

import * as React from 'react';
import { notFound, useRouter } from 'next/navigation';

import { Compass } from 'lucide-react';

import { PageLayout } from '@/components/page-layout';
import { useAreas } from '@/components/shared/area-switcher';
import { QueryError } from '@/components/shared/query-states';
import { Skeleton } from '@/components/ui/skeleton';
import { useNavAllows } from '@/hooks/me-queries';
import { AREA_LABEL, type AreaName, firstPageOf, offeredAreas } from '@/lib/nav';

/**
 * The address of a section on its own (/work, /build, /data, /govern): opens the first page of it the person may open,
 * from the same nav table and cells the sidebar reads. A person with no page in the section gets the normal not-found.
 */
export function SectionRoot({ area }: { area: AreaName }) {
  const router = useRouter();
  const allows = useNavAllows();
  const { failed, retry } = useAreas();
  // Until the person's cells answer nothing is offered, which must not read as "no page here".
  const ready = allows({ area: 'chat', action: 'run' }) !== undefined;
  const target = ready && offeredAreas(allows).includes(area) ? firstPageOf(area, allows) : null;
  React.useEffect(() => {
    if (target) router.replace(target);
  }, [target, router]);
  if (ready && !target) notFound();
  // The same failed read the sidebar offers a retry for: without this the skeleton below would show for ever.
  if (failed) return <PageLayout icon={Compass} title={AREA_LABEL[area]}><QueryError what="pages" onRetry={retry} testId="section-root-failed" /></PageLayout>;
  return (
    <PageLayout icon={Compass} title={AREA_LABEL[area]} description="Opening the first page you can use.">
      <Skeleton className="h-8 w-64" data-testid="section-root-loading" />
    </PageLayout>
  );
}
