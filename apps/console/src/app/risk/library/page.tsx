'use client';

import { PolicyLibraryPage } from '@/components/risk/policy-library-page';
import { RiskAreaGate } from '@/components/risk/risk-parts';

/** The team's Policy library, under the risk_area flag like the rest of the risk pages. */
export default function Page() {
  return (
    <RiskAreaGate>
      <PolicyLibraryPage />
    </RiskAreaGate>
  );
}
