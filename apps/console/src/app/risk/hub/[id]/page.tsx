'use client';

import { useParams } from 'next/navigation';

import { RiskProjectHubPage } from '@/components/risk/project-hub-page';
import { RiskAreaGate } from '@/components/risk/risk-parts';

/** One risk project's hub, under the risk_area flag like the rest of the area. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return (
    <RiskAreaGate>
      <RiskProjectHubPage projectId={id} />
    </RiskAreaGate>
  );
}
