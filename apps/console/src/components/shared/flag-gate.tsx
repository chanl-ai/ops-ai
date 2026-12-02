'use client';

import * as React from 'react';
import { notFound } from 'next/navigation';

import { PageSkeleton } from '@/components/shared/page-skeleton';
import { useFlagState } from '@/hooks/flag-queries';
import type { FlagName } from '@/lib/types/flags';

/**
 * A page that exists only while the install turns `flag` on: a skeleton while the answer loads, the not-found page
 * when off. The page's own hooks sit in `children`, so they run only once the flag is known to be on.
 */
export function FlagGate({ flag, children }: { flag: FlagName; children: React.ReactNode }) {
  const state = useFlagState(flag);
  if (state === 'loading') return <PageSkeleton statCards={0} tableRows={4} />;
  if (state === 'off') notFound();
  return <>{children}</>;
}
