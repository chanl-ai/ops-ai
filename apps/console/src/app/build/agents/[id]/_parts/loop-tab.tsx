'use client';

import * as React from 'react';
import { RefreshCw } from 'lucide-react';

import { Label } from '@/components/ui/label';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { Skeleton } from '@/components/ui/skeleton';
import { Button } from '@/components/ui/button';
import { BuilderFieldset } from '@/components/shared/builder-only';
import { NewerCopyNotice } from '@/components/shared/newer-copy-notice';
import { PageSaveActions } from '@/components/shared/page-save-actions';
import { QueryError } from '@/components/shared/query-states';
import { SaveProblem } from '@/components/shared/save-problem';
import { type Schema, SchemaForm, formFromSchema } from '@/components/shared/schema-form';
import { SettingsSection } from '@/components/shared/settings-section';
import { type AgentSpec, type LoopKind, useAgentSpec, useLoopKinds, useSaveSpecPart } from '@/hooks/agent-spec-queries';
import { ApiError } from '@/lib/api/contract';
import { cn } from '@/lib/utils';

type Loop = NonNullable<AgentSpec['loop']>;
type Settings = Record<string, unknown>;

/** The kind the spec names, and its own settings; an agent with no loop runs the automatic one. */
const split = (loop: AgentSpec['loop']): { kind: string; settings: Settings } => {
  const { kind = 'auto', ...settings } = (loop ?? {}) as Settings & { kind?: string };
  return { kind, settings };
};
const inOrder = (l: { kind: string; settings: Settings }) => JSON.stringify([l.kind, Object.entries(l.settings).sort(([a], [b]) => a.localeCompare(b))]);
const pick = (settings: Settings, keep: (name: string, value: unknown) => boolean): Settings => Object.fromEntries(Object.entries(settings).filter(([name, value]) => keep(name, value)));
/** What `next` sets or clears against `from`; a cleared setting is undefined. */
const changes = (from: Settings, next: Settings): Settings => pick({ ...Object.fromEntries(Object.keys(from).map((name) => [name, undefined])), ...next }, (name, value) => !Object.is(value, from[name]));

/**
 * Loop: how the agent works through a request, one card per kind the loops route lists. A kind the install cannot run
 * is drawn disabled with the route's reason. A save changes only the spec's `loop`, from the version this tab read.
 */
export function AgentLoopTab({ agentId, blockedReason }: { agentId: string; blockedReason?: string }) {
  const spec = useAgentSpec(agentId);
  const kinds = useLoopKinds();
  const save = useSaveSpecPart(agentId);
  const stored = React.useMemo(() => split(spec.data?.spec.loop), [spec.data]);
  // Only what the person changed, so a newer read of the agent keeps its own settings under it.
  const [edit, setEdit] = React.useState<{ kind: string; changed: Settings } | null>(null);
  const [copyOpen, setCopyOpen] = React.useState(false);
  const settingsOf = (kind: string) => formFromSchema((kinds.data?.find((k) => k.kind === kind)?.settingsSchema ?? {}) as Schema);
  // A kind takes every setting it also has; the others stay in `stored` and `changed`, so choosing the first one again loses nothing.
  const own = edit && settingsOf(edit.kind).fields;
  const current =
    edit && own ? { kind: edit.kind, settings: pick({ ...stored.settings, ...edit.changed }, (name, value) => value !== undefined && (name in own || (edit.kind === stored.kind && name in stored.settings))) } : stored;
  const dirty = edit !== null && inOrder(current) !== inOrder(stored);
  const stale = save.error instanceof ApiError && save.error.code === 'stale_base';

  if (spec.isPending || kinds.isPending)
    return (
      <div className="flex flex-col gap-3" data-testid="agent-loop-loading">
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-16 w-full" />
        ))}
      </div>
    );
  if (spec.isError || kinds.isError)
    return <QueryError what="the agent's loop" error={spec.error ?? kinds.error} onRetry={() => void Promise.all([spec.refetch(), kinds.refetch()])} retrying={spec.isFetching || kinds.isFetching} />;

  const view = spec.data;
  const canEdit = view.canEdit && !blockedReason;
  const chosen = kinds.data.find((k) => k.kind === current.kind);
  const was = settingsOf(stored.kind);
  const dropped = was.order.filter((name) => name in stored.settings && !(name in settingsOf(current.kind).fields)).map((name) => was.fields[name].label);
  const send = async () => {
    // A newer copy saved meanwhile is read first, so "save mine" lands on it and changes only the loop.
    const base = stale ? (await spec.refetch()).data : view;
    if (!base) return;
    save.mutate({ base, part: 'loop', value: { kind: current.kind, ...current.settings } as Loop }, { onSuccess: () => (setEdit(null), setCopyOpen(false)) });
  };

  return (
    <div className="flex flex-col gap-4" data-testid="agent-loop">
      {blockedReason && view.canEdit && <p className="text-sm text-muted-foreground">{blockedReason}</p>}
      {stale && (
        <NewerCopyNotice
          testId="agent-loop-newer-copy"
          title="Someone else saved this agent"
          copyOpen={copyOpen}
          onToggleCopy={() => setCopyOpen((o) => !o)}
          openLabel="Show my choice"
          closeLabel="Hide my choice"
          actions={
            <>
              <Button size="sm" variant="outline" onClick={() => void send()} title="Save my loop on their version" data-testid="agent-loop-save-mine">
                Save mine
              </Button>
              <Button size="sm" variant="ghost" onClick={() => (setEdit(null), save.reset(), void spec.refetch())} data-testid="agent-loop-take-theirs">
                <RefreshCw className="size-3.5" /> Use theirs
              </Button>
            </>
          }
        >
          {(save.error as ApiError).message} Nothing was saved over their version.
          {copyOpen && <p className="mt-1">Your choice: {chosen?.name ?? current.kind}.</p>}
        </NewerCopyNotice>
      )}
      {!stale && <SaveProblem error={save.error} />}
      <SettingsSection title="Loop" description="How the agent works through a request. Every loop keeps approvals, the budget and the agent’s tool permissions.">
        <BuilderFieldset canEdit={canEdit}>
          <RadioGroup value={current.kind} onValueChange={(kind) => setEdit({ kind, changed: edit?.changed ?? {} })} className="grid gap-2" aria-label="Loop kind">
            {kinds.data.map((k) => (
              <LoopCard key={k.kind} kind={k} checked={k.kind === current.kind} />
            ))}
          </RadioGroup>
          {chosen && dropped.length > 0 && (
            <p role="status" className="text-sm text-muted-foreground" data-testid="agent-loop-dropped">{`${chosen.name} does not have these settings, so saving drops them: ${dropped.join(', ')}.`}</p>
          )}
        </BuilderFieldset>
      </SettingsSection>
      {chosen && Object.keys((chosen.settingsSchema as Schema).properties ?? {}).length > 0 && (
        <SettingsSection title={`${chosen.name} settings`} description={chosen.whenToUse}>
          <SchemaForm
            schema={chosen.settingsSchema as Schema}
            value={current.settings as never}
            idPrefix="agent-loop"
            readOnly={!canEdit}
            onChange={(next) => setEdit({ kind: current.kind, changed: { ...edit?.changed, ...changes(current.settings, next as Settings) } })}
            testId="agent-loop-settings"
          />
        </SettingsSection>
      )}
      {view.canEdit && <PageSaveActions dirty={dirty} saving={save.isPending} invalid={!!blockedReason || stale} onSave={() => void send()} onDiscard={() => (setEdit(null), save.reset())} status={save.isPending ? 'saving' : save.isError ? 'failed' : dirty ? 'unsaved' : 'saved'} testId="agent-loop-save" />}
    </div>
  );
}

/** One kind as a card: its name, what it does and when to use it, or why it cannot be chosen here. */
function LoopCard({ kind, checked }: { kind: LoopKind; checked: boolean }) {
  const id = `agent-loop-${kind.kind}`;
  return (
    <Label
      htmlFor={id}
      className={cn('flex items-start gap-3 rounded-lg border p-3 font-normal', kind.available ? 'cursor-pointer hover:bg-accent' : 'opacity-60', checked && 'border-primary')}
      data-testid={`agent-loop-card-${kind.kind}`}
      data-available={kind.available}
    >
      <RadioGroupItem id={id} value={kind.kind} disabled={!kind.available} className="mt-0.5" />
      <span className="flex min-w-0 flex-col gap-1">
        <span className="text-sm font-medium">{kind.name}</span>
        <span className="text-sm text-muted-foreground">{kind.available ? kind.description : (kind.unavailableReason ?? kind.description)}</span>
        {kind.available && <span className="text-xs text-muted-foreground">{kind.whenToUse}</span>}
      </span>
    </Label>
  );
}
