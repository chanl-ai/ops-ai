'use client';

import * as React from 'react';

import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';

export const KINDS = ['document', 'deck'] as const;
export type Kind = (typeof KINDS)[number];

/** Documents or Slides over a list, one kind at a time. Without any slides (`shown` false) only the list is drawn. */
export function KindTabs({ kind, onKind, shown, children }: { kind: Kind; onKind: (kind: Kind) => void; shown: boolean; children: React.ReactNode }) {
  if (!shown) return children;
  return (
    <Tabs value={kind} onValueChange={(next) => onKind(next as Kind)}>
      <TabsList>
        <TabsTrigger value="document" data-testid="library-kind-document">Documents</TabsTrigger>
        <TabsTrigger value="deck" data-testid="library-kind-deck">Slides</TabsTrigger>
      </TabsList>
      <TabsContent value={kind}>{children}</TabsContent>
    </Tabs>
  );
}
