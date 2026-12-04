'use client';

import { useParams } from 'next/navigation';

import { RiskDraftPage } from '@/components/risk/draft-page';
import { RiskAreaGate } from '@/components/risk/risk-parts';

/** One risk assessment's draft, under the risk_area flag like the rest of the area. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return (
    <RiskAreaGate>
      <RiskDraftPage assessmentId={id} />
    </RiskAreaGate>
  );
}
