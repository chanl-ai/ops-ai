'use client';

import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { FlaskConical, Play, Plus, ShieldCheck, ShieldX, Trash2, Upload } from 'lucide-react';
import { toast } from 'sonner';

import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { EvalSteps } from '@/components/agents/eval-problems';
import { EvalCaseDialog } from '@/components/evals/eval-case-dialog';
import { CheckChips } from '@/components/evals/eval-meta';
import { costLabel, EvalResultsTable, EvalRunSummary, triggerLabel, versionsLabel } from '@/components/evals/eval-results';
import { ImportEvalCasesDialog } from '@/components/evals/import-eval-cases-dialog';
import { SelectedList } from '@/components/shared/bulk';
import { ListCell } from '@/components/shared/table-cells';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { EmptyState } from '@/components/shared/empty-state';
import { StopRowClick } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { NewerCopyNotice } from '@/components/shared/newer-copy-notice';
import { ListEmpty, QueryError } from '@/components/shared/query-states';
import { SaveProblem } from '@/components/shared/save-problem';
import { selectColumn } from '@/components/shared/select-column';
import { serverPagination } from '@/components/shared/server-pagination';
import { Row, Rows, Section } from '@/components/shared/surface';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { useAgentSpec, useSaveSpecPart } from '@/hooks/agent-spec-queries';
import { useEvalRun, useEvalRuns, useLatestEvalRun, useRunEvals } from '@/hooks/eval-queries';
import { useCan } from '@/hooks/me-queries';
import { useGrantableTools } from '@/hooks/queries';
import { facetFilterFn, useListParams } from '@/hooks/use-list-params';
import { useCreatedRows } from '@/hooks/use-created-rows';
import { useSticky } from '@/hooks/use-sticky';
import { ApiError } from '@/lib/api/contract';
import { caseChecks, otherChecks, specCases, toSpecCase, withCases, type SpecCase } from '@/lib/agent-spec-evals';
import { pct, relativeTime, shortId } from '@/lib/format';
import { slugify } from '@/lib/validation/names';
import type { Agent } from '@/lib/types/domain';
import type { EvalCaseInput, EvalRunRow } from '@/lib/types/evals';

type CaseRow = { id: string; index: number; case: SpecCase; rowTestId: string };
type RunRow = EvalRunRow & { onRowClick: (r: EvalRunRow) => void; rowTestId: string };
type RunFilters = { trigger?: string[] };

/** A case row's test id, from its name: the spec names cases by name, not by id. */
const caseTestId = (c: SpecCase) => `eval-case-${slugify(c.name)}`;

function caseColumns(onDelete: ((r: CaseRow) => void) | null): ColumnDef<CaseRow>[] {
  return [
    ...(onDelete ? [selectColumn<CaseRow>((r) => r.case.name)] : []),
    {
      id: 'name',
      accessorFn: (r) => `${r.case.name} ${r.case.say}`,
      header: ({ column }) => <DataTableColumnHeader column={column} title="Case" />,
      cell: ({ row }) => (
        <div className="max-w-80 min-w-56">
          <div className="truncate font-medium">{row.original.case.name}</div>
          <div className="truncate text-xs text-muted-foreground">{row.original.case.say}</div>
        </div>
      ),
      enableHiding: false,
    },
    {
      id: 'context',
      header: 'Knowledge',
      cell: ({ row }) => <div className="text-xs text-muted-foreground"><ListCell values={row.original.case.context?.collections ?? []} empty="The agent’s own" label="Collections" className="max-w-48" /></div>,
    },
    {
      id: 'checks',
      header: 'Checks',
      cell: ({ row }) => {
        const more = otherChecks(row.original.case);
        return (
          <div className="flex flex-wrap items-center gap-1">
            <CheckChips checks={caseChecks(row.original.case)} max={2} />
            {more > 0 && <span className="text-xs text-muted-foreground">+{more} in the file</span>}
          </div>
        );
      },
    },
    ...(onDelete
      ? [
          {
            id: 'actions',
            meta: { kind: 'actions' },
            cell: ({ row }) => (
              <StopRowClick>
                <Button variant="ghost" size="icon" aria-label={`Delete ${row.original.case.name}`} onClick={() => onDelete(row.original)} data-testid={`${row.original.rowTestId}-delete`}>
                  <Trash2 className="size-4" />
                </Button>
              </StopRowClick>
            ),
            enableHiding: false,
          } satisfies ColumnDef<CaseRow>,
        ]
      : []),
  ];
}

const runColumns: ColumnDef<RunRow>[] = [
  {
    id: 'id',
    accessorFn: (r) => r.id,
    header: ({ column }) => <DataTableColumnHeader column={column} title="Run" />,
    cell: ({ row }) => (
      <div className="min-w-44">
        <div className="font-medium">{versionsLabel(row.original)}</div>
        <div className="font-mono text-xs text-muted-foreground" title={row.original.id}>
          {shortId(row.original.id)}
        </div>
      </div>
    ),
    enableHiding: false,
  },
  {
    accessorKey: 'trigger',
    header: ({ column }) => <DataTableColumnHeader column={column} title="Started by" />,
    cell: ({ row }) => (
      <span className="whitespace-nowrap text-xs text-muted-foreground">
        {triggerLabel(row.original.trigger)} · {row.original.startedBy}
      </span>
    ),
    filterFn: facetFilterFn,
    enableSorting: false,
  },
  {
    id: 'passRate',
    header: 'Pass rate',
    cell: ({ row }) => {
      const s = row.original.summary;
      return (
        <span className="tabular-nums">
          {s.total ? pct(s.passed / s.total) : '—'} <span className="text-xs text-muted-foreground">({s.passed}/{s.total})</span>
        </span>
      );
    },
  },
  {
    id: 'regressions',
    header: 'Regressions',
    cell: ({ row }) => <span className={row.original.summary.regressions ? 'font-medium text-destructive-text tabular-nums' : 'tabular-nums text-muted-foreground'}>{row.original.summary.regressions}</span>,
  },
  { id: 'cost', header: 'Cost', cell: ({ row }) => <span className="tabular-nums">{costLabel(row.original)}</span> },
  {
    accessorKey: 'ranAt',
    header: ({ column }) => <DataTableColumnHeader column={column} title="Ran" />,
    cell: ({ row }) => <span className="whitespace-nowrap text-xs text-muted-foreground">{relativeTime(row.original.ranAt)}</span>,
  },
];

/** The table's columns the server sorts by, each with its `sortBy` value. */
const RUN_SORT = { trigger: 'trigger', ranAt: 'ranAt' };

/**
 * The agent's Evals tab: the spec's cases (`evals.cases`) and the kept runs as two views of one table, the newest run
 * above them, and what the publish gate says after a run. A case added or deleted here saves the spec from the version
 * this tab read, so a run scores what the file holds. A run happens when someone presses Run evals or runs
 * `opsai agents eval`; it answers when it has finished.
 */
export function EvalsTab({ agent }: { agent: Agent }) {
  const mayRun = useCan('evals', 'run') === true;
  const spec = useAgentSpec(agent.id);
  const latest = useLatestEvalRun(agent.id);
  const grantable = useGrantableTools();
  const runEvals = useRunEvals(agent.id);
  const save = useSaveSpecPart(agent.id);
  const createdCases = useCreatedRows<CaseRow>();

  const runList = useListParams<RunFilters>('id', 10, undefined, RUN_SORT);
  const runs = useEvalRuns(agent.id, runList.params);

  const [view, setView] = React.useState<'cases' | 'runs'>('cases');
  const [addOpen, setAddOpen] = React.useState(false);
  // A success check from the agent's brief, offered as the rubric of a new case; the brief no longer shows them.
  const [seed, setSeed] = React.useState<Partial<EvalCaseInput> | undefined>();
  const successChecks = agent.brief?.success ?? [];
  const openAdd = (from?: string) => (setSeed(from ? { name: from, checks: [{ type: 'judge', rubric: from }] } : undefined), setAddOpen(true));
  const [importOpen, setImportOpen] = React.useState(false);
  const [deleting, setDeleting] = React.useState<CaseRow[] | null>(null);
  const shownDeleting = useSticky(deleting);
  const [resetKey, setResetKey] = React.useState(0);
  const [openRunId, setOpenRunId] = React.useState<string | null>(null);
  const openRun = useEvalRun(openRunId);

  const cases = React.useMemo(() => (spec.data ? specCases(spec.data.spec) : []), [spec.data]);
  const mayEdit = !!spec.data?.canEdit && !save.isPending;
  const stale = save.error instanceof ApiError && save.error.code === 'stale_base';
  // The agent's own tools, by the name a calls check matches on.
  const toolNames = React.useMemo(() => (grantable.data ?? []).filter((t) => agent.toolIds.includes(t.id)).map((t) => t.name), [grantable.data, agent.toolIds]);
  const caseRows: CaseRow[] = React.useMemo(() => cases.map((c, index) => ({ id: c.name, index, case: c, rowTestId: caseTestId(c) })), [cases]);
  const caseCols = React.useMemo(() => caseColumns(spec.data?.canEdit ? (r) => setDeleting([r]) : null), [spec.data?.canEdit]);
  const runRows: RunRow[] = React.useMemo(() => (runs.data?.data ?? []).map((r) => ({ ...r, onRowClick: (x: EvalRunRow) => setOpenRunId(x.id), rowTestId: `eval-run-${r.id}` })), [runs.data]);
  const runIndex = runRows.findIndex((r) => r.id === openRunId);
  const runFacets = runs.data?.facets ?? {};
  const hasCases = cases.length > 0;
  const gate = runEvals.data?.gate;

  /** Saves the spec with `next` as its cases, from the copy this tab read. A name already used is refused first. */
  const writeCases = async (next: SpecCase[]) => {
    if (!spec.data) return;
    const names = next.map((c) => c.name);
    const twice = names.find((n, i) => names.indexOf(n) !== i);
    if (twice) throw new Error(`A case named “${twice}” is already in this agent’s file.`);
    await save.mutateAsync({ base: spec.data, part: 'evals', value: withCases(spec.data.spec.evals, next) });
  };

  const start = () =>
    runEvals.mutate(undefined, {
      onSuccess: (r) => toast.success(`Ran ${versionsLabel(r)}: ${r.summary.passed} of ${r.summary.total} passed`, { description: `Cost ${costLabel(r)}.` }),
      onError: (e) => toast.error('Evals could not run', { description: e.message }),
    });

  if (spec.isPending)
    return (
      <div className="flex flex-col gap-3" data-testid="agent-evals-loading">
        <Skeleton className="h-40 w-full rounded-lg" />
        <Skeleton className="h-24 w-full rounded-lg" />
      </div>
    );
  if (spec.isError) return <QueryError what={`${agent.name}'s eval cases`} error={spec.error} onRetry={() => spec.refetch()} retrying={spec.isFetching} />;

  return (
    <div className="flex flex-col gap-6" data-testid="agent-evals-tab">
      {stale ? (
        <NewerCopyNotice
          testId="agent-evals-newer-copy"
          title="Someone else saved this agent"
          copyOpen={false}
          onToggleCopy={() => (save.reset(), void spec.refetch())}
          openLabel="Use theirs"
        >
          {(save.error as ApiError).message} Nothing was saved over their version; add the case again on theirs.
        </NewerCopyNotice>
      ) : (
        <SaveProblem error={save.error} />
      )}
      <Section
        title="Latest run"
        description="Runs this agent's cases on the newest version, and on the live one when that is another. A run happens when someone presses Run evals or runs opsai agents eval."
        bodyClassName="flex flex-col gap-3 p-4"
        actions={
          (mayEdit || mayRun) && (
            <div className="flex flex-wrap gap-2">
              {mayEdit && (
                <>
                  <Button variant="outline" size="sm" onClick={() => setImportOpen(true)}>
                    <Upload className="size-3.5" /> Import CSV
                  </Button>
                  <Button variant="outline" size="sm" onClick={() => openAdd()} data-testid="add-eval-case-button">
                    <Plus className="size-3.5" /> Add case
                  </Button>
                </>
              )}
              {mayRun && (
                <LoadingButton size="sm" isLoading={runEvals.isPending} loadingText="Running…" disabled={!hasCases || save.isPending} onClick={start} data-testid="run-evals-button">
                  <Play className="size-3.5" /> Run evals
                </LoadingButton>
              )}
            </div>
          )
        }
      >
        {latest.isPending ? (
          <Skeleton className="h-40 w-full rounded-lg" />
        ) : latest.isError ? (
          <QueryError what="the latest eval run" onRetry={() => latest.refetch()} error={latest.error} retrying={latest.isFetching} />
        ) : !latest.data ? (
          <EmptyState
            icon={FlaskConical}
            title={hasCases ? 'No eval runs yet' : 'No cases yet'}
            description={hasCases ? 'Run evals to test this agent against its cases.' : 'Add the cases this agent must keep getting right, then run them.'}
            action={hasCases ? (mayRun ? { label: 'Run evals', onClick: start } : undefined) : mayEdit ? { label: 'Add case', onClick: () => openAdd() } : undefined}
          />
        ) : (
          <>
            <div className="text-xs text-muted-foreground">
              <span className="font-mono" title={latest.data.id}>
                {shortId(latest.data.id)}
              </span>{' '}
              · {versionsLabel(latest.data)} · {triggerLabel(latest.data.trigger)} by {latest.data.startedBy} · {relativeTime(latest.data.ranAt)}
            </div>
            <EvalRunSummary run={latest.data} />
            {gate && (
              <Alert variant={gate.blocked ? 'destructive' : 'default'} data-testid="eval-gate" data-blocked={gate.blocked}>
                {gate.blocked ? <ShieldX className="size-4" /> : <ShieldCheck className="size-4" />}
                <AlertTitle>{gate.blocked ? 'Publishing is blocked until these steps pass' : 'This version passes the publish gate'}</AlertTitle>
                <AlertDescription>
                  <EvalSteps steps={gate.steps} />
                </AlertDescription>
              </Alert>
            )}
            <EvalResultsTable results={latest.data.results} liveVersion={latest.data.liveVersion} />
          </>
        )}
      </Section>

      {mayEdit && successChecks.length > 0 && (
        <Section title="Success checks from the brief" description="Written on an earlier version of the brief. Make each a case so a run grades it." flush>
          <Rows testId="eval-success-checks">
            {successChecks.map((check) => (
              <Row
                key={check}
                wrap
                title={check}
                trailing={
                  <Button variant="outline" size="sm" onClick={() => openAdd(check)}>
                    <Plus className="size-3.5" /> Make case
                  </Button>
                }
              />
            ))}
          </Rows>
        </Section>
      )}

      {(hasCases || !!latest.data) && (
        <section className="flex flex-col gap-3">
          <ToggleGroup type="single" variant="outline" size="sm" value={view} onValueChange={(v) => v && setView(v as 'cases' | 'runs')} className="self-start" aria-label="Cases or kept runs">
            <ToggleGroupItem value="cases" data-testid="evals-view-cases">
              Cases
            </ToggleGroupItem>
            <ToggleGroupItem value="runs" data-testid="evals-view-runs">
              Runs
            </ToggleGroupItem>
          </ToggleGroup>
          {view === 'cases' ? (
            <DataTableWithViews
              key="cases"
              columns={caseCols}
              data={caseRows}
              getRowId={(r) => r.id}
              created={createdCases}
              searchColumn="name"
              searchPlaceholder="Search cases…"
              selectionResetKey={resetKey}
              bulkActions={spec.data.canEdit ? [{ label: 'Delete', icon: Trash2, variant: 'destructive', onClick: (rows) => setDeleting(rows) }] : undefined}
              rowNoun="case"
              emptyState={<ListEmpty icon={FlaskConical} noun="eval cases" filtered={false} description="Add the cases this agent must keep getting right." createLabel={mayEdit ? 'Add case' : undefined} onCreate={mayEdit ? () => openAdd() : undefined} />}
            />
          ) : runs.isPending ? (
            <Skeleton className="h-40 w-full" />
          ) : runs.isError && !runs.data ? (
            <QueryError what="eval run history" onRetry={() => runs.refetch()} error={runs.error} retrying={runs.isFetching} />
          ) : (
            <DataTableWithViews
              key="runs"
              columns={runColumns}
              data={runRows}
              getRowId={(r) => r.id}
              searchColumn="id"
              searchPlaceholder="Search runs…"
              filters={[{ column: 'trigger', title: 'Started by', options: (['manual', 'cli', 'publish_request'] as const).map((v) => ({ value: v, label: triggerLabel(v), count: runFacets.trigger?.[v] ?? 0 })) }]}
              onColumnFiltersChange={runList.onColumnFiltersChange}
              serverPagination={serverPagination(runList, runs)}
              serverSorting={runList.serverSort}
              emptyState={<ListEmpty icon={FlaskConical} noun="eval runs" filtered={runList.isFiltered} description="Runs appear here each time someone runs evals." />}
            />
          )}
        </section>
      )}

      <DetailSheet
        open={!!openRunId}
        onOpenChange={(o) => !o && setOpenRunId(null)}
        title={openRun.data ? `Eval run · ${versionsLabel(openRun.data)}` : 'Eval run'}
        description={openRun.data ? `${openRun.data.id} · ${triggerLabel(openRun.data.trigger)} by ${openRun.data.startedBy} · ${relativeTime(openRun.data.ranAt)}` : undefined}
        navigation={
          openRunId && runIndex >= 0
            ? {
                currentIndex: runIndex + (runList.pagination.page - 1) * runList.pagination.pageSize,
                totalCount: runs.data?.pagination.total ?? runRows.length,
                onPrev: runIndex > 0 ? () => setOpenRunId(runRows[runIndex - 1].id) : undefined,
                onNext: runIndex < runRows.length - 1 ? () => setOpenRunId(runRows[runIndex + 1].id) : undefined,
              }
            : undefined
        }
        scrollKey={openRunId ?? undefined}
        testId="eval-run-sheet"
      >
        {openRun.isPending ? (
          <div className="flex flex-col gap-3">
            <Skeleton className="h-24 w-full" />
            <Skeleton className="h-48 w-full" />
          </div>
        ) : openRun.isError ? (
          <QueryError what="this eval run" onRetry={() => openRun.refetch()} error={openRun.error} retrying={openRun.isFetching} />
        ) : (
          <div className="flex flex-col gap-4">
            <EvalRunSummary run={openRun.data} />
            <EvalResultsTable results={openRun.data.results} liveVersion={openRun.data.liveVersion} />
          </div>
        )}
      </DetailSheet>

      <EvalCaseDialog
        open={addOpen}
        onOpenChange={setAddOpen}
        tools={toolNames}
        collections={agent.collections}
        seed={seed}
        isPending={save.isPending}
        onSubmit={async (i) => {
          const added = toSpecCase(i);
          await writeCases([...cases, added]);
          createdCases.show({ id: added.name, index: cases.length, case: added, rowTestId: caseTestId(added) });
          toast.success(`Added ${i.name}`, { description: 'It runs the next time someone runs evals.' });
        }}
      />
      <ImportEvalCasesDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        collections={agent.collections}
        tools={toolNames}
        isPending={save.isPending}
        onImport={async (rows) => {
          const added = rows.map(toSpecCase);
          await writeCases([...cases, ...added]);
          added.forEach((c, i) => createdCases.show({ id: c.name, index: cases.length + i, case: c, rowTestId: caseTestId(c) }));
          toast.success(`Imported ${rows.length} ${rows.length === 1 ? 'case' : 'cases'}`);
        }}
      />
      <DeleteDialog
        open={!!deleting}
        onOpenChange={(o) => !o && setDeleting(null)}
        entityType="eval case"
        entityName={shownDeleting?.length === 1 ? shownDeleting[0].case.name : undefined}
        count={shownDeleting && shownDeleting.length > 1 ? shownDeleting.length : undefined}
        description={shownDeleting?.length === 1 ? `“${shownDeleting[0].case.name}” stops running. Past runs keep its results.` : 'They stop running. Past runs keep their results.'}
        isLoading={save.isPending}
        onConfirm={async () => {
          // By name, which the spec keeps unique: a row pinned after an add carries the index it had then.
          const gone = new Set((deleting ?? []).map((r) => r.case.name));
          try {
            await writeCases(cases.filter((c) => !gone.has(c.name)));
            toast.success(gone.size === 1 ? `Deleted ${deleting?.[0].case.name}` : `Deleted ${gone.size} cases`);
            setDeleting(null);
            setResetKey((k) => k + 1);
          } catch (e) {
            toast.error('Couldn’t delete', { description: (e as Error).message });
          }
        }}
      >
        {shownDeleting && shownDeleting.length > 1 && <SelectedList names={shownDeleting.map((r) => r.case.name)} />}
      </DeleteDialog>
    </div>
  );
}
