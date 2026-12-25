import * as React from 'react';

// Tabs with every panel drawn, for a test that reads a tab that is not the open one: the real tabs draw only the open
// panel. The set says which tab is open (`data-value`), and each tab and panel says its own.

type Part = { children?: React.ReactNode; className?: string; 'data-testid'?: string };

export function Tabs({ value, children, className, 'data-testid': testId }: Part & { value?: string }) {
  return (
    <div data-slot="tabs" data-value={value} className={className} data-testid={testId}>
      {children}
    </div>
  );
}
export function TabsList({ children, className }: Part) {
  return (
    <div role="tablist" className={className}>
      {children}
    </div>
  );
}
export function TabsTrigger({ value, children, className }: Part & { value: string }) {
  return (
    <button type="button" role="tab" data-value={value} className={className}>
      {children}
    </button>
  );
}
export function TabsContent({ value, children, className, 'data-testid': testId }: Part & { value: string }) {
  return (
    <div role="tabpanel" data-value={value} className={className} data-testid={testId}>
      {children}
    </div>
  );
}
