'use client';

import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { CheckCircle2, FlaskConical, ListChecks, Trash2, UserPlus } from 'lucide-react';
import Link from 'next/link';
import { toast } from 'sonner';

import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableRowActions } from '@/components/data-table-row-actions';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { TestSheet } from '@/components/knowledge/test-sheet';
import { DialogShell } from '@/components/shared/dialog-shell';
import { StopRowClick } from '@/components/shared/form-field';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { ListEmpty, QueryError } from '@/components/shared/query-states';
import { SearchSelect } from '@/components/shared/search-select';
import { selectColumn } from '@/components/shared/select-column';
import { serverPagination } from '@/components/shared/server-pagination';
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from '@/components/ui/alert-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Label } from '@/components/ui/label';
import { type OptionSource, peopleOptions } from '@/hooks/options-queries';
import { documentsOf, useChangeQuestions, useQuestions } from '@/hooks/knowledge-question-queries';
import { useCan } from '@/hooks/me-queries';
import { facetFilterFn, useListParams } from '@/hooks/use-list-params';
import { plural, relativeTime } from '@/lib/format';
import type { KnowledgeBaseDetail, UnansweredFilters, UnansweredQuestion, UnansweredQuestionInput } from '@/lib/types/knowledge';

const KINDS = [
  { label: 'Unanswered', value: 'unanswered' },
  { label: 'Reported', value: 'reported' },
];

type Row = UnansweredQuestion & { rowTestId: string };

/**
 * What a base could not answer and what was marked wrong, on its Changes tab: assigned, solved by naming the document
 * that was fixed, or discarded. Only someone who may edit knowledge sees the actions.
 */
export function QuestionsToFix({ kb, solved }: { kb: KnowledgeBaseDetail; solved: boolean }) {
  const canEdit = useCan('knowledge', 'edit') === true;
  const list = useListParams<UnansweredFilters>('question');
  const params = { ...list.params, filters: { ...list.params.filters, status: [solved ? 'solved' : 'open'] as ('open' | 'solved')[] } };
  const query = useQuestions(kb.id, params);
  const write = useChangeQuestions(kb.id);
  const [testing, setTesting] = React.useState<string | null>(null);
  const [assigning, setAssigning] = React.useState<UnansweredQuestion | null>(null);
  const [solving, setSolving] = React.useState<UnansweredQuestion | null>(null);
  const [discarding, setDiscarding] = React.useState<string[]>([]);
  const [clearSelection, setClearSelection] = React.useState(0);

  const run = async (ids: string[], input: UnansweredQuestionInput, done: string) => {
    try {
      await write.mutateAsync({ ids, input });
      toast.success(done);
      setClearSelection((n) => n + 1);
    } catch (e) {
      toast.error('Couldn’t change the question', { description: (e as Error).message });
    }
  };

  const columns: ColumnDef<Row>[] = [
    ...(canEdit ? [selectColumn<Row>((q) => q.question)] : []),
    {
      id: 'question',
      accessorKey: 'question',
      header: ({ column }) => <DataTableColumnHeader column={column} title="Question" />,
      cell: ({ row }) => <QuestionCell q={row.original} solved={solved} />,
      enableHiding: false,
    },
    { accessorKey: 'count', header: 'Asked', cell: ({ row }) => <span className="tabular-nums">{row.original.count}</span>, enableSorting: false },
    {
      accessorKey: 'kind',
      header: 'Kind',
      cell: ({ row }) => (row.original.kind === 'reported' ? <Badge className="bg-warning text-warning-foreground">Reported</Badge> : <Badge variant="secondary">Unanswered</Badge>),
      filterFn: facetFilterFn,
      enableSorting: false,
    },
    {
      accessorKey: 'lastAsked',
      header: 'Last seen',
      cell: ({ row }) => <span className="text-xs whitespace-nowrap text-muted-foreground">{relativeTime(row.original.lastAsked)}</span>,
      enableSorting: false,
    },
    {
      accessorKey: 'assignee',
      header: 'Assignee',
      cell: ({ row }) =>
        row.original.assignee ? (
          <span className="text-sm">{row.original.assignee}</span>
        ) : canEdit && !solved ? (
          <StopRowClick>
            <Button variant="ghost" size="sm" onClick={() => setAssigning(row.original)} data-testid={`assign-question-${row.original.id}`}>
              <UserPlus className="size-4" /> Assign
            </Button>
          </StopRowClick>
        ) : (
          <span className="text-sm text-muted-foreground">None</span>
        ),
      enableSorting: false,
    },
    ...(canEdit && !solved
      ? [
          {
            id: 'actions',
            meta: { className: 'w-10' },
            cell: ({ row }) => (
              <StopRowClick>
                <DataTableRowActions
                  row={row}
                  actions={[
                    { label: 'Test', icon: FlaskConical, onClick: (r) => setTesting(r.original.question) },
                    { label: 'Assign', icon: UserPlus, onClick: (r) => setAssigning(r.original) },
                    { label: 'Mark solved', icon: CheckCircle2, onClick: (r) => setSolving(r.original) },
                    { label: 'Discard', icon: Trash2, variant: 'destructive', onClick: (r) => setDiscarding([r.original.id]) },
                  ]}
                />
              </StopRowClick>
            ),
            enableHiding: false,
          } satisfies ColumnDef<Row>,
        ]
      : []),
  ];

  if (query.isPending) return <PageSkeleton statCards={0} tableRows={6} />;
  if (query.isError && !query.data) return <QueryError what="questions to fix" onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error} />;

  const facets = query.data?.facets ?? {};
  const rows: Row[] = (query.data?.data ?? []).map((q) => ({ ...q, rowTestId: `question-row-${q.id}` }));
  const assignees = Object.keys(facets.assignee ?? {}).filter(Boolean);

  return (
    <div className="flex flex-col gap-2">
      <DataTableWithViews
        columns={columns}
        data={rows}
        getRowId={(r) => r.id}
        searchColumn="question"
        searchPlaceholder="Search questions…"
        hideViewSwitcher
        rowNoun="question"
        filters={[
          { column: 'kind', title: 'Kind', options: KINDS.map((o) => ({ ...o, count: facets.kind?.[o.value] ?? 0 })) },
          ...(assignees.length ? [{ column: 'assignee', title: 'Assignee', options: assignees.map((a) => ({ label: a, value: a, count: facets.assignee?.[a] ?? 0 })) }] : []),
        ]}
        bulkActions={canEdit && !solved ? [{ label: 'Discard questions', icon: Trash2, variant: 'outline', onClick: (picked) => setDiscarding(picked.map((r) => r.id)) }] : []}
        selectionResetKey={clearSelection}
        onColumnFiltersChange={list.onColumnFiltersChange}
        serverPagination={serverPagination(list, query)}
        emptyState={
          list.isFiltered || solved ? (
            <ListEmpty icon={ListChecks} noun={solved ? 'solved questions' : 'questions'} filtered={list.isFiltered} description={solved ? 'Questions marked solved appear here.' : 'Change the search or remove a filter to see more.'} />
          ) : (
            <div className="flex flex-col items-center gap-2 py-6 text-center">
              <p className="font-medium">No questions to fix yet</p>
              <p className="text-sm text-muted-foreground">Questions this base could not answer appear here. Ask one yourself to check it.</p>
              <Button variant="outline" size="sm" onClick={() => setTesting('')} data-testid="test-this-base">
                <FlaskConical className="size-4" /> Test base
              </Button>
            </div>
          )
        }
      />
      <p className="text-xs text-muted-foreground">Personal data is removed from questions.</p>

      <TestSheet key={testing ?? ''} kb={kb} canSave={canEdit} initial={testing ?? ''} open={testing !== null} onOpenChange={(o) => !o && setTesting(null)} />

      {assigning && (
        <PickDialog
          title="Assign question"
          description={assigning.question}
          label="Assignee"
          source={peopleOptions}
          searchPlaceholder="Search people…"
          emptyText="No one matches. Try another name."
          keep="Keep it unassigned"
          confirm="Assign"
          required
          onClose={() => setAssigning(null)}
          onConfirm={(picked) => void run([assigning.id], { assignee: picked!.label }, 'Question assigned').then(() => setAssigning(null))}
        />
      )}
      {solving && (
        <PickDialog
          title="Mark solved"
          description={solving.question}
          label="Document you fixed (optional)"
          source={documentsOf(kb.id)}
          searchPlaceholder="Search documents…"
          emptyText="No document matches. You can mark it solved without one."
          keep="Keep it open"
          confirm="Mark solved"
          onClose={() => setSolving(null)}
          onConfirm={(picked) => void run([solving.id], { status: 'solved', fixedItemId: picked?.id }, 'Question marked solved').then(() => setSolving(null))}
        />
      )}
      <AlertDialog open={discarding.length > 0} onOpenChange={(o) => !o && setDiscarding([])}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Discard {plural(discarding.length, 'question')}?</AlertDialogTitle>
            <AlertDialogDescription>This runs as soon as you confirm. Discarded questions are not shown again.</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Keep the questions</AlertDialogCancel>
            <AlertDialogAction onClick={() => void run(discarding, { status: 'discarded' }, 'Questions discarded')} data-testid="confirm-discard-questions">
              Discard
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

function QuestionCell({ q, solved }: { q: UnansweredQuestion; solved: boolean }) {
  const link = (d: { id: string; title: string }) => (
    <Link className="underline underline-offset-4" href={`?tab=documents&doc=${d.id}`}>
      {d.title}
    </Link>
  );
  return (
    <div className="max-w-md min-w-56 whitespace-normal">
      <div className="font-medium break-words">{q.question}</div>
      <div className="text-sm break-words text-muted-foreground">
        {solved && q.fixed ? (
          <>Fixed in {link(q.fixed)}</>
        ) : q.kind === 'reported' ? (
          <>
            Thumbs down{q.cited.length > 0 && <> · cited {link(q.cited[0])}</>}
            {q.reasons.length > 0 && <div>{q.reasons[q.reasons.length - 1]}</div>}
          </>
        ) : (
          q.origin === 'withheld' ? 'Answer withheld' : 'Search miss · nothing matched closely enough'
        )}
      </div>
    </div>
  );
}

/** One picked thing and a confirm: the assignee of a question, or the document that solved it. */
function PickDialog({
  title,
  description,
  label,
  source,
  searchPlaceholder,
  emptyText,
  keep,
  confirm,
  required,
  onClose,
  onConfirm,
}: {
  title: string;
  description: string;
  label: string;
  source: OptionSource;
  searchPlaceholder: string;
  emptyText: string;
  keep: string;
  confirm: string;
  required?: boolean;
  onClose: () => void;
  onConfirm: (picked: { id: string; label: string } | null) => void;
}) {
  const [picked, setPicked] = React.useState<{ id: string; label: string } | null>(null);
  return (
    <DialogShell
      open
      onOpenChange={(o) => !o && onClose()}
      title={title}
      description={description}
      footer={
        <>
          <Button variant="outline" onClick={onClose}>
            {keep}
          </Button>
          <Button disabled={required && !picked} onClick={() => onConfirm(picked)} data-testid="confirm-question-pick">
            {confirm}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-2">
        <Label htmlFor="question-pick">{label}</Label>
        <SearchSelect id="question-pick" source={source} value={picked} onChange={(id, o) => setPicked(o ? { id, label: o.label } : null)} placeholder="Choose…" searchPlaceholder={searchPlaceholder} emptyText={emptyText} className="w-full" />
      </div>
    </DialogShell>
  );
}
