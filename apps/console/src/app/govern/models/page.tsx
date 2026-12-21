'use client';

import { InventoryPage } from '@/components/risk/inventory-page';
import { RiskAreaGate } from '@/components/risk/risk-parts';

/** The AI inventory, under the risk_area flag like the rest of the Risk area: its entries are risk projects. */
export default function Page() {
  return (
    <RiskAreaGate>
      <InventoryPage />
    </RiskAreaGate>
  );
}
