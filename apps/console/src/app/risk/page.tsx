'use client';

import { RiskPortfolioPage } from '@/components/risk/portfolio-page';
import { RiskAreaGate } from '@/components/risk/risk-parts';

/** AI Risk › Portfolio; it exists only while the install turns risk_area on, else not found. */
export default function Page() {
  return (
    <RiskAreaGate>
      <RiskPortfolioPage />
    </RiskAreaGate>
  );
}
