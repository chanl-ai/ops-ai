'use client';

import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { Cpu, Info, KeyRound, List, Plug, Plus, RotateCcw, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableRowActions } from '@/components/data-table-row-actions';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { ConnectProviderDialog } from '@/components/models/connect-provider-dialog';
import { ConnectionModelsSheet } from '@/components/models/connection-models-sheet';
import { ModelSetupCard } from '@/components/models/model-setup-card';
import { SharedModelCard } from '@/components/models/shared-model-card';
import { SettingsPageLayout } from '@/components/settings/settings-page-layout';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { TextCell } from '@/components/shared/table-cells';
import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField, StopRowClick } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { ListEmpty, QueryError } from '@/components/shared/query-states';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { useCan } from '@/hooks/me-queries';
import { serverPagination } from '@/components/shared/server-pagination';
import { useCreatedRows } from '@/hooks/use-created-rows';
import { useListParams } from '@/hooks/use-list-params';
import { useProviderTypes, useSharedDefault } from '@/hooks/model-queries';
import { useDeleteProviderConnection, useProviderConnections } from '@/hooks/provider-connection-queries';
import { useCheckProviderKey, useProviderKeys, useRemoveProviderKey, useSaveProviderKey } from '@/hooks/provider-key-queries';
import { keyWhere, modelSetupOnly, setupAccess } from '@/lib/model-forms';
import { plural, relativeTime } from '@/lib/format';
import type { ProviderConnection } from '@/lib/types/models';
import type { ProviderKey } from '@/lib/types/provider-keys';

// The rule models-service holds a key name to: what a provider connection's key reference gives (OPENAI, openai).
const NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$/;

/** Adds a key, or replaces the value of `replacing`. The value goes to models-service once and is never shown again. */
function KeyDialog({ open, onOpenChange, replacing, onSaved }: { open: boolean; onOpenChange: (o: boolean) => void; replacing: string | null; onSaved: (key: ProviderKey) => void }) {
  const save = useSaveProviderKey();
  const [name, setName] = React.useState('');
  const [value, setValue] = React.useState('');
  const [error, setError] = React.useState<string>();
  React.useEffect(() => {
    if (open) (setName(replacing ?? ''), setValue(''), setError(undefined));
  }, [open, replacing]);
  const submit = async () => {
    if (!NAME.test(name)) return setError('Use letters, digits, _, . and -, starting with a letter or digit, up to 120.');
    if (!value.trim()) return setError('Paste the provider’s key.');
    try {
      const saved = await save.mutateAsync({ name, value: value.trim() });
      if (!replacing) onSaved(saved);
      // Cleared at once, so the key leaves the page with the dialog.
      setValue('');
      toast.success(replacing ? `Replaced ${name}` : `Saved ${name}`, { description: 'The next model call that signs in with it uses this value.' });
      onOpenChange(false);
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      title={replacing ? `Replace ${replacing}` : 'Add a model provider key'}
      description="Kept encrypted by the models service and read by it alone. After saving, only its name and when it changed are shown."
      onSubmit={submit}
      footer={
        <>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <LoadingButton type="submit" isLoading={save.isPending} loadingText="Saving…" data-testid="provider-key-save">
            {replacing ? 'Replace key' : 'Save key'}
          </LoadingButton>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <FormField id="pk-name" label="Name" error={error} hint="The name the provider connection signs in with, such as OPENAI. Saving the same name again replaces its value.">
          <Input id="pk-name" value={name} readOnly={!!replacing} onChange={(e) => (setName(e.target.value), setError(undefined))} placeholder="e.g. OPENAI" className="font-mono text-sm" />
        </FormField>
        <FormField id="pk-value" label="Key">
          <Input id="pk-value" type="password" autoComplete="off" value={value} onChange={(e) => (setValue(e.target.value), setError(undefined))} className="font-mono text-sm" />
        </FormField>
      </div>
    </DialogShell>
  );
}

/** The region a connection names and, once called, the one Azure answered from. A mismatch is shown, not refused. */
function Region({ c }: { c: ProviderConnection }) {
  if (!c.region) return <span className="text-sm text-muted-foreground">Not applicable</span>;
  const seen = c.observedRegion;
  return (
    <span className="flex flex-wrap items-center gap-1.5 text-sm">
      {c.region}
      {!seen ? (
        <Badge variant="outline">Not called yet</Badge>
      ) : c.regionMismatch ? (
        <Badge variant="destructive" data-testid="region-mismatch">
          {c.regionMismatch.charAt(0).toUpperCase() + c.regionMismatch.slice(1)}
        </Badge>
      ) : (
        <Badge variant="outline">Answered from {seen}</Badge>
      )}
    </span>
  );
}

/** The connection table's columns; `labels` gives each registry type's name and `actions` the row menu. */
function connectionColumns(labels: Record<string, string>, actions: { onModels: (c: ProviderConnection) => void; onTest: (c: ProviderConnection) => void; onDelete: (c: ProviderConnection) => void }): ColumnDef<ProviderConnection>[] {
  return [
    {
      accessorKey: 'name',
      header: ({ column }) => <DataTableColumnHeader column={column} title="Name" />,
      cell: ({ row }) => (
        <div className="min-w-0">
          <div className="text-sm font-medium">{row.original.name}</div>
          <div className="text-xs text-muted-foreground">{labels[row.original.type] ?? row.original.type}</div>
        </div>
      ),
      enableHiding: false,
    },
    {
      accessorKey: 'baseUrl',
      header: ({ column }) => <DataTableColumnHeader column={column} title="Endpoint" />,
      cell: ({ row }) => (
        <div className="min-w-0">
          <code className="font-mono text-xs"><TextCell>{row.original.baseUrl ?? 'None'}</TextCell></code>
          {row.original.apiVersion && <div className="text-xs text-muted-foreground">API {row.original.apiVersion}</div>}
        </div>
      ),
    },
    {
      accessorKey: 'region',
      header: ({ column }) => <DataTableColumnHeader column={column} title="Region" />,
      cell: ({ row }) => <Region c={row.original} />,
    },
    {
      accessorKey: 'keyRef',
      header: ({ column }) => <DataTableColumnHeader column={column} title="Signs in with" />,
      cell: ({ row }) => (row.original.keyRef ? <code className="font-mono text-sm">{row.original.keyRef}</code> : <span className="text-sm text-muted-foreground">No key</span>),
    },
    {
      id: 'actions',
      meta: { className: 'sticky right-0 z-[1] w-10 bg-card shadow-[-8px_0_8px_-8px_rgb(0_0_0/0.12)]' },
      cell: ({ row }) => (
        <StopRowClick>
          <DataTableRowActions
            row={row}
            actions={[
              { label: 'Models', icon: List, onClick: (r) => actions.onModels(r.original) },
              { label: 'Test connection', icon: Plug, onClick: (r) => actions.onTest(r.original), disabledReason: row.original.keyRef ? undefined : 'This connection takes no key, so there is nothing to test.' },
              { label: 'Delete', icon: Trash2, variant: 'destructive', onClick: (r) => actions.onDelete(r.original) },
            ]}
          />
        </StopRowClick>
      ),
      enableHiding: false,
    },
  ];
}

function columns(onReplace: (k: ProviderKey) => void, onRemove: (k: ProviderKey) => void): ColumnDef<ProviderKey>[] {
  return [
    {
      accessorKey: 'name',
      header: ({ column }) => <DataTableColumnHeader column={column} title="Name" />,
      cell: ({ row }) => <code className="font-mono text-sm">{row.original.name}</code>,
      enableHiding: false,
    },
    {
      accessorKey: 'createdAt',
      header: ({ column }) => <DataTableColumnHeader column={column} title="Saved" />,
      cell: ({ row }) => (
        <span className="text-sm whitespace-nowrap text-muted-foreground">
          {relativeTime(row.original.createdAt)} by {row.original.createdBy}
        </span>
      ),
    },
    {
      accessorKey: 'rotatedAt',
      header: ({ column }) => <DataTableColumnHeader column={column} title="Last replaced" />,
      cell: ({ row }) => <span className="text-sm whitespace-nowrap text-muted-foreground">{row.original.rotatedAt ? `${relativeTime(row.original.rotatedAt)} (version ${row.original.version})` : 'Never'}</span>,
    },
    {
      id: 'actions',
      meta: { className: 'sticky right-0 z-[1] w-10 bg-card shadow-[-8px_0_8px_-8px_rgb(0_0_0/0.12)]' },
      cell: ({ row }) => (
        <StopRowClick>
          <DataTableRowActions
            row={row}
            actions={[
              { label: 'Replace key', icon: RotateCcw, onClick: (r) => onReplace(r.original) },
              { label: 'Remove', icon: Trash2, variant: 'destructive', onClick: (r) => onRemove(r.original) },
            ]}
          />
        </StopRowClick>
      ),
      enableHiding: false,
    },
  ];
}

/** The table's columns the server sorts by, each with its `sortBy` value. */
const CONNECTION_SORT = { name: 'name', type: 'type' };

/** The table's columns the server sorts by, each with its `sortBy` value. */
const KEY_SORT = { name: 'name', createdAt: 'createdAt', rotatedAt: 'rotatedAt' };

/**
 * The account's model provider keys (models-service `/v1/provider-keys`): account admins add, replace
 * and remove them; only the models service reads a value, and no team sees one, so a new team needs no setup.
 */
export default function ModelProvidersPage() {
  const access = setupAccess(useCan('settings', 'manage'));
  const admin = access === 'allowed';
  const keyList = useListParams('name', undefined, undefined, KEY_SORT);
  const connectionList = useListParams('name', undefined, undefined, CONNECTION_SORT);
  const keys = useProviderKeys(keyList.params, admin);
  const connections = useProviderConnections(connectionList.params, admin);
  const types = useProviderTypes(admin);
  // With the install's shared model serving the workspace, its own connections are optional, so no setup card.
  const shared = useSharedDefault(admin);
  const offered = !!shared.data || (shared.isError && (shared.error as { status?: number }).status !== 404);
  const check = useCheckProviderKey();
  const [listing, setListing] = React.useState<ProviderConnection | null>(null);
  const newKeys = useCreatedRows<ProviderKey>();
  const newConnections = useCreatedRows<ProviderConnection>();
  const [connecting, setConnecting] = React.useState(false);
  const remove = useRemoveProviderKey();
  const [editing, setEditing] = React.useState<{ replacing: string | null } | null>(null);
  const [removing, setRemoving] = React.useState<string | null>(null);
  const removeConnection = useDeleteProviderConnection();
  const [deleting, setDeleting] = React.useState<ProviderConnection | null>(null);
  const cols = React.useMemo(() => columns((k) => setEditing({ replacing: k.name }), (k) => setRemoving(k.name)), []);
  const labels = React.useMemo(() => Object.fromEntries((types.data ?? []).map((t) => [t.id, t.label])), [types.data]);
  const testConnection = async (c: ProviderConnection) => {
    try {
      const result = await check.mutateAsync({ name: c.keyRef!, where: keyWhere(c.type, c) });
      if (result.ok) toast.success(`${c.name}: key accepted`, { description: `It reaches ${plural(result.models, 'model')}.` });
      else toast.error(`${c.name}: key refused`, { description: result.reason ?? 'The provider refused the key.' });
    } catch (e) {
      toast.error(`Couldn’t test ${c.name}`, { description: (e as Error).message });
    }
  };
  const connCols = React.useMemo(() => connectionColumns(labels, { onModels: setListing, onTest: testConnection, onDelete: setDeleting }), [labels]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <SettingsPageLayout
      sample={false}
      section="Connections"
      description="Where the workspace’s AI models are called, and the key each one signs in with. A key is never shown after saving."
      actions={
        admin && (
          <Button onClick={() => setEditing({ replacing: null })} data-testid="provider-key-add">
            <Plus className="size-4" /> Add key
          </Button>
        )
      }
    >
      {access === 'refused' ? (
        <Alert>
          <Info />
          <AlertDescription>{modelSetupOnly('model connections and provider keys')}</AlertDescription>
        </Alert>
      ) : access === 'loading' || connections.isPending || keys.isPending ? (
        <PageSkeleton statCards={0} tableRows={2} />
      ) : keys.isError && !keys.data ? (
        <QueryError what="model provider keys" onRetry={() => keys.refetch()} retrying={keys.isFetching} error={keys.error} testId="provider-keys-error" />
      ) : (
        <div className="flex flex-col gap-8">
          <SharedModelCard />
          <section className="flex flex-col gap-3" data-testid="provider-connections">
            <div className="flex items-center justify-between gap-3">
              <h2 className="text-sm font-medium">{offered ? 'Your own connections' : 'Connections'}</h2>
              <Button size="sm" variant="outline" onClick={() => setConnecting(true)} data-testid="provider-connect">
                <Plus className="size-4" /> Connect a provider
              </Button>
            </div>
            {connections.isError && !connections.data ? (
              <QueryError what="provider connections" onRetry={() => connections.refetch()} retrying={connections.isFetching} error={connections.error} testId="provider-connections-error" />
            ) : connections.data?.pagination.total === 0 && !connectionList.isFiltered && offered ? (
              <ListEmpty icon={Cpu} noun="connections of your own" filtered={false} description="Connect a provider and choose it as your default to use your own key instead of the shared one." createLabel="Connect a provider" onCreate={() => setConnecting(true)} />
            ) : connections.data?.pagination.total === 0 && !connectionList.isFiltered && !shared.isPending ? (
              <ModelSetupCard onSetup={() => setConnecting(true)} />
            ) : (
              <DataTableWithViews
                columns={connCols}
                data={connections.data?.data ?? []}
                getRowId={(c) => c.id}
                searchColumn="name"
                searchPlaceholder="Search connections…"
                created={newConnections}
                onColumnFiltersChange={connectionList.onColumnFiltersChange}
                serverPagination={serverPagination(connectionList, connections)}
                serverSorting={connectionList.serverSort}
                hideViewSwitcher
                emptyState={<ListEmpty icon={Cpu} noun="provider connections" filtered={connectionList.isFiltered} createLabel="Connect a provider" onCreate={() => setConnecting(true)} description="Connect the endpoint your model calls go to, such as an Azure OpenAI resource." />}
              />
            )}
          </section>
          <section className="flex flex-col gap-3" data-testid="provider-keys">
            <h2 className="text-sm font-medium">Keys</h2>
            <DataTableWithViews
              columns={cols}
              data={keys.data?.data ?? []}
              getRowId={(k) => k.name}
              searchColumn="name"
              searchPlaceholder="Search key names…"
              created={newKeys}
              onColumnFiltersChange={keyList.onColumnFiltersChange}
              serverPagination={serverPagination(keyList, keys)}
              serverSorting={keyList.serverSort}
              hideViewSwitcher
              emptyState={<ListEmpty icon={KeyRound} noun="model provider keys" filtered={keyList.isFiltered} createLabel="Add key" onCreate={() => setEditing({ replacing: null })} description="Add the key your model provider gave you, named the way its connection refers to it." />}
            />
          </section>
        </div>
      )}
      <KeyDialog open={!!editing} onOpenChange={(o) => !o && setEditing(null)} replacing={editing?.replacing ?? null} onSaved={newKeys.show} />
      <ConnectProviderDialog
        open={connecting}
        onOpenChange={setConnecting}
        onConnected={(row) => {
          newConnections.show(row);
          toast.success(`Connected ${row.name}`, { description: 'Point an alias at it to use it.' });
        }}
      />
      <ConnectionModelsSheet connection={listing} onClose={() => setListing(null)} />
      <DeleteDialog
        open={!!deleting}
        onOpenChange={(o) => !o && setDeleting(null)}
        entityType="connection"
        entityName={deleting?.name}
        description="A connection an alias still uses cannot be deleted. Its saved key is deleted too, unless another connection signs in with it."
        isLoading={removeConnection.isPending}
        onConfirm={async () => {
          const { id, name } = deleting!;
          try {
            await removeConnection.mutateAsync(id);
            toast.success(`Deleted ${name}`);
            setDeleting(null);
          } catch (e) {
            toast.error(`Couldn’t delete ${name}`, { description: (e as Error).message });
          }
        }}
      />
      <DeleteDialog
        open={!!removing}
        onOpenChange={(o) => !o && setRemoving(null)}
        entityType="key"
        entityName={removing ?? undefined}
        verb="Remove"
        description="A key a provider connection still signs in with cannot be removed. The value cannot be recovered."
        isLoading={remove.isPending}
        onConfirm={async () => {
          const name = removing!;
          try {
            await remove.mutateAsync(name);
            toast.success(`Removed ${name}`);
            setRemoving(null);
          } catch (e) {
            toast.error(`Couldn’t remove ${name}`, { description: (e as Error).message });
          }
        }}
      />
    </SettingsPageLayout>
  );
}
