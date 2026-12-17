'use client';

import { Lock, UserCheck, Users } from 'lucide-react';

import { StopRowClick } from '@/components/shared/form-field';
import { RowOpen } from '@/components/shared/row-open';
import { AccessBadge } from '@/components/status-badges';
import { Switch } from '@/components/ui/switch';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { count } from '@/lib/format';
import type { ModuleOperation, OperationChange } from '@/lib/types/tool-modules';
import { cn } from '@/lib/utils';

import { BindingText, errorTone, pctText } from './module-meta';
import { liveOf } from './staged-text';

/** How a call to this operation is supervised, in one line: the service's answer for the team in view. */
export function SupervisionText({ op }: { op: Pick<ModuleOperation, 'access' | 'approvers' | 'answer' | 'waits' | 'liveAnswer' | 'liveApprovers'> }) {
  // What calls run right now: a looser change waiting for Security does not show here until it is decided.
  const live = liveOf(op);
  if (op.access === 'write' && live.approvers === 2)
    return (
      <span className="inline-flex items-center gap-1 text-xs whitespace-nowrap text-warning-text">
        <Users className="size-3.5" /> Two approvals
      </span>
    );
  if (op.access === 'read') return <span className="text-xs text-muted-foreground">None</span>;
  if (!live.answer) return <span className="text-xs whitespace-nowrap text-muted-foreground">Follows the app</span>;
  if (!live.waits) return <span className="text-xs whitespace-nowrap text-muted-foreground">Runs without asking</span>;
  return (
    <span className="inline-flex items-center gap-1 text-xs whitespace-nowrap text-warning-text">
      <UserCheck className="size-3.5" /> {live.answer === 'person' ? 'Asks the person' : 'Asks a reviewer'}
    </span>
  );
}

/** The module's operations; a row opens the operation (its name is the row's one tab stop, a link to `hrefOf`), the switch exposes or hides it (a staged change). */
/** `stagedCalls` names operations whose call (method, path or body) is staged: the row shows the staged call, labelled, since calls still run the published one. */
export function OperationsTable({ operations, onOpen, hrefOf, onToggle, toggling, stagedCalls, staged }: { operations: ModuleOperation[]; onOpen: (op: ModuleOperation) => void; hrefOf: (op: ModuleOperation) => string; onToggle: (op: ModuleOperation, enabled: boolean) => void; toggling: boolean; stagedCalls?: Set<string>; staged?: OperationChange[] }) {
  return (
    <div className="overflow-x-auto rounded-md border bg-card">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Operation</TableHead>
            <TableHead>Access</TableHead>
            <TableHead>Record binding</TableHead>
            <TableHead>Approval · limit</TableHead>
            <TableHead className="text-right">Workflows</TableHead>
            <TableHead className="text-right">Calls · 24h</TableHead>
            <TableHead>Exposed</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {operations.map((o) => (
            <TableRow
              key={o.id}
              className="cursor-pointer"
              onClick={(e) => {
                // The name cell's own link navigates; opening as well would push the address twice.
                if (!(e.target as HTMLElement).closest('a[href]')) onOpen(o);
              }}
            >
              <TableCell className={cn('w-72 max-w-72', !o.enabled && 'opacity-60')} title={`${o.name}: ${o.description}${o.method ? ` (${o.method} ${o.path})` : ''}`}>
                <RowOpen href={hrefOf(o)}>
                  <code className="block truncate font-mono text-[13px] font-medium">{o.name}</code>
                  <div className="text-xs text-muted-foreground break-words whitespace-normal">{o.description}</div>
                  {o.method && (
                    <div className="truncate font-mono text-[11px] text-muted-foreground">
                      {o.method} {o.path}
                      {stagedCalls?.has(o.name) && <span className="font-sans text-warning-text"> · staged, not yet called</span>}
                    </div>
                  )}
                </RowOpen>
                {!o.enabled && <div className="text-xs text-muted-foreground">Hidden: calls are refused</div>}
              </TableCell>
              <TableCell>
                <AccessBadge access={o.access} />
              </TableCell>
              <TableCell>
                {o.binding ? (
                  <span className="inline-flex items-center gap-1">
                    <Lock className="size-3 text-muted-foreground" />
                    <BindingText binding={o.binding} />
                  </span>
                ) : (
                  <BindingText binding={null} />
                )}
              </TableCell>
              <TableCell>
                <SupervisionText op={o} />
                <div className="text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                  {o.rateLimitPerMin} a minute{o.amountMax ? ` · up to $${count(o.amountMax)}` : ''}
                </div>
              </TableCell>
              <TableCell className="text-right tabular-nums">{o.approvedWorkflows}</TableCell>
              <TableCell className="text-right whitespace-nowrap tabular-nums">
                {count(o.calls24h)}
                <div className={cn('text-xs', o.calls24h ? errorTone(o.errorRate) : 'text-muted-foreground')}>{o.calls24h ? `${pctText(o.errorRate)} errors` : 'No calls'}</div>
              </TableCell>
              <TableCell>
                <StopRowClick align="start">
                  <Switch checked={o.enabled} disabled={toggling} onCheckedChange={(v) => onToggle(o, v)} aria-label={`${o.enabled ? 'Hide' : 'Expose'} ${o.name}`} />
                </StopRowClick>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
