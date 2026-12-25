import * as React from 'react';

// A sheet drawn in place, for a test that reads what a sheet holds: the real one draws through a portal, which has no
// place to draw outside a browser. An open sheet draws its parts in order; a closed one draws nothing, as the real one.

type Part = { children?: React.ReactNode; className?: string; 'data-testid'?: string };

const part = (slot: string) =>
  function PlainPart({ children, className, 'data-testid': testId }: Part) {
    return (
      <div data-slot={slot} className={className} data-testid={testId}>
        {children}
      </div>
    );
  };

export function Sheet({ open, children }: { open?: boolean; children?: React.ReactNode }) {
  return open ? <>{children}</> : null;
}
export const SheetTrigger = part('sheet-trigger');
export const SheetClose = part('sheet-close');
export const SheetContent = part('sheet-content');
export const SheetHeader = part('sheet-header');
export const SheetFooter = part('sheet-footer');
export const SheetTitle = part('sheet-title');
export const SheetDescription = part('sheet-description');
