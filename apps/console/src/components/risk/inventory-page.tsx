'use client';

import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { Plus, Scale } from 'lucide-react';
import { useRouter } from 'next/navigation';

import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { PageLayout } from '@/components/page-layout';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { ListEmpty, QueryError } from '@/components/shared/query-states';
import { serverPagination } from '@/components/shared/server-pagination';
import { RiskBadge } from '@/components/status-badges';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { useCan } from '@/hooks/me-queries';
import {
  readRiskInventoryEntry,
  type RiskInventoryEntry,
  type RiskInventoryParams,
  useRiskAssessmentForm,
  useRiskInventory,
} from '@/hooks/risk-queries';
import { useCreatedRows } from '@/hooks/use-created-rows';
import { facetFilterFn, useListParams } from '@/hooks/use-list-params';

import { InventoryAddDialog } from './inventory-add-dialog';

type Kind = NonNullable<RiskInventoryEntry['kind']>;
type Row = RiskInventoryEntry & { onRowClick: (e: RiskInventoryEntry) => void; href: string; rowTestId: string };
type Filters = { kind?: string[]; provider?: string[]; riskLevel?: string[]; source?: string[] };

export const INVENTORY_KIND_LABEL: Record<Kind, string> = {
  agent: 'Agent',
  workflow: 'Workflow',
  outside_system: 'Outside system',
  vendor_feature: 'Vendor feature',
  model: 'Model',
};
export const INVENTORY_SOURCE_LABEL: Record<RiskInventoryEntry['source'], string> = { built_here: 'Built here', added: 'Added' };
// Only the name is ordered on the server.
const SORT_COLUMNS = { name: 'name' };

/** The risk level, or the assessment form's words for a project with no level. */
export function InventoryRisk({ level }: { level: RiskInventoryEntry['riskLevel'] }) {
  const form = useRiskAssessmentForm();
  return level ? <RiskBadge risk={level} /> : <Badge variant="outline">{form.data?.unrated.label ?? '—'}</Badge>;
}

const columns: ColumnDef<Row>[] = [
  {
    id: 'name',
    accessorFn: (e) => e.name,
    header: ({ column }) => <DataTableColumnHeader column={column} title="System" />,
    cell: ({ row }) => (
      <div className="w-56 max-w-56" title={row.original.name}>
        <div className="truncate font-medium">{row.original.name}</div>
        <div className="text-xs text-muted-foreground">{row.original.kind ? INVENTORY_KIND_LABEL[row.original.kind] : 'Other'}</div>
      </div>
    ),
    enableHiding: false,
  },
  { id: 'kind', accessorFn: (e) => e.kind ?? '', header: 'Kind', cell: ({ row }) => (row.original.kind ? INVENTORY_KIND_LABEL[row.original.kind] : 'Other'), enableSorting: false, filterFn: facetFilterFn },
  { id: 'source', accessorFn: (e) => e.source, header: 'Source', cell: ({ row }) => INVENTORY_SOURCE_LABEL[row.original.source], enableSorting: false, filterFn: facetFilterFn },
  { id: 'provider', accessorFn: (e) => e.provider ?? '', header: 'Provider', cell: ({ row }) => row.original.provider ?? '—', enableSorting: false, filterFn: facetFilterFn },
  {
    id: 'model',
    accessorFn: (e) => e.model ?? '',
    header: 'Model and version',
    cell: ({ row }) =>
      row.original.model || row.original.version ? (
        <span className="whitespace-nowrap text-xs">
          {row.original.model && <code className="font-mono">{row.original.model}</code>}
          {row.original.model && row.original.version && ' · '}
          {row.original.version}
        </span>
      ) : (
        '—'
      ),
    enableSorting: false,
  },
  {
    id: 'owner',
    accessorFn: (e) => e.owner ?? '',
    header: 'Owner',
    cell: ({ row }) => (
      <div className="max-w-40 text-xs">
        <div className="truncate">{row.original.owner ?? '—'}</div>
        {row.original.businessLine && <div className="truncate text-muted-foreground">{row.original.businessLine}</div>}
      </div>
    ),
    enableSorting: false,
  },
  { id: 'riskLevel', accessorFn: (e) => e.riskLevel ?? 'not_rated', header: 'Risk level', cell: ({ row }) => <InventoryRisk level={row.original.riskLevel} />, enableSorting: false, filterFn: facetFilterFn },
];

const options = (labels: Record<string, string>, counts: Record<string, number> | undefined) =>
  Object.entries(labels).map(([value, label]) => ({ value, label, count: counts?.[value] ?? 0 }));

/**
 * The AI inventory: every AI system the team has saved as a risk project, with its provider, model, version, owner and
 * risk level. Agents and workflows built here are listed once a project stands for them.
 */
export function InventoryPage() {
  const router = useRouter();
  const list = useListParams<Filters>('name', undefined, undefined, SORT_COLUMNS);
  const { filters, ...paging } = list.params;
  // The filter keys are the route's query keys; the server reads each repeated value as any-of.
  const params = { ...paging, ...filters } as RiskInventoryParams;
  const query = useRiskInventory(params);
  const form = useRiskAssessmentForm();
  // The levels highest first, then the words and filter value for a project with no level.
  const riskLabels = React.useMemo(
    () =>
      form.data
        ? Object.fromEntries([...form.data.levels.map((l) => [l.value, l.label]), [form.data.unrated.value, form.data.unrated.label]])
        : {},
    [form.data],
  );
  const canAdd = useCan('risk', 'manage') === true;
  const [adding, setAdding] = React.useState(false);
  const created = useCreatedRows<Row>();
  const toRow = React.useCallback(
    (e: RiskInventoryEntry): Row => ({
      ...e,
      href: `/govern/models/${e.id}`,
      onRowClick: (x: RiskInventoryEntry) => router.push(`/govern/models/${x.id}`),
      rowTestId: `inventory-row-${e.id}`,
    }),
    [router],
  );
  // The new system shows at the top whatever page, search or filter the list is on; if it cannot be read back, the
  // refreshed list still holds it.
  const showAdded = (id: string) => void readRiskInventoryEntry(id).then((e) => created.show(toRow(e)), () => undefined);

  const rows: Row[] = React.useMemo(() => (query.data?.data ?? []).map(toRow), [query.data, toRow]);
  const facets = (query.data?.facets ?? {}) as Record<string, Record<string, number>>;
  const providers = Object.fromEntries(Object.keys(facets.provider ?? {}).sort().map((p) => [p, p]));

  return (
    <PageLayout
      switcher
      icon={Scale}
      title="AI inventory"
      description="Every AI system the team has saved for review: who answers for it, its provider and version, and its risk level"
      actions={
        canAdd ? (
          <Button onClick={() => setAdding(true)} data-testid="inventory-add-button">
            <Plus className="size-4" aria-hidden />
            Add system
          </Button>
        ) : undefined
      }
    >
      {query.isPending ? (
        <PageSkeleton tableRows={8} />
      ) : query.isError && !query.data ? (
        <QueryError what="the AI inventory" onRetry={() => query.refetch()} error={query.error} retrying={query.isFetching} />
      ) : (
        <div data-testid="inventory-table">
          <DataTableWithViews
            columns={columns}
            data={rows}
            getRowId={(r) => r.id}
            searchColumn="name"
            searchPlaceholder="Search systems…"
            initialColumnVisibility={{ kind: false, source: false }}
            filters={[
              { column: 'kind', title: 'Kind', options: options(INVENTORY_KIND_LABEL, facets.kind) },
              { column: 'source', title: 'Source', options: options(INVENTORY_SOURCE_LABEL, facets.source) },
              { column: 'riskLevel', title: 'Risk level', options: options(riskLabels, facets.riskLevel) },
              { column: 'provider', title: 'Provider', options: options(providers, facets.provider) },
            ]}
            onColumnFiltersChange={list.onColumnFiltersChange}
            serverPagination={serverPagination(list, query)}
            serverSorting={list.serverSort}
            hideViewSwitcher
            created={created}
            emptyState={
              <ListEmpty
                icon={Scale}
                noun="AI systems"
                filtered={list.isFiltered}
                description="Add a system built outside Ops AI, or create a risk project for an agent or workflow built here."
              />
            }
          />
        </div>
      )}
      <InventoryAddDialog open={adding} onOpenChange={setAdding} onAdded={showAdded} />
    </PageLayout>
  );
}
