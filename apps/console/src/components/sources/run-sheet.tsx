'use client';

import Link from 'next/link';
import { RefreshCw, RotateCcw, Square } from 'lucide-react';

import { ERROR_CLASS_LABEL, RunStatusBadge, stepLabel, triggerLabel, waitingWords } from '@/components/knowledge/knowledge-meta';
import { DetailSheet, type DetailSheetNavigation } from '@/components/shared/detail-sheet';
import { FieldRow, FieldSectionLabel } from '@/components/shared/field-row';
import { LoadingButton } from '@/components/shared/loading-button';
import { labelOf } from '@/components/shared/readable-value';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { count, dateTime, duration, ms } from '@/lib/format';
import type { RunCounts, SyncRun } from '@/lib/types/knowledge';

/** What a run looked at: a sync's listing, or the items a settings rebuild has checked. */
export const runChecked = (r: SyncRun) => r.counts.listed ?? r.counts.checked;

/** How many changes a sync put in Changes to be approved; undefined when none. */
export const runToApprove = (r: SyncRun) => (r.counts.waiting ? `${count(r.counts.waiting)} to approve` : undefined);

/** The model calls and tokens a run's AI steps used, as the run records them; undefined when none ran. */
export function runModelUse(r: SyncRun) {
  const { modelCalls, inputTokens, outputTokens } = r.counts;
  if (!modelCalls) return undefined;
  const tokens = inputTokens !== undefined || outputTokens !== undefined ? ` · ${count(inputTokens ?? 0)} in, ${count(outputTokens ?? 0)} out` : '';
  return `${count(modelCalls)} ${modelCalls === 1 ? 'call' : 'calls'}${tokens}`;
}

const STEP_LABEL: Record<string, string> = { card: 'Cards', questions: 'Likely questions', index: 'Indexing', query: 'Answers' };

/** Each AI step's calls, as the run records them under `modelCalls.<step>`, in the order the run wrote them. */
export function runModelSteps(r: SyncRun): [string, string][] {
  return Object.entries(r.counts).flatMap(([k, v]) => {
    if (!k.startsWith('modelCalls.') || typeof v !== 'number' || v <= 0) return [];
    const step = k.slice('modelCalls.'.length);
    return [[STEP_LABEL[step] ?? step, `${count(v)} ${v === 1 ? 'call' : 'calls'}`]];
  });
}

const CHANGE_LABEL = { added: 'Added', updated: 'Updated', removed: 'Removed' } as const;

const COUNT_LABEL: [keyof RunCounts, string][] = [
  ['listed', 'Listed'],
  ['total', 'To rebuild'],
  ['checked', 'Checked'],
  ['unchanged', 'Unchanged'],
  ['upserted', 'Taken in'],
  ['waiting', 'To approve'],
  ['rebuilt', 'Rebuilt'],
  ['deleted', 'Removed'],
  ['reading', 'Still reading'],
  ['excluded', 'Excluded by rules'],
  ['skipped', 'Skipped'],
  ['failed', 'Failed'],
];

/** One run: its counts, model use, the documents it changed, each error with its step and reason, and the log. */
export function RunSheet({
  run,
  onOpenChange,
  navigation,
  canEdit,
  blocked,
  busy,
  cancelling,
  onCancel,
  onRetryFailed,
  onFullSync,
}: {
  run: SyncRun | null;
  onOpenChange: (open: boolean) => void;
  navigation?: DetailSheetNavigation;
  /** Whether the reader may start and cancel runs; without it the sheet only shows the run. */
  canEdit: boolean;
  /** Why new runs cannot start (connection revoked, another run in progress); undefined when they can. */
  blocked?: string;
  busy: boolean;
  cancelling: boolean;
  onCancel: () => void;
  onRetryFailed: () => void;
  onFullSync: () => void;
}) {
  const running = run?.status === 'running';
  const shown = run ? COUNT_LABEL.filter(([k]) => run.counts[k] !== undefined) : [];
  const model = run && runModelUse(run);

  return (
    <DetailSheet
      open={!!run}
      onOpenChange={onOpenChange}
      title={run ? `Run ${dateTime(run.startedAt)}` : 'Run'}
      description={run && <span className="font-mono text-xs">{run.id}</span>}
      tags={run && <RunStatusBadge status={run.status} label={waitingWords(run)} />}
      navigation={navigation}
      scrollKey={run?.id}
      testId="run-sheet"
      footerActions={
        run &&
        canEdit &&
        (running ? (
          <LoadingButton size="sm" variant="outline" isLoading={cancelling} onClick={onCancel}>
            <Square className="size-3.5" /> Cancel run
          </LoadingButton>
        ) : (
          <>
            <Button size="sm" disabled={busy || !!blocked || !run.counts.failed} onClick={onRetryFailed} title={blocked}>
              <RotateCcw className="size-3.5" /> Retry failed items
            </Button>
            <Button size="sm" variant="outline" disabled={busy || !!blocked} onClick={onFullSync} title={blocked}>
              <RefreshCw className="size-3.5" /> Full resync
            </Button>
          </>
        ))
      }
    >
      {run && (
        <div className="flex flex-col gap-5">
          {canEdit && blocked && !running && <p className="text-xs text-muted-foreground">New runs can’t start: {blocked.toLowerCase()}.</p>}

          <div>
            <FieldRow label="Trigger" value={triggerLabel(run.trigger)} />
            <FieldRow label="Started" value={dateTime(run.startedAt)} />
            <FieldRow label="Duration" value={running ? 'Running' : duration(run.durationSec)} />
            {run.phases.map((stage) => (
              <FieldRow key={stage.name} label={stepLabel(stage.name)} value={ms(stage.durationMs)} className="pl-4" testId="run-stage" />
            ))}
            {run.cancelledBy && <FieldRow label="Cancelled by" value={run.cancelledBy} />}
            <FieldRow label="Model use" value={model ?? 'None'} />
            {model &&
              runModelSteps(run).map(([label, calls]) => (
                <FieldRow key={label} label={label} value={calls} className="pl-4" testId="run-model-step" />
              ))}
          </div>

          {shown.length > 0 && (
            <div>
              <FieldSectionLabel>Counts</FieldSectionLabel>
              <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-md border bg-border sm:grid-cols-3">
                {shown.map(([k, label]) => {
                  const v = run.counts[k] ?? 0;
                  return (
                    <div key={k} className="bg-card px-3 py-2">
                      <dt className="text-xs text-muted-foreground">{label}</dt>
                      <dd className={k === 'failed' && v > 0 ? 'text-lg font-semibold tabular-nums text-destructive-text' : 'text-lg font-semibold tabular-nums'}>{count(v)}</dd>
                    </div>
                  );
                })}
              </dl>
            </div>
          )}

          {run.documents && (
            <div data-testid="run-documents">
              <FieldSectionLabel>Documents changed</FieldSectionLabel>
              {run.documents.total === 0 ? (
                <p className="text-sm text-muted-foreground">Nothing changed in this run.</p>
              ) : (
                <>
                  <ul className="divide-y rounded-md border text-sm">
                    {run.documents.rows.map((d) => (
                      <li key={d.itemId} className="flex items-center justify-between gap-3 px-3 py-1.5">
                        {d.change === 'removed' ? (
                          <span className="min-w-0 truncate">{d.title}</span>
                        ) : (
                          <Link href={`/data/knowledge/documents/${d.itemId}`} className="min-w-0 truncate underline-offset-2 hover:underline">
                            {d.title}
                          </Link>
                        )}
                        <Badge variant="outline" className="shrink-0 font-normal">
                          {CHANGE_LABEL[d.change]}
                        </Badge>
                      </li>
                    ))}
                  </ul>
                  {run.documents.total > run.documents.rows.length && (
                    <p className="mt-1.5 text-xs text-muted-foreground">
                      The first {count(run.documents.rows.length)} of {count(run.documents.total)}.
                    </p>
                  )}
                </>
              )}
            </div>
          )}

          <div>
            <FieldSectionLabel>Errors</FieldSectionLabel>
            {run.errors.length === 0 ? (
              <p className="text-sm text-muted-foreground">No errors in this run.</p>
            ) : (
              <div className="rounded-md border" data-testid="run-errors">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Item</TableHead>
                      <TableHead>Step</TableHead>
                      <TableHead>Reason</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {run.errors.map((e, i) => (
                      <TableRow key={`${e.itemId ?? e.itemTitle ?? 'run'}-${i}`}>
                        <TableCell className="max-w-40 truncate font-medium">{e.itemTitle ?? 'The whole run'}</TableCell>
                        <TableCell>{stepLabel(e.phase)}</TableCell>
                        <TableCell className="max-w-64 text-xs whitespace-normal">
                          <Badge variant="outline" className="mr-1 font-normal">
                            {(ERROR_CLASS_LABEL as Record<string, string>)[e.errorClass.toLowerCase()] ?? labelOf(e.errorClass)}
                          </Badge>
                          <span className="text-muted-foreground">{e.message}</span>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
          </div>

          <div>
            <FieldSectionLabel>Log</FieldSectionLabel>
            {run.log.length === 0 ? (
              <p className="text-sm text-muted-foreground">Nothing logged.</p>
            ) : (
              <ul className="divide-y rounded-md border text-xs" data-testid="run-log">
                {run.log.map((line, i) => (
                  <li key={i} className="px-3 py-1.5 break-words">
                    {line}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </DetailSheet>
  );
}
