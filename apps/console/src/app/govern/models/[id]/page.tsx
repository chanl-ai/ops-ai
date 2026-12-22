'use client';

import { useParams } from 'next/navigation';

import { InventoryEntryPage } from '@/components/risk/inventory-entry-page';
import { RiskAreaGate } from '@/components/risk/risk-parts';

/** One AI system in the inventory, under the risk_area flag like the rest of the Risk area. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return (
    <RiskAreaGate>
      <InventoryEntryPage id={id} />
    </RiskAreaGate>
  );
}
