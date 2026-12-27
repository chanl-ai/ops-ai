'use client';

import * as React from 'react';
import { AlertTriangle, CheckCircle2, Loader2 } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import type { DefinitionValidation } from '@/lib/types/engine';
import { cn } from '@/lib/utils';

import { ChecksPanel } from './checks-panel';

/**
 * The working copy's problems in the page header, beside its save state: a count that opens the list, each line
 * naming its step and opening that step's settings. An error stops a publish; a warning never does. Below 1280px it is an
 * icon and a count, and shows only when there is something to read; "No problems" is in the header's menu (WorkflowMenu).
 * Checks that could not be read say so and always show: nothing then says the workflow has no problems.
 */
export function ProblemsChip({
  validation,
  checking,
  failed,
  nodeName,
  onSelectNode,
}: {
  validation: DefinitionValidation | null;
  checking: boolean;
  failed: string | null;
  nodeName: (id: string) => string;
  onSelectNode: (id: string) => void;
}) {
  const [open, setOpen] = React.useState(false);
  const checks = validation?.checks ?? [];
  const errors = checks.filter((c) => c.level === 'error').length;
  const warnings = checks.filter((c) => c.level === 'warning').length;
  const unread = !validation && !!failed;
  const found = errors || warnings;
  const what = errors ? (errors === 1 ? 'problem' : 'problems') : warnings === 1 ? 'warning' : 'warnings';
  const tone = errors ? 'text-destructive-text' : unread || warnings ? 'text-warning-text' : 'text-success-text';
  const Icon = errors || unread || warnings ? AlertTriangle : checking ? Loader2 : CheckCircle2;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button type="button" variant="outline" size="sm" className={cn(errors > 0 && 'border-destructive text-destructive-text', !found && !unread && 'max-xl:hidden')} data-testid="definition-problems" data-errors={errors}>
          <Icon className={cn(tone, !found && !unread && checking && 'animate-spin text-muted-foreground')} />
          {found ? (
            <span className="tabular-nums">
              {found}
              <span className="max-xl:sr-only"> {what}</span>
            </span>
          ) : (
            <span className={unread ? 'max-sm:sr-only' : undefined}>{unread ? 'Checks not read' : checking ? 'Checking…' : 'No problems'}</span>
          )}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-96 max-w-[calc(100vw-2rem)] p-0">
        <ChecksPanel
          validation={validation}
          checking={checking}
          failed={failed}
          nodeName={nodeName}
          onSelectNode={(id) => {
            setOpen(false);
            onSelectNode(id);
          }}
        />
      </PopoverContent>
    </Popover>
  );
}
