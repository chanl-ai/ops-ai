'use client';

/** The slides of a deck one under the other, only to read. */
import { QueryError } from '@/components/shared/query-states';
import { Skeleton } from '@/components/ui/skeleton';
import { useLayouts } from '@/hooks/deck-queries';
import type { WrittenItem } from '@/lib/types/written';
import { slidesOf } from '@/lib/written/deck';
import { factsOf } from '@/lib/written/facts';

import { SlideDrawing } from './slide-drawing';

/** `what`: what could not be loaded, in the words of the error. `inert`: a picture, whose words cannot be selected. */
export function SlideList({ item, what, inert, testId }: { item: WrittenItem; what: string; inert?: boolean; testId?: string }) {
  const layouts = useLayouts();
  if (!layouts.data) return layouts.isError ? <QueryError what={what} onRetry={() => void layouts.refetch()} retrying={layouts.isFetching} error={layouts.error} /> : <Skeleton className="aspect-video w-full" />;
  return (
    <ol className="flex flex-col gap-3" inert={inert} data-testid={testId}>
      {slidesOf(item, layouts.data).map((slide, i) => (
        <li key={slide.key} className="overflow-hidden rounded-lg border">
          <SlideDrawing slide={slide} layouts={layouts.data} title={item.title} number={i + 1} theme={item.theme} facts={factsOf(item)} />
        </li>
      ))}
    </ol>
  );
}
