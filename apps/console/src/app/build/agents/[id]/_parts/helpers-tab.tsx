'use client';

import * as React from 'react';
import Link from 'next/link';
import type { ColumnDef } from '@tanstack/react-table';
import { Bot, EyeOff, RefreshCw, Trash2 } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { EmptyState } from '@/components/shared/empty-state';
import { EntityPicker } from '@/components/shared/entity-picker';
import { NewerCopyNotice } from '@/components/shared/newer-copy-notice';
import { QueryError } from '@/components/shared/query-states';
import { SaveProblem } from '@/components/shared/save-problem';
import { SettingsSection } from '@/components/shared/settings-section';
import { type AgentSpec, type HelperView, useAgentHelpers, useAgentSpec, useSaveSpecPart } from '@/hooks/agent-spec-queries';
import { publishedAgentOptions } from '@/hooks/options-queries';
import { ApiError } from '@/lib/api/contract';

type Helper = NonNullable<AgentSpec['agents']>[number];
const MAX_HELPERS = 12;

/** How a helper may be used under the spec's loop: called as a tool by auto and supervisor, handed the chat by hand-overs. */
const useFor = (loop: AgentSpec['loop']): Helper['use'] | null => {
  const kind = (loop as { kind?: string } | null | undefined)?.kind ?? 'auto';
  return kind === 'auto' || kind === 'supervisor' ? 'tool' : kind === 'swarm' ? 'handoff' : null;
};

/**
 * Helpers: the agents this one may call as a tool or hand the conversation to, as the helpers route joins them. Each
 * change saves at once, changing only the spec's `agents`, from the version this tab read. A helper the person may
 * not open shows as hidden; one that was deleted shows as missing, so it can be removed.
 */
export function AgentHelpersTab({ agentId, agentName, blockedReason }: { agentId: string; agentName: string; blockedReason?: string }) {
  const spec = useAgentSpec(agentId);
  const helpers = useAgentHelpers(agentId);
  const save = useSaveSpecPart(agentId);
  const [pending, setPending] = React.useState<Helper[] | null>(null);

  if (spec.isPending || helpers.isPending)
    return (
      <div className="flex flex-col gap-3" data-testid="agent-helpers-loading">
        {[0, 1].map((i) => (
          <Skeleton key={i} className="h-12 w-full" />
        ))}
      </div>
    );
  if (spec.isError || helpers.isError)
    return <QueryError what={`${agentName}'s helpers`} error={spec.error ?? helpers.error} onRetry={() => void Promise.all([spec.refetch(), helpers.refetch()])} retrying={spec.isFetching || helpers.isFetching} />;

  const view = spec.data;
  const listed = view.spec.agents ?? [];
  const use = useFor(view.spec.loop);
  const canEdit = view.canEdit && !blockedReason && !save.isPending;
  const stale = save.error instanceof ApiError && save.error.code === 'stale_base';
  const write = (next: Helper[], base = view) => {
    setPending(next);
    save.mutate({ base, part: 'agents', value: next }, { onSuccess: () => setPending(null) });
  };
  const retryOnTheirs = async () => {
    const base = (await spec.refetch()).data;
    if (base && pending) write(pending, base);
  };
  const add = (ids: string[]) => {
    const fresh = ids.filter((id) => id !== agentId && !listed.some((h) => h.id === id));
    if (fresh.length && use) write([...listed, ...fresh.map((id) => ({ id, use }))]);
  };

  return (
    <div className="flex flex-col gap-4" data-testid="agent-helpers">
      {blockedReason && view.canEdit && <p className="text-sm text-muted-foreground">{blockedReason}</p>}
      {stale ? (
        <NewerCopyNotice
          testId="agent-helpers-newer-copy"
          title="Someone else saved this agent"
          copyOpen={false}
          onToggleCopy={() => void retryOnTheirs()}
          openLabel="Retry"
          actions={
            <Button size="sm" variant="ghost" onClick={() => (setPending(null), save.reset(), void spec.refetch())} data-testid="agent-helpers-take-theirs">
              <RefreshCw className="size-3.5" /> Use theirs
            </Button>
          }
        >
          {(save.error as ApiError).message} Nothing was saved over their version.
        </NewerCopyNotice>
      ) : (
        <SaveProblem error={save.error} />
      )}
      <SettingsSection title="Helper agents" description="Published agents this one may call as a tool, or hand the conversation to. Each helper runs with its own tools and permissions.">
        <DataTableWithViews
          columns={columns}
          data={helpers.data.map((h) => ({ ...h, canEdit, allowed: use, onUse: (use: Helper['use']) => write(listed.map((x) => (x.id === h.id ? { ...x, use } : x))), onRemove: () => write(listed.filter((x) => x.id !== h.id)) }))}
          getRowId={(r) => r.id}
          hideViewSwitcher
          hideToolbar
          hidePaginationOnOnePage
          emptyState={<EmptyState icon={Bot} title="No helper agents yet" description="Add an agent this one can call for part of a job, or hand the conversation to when the request is theirs." testId="agent-helpers-empty" />}
        />
        {view.canEdit && (
          <div className="mt-3">
            <EntityPicker
              source={publishedAgentOptions}
              value={[]}
              onChange={add}
              multiple={false}
              showChosen={false}
              addLabel="Add helper"
              searchPlaceholder="Search agents"
              disabled={!canEdit || !use || listed.length >= MAX_HELPERS}
              icon={Bot}
              testId="agent-helpers-add"
            />
            {!use && (
              <p className="mt-2 text-xs text-muted-foreground" data-testid="agent-helpers-loop-reason">
                This loop runs without helpers. Choose Automatic, Supervisor or Hand-overs on Loop to add one.
              </p>
            )}
            {listed.length >= MAX_HELPERS && <p className="mt-2 text-xs text-muted-foreground">An agent can name at most {MAX_HELPERS} helpers.</p>}
          </div>
        )}
      </SettingsSection>
    </div>
  );
}

type Row = HelperView & { canEdit: boolean; allowed: Helper['use'] | null; onUse: (use: Helper['use']) => void; onRemove: () => void };
const labelOf = (h: HelperView) => (h.hidden ? 'An agent you can’t open' : h.missing ? 'A deleted agent' : (h.name ?? h.id));

/** Agent, how it is used, the version it runs and Remove; a hidden or missing helper shows no name and no link. */
const columns: ColumnDef<Row>[] = [
  {
    id: 'agent',
    header: 'Agent',
    meta: { kind: 'name' },
    cell: ({ row: { original: h } }) => (
      <div className="flex min-w-0 flex-col" data-testid={`agent-helper-${h.id}`}>
        {h.hidden || h.missing ? (
          <span className="flex items-center gap-1.5 text-muted-foreground">
            {h.hidden && <EyeOff className="size-3.5" />}
            {labelOf(h)}
          </span>
        ) : (
          <Link href={`/build/agents/${h.id}`} className="truncate font-medium hover:underline">
            {labelOf(h)}
          </Link>
        )}
        {h.role && !h.hidden && <span className="truncate text-xs text-muted-foreground">{h.role}</span>}
      </div>
    ),
  },
  {
    id: 'use',
    header: 'Used as',
    cell: ({ row: { original: h } }) => (
      <Select value={h.use} onValueChange={(v) => h.onUse(v as Helper['use'])} disabled={!h.canEdit || h.missing}>
        <SelectTrigger size="sm" className="w-36" aria-label={`How ${labelOf(h)} is used`} data-testid={`agent-helper-use-${h.id}`}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {/* The loop decides the use: the other one would be refused on save. */}
          <SelectItem value="tool" disabled={h.allowed !== 'tool'}>
            Called as a tool
          </SelectItem>
          <SelectItem value="handoff" disabled={h.allowed !== 'handoff'}>
            Handed the chat
          </SelectItem>
        </SelectContent>
      </Select>
    ),
  },
  {
    id: 'version',
    header: 'Version',
    meta: { kind: 'status' },
    cell: ({ row: { original: h } }) =>
      h.missing ? (
        <Badge variant="destructive">Missing</Badge>
      ) : h.version != null ? (
        <span className="tabular-nums">v{h.version}</span>
      ) : h.liveVersion != null ? (
        <span className="tabular-nums text-muted-foreground">Live (v{h.liveVersion})</span>
      ) : (
        <span className="text-muted-foreground">Not published</span>
      ),
  },
  {
    id: 'remove',
    header: () => <span className="sr-only">Remove</span>,
    // On a phone Remove stays at the right edge while Used as and Version scroll under it.
    meta: { kind: 'actions' },
    cell: ({ row: { original: h } }) => (
      <Button variant="ghost" size="icon" onClick={h.onRemove} disabled={!h.canEdit} aria-label={`Remove ${labelOf(h)}`} data-testid={`agent-helper-remove-${h.id}`}>
        <Trash2 className="size-4" />
      </Button>
    ),
  },
];
