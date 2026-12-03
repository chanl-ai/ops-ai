'use client';

import { RiskOverviewPage } from '@/components/risk/overview-page';
import { RiskAreaGate } from '@/components/risk/risk-parts';

/** AI Risk › Overview; it exists only while the install turns risk_area on, else not found. */
export default function Page() {
  return (
    <RiskAreaGate>
      <RiskOverviewPage />
    </RiskAreaGate>
  );
}
